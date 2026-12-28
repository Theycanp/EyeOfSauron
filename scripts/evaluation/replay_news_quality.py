#!/usr/bin/env python3
"""Replay archived observations through the current news pipeline.

Reads a database *snapshot* and writes a new, isolated database. Reports arrive
in their original order, the learned prior only ever sees the past, and nothing
is delivered: the outbox of the replay database is never connected to a
notifier.

Model answers come from a recording, keyed by the exact question. With
``--live`` a question without an answer is put to the gateway and recorded, so
a second run is free and gives the same result. Without a recording every
model rests and the rules decide alone.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import heapq
import json
import logging
import sqlite3
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from argus.ai_gateway import ChatAnswer, ModelRouter, OpenAICompatibleGateway  # noqa: E402
from argus.ai_models import DEFAULT_CHAINS, KIND_QUOTA, AiSettings, ModelError  # noqa: E402
from argus.analysis import analyze_observation  # noqa: E402
from argus.attention import AttentionSettings  # noqa: E402
from argus.attention_engine import AttentionEngine  # noqa: E402
from argus.config import DigestConfig  # noqa: E402
from argus.coverage_model import CoverageExample, bundled_coverage_model, train_coverage_model  # noqa: E402
from argus.database import Database  # noqa: E402
from argus.digest_overview import OverviewWriter  # noqa: E402
from argus.digest_schedule import DigestScheduler  # noqa: E402
from argus.event_judge import RoutedEventJudge  # noqa: E402
from argus.event_linker import EventLinker, RoutedLinkJudge  # noqa: E402
from argus.event_pool import EventPoolProjector  # noqa: E402
from argus.models import Observation  # noqa: E402
from argus.sqlite_attention import assessment_json  # noqa: E402
from argus.triage import HeadlineTriage  # noqa: E402

COLUMNS = ("id,source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json,"
           "region,topic,source_tier,confidence,relevance,information_type")


class RecordedGateway:
    """The model gateway, answering from a file that several replays may share."""

    def __init__(self, path: Path, live: OpenAICompatibleGateway | None) -> None:
        self.path, self.live = path, live
        self.asked = self.input_tokens = self.output_tokens = 0
        self.answers: dict[str, list[object]] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                key, *answer = json.loads(line)
                self.answers[key] = answer

    def chat(self, model: str, system: str, user: str, *, max_tokens: int, timeout: float) -> ChatAnswer:
        key = hashlib.sha256(json.dumps([model, system, user], ensure_ascii=False).encode()).hexdigest()[:32]
        if key not in self.answers:
            if self.live is None:
                raise ModelError(KIND_QUOTA, "no recorded answer")
            answer = self.live.chat(model, system, user, max_tokens=max_tokens, timeout=max(timeout, 90))
            self.answers[key] = [answer.text, answer.input_tokens, answer.output_tokens]
            self.asked += 1
            self.input_tokens += answer.input_tokens or 0
            self.output_tokens += answer.output_tokens or 0
            with self.path.open("a", encoding="utf-8") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                stream.write(json.dumps([key, *self.answers[key]], ensure_ascii=False) + "\n")
        text, given, taken = self.answers[key]
        return ChatAnswer(str(text), given, taken)  # type: ignore[arg-type]


def epoch(day: str) -> int:
    return int(datetime.fromisoformat(f"{day}T00:00:00+00:00").timestamp())


def source_catalogue(snapshot: sqlite3.Connection) -> tuple[dict[str, tuple[str, int]], dict[str, int]]:
    payload = json.loads(snapshot.execute("SELECT payload_json FROM config_revisions WHERE active=1").fetchone()[0])
    sources = {item["id"]: (item["kind"], int(item.get("default_importance") or 3)) for item in payload.get("sources", [])}
    weights = {str(key): int(value) for key, value in payload.get("analysis", {}).get("region_weights", {}).items()}
    return sources, weights


def extra_reports(path: Path | None, begin: int, end: int) -> list[dict[str, Any]]:
    """Reports of a source the snapshot does not have yet, one JSON object a line,
    to see what the pipeline would have made of it."""
    if path is None:
        return []
    found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    found = sorted((row for row in found if begin <= row["fetched_at"] < end), key=lambda row: row["fetched_at"])
    return [{"region": "GLOBAL", "topic": "markets", "source_tier": "secondary", "confidence": 0.5, "relevance": 3, "summary": "",
             "information_type": "report", "attributes_json": "{}", "dedupe_scope": row["source_id"], "external_id": row["url"],
             **row, "id": 10**9 + begin % 10**8 + number} for number, row in enumerate(found)]


async def replay(args: argparse.Namespace) -> None:
    snapshot = sqlite3.connect(f"file:{args.snapshot}?mode=ro", uri=True)
    snapshot.row_factory = sqlite3.Row
    sources, region_weights = source_catalogue(snapshot)
    hints = {int(row[0]): str(row[1]) for row in snapshot.execute(
        "SELECT observation_id,rule_id FROM alerts WHERE observation_id IS NOT NULL AND notification_category='news'")}
    if args.output.exists():
        raise SystemExit(f"refusing to overwrite {args.output}")
    begin, end = epoch(args.start), epoch(args.end)
    clock = begin

    database = Database(args.output)
    database.connection.execute("PRAGMA synchronous=OFF")
    settings = replace(AttentionSettings(), **json.loads(args.settings.read_text())) if args.settings else AttentionSettings()
    database.attention.save_settings(settings, expected_revision=0, actor="replay", now=begin)
    router = None
    gateway = None
    if args.recording is not None:
        live = OpenAICompatibleGateway(args.live, api_key_env=args.api_key_env) if args.live else None
        gateway = RecordedGateway(args.recording, live)
        database.ai.save_settings(AiSettings(
            triage_headlines=not args.no_triage, review_pushes=True, review_digest=True, link_events=True, daily_calls=20000),
            expected_revision=0, actor="replay", now=begin)
        router = ModelRouter(gateway, database.ai, defaults=DEFAULT_CHAINS, clock=lambda: clock)  # type: ignore[arg-type]
    projector = EventPoolProjector(database)
    linker = EventLinker(database.attention, projector, RoutedLinkJudge(router) if router else None)
    triage = HeadlineTriage(database.attention, router if router and not args.no_triage else None)
    judge = RoutedEventJudge(router, clock=lambda: datetime.fromtimestamp(clock, database.zone).strftime("%m-%d %H:%M")) if router else None
    engine = AttentionEngine(database.attention, projector, topic="replay", judge=judge)
    scheduler = DigestScheduler(DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai"), database, topic="replay",
                                region_weights=region_weights, writer=OverviewWriter(router) if router and args.overview else None)
    scheduler.builder.projector = projector
    scheduler.event_reviewer, scheduler.item_reviewer = engine.review_digest_window, engine.review_digest_events
    if args.bundled_prior:
        database.coverage_model = bundled_coverage_model()
    rows = heapq.merge(
        map(dict, snapshot.execute(
            f"SELECT {COLUMNS} FROM observations WHERE fetched_at>=? AND fetched_at<? ORDER BY fetched_at,id", (begin, end))),
        extra_reports(args.extra, begin, end), key=lambda row: row["fetched_at"])
    for name in ("report_watermark", "link_watermark"):
        database.attention.set_state(name, "0", begin)
    step_end = begin + args.step
    next_training = begin + args.train_after * 86400
    pending = 0
    total = pushes = 0
    started = time.monotonic()

    async def flush(now: int) -> int:
        nonlocal clock
        clock = now
        while (graded := await triage.process_once(now))[0]:
            linker.remember(graded[1], now)
        while projector.project_pending(now=now, limit=500):
            pass
        while await linker.process_once(now):
            pass
        grown = linker.grown()
        pushed = await engine.process_once(now, also=grown)
        linker.settle_grown(grown, now)
        return pushed

    for row in rows:
        row["published_at"] = min(row["published_at"], row["fetched_at"])
        while row["fetched_at"] >= step_end:
            if pending:
                pushes += await flush(step_end)
                pending = 0
            clock = step_end
            await scheduler.process_once_async(step_end)
            if step_end >= next_training and not args.bundled_prior:
                examples = [CoverageExample(title, count) for title, count in database.attention.list_coverage_examples(
                    max(0, step_end - 60 * 86400), step_end - 36 * 3600, limit=30000)]
                database.coverage_model = train_coverage_model(examples) or database.coverage_model
                next_training += args.train_days * 86400
            step_end += args.step
        kind, prior = sources.get(row["source_id"], ("rss", 3))
        attributes = json.loads(row["attributes_json"])
        attributes.update({"source_kind": kind, "importance": prior, "source_tier": row["source_tier"]})
        analysis = analyze_observation(Observation(
            source_id=row["source_id"], publisher=row["publisher"], dedupe_scope=row["dedupe_scope"],
            external_id=row["external_id"], published_at=datetime.fromtimestamp(row["published_at"], UTC), title=row["title"],
            summary=row["summary"], url=row["url"], attributes=attributes, region=row["region"], topic=row["topic"],
            source_tier=row["source_tier"], confidence=row["confidence"], relevance=row["relevance"],
        ), coverage=database.coverage_model)
        with database.unit_of_work():
            database.connection.execute(
                "INSERT INTO observations(id,source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,"
                "attributes_json,importance,urgency,relevance,confidence,region,topic,source_tier,information_type,handling,"
                "processing_state,salience,assessment_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'analyzed',?,?)",
                (row["id"], row["source_id"], row["publisher"], row["dedupe_scope"], row["external_id"], row["published_at"],
                 row["fetched_at"], row["title"], row["summary"], row["url"], json.dumps(attributes, ensure_ascii=False),
                 analysis.importance, analysis.urgency, analysis.relevance, analysis.confidence, analysis.region, analysis.topic,
                 analysis.source_tier, row["information_type"], analysis.handling, analysis.salience, assessment_json(analysis)))
            if hints.get(row["id"]) in settings.gated_rules:
                database.attention.add_rule_hint(row["id"], hints[row["id"]])
        pending += 1
        total += 1
    pushes += await flush(step_end)
    calls = {str(row[0]): [row[1], row[2], row[3], row[4]] for row in database.connection.execute(
        "SELECT purpose,COUNT(*),SUM(status='failed'),SUM(input_tokens),SUM(output_tokens) FROM ai_calls GROUP BY purpose")}
    print(json.dumps({"start": args.start, "observations": total, "pushes": pushes, "calls": calls,
                      "asked_live": gateway.asked if gateway else 0, "seconds": round(time.monotonic() - started, 1)}))
    database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--extra", type=Path, help="reports of further sources, one JSON object a line")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", required=True, help="first UTC day, YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="exclusive UTC day, YYYY-MM-DD")
    parser.add_argument("--step", type=int, default=300, help="seconds of arrivals processed together")
    parser.add_argument("--train-days", type=int, default=3, help="days between refits of the learned prior")
    parser.add_argument("--train-after", type=int, default=14, help="days of history before the first fit")
    parser.add_argument("--recording", type=Path, help="JSONL file with model answers; without it the rules decide alone")
    parser.add_argument("--live", help="address of a gateway for questions without a recorded answer")
    parser.add_argument("--api-key-env", default="ARGUS_ANALYSIS_API_KEY")
    parser.add_argument("--no-triage", action="store_true", help="leave out the first look at headlines")
    parser.add_argument("--overview", action="store_true", help="also write the digest overviews")
    parser.add_argument("--bundled-prior", action="store_true", help="use the shipped vocabulary prior, as a fresh installation does")
    parser.add_argument("--settings", type=Path, help="JSON file with overrides for the attention settings")
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(replay(parser.parse_args()))


if __name__ == "__main__":
    main()
