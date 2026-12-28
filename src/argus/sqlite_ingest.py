"""SQLite store for what the collectors bring in and for the state of each source."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from .agenda import save_agenda
from .analysis import NEWS_SOURCE_KINDS, InformationAnalysis, analyze_observation
from .models import AlertCandidate, FeedFetchResult, IngestReport, Observation, SourceState
from .rules import RuleSet
from .source_watch import (
    CONSOLE_ONLY, DAY, HOUR, QUIET_REVIEW_SECONDS, REPORT_NEWS_AFTER, address_and_title, away_periods, clock, duration, failure_reason, headline_words, item_identity,
    judge_board, judge_silence, list_names, report_after, says_something_else,
)
from .sqlite_attention import SQLiteAttention, assessment_json
from .sqlite_markets import SQLiteMarkets
from .util import sanitize_error, to_epoch

# From this many failing at once the cause is not the sources.
WIDESPREAD_OUTAGE_SOURCES = 6
WIDESPREAD_OUTAGE_WINDOW = 1800
WIDESPREAD_REPORT_AFTER = HOUR
# A changed headline counts while its story is young; older pages are only tidied up.
REVISION_WINDOW = 3 * DAY
MAX_HEADLINES = 6
# An item is remembered while it is listed and a month beyond. Without a date
# there is nothing else to tell an old one by, so those stay for longer.
FORGET_AFTER, FORGET_UNDATED_AFTER = 30 * DAY, 400 * DAY


def create_ingest_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS seen_items ("
        "dedupe_scope TEXT NOT NULL, external_id TEXT NOT NULL, first_seen_at INTEGER NOT NULL, last_listed_at INTEGER NOT NULL, "
        # Headlines the item carried besides the stored one, one per line. More
        # than none means it was edited; most edits say nothing new.
        "undated INTEGER NOT NULL DEFAULT 0, other_titles TEXT NOT NULL DEFAULT '', PRIMARY KEY(dedupe_scope, external_id)) WITHOUT ROWID")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS source_watch ("
        "source_id TEXT PRIMARY KEY, publisher TEXT NOT NULL DEFAULT '', section TEXT NOT NULL DEFAULT '', "
        "last_new_at INTEGER, longest_pause INTEGER NOT NULL DEFAULT 0, signature TEXT, "
        # The message that told the owner about an outage, and when to look again.
        "report_key INTEGER, report_after INTEGER NOT NULL DEFAULT 0, "
        "quiet_since INTEGER, quiet_usual INTEGER, quiet_reported INTEGER NOT NULL DEFAULT 0)")


@dataclass(slots=True)
class _Known:
    """What is remembered about a listed item."""

    observation_id: int | None = None
    source_id: str = ""
    title: str = ""
    salience: float | None = None
    fetched_at: int = 0
    first_seen_at: int = 0
    last_listed_at: int = 0
    other_titles: str = ""


@dataclass(frozen=True, slots=True)
class _Arrival:
    """An item to store, already assessed; ``revises`` names the earlier version."""

    observation: Observation
    analysis: InformationAnalysis
    assessment: str | None
    revises: int | None = None


class IngestStore:
    """Part of ``Database``: items as they arrive, once each, and source health."""

    # What was published longer ago than this has been removed on purpose.
    retention_seconds = 90 * DAY
    _silence_review_due: int | None = None

    def get_source_state(self, source_id: str) -> SourceState:
        row = self.connection.execute("SELECT * FROM collector_state WHERE source_id = ?", (source_id,)).fetchone()
        if row is None:
            with self.connection:
                self.connection.execute("INSERT OR IGNORE INTO collector_state(source_id) VALUES (?)", (source_id,))
            row = self.connection.execute("SELECT * FROM collector_state WHERE source_id = ?", (source_id,)).fetchone()
        return SourceState(
            source_id=source_id,
            initialized=bool(row["initialized"]),
            etag=row["etag"],
            last_modified=row["last_modified"],
            last_attempt_at=row["last_attempt_at"],
            last_success_at=row["last_success_at"],
            consecutive_failures=int(row["consecutive_failures"]),
            outage_alerted=bool(row["outage_alerted"]),
            outage_started_at=row["outage_started_at"],
            cursor=row["cursor"],
        )

    # --- new, revised, seen or too old ------------------------------------------
    def _recall(self, scope: str, items: Sequence[Observation]) -> dict[str, _Known]:
        """Everything known about these items, under every spelling of their identity."""
        spellings: dict[str, str] = {}
        for item in items:
            identity = item_identity(item.external_id)
            spellings[identity] = spellings[item.external_id] = identity
            if identity.startswith("https://"):
                spellings[f"http://{identity[8:]}"] = identity
                if item.external_id == item.url:
                    # Until schema 34 an entry without an identifier was known by both.
                    spellings[address_and_title(item.url, item.title)] = identity
        known: dict[str, _Known] = {}
        names = json.dumps(list(spellings), ensure_ascii=False)
        columns = "SELECT id,external_id,source_id,title,salience,fetched_at FROM observations WHERE dedupe_scope=? AND "
        rows: list[sqlite3.Row] = []
        for spelling, identity in spellings.items():
            if spelling.startswith(f"{identity}#"):
                # Older versions stored one row for each edit of the page.
                rows += self.connection.execute(
                    columns + "external_id>? AND external_id<? ORDER BY id DESC LIMIT 1", (scope, f"{identity}#", f"{identity}$")).fetchall()
        rows += self.connection.execute(columns + "external_id IN (SELECT value FROM json_each(?)) ORDER BY id", (scope, names)).fetchall()
        for row in rows:
            identity = spellings.get(str(row["external_id"])) or item_identity(str(row["external_id"]))
            known[identity] = _Known(int(row["id"]), str(row["source_id"]), str(row["title"]), row["salience"], int(row["fetched_at"]),
                                     int(row["fetched_at"]))
        for row in self.connection.execute(
                "SELECT * FROM seen_items WHERE dedupe_scope=? AND external_id IN (SELECT value FROM json_each(?))", (scope, names)):
            memory = known.setdefault(str(row["external_id"]), _Known())
            memory.first_seen_at, memory.last_listed_at = int(row["first_seen_at"]), int(row["last_listed_at"])
            memory.other_titles = str(row["other_titles"])
        return known

    def _sort_items(self, items: Iterable[Observation], *, initialized: bool, now: int) -> tuple[list[_Arrival], list[tuple[Any, ...]]]:
        """Decide once, before the write lock is taken, what each listed item is.

        Returns what has to be stored and what has to be remembered.
        """
        arrivals: list[_Arrival] = []
        memories: dict[tuple[str, str], tuple[Any, ...]] = {}
        listed: dict[str, dict[str, Observation]] = {}
        for item in items:
            if item.attributes.get("live_state") is True or item.attributes.get("stateful") is True:
                arrivals.append(self._assess(item, initialized=initialized))  # a state of now, not a listed document
            else:
                listed.setdefault(item.dedupe_scope, {}).setdefault(item_identity(item.external_id), item)
        for scope, entries in listed.items():
            known = self._recall(scope, list(entries.values()))
            for identity, item in entries.items():
                item = replace(item, external_id=identity)
                undated = item.attributes.get("published_at_inferred") is True
                memory = known.get(identity)
                if memory is None:
                    if initialized and not undated and to_epoch(item.published_at) < now - self.retention_seconds:
                        continue
                    arrivals.append(self._assess(item, initialized=initialized))
                    memories[(scope, identity)] = (scope, identity, now, now, int(undated), "")
                    continue
                titles = memory.other_titles
                if self._reworded(item, memory):
                    revision = self._revision(item, memory, now)
                    if revision is not None:
                        arrivals.append(revision)
                    # The stored headline is known anyway; remember the other one.
                    titles = "\n".join([*titles.splitlines(), " ".join(headline_words(item.title if revision is None else memory.title))])
                if titles != memory.other_titles or memory.last_listed_at < now - DAY:
                    memories[(scope, identity)] = (scope, identity, memory.first_seen_at or now, now, int(undated), titles)
        return arrivals, list(memories.values())

    def _assess(self, item: Observation, *, initialized: bool, revises: int | None = None) -> _Arrival:
        analysis = analyze_observation(item, coverage=self.coverage_model)
        assessment = assessment_json(analysis)
        if not initialized and item.attributes.get("live_state") is not True:
            # The first poll returns what was already there. It may
            # confirm an event, but it is never news to the reader, and
            # an item without a date cannot be placed in time at all.
            undated = item.attributes.get("published_at_inferred") is True
            if assessment is not None:
                assessment = json.dumps({**json.loads(assessment), "baseline": True, **({"undated": True} if undated else {})},
                                        ensure_ascii=False, separators=(",", ":"))
            if undated:
                analysis = replace(analysis, handling="archive")
        return _Arrival(item, analysis, assessment, revises)

    @staticmethod
    def _reworded(item: Observation, memory: _Known) -> bool:
        words, others = " ".join(headline_words(item.title)), memory.other_titles.splitlines()
        return (memory.observation_id is not None and len(others) < MAX_HEADLINES
                and words not in others and words != " ".join(headline_words(memory.title)))

    def _revision(self, item: Observation, memory: _Known, now: int) -> _Arrival | None:
        """The new version of a known item, if its headline says something else now."""
        # Another section may word the same story differently from the start, and
        # nobody knows when a headline changed that was not watched before.
        if memory.source_id != item.source_id or memory.fetched_at < now - REVISION_WINDOW or not memory.last_listed_at:
            return None
        # The page keeps its first date, but what it says now was not known then.
        revised = replace(item, published_at=datetime.fromtimestamp(now, UTC), attributes={
            **item.attributes, "revises": memory.observation_id, "earlier_title": memory.title, "first_published_at": to_epoch(item.published_at)})
        arrival = self._assess(revised, initialized=True, revises=memory.observation_id)
        weightier = (memory.salience is not None and arrival.analysis.salience is not None
                     and arrival.analysis.salience >= memory.salience + 8.0)
        return arrival if weightier or says_something_else(memory.title, item.title) else None

    def _store_arrival(self, arrival: _Arrival, *, first_poll: bool, rules: RuleSet, now: int) -> int | None:
        """Insert one item; returns the number of notifications it queued."""
        observation, analysis = arrival.observation, arrival.analysis
        if arrival.revises is not None:
            # The newest version carries the identity; the earlier one stays as
            # evidence under a derived name.
            self.connection.execute(
                "UPDATE observations SET external_id=substr(external_id,1,480)||'~'||id WHERE id=?", (arrival.revises,))
        cursor = self.connection.execute(
            """
            INSERT INTO observations(
                source_id, publisher, dedupe_scope, external_id,
                published_at, fetched_at, title, summary, url, attributes_json,
                importance, urgency, relevance, confidence, region, topic,
                source_tier, information_type, handling, processing_state,
                salience, assessment_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dedupe_scope, external_id) DO NOTHING
            """,
            (
                observation.source_id,
                observation.publisher,
                observation.dedupe_scope,
                observation.external_id,
                to_epoch(observation.published_at),
                now,
                observation.title,
                observation.summary,
                observation.url,
                json.dumps(observation.attributes, ensure_ascii=False, sort_keys=True),
                analysis.importance,
                analysis.urgency,
                analysis.relevance,
                analysis.confidence,
                analysis.region,
                analysis.topic,
                analysis.source_tier,
                analysis.information_type,
                analysis.handling,
                observation.processing_state,
                analysis.salience,
                arrival.assessment,
            ),
        )
        if cursor.rowcount != 1:
            return None
        observation_id = int(cursor.lastrowid)
        for document in observation.content_documents:
            self._insert_content_document(observation_id, document, now)
        # A first successful poll establishes the deduplication baseline.
        # Persist feed-provided content, but do not unexpectedly crawl all
        # historical article URLs from that initial batch.
        if not first_poll and observation.content_fetch is not None:
            self._enqueue_content_fetch(observation_id, observation.content_fetch, now, again=arrival.revises is not None)
        queued = 0
        if not first_poll or observation.attributes.get("live_state") is True:
            for candidate in rules.evaluate(observation, now):
                if "notification_priority" in observation.attributes:
                    # A check of this server and a move of the markets write their own
                    # message; the rule only says whether the owner wants it.
                    candidate = replace(candidate, title=observation.title, message=observation.summary,
                                        priority=int(observation.attributes["notification_priority"]))
                if candidate.rule_id in self.gated_rules and candidate.category == "news":
                    SQLiteAttention(self).add_rule_hint(observation_id, candidate.rule_id)
                elif self._insert_alert(candidate, observation_id, now):
                    queued += 1
                    self.connection.execute("UPDATE observations SET handling = 'immediate' WHERE id = ?", (observation_id,))
        return queued

    def record_source_success(
        self,
        source_id: str,
        result: FeedFetchResult,
        rules: RuleSet,
        now: int,
        default_topic: str,
        duration_ms: int | None = None,
    ) -> IngestReport:
        state = self.get_source_state(source_id)
        arrivals, memories = self._sort_items(result.observations, initialized=state.initialized, now=now)
        inserted = 0
        queued = 0
        with self.unit_of_work():
            for arrival in arrivals:
                alerts = self._store_arrival(arrival, first_poll=not state.initialized, rules=rules, now=now)
                if alerts is not None:
                    inserted += 1
                    queued += alerts
            self.connection.executemany(
                "INSERT INTO seen_items(dedupe_scope,external_id,first_seen_at,last_listed_at,undated,other_titles) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(dedupe_scope,external_id) DO UPDATE SET last_listed_at=excluded.last_listed_at,other_titles=excluded.other_titles",
                memories)
            if result.quotes:
                SQLiteMarkets(self).record(source_id, result.quotes, now)
            if result.agenda:
                save_agenda(self, result.agenda, now)
            self._note_movement(source_id, result, inserted, now)
            recovery_queued = self._report_recovery(source_id, state, default_topic, now)
            queued += int(recovery_queued)
            self.connection.execute(
                """
                UPDATE collector_state
                SET initialized = 1,
                    etag = ?,
                    last_modified = ?,
                    last_attempt_at = ?,
                    last_success_at = ?,
                    consecutive_failures = 0,
                    outage_alerted = 0,
                    outage_started_at = NULL,
                    last_error = NULL,
                    cursor = ?,
                    last_duration_ms = ?,
                    last_error_kind = NULL,
                    last_http_status = NULL,
                    poll_count = poll_count + 1,
                    success_count = success_count + 1,
                    last_observation_count = ?,
                    last_alert_count = ?,
                    last_warning = ?
                WHERE source_id = ?
                """,
                (
                    result.etag,
                    result.last_modified,
                    now,
                    now,
                    result.cursor,
                    duration_ms,
                    inserted,
                    queued,
                    "; ".join(result.warnings)[:1024] if result.warnings else None,
                    source_id,
                ),
            )
        if self._silence_review_due is None:
            self._silence_review_due = now + HOUR  # let every source answer once after a start
        elif now >= self._silence_review_due:
            self._silence_review_due = now + QUIET_REVIEW_SECONDS
            self.review_silent_sources(now, default_topic)
        return IngestReport(
            inserted_observations=inserted,
            queued_alerts=queued,
            baseline_created=not state.initialized,
            recovery_queued=recovery_queued,
        )

    # --- silence --------------------------------------------------------------------
    def _note_movement(self, source_id: str, result: FeedFetchResult, inserted: int, now: int) -> None:
        """Remember when a source last brought something it had not brought before."""
        signature = None
        first = result.observations[0] if result.observations else None
        publisher, section = (first.publisher, str(first.attributes.get("section") or "")) if first is not None else ("", "")
        if result.hot_entries:
            signature = hashlib.sha256("\n".join(sorted(entry.title for entry in result.hot_entries)).encode()).hexdigest()[:32]
            row = self.connection.execute("SELECT signature FROM source_watch WHERE source_id=?", (source_id,)).fetchone()
            if row is not None and row["signature"] == signature:
                return
        elif not inserted:
            return
        self.connection.execute(
            "INSERT INTO source_watch(source_id,publisher,section,last_new_at,signature) VALUES(?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "publisher=excluded.publisher,section=excluded.section,"
            "longest_pause=MAX(longest_pause,excluded.last_new_at-COALESCE(last_new_at,excluded.last_new_at)),"
            "last_new_at=excluded.last_new_at,signature=excluded.signature,quiet_since=NULL,quiet_usual=NULL,quiet_reported=0",
            (source_id, publisher, section, now, signature))

    def review_silent_sources(self, now: int, topic: str) -> list[str]:
        """Find sources that answer normally but stopped bringing anything new.

        A feed that moved to another address often keeps answering for years. Its
        own history says how long it may pause; the owner is told once.
        """
        with self.unit_of_work():
            self.connection.execute(
                "DELETE FROM seen_items WHERE last_listed_at<? AND (undated=0 OR last_listed_at<?)", (now - FORGET_AFTER, now - FORGET_UNDATED_AFTER))
        arrivals: dict[str, list[int]] = {}
        everybody: list[int] = []
        for row in self.connection.execute(
                "SELECT DISTINCT source_id,fetched_at FROM observations WHERE fetched_at>=? ORDER BY fetched_at", (now - self.retention_seconds,)):
            arrivals.setdefault(str(row[0]), []).append(int(row[1]))
            everybody.append(int(row[1]))
        away = away_periods([*everybody, now])
        found: list[tuple[str, int, int, bool]] = []
        healthy = self.connection.execute(
            "SELECT r.source_id,r.kind,w.last_new_at,w.longest_pause,w.quiet_reported FROM source_runtime r "
            "JOIN collector_state c ON c.source_id=r.source_id LEFT JOIN source_watch w ON w.source_id=r.source_id "
            "WHERE r.configured_enabled=1 AND c.consecutive_failures=0 AND c.last_success_at>=?", (now - DAY,)).fetchall()
        for row in healthy:
            source_id = str(row["source_id"])
            if row["kind"] == "hot_board" and row["last_new_at"] is not None:
                silence = judge_board(int(row["last_new_at"]), int(row["longest_pause"]), now)
                since = int(row["last_new_at"])
            elif row["kind"] in NEWS_SOURCE_KINDS and source_id in arrivals:
                since = arrivals[source_id][-1]
                silence = judge_silence(arrivals[source_id], now, away)
            else:
                continue
            if silence is not None and silence.unusual:
                found.append((source_id, since, silence.usual, bool(row["quiet_reported"])))
        # A third of all sources does not fall silent at once; then the fault is here.
        if len(found) > 3 and 3 * len(found) > len(healthy):
            return []
        told = [item for item in found if not item[3]]
        with self.unit_of_work():
            self.connection.execute(
                "UPDATE source_watch SET quiet_since=NULL,quiet_usual=NULL WHERE source_id NOT IN (SELECT value FROM json_each(?))",
                (json.dumps([item[0] for item in found]),))
            for source_id, since, usual, _ in found:
                self.connection.execute(
                    "INSERT INTO source_watch(source_id,last_new_at,quiet_since,quiet_usual,quiet_reported) VALUES(?,?,?,?,1) ON CONFLICT(source_id) "
                    "DO UPDATE SET quiet_since=excluded.quiet_since,quiet_usual=excluded.quiet_usual,quiet_reported=1", (source_id, since, since, usual))
            if told:
                names = self.source_names(item[0] for item in told)
                lines = [f"· {names[source_id]}：{duration(now - since)}没有新内容，平时最多隔 {duration(usual)}" for source_id, since, usual, _ in told[:8]]
                if len(told) > 8:
                    lines.append(f"· 另有 {len(told) - 8} 个")
                self._insert_alert(AlertCandidate(
                    rule_id="system.source_quiet", category="system", dedupe_key=f"source-quiet:{told[0][0]}:{told[0][1]}",
                    title=f"{names[told[0][0]]}很久没有新内容" if len(told) == 1 else f"{len(told)} 个来源很久没有新内容",
                    message="\n".join([*lines, "", "网站能正常打开，只是内容停住了，多半是对方换了地址或停更。其他来源照常，有空时到“来源”页看看是否要换掉。"]),
                    priority=2, tags=("zzz",), click_url="", topic=topic), None, now)
        return [item[0] for item in found]

    # --- outages --------------------------------------------------------------------
    def source_names(self, source_ids: Iterable[str]) -> dict[str, str]:
        """Names a reader knows, with the section where a publisher has several."""
        names = {str(row[0]): (str(row[1]), str(row[2])) for row in self.connection.execute(
            "SELECT source_id,publisher,section FROM source_watch WHERE publisher!=''")}
        row = self.connection.execute("SELECT payload_json FROM config_revisions WHERE active=1 ORDER BY revision DESC LIMIT 1").fetchone()
        try:
            configured = json.loads(row[0]).get("sources", []) if row is not None else []
        except (AttributeError, TypeError, ValueError):
            configured = []
        for source in configured:
            if isinstance(source, Mapping) and source.get("id") and source.get("publisher"):
                names[str(source["id"])] = (str(source["publisher"]), str(source.get("section") or ""))
        result = {}
        for source_id in dict.fromkeys(source_ids):
            if source_id not in names:
                row = self.connection.execute(
                    "SELECT publisher,COALESCE(json_extract(attributes_json,'$.section'),'') FROM observations WHERE source_id=? "
                    "ORDER BY id DESC LIMIT 1", (source_id,)).fetchone()
                names[source_id] = (str(row[0]), str(row[1])) if row is not None else (source_id, "")
            publisher, section = names[source_id]
            several = sum(1 for other, _ in names.values() if other == publisher) > 1
            result[source_id] = f"{publisher}（{section}）" if several and section and section != publisher else publisher
        return result

    def _failing(self, threshold: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT c.source_id,c.outage_started_at,c.outage_alerted,c.last_error,c.last_error_kind,COALESCE(r.kind,'') AS kind,"
            "COALESCE(w.report_after,0) AS report_after FROM collector_state c LEFT JOIN source_runtime r ON r.source_id=c.source_id "
            "LEFT JOIN source_watch w ON w.source_id=c.source_id WHERE c.consecutive_failures>=? AND c.outage_started_at IS NOT NULL "
            "AND COALESCE(r.configured_enabled,1)=1 ORDER BY c.outage_started_at,c.source_id", (threshold,)).fetchall()

    def _mark_reported(self, rows: Sequence[sqlite3.Row], flag: int, key: int) -> None:
        self.connection.executemany("UPDATE collector_state SET outage_alerted=? WHERE source_id=?", [(flag, row["source_id"]) for row in rows])
        self.connection.executemany(
            "INSERT INTO source_watch(source_id,report_key) VALUES(?,?) ON CONFLICT(source_id) DO UPDATE SET report_key=excluded.report_key",
            [(row["source_id"], key) for row in rows])

    def _report_outages(self, source_id: str, threshold: int, topic: str, now: int, extra_wait: int) -> bool:
        """Tell the owner about outages that last, all of them in one message."""
        failing = [row for row in self._failing(threshold) if row["kind"] not in CONSOLE_ONLY]
        current = next((row for row in failing if row["source_id"] == source_id), None)
        if current is None or current["outage_alerted"]:
            return False
        started = int(current["outage_started_at"])
        # Only sources that broke at about the same time share a cause. Feeds that
        # have been gone for days, or were switched off, say nothing about today.
        together = [row for row in failing if abs(int(row["outage_started_at"]) - started) <= WIDESPREAD_OUTAGE_WINDOW and row["kind"] != "host"]
        told = next((row for row in together if row["outage_alerted"] == 2), None)
        fresh = [row for row in together if not row["outage_alerted"]]
        if current in together and told is not None:
            key = self.connection.execute("SELECT report_key FROM source_watch WHERE source_id=?", (told["source_id"],)).fetchone()
            self._mark_reported([current], 2, int(key[0]) if key is not None and key[0] is not None else started)
            return False
        if current in together and len(fresh) >= WIDESPREAD_OUTAGE_SOURCES:
            if now - started < WIDESPREAD_REPORT_AFTER:
                return False
            begin = min(int(row["outage_started_at"]) for row in fresh)
            enabled = int(self.connection.execute("SELECT COUNT(*) FROM source_runtime WHERE configured_enabled=1").fetchone()[0])
            self._mark_reported(fresh, 2, begin)
            return self._insert_alert(AlertCandidate(
                rule_id="system.source_failure", category="system", dedupe_key=f"source-failure:widespread:{begin}",
                title=f"新闻采集大面积中断：{len(fresh)} 个来源读不到",
                message=(f"从 {clock(begin)} 起，{enabled} 个来源里有 {len(fresh)} 个同时读不到，多半是家里的网络或代理出了问题。\n\n"
                         "恢复之前，重要新闻可能会漏掉或晚到。请看看路由器和代理是否正常；恢复后会自动补收，并再告诉你一声。"),
                priority=4, tags=("warning",), click_url="", topic=topic,
                incident_key=f"system:sources:{begin}", incident_kind="stateful"), None, now)

        def due(row: sqlite3.Row, share: float) -> bool:
            wait = max(report_after(str(row["kind"])), extra_wait) * share
            return now >= int(row["outage_started_at"]) + wait and now >= int(row["report_after"])

        if not due(current, 1.0):
            return False
        # Others that are well on their way there come along instead of following
        # one by one.
        rows = [row for row in failing if not row["outage_alerted"] and (row is current or due(row, 0.5))]
        own = [row for row in rows if row["kind"] == "host"]
        rows = own if current["kind"] == "host" else [row for row in rows if row["kind"] != "host"]
        self._mark_reported(rows, 1, now)
        if own and current["kind"] == "host":
            title = "服务器自检停了"
            message = (f"从 {clock(started)} 起，对这台服务器的检查（磁盘、内存、服务状态）没有完成过。在恢复之前，服务器出问题不会有提醒。\n\n"
                       "其他功能照常。请登录服务器看看，或重启一次 EOS。")
        else:
            names = self.source_names(str(row["source_id"]) for row in rows)
            reasons = [failure_reason(str(row["last_error_kind"] or ""), str(row["last_error"] or "")) for row in rows]
            lines = [f"· {names[str(row['source_id'])]}：{reason}，从 {clock(int(row['outage_started_at']))} 起"
                     for row, reason in list(zip(rows, reasons))[:8]]
            if len(rows) > 8:
                lines.append(f"· 另有 {len(rows) - 8} 个")
            title = (f"{names[source_id]}已 {duration(now - started)}读不到" if len(rows) == 1 else f"{len(rows)} 个来源长时间读不到")
            message = "\n".join([*lines, "", "这些来源的消息会缺失或晚到，其他来源照常。系统会一直重试，恢复后自动补上；几天后还没好，可能是对方换了地址。"])
        return self._insert_alert(AlertCandidate(
            rule_id="system.source_failure", category="system", dedupe_key=f"source-failure:{source_id}:{started}:{now}",
            title=title, message=message, priority=4 if own and current["kind"] == "host" else 2, tags=("warning",), click_url="", topic=topic,
            incident_key=f"system:sources:{now}", incident_kind="stateful"), None, now)

    def _report_recovery(self, source_id: str, state: SourceState, topic: str, now: int) -> bool:
        """Close what was reported: one message, once the whole group is back."""
        if not state.outage_alerted:
            return False
        flag = int(self.connection.execute("SELECT outage_alerted FROM collector_state WHERE source_id=?", (source_id,)).fetchone()[0])
        row = self.connection.execute("SELECT report_key FROM source_watch WHERE source_id=?", (source_id,)).fetchone()
        key = row["report_key"] if row is not None else None
        group = [str(item[0]) for item in self.connection.execute("SELECT source_id FROM source_watch WHERE report_key=?", (key,))] if key is not None else [source_id]
        out = [str(item[0]) for item in self.connection.execute(
            "SELECT c.source_id FROM collector_state c JOIN source_runtime r ON r.source_id=c.source_id WHERE r.configured_enabled=1 "
            "AND c.outage_alerted=? AND c.source_id!=? AND c.source_id IN (SELECT value FROM json_each(?)) ORDER BY c.source_id",
            (flag, source_id, json.dumps(group)))]
        if out and (flag == 1 or len(out) > max(2, len(group) // 5)):
            return False
        started = state.outage_started_at or now
        names = self.source_names([*(group if flag == 1 else ()), *out, source_id])
        if flag == 2:
            began = int(key) if key is not None else started
            title = "新闻采集已恢复"
            message = (f"从 {clock(began)} 到 {clock(now)}，大部分来源有 {duration(now - began)}读不到，现在恢复了。"
                       "这段时间的新闻正在补收，其中重要的会照常提醒。")
            if out:
                message += f"\n\n还没恢复或还没轮到检查的：{list_names([names[item] for item in out])}。一直不好会再告诉你。"
                # They are on their own now: the ordinary rule looks at them again.
                self.connection.executemany("UPDATE collector_state SET outage_alerted=0 WHERE source_id=?", [(item,) for item in out])
                self.connection.executemany("UPDATE source_watch SET report_after=? WHERE source_id=?", [(now + REPORT_NEWS_AFTER, item) for item in out])
        else:
            members = [names[item] for item in group]
            title = f"{members[0]}已恢复" if len(members) == 1 else f"{len(members)} 个来源已恢复"
            message = f"{list_names(members)}又能正常读取了，中断了 {duration(now - started)}，错过的内容正在补收。"
        self.connection.execute("UPDATE source_watch SET report_key=NULL WHERE source_id IN (SELECT value FROM json_each(?))", (json.dumps(group),))
        return self._insert_alert(AlertCandidate(
            rule_id="system.source_recovery", category="system", dedupe_key=f"source-recovery:{key if key is not None else source_id}:{started}",
            title=title, message=message, priority=3 if flag == 2 else 2, tags=("white_check_mark",), click_url="", topic=topic,
            incident_key=f"system:sources:{key}" if key is not None else f"system:source:{source_id}",
            incident_kind="stateful", recovery=True), None, now)

    def source_problems(self, now: int) -> list[dict[str, Any]]:
        """Sources that need a look, in sentences for the console."""
        problems = [(str(row["source_id"]), "failing", int(row["outage_started_at"]),
                     f"已 {duration(now - int(row['outage_started_at']))}读不到：{failure_reason(str(row['last_error_kind'] or ''), str(row['last_error'] or ''))}")
                    for row in self._failing(1) if now - int(row["outage_started_at"]) >= report_after(str(row["kind"]))]
        problems += [(str(row["source_id"]), "quiet", int(row["quiet_since"]),
                      f"能打开，但已 {duration(now - int(row['quiet_since']))}没有新内容（平时最多隔 {duration(int(row['quiet_usual'] or 0))}）")
                     for row in self.connection.execute(
                         "SELECT w.source_id,w.quiet_since,w.quiet_usual FROM source_watch w JOIN source_runtime r ON r.source_id=w.source_id "
                         "WHERE r.configured_enabled=1 AND w.quiet_since IS NOT NULL ORDER BY w.quiet_since")]
        names = self.source_names(item[0] for item in problems)
        return [{"source_id": source_id, "kind": kind, "since": since, "name": names[source_id], "text": f"{names[source_id]}{text}"}
                for source_id, kind, since, text in problems]

    def record_source_failure(
        self,
        source_id: str,
        error: BaseException | str,
        threshold: int,
        default_topic: str,
        now: int,
        duration_ms: int | None = None,
        error_kind: str | None = None,
        http_status: int | None = None,
        min_outage_seconds: int = 0,
    ) -> bool:
        """Count a failed poll and report an outage that lasts.

        With many sources a brief hiccup is routine, and one lost connection
        fails all of them: the owner gets one message about it, not ninety. How
        long is too long depends on the kind of source; a caller may only ask
        for more patience.
        """
        state = self.get_source_state(source_id)
        with self.unit_of_work():
            self.connection.execute(
                """
                UPDATE collector_state
                SET last_attempt_at = ?,
                    consecutive_failures = consecutive_failures + 1,
                    outage_started_at = ?,
                    last_error = ?,
                    last_duration_ms = ?,
                    last_error_kind = ?,
                    last_http_status = ?,
                    poll_count = poll_count + 1,
                    failure_count = failure_count + 1,
                    last_observation_count = NULL,
                    last_alert_count = NULL,
                    last_warning = NULL
                WHERE source_id = ?
                """,
                (
                    now,
                    state.outage_started_at or now,
                    sanitize_error(error),
                    duration_ms,
                    # A fetch says itself what went wrong; anything else has a type.
                    getattr(error, "kind", None) or error_kind,
                    http_status if http_status is not None else getattr(error, "status", None),
                    source_id,
                ),
            )
            return self._report_outages(source_id, threshold, default_topic, now, min_outage_seconds)

    def sync_source_runtime(
        self,
        sources: list[tuple[str, str, bool, int]],
        active_source_ids: set[str],
        *,
        config_revision: int | None,
        now: int,
    ) -> None:
        identifiers = {source_id for source_id, _, _, _ in sources}
        explicitly_disabled = {source_id for source_id, _, enabled, _ in sources if not enabled}
        with self.unit_of_work():
            if identifiers:
                placeholders = ",".join("?" for _ in identifiers)
                self.connection.execute(
                    f"DELETE FROM source_runtime WHERE source_id NOT IN ({placeholders})",
                    tuple(sorted(identifiers)),
                )
            else:
                self.connection.execute("DELETE FROM source_runtime")
            for source_id, kind, enabled, interval in sources:
                self.connection.execute(
                    "INSERT OR IGNORE INTO collector_state(source_id) VALUES (?)",
                    (source_id,),
                )
                status = "active" if source_id in active_source_ids else "disabled" if not enabled else "invalid"
                self.connection.execute(
                    """
                    INSERT INTO source_runtime(
                        source_id, kind, configured_enabled, runtime_status,
                        expected_interval_seconds, config_revision, registered_at,
                        heartbeat_at, last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        kind = excluded.kind,
                        configured_enabled = excluded.configured_enabled,
                        runtime_status = excluded.runtime_status,
                        expected_interval_seconds = excluded.expected_interval_seconds,
                        config_revision = excluded.config_revision,
                        registered_at = excluded.registered_at,
                        heartbeat_at = excluded.heartbeat_at,
                        last_error = NULL,
                        updated_at = excluded.updated_at
                    """,
                    (
                        source_id,
                        kind,
                        int(enabled),
                        status,
                        interval,
                        config_revision,
                        now if source_id in active_source_ids else None,
                        now if source_id in active_source_ids else None,
                        now,
                    ),
                )
            for source_id in sorted(explicitly_disabled):
                self.connection.execute(
                    """
                    UPDATE collector_state
                    SET consecutive_failures = 0, outage_alerted = 0,
                        outage_started_at = NULL, last_error = NULL,
                        last_error_kind = NULL, last_http_status = NULL
                    WHERE source_id = ?
                    """,
                    (source_id,),
                )
            open_source_incidents = list(self.connection.execute(
                "SELECT id, incident_key, evidence_json FROM incidents "
                "WHERE kind = 'stateful' AND status = 'open' "
                "AND incident_key LIKE 'system:source%'"
            ))
            for incident in open_source_incidents:
                # Before schema 34 every source had an incident of its own.
                group, _, name = str(incident["incident_key"]).removeprefix("system:").partition(":")
                members = {name} if group == "source" else {str(row[0]) for row in self.connection.execute(
                    "SELECT source_id FROM source_watch WHERE report_key=?", (int(name),))} if name.isdigit() else set()
                if members & (identifiers - explicitly_disabled):
                    continue
                try:
                    evidence = list(json.loads(incident["evidence_json"]))
                except (TypeError, ValueError):
                    evidence = []
                resolution = (
                    "source disabled by configuration"
                    if members & explicitly_disabled
                    else "source removed from configuration"
                )
                if resolution not in evidence:
                    evidence.append(resolution)
                self.connection.execute(
                    """
                    UPDATE incidents
                    SET status = 'recovered', recovered_at = ?, updated_at = ?, evidence_json = ?
                    WHERE id = ?
                    """,
                    (now, now, json.dumps(evidence, ensure_ascii=False), int(incident["id"])),
                )
            self.connection.execute(
                "UPDATE source_watch SET report_key=NULL,report_after=0,quiet_since=NULL,quiet_usual=NULL,quiet_reported=0 "
                "WHERE source_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(explicitly_disabled)),))

    def mark_source_runtime(
        self,
        source_id: str,
        status: str,
        now: int,
        error: BaseException | str | None = None,
    ) -> None:
        with self.connection:
            self.connection.execute(
                """
                UPDATE source_runtime
                SET runtime_status = ?, heartbeat_at = ?, last_error = ?, updated_at = ?
                WHERE source_id = ?
                """,
                (
                    status,
                    now,
                    sanitize_error(error) if error is not None else None,
                    now,
                    source_id,
                ),
            )
