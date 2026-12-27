#!/usr/bin/env python3
"""Replay archived observations through the current news pipeline.

Reads a database *snapshot* and writes a new, isolated database. Reports arrive
in their original order, the learned prior only ever sees the past, and nothing
is delivered: the outbox of the replay database is never connected to a
notifier. Model review stays off unless a recorded judgement file is supplied.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import sqlite3
import sys
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from argus.analysis import analyze_observation  # noqa: E402
from argus.attention import AttentionSettings  # noqa: E402
from argus.attention_engine import AttentionEngine  # noqa: E402
from argus.coverage_model import CoverageExample, bundled_coverage_model, train_coverage_model  # noqa: E402
from argus.database import Database  # noqa: E402
from argus.digest import ITEM_REVIEW_PASSES, DigestBuilder  # noqa: E402
from argus.attention import EventJudgement  # noqa: E402
from argus.ai_models import AiSettings, AiUnavailable  # noqa: E402
from argus.event_judge import JudgeCandidate  # noqa: E402
from argus.event_linker import EventLinker, LinkQuestion  # noqa: E402
from argus.event_pool import EventPoolProjector  # noqa: E402
from argus.models import Observation  # noqa: E402
from argus.sqlite_attention import assessment_json  # noqa: E402


class RecordedJudge:
    """Answers from a file so a replay is repeatable and never calls a model.

    Unknown candidates are appended to ``missing``; judging that file once and
    replaying again measures the reviewed pipeline without live requests.
    """

    def __init__(self, recorded: Path | None, missing: Path | None) -> None:
        self.answers = json.loads(recorded.read_text(encoding="utf-8")) if recorded and recorded.exists() else {}
        self.missing = missing
        self.requests = 0

    @staticmethod
    def key(candidate: JudgeCandidate) -> str:
        return hashlib.sha256(json.dumps([candidate.titles, candidate.publishers], ensure_ascii=False).encode()).hexdigest()[:24]

    def ready(self) -> bool:
        return True

    async def judge(self, candidates: Sequence[JudgeCandidate], *, purpose: str) -> tuple[Mapping[str, EventJudgement], str]:
        self.requests += 1
        result = {}
        for candidate in candidates:
            key = self.key(candidate)
            if key in self.answers:
                importance, interrupt, headline, reason = self.answers[key]
                result[candidate.event_key] = EventJudgement(importance, interrupt, headline, reason)
            elif self.missing is not None:
                with self.missing.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"key": key, **asdict(candidate)}, ensure_ascii=False) + "\n")
        if not result:
            raise AiUnavailable("recorded", "no recorded judgement")
        return result, "recorded"


class RecordedLinkJudge:
    """Same idea for same-event questions; one answer per pair of headlines."""

    def __init__(self, recorded: Path | None, missing: Path | None) -> None:
        self.answers = json.loads(recorded.read_text(encoding="utf-8")) if recorded and recorded.exists() else {}
        self.missing = missing
        self.requests = 0

    @staticmethod
    def key(left: Sequence[str], right: Sequence[str]) -> str:
        return hashlib.sha256(json.dumps([list(left)[:3], list(right)[:2]], ensure_ascii=False).encode()).hexdigest()[:24]

    def ready(self) -> bool:
        return True

    async def same_events(self, questions: Sequence[LinkQuestion]) -> tuple[Mapping[str, frozenset[str]], str]:
        self.requests += 1
        result = {}
        for question in questions:
            keys = [self.key(question.titles, item.titles) for item in question.candidates]
            if all(key in self.answers for key in keys):
                result[question.event_key] = frozenset(
                    item.event_key for key, item in zip(keys, question.candidates, strict=True) if self.answers[key])
            elif self.missing is not None:
                with self.missing.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"event": question.titles[:3], "candidates": [
                        [key, item.titles[:2]] for key, item in zip(keys, question.candidates, strict=True)]}, ensure_ascii=False) + "\n")
        return result, "recorded"


COLUMNS = ("id,source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json,"
           "region,topic,source_tier,confidence,relevance,information_type")


def epoch(day: str) -> int:
    return int(datetime.fromisoformat(f"{day}T00:00:00+00:00").timestamp())


def source_catalogue(snapshot: sqlite3.Connection) -> tuple[dict[str, tuple[str, int]], dict[str, int]]:
    payload = json.loads(snapshot.execute("SELECT payload_json FROM config_revisions WHERE active=1").fetchone()[0])
    sources = {item["id"]: (item["kind"], int(item.get("default_importance") or 3)) for item in payload.get("sources", [])}
    weights = {str(key): int(value) for key, value in payload.get("analysis", {}).get("region_weights", {}).items()}
    return sources, weights


async def replay(args: argparse.Namespace) -> None:
    snapshot = sqlite3.connect(f"file:{args.snapshot}?mode=ro", uri=True)
    snapshot.row_factory = sqlite3.Row
    sources, region_weights = source_catalogue(snapshot)
    hints = {int(row[0]): str(row[1]) for row in snapshot.execute(
        "SELECT observation_id,rule_id FROM alerts WHERE observation_id IS NOT NULL AND notification_category='news'")}
    if args.output.exists():
        raise SystemExit(f"refusing to overwrite {args.output}")
    database = Database(args.output)
    database.connection.execute("PRAGMA synchronous=OFF")
    settings = replace(AttentionSettings(), **json.loads(args.settings.read_text())) if args.settings else AttentionSettings()
    database.attention.save_settings(settings, expected_revision=0, actor="replay", now=epoch(args.start))
    reviewed, linked = bool(args.judgements or args.missing), bool(args.link_judgements or args.missing_links)
    database.ai.save_settings(AiSettings(review_pushes=reviewed, review_digest=reviewed, link_events=linked),
                              expected_revision=0, actor="replay", now=epoch(args.start))
    projector = EventPoolProjector(database)
    judge = RecordedJudge(args.judgements, args.missing) if reviewed else None
    link_judge = RecordedLinkJudge(args.link_judgements, args.missing_links) if linked else None
    linker = EventLinker(database.attention, projector, link_judge)
    if args.bundled_prior:
        database.coverage_model = bundled_coverage_model()
    engine = AttentionEngine(database.attention, projector, topic="replay", judge=judge)
    begin, end = epoch(args.start), epoch(args.end)
    rows = snapshot.execute(
        f"SELECT {COLUMNS} FROM observations WHERE fetched_at>=? AND fetched_at<? ORDER BY fetched_at,id", (begin, end))
    database.attention.set_state("report_watermark", "0", begin)
    database.attention.set_state("link_watermark", "0", begin)
    step_end = begin + args.step
    next_digest = begin - begin % 86400 + 12 * 3600
    next_training = begin + args.train_after * 86400
    pending = 0
    total = pushes = 0
    started = time.monotonic()

    async def flush(now: int) -> int:
        while projector.project_pending(now=now, limit=500):
            pass
        while await linker.process_once(now):
            pass
        grown = linker.grown()
        pushed = await engine.process_once(now, also=grown)
        linker.settle_grown(grown, now)
        return pushed

    for record in rows:
        row = dict(record)
        row["published_at"] = min(row["published_at"], row["fetched_at"])
        while row["fetched_at"] >= step_end:
            if pending:
                pushes += await flush(step_end)
                pending = 0
            if step_end >= next_digest:
                await engine.review_digest_window(next_digest - 86400, next_digest, step_end)
                day = datetime.fromtimestamp(next_digest, UTC).date().isoformat()
                builder = DigestBuilder(database, region_weights=region_weights, projector=projector)
                for _ in range(ITEM_REVIEW_PASSES):
                    await engine.review_digest_events(builder.selected_keys(
                        period_start=next_digest - 86400, period_end=next_digest, created_at=step_end), next_digest - 86400, step_end)
                document = builder.build_and_save(
                    digest_key=f"daily:{day}", period_start=next_digest - 86400, period_end=next_digest,
                    timezone="Asia/Shanghai", created_at=step_end)
                database.publish_digest(document.digest_key, document.version, step_end)
                next_digest += 86400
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
    print(json.dumps({"judge_calls": judge.requests if judge else 0, "link_calls": link_judge.requests if link_judge else 0, "observations": total, "pushes": pushes, "seconds": round(time.monotonic() - started, 1)}))
    database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--start", required=True, help="first UTC day, YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="exclusive UTC day, YYYY-MM-DD")
    parser.add_argument("--step", type=int, default=300, help="seconds of arrivals processed together")
    parser.add_argument("--train-days", type=int, default=3, help="days between refits of the learned prior")
    parser.add_argument("--train-after", type=int, default=14, help="days of history before the first fit")
    parser.add_argument("--judgements", type=Path, help="recorded model answers, JSON")
    parser.add_argument("--missing", type=Path, help="append candidates without a recorded answer to this JSONL file")
    parser.add_argument("--link-judgements", type=Path, help="recorded same-event answers, JSON")
    parser.add_argument("--missing-links", type=Path, help="append unanswered same-event questions to this JSONL file")
    parser.add_argument("--bundled-prior", action="store_true", help="use the shipped vocabulary prior, as a fresh installation does")
    parser.add_argument("--settings", type=Path, help="JSON file with overrides for the attention settings")
    logging.basicConfig(level=logging.ERROR)
    asyncio.run(replay(parser.parse_args()))


if __name__ == "__main__":
    main()
