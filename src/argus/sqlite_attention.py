"""SQLite adapter for news assessment, event attention and the learned prior."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping, Sequence

from .analysis import NEWS_SOURCE_KINDS, InformationAnalysis
from .attention import AttentionDecision, AttentionReport, AttentionSettings, EventJudgement, RecentPush
from .models import AlertCandidate
from .news_assessment import KIND_DATA, KIND_EVENT, news_section
from .triage import KEPT_SALIENCE, REVIEWED_SALIENCE, Grade, Headline

if TYPE_CHECKING:
    from .database import Database


ATTENTION_RULE_ID = "attention.event"
FEEDBACK_VERDICTS = frozenset({"important", "unimportant", "should_push", "should_not_push"})


class AttentionConflict(ValueError):
    """Settings changed after the editor loaded them."""


@dataclass(frozen=True, slots=True)
class StoredJudgement:
    judgement: EventJudgement
    report_count: int
    publishers: int
    judged_at: int
    strongest: float = 0.0


def report_salience(salience: Any, importance: int) -> float:
    """One scale for every item: explicit importance stands in for non-news."""
    return float(salience) if salience is not None else max(1, min(5, importance)) * 20.0 - 14.0


def decode_assessment(value: Any) -> dict[str, Any]:
    try:
        data = json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def migrate_attention(database: Database) -> None:
    """Additive schema 30. Existing rows keep their old scores until re-assessed."""
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 30:
            return
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(observations)")}
        if "salience" not in columns:
            connection.execute("ALTER TABLE observations ADD COLUMN salience REAL")
        if "assessment_json" not in columns:
            connection.execute("ALTER TABLE observations ADD COLUMN assessment_json TEXT")
        for statement in (
            "CREATE INDEX IF NOT EXISTS observations_unassessed_idx ON observations(id) WHERE salience IS NULL",
            "CREATE INDEX IF NOT EXISTS event_reports_published_idx ON event_reports(published_at)",
            # One row per event whose attention outcome was considered; the
            # latest decision replaces the earlier one, pushes are never undone.
            "CREATE TABLE IF NOT EXISTS event_attention ("
            "event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, "
            "outcome TEXT NOT NULL CHECK(outcome IN ('push','hold','suppress')), "
            "score REAL NOT NULL, priority INTEGER CHECK(priority BETWEEN 1 AND 5), publishers INTEGER NOT NULL, "
            "reasons_json TEXT NOT NULL, headline TEXT NOT NULL, first_push_at INTEGER, last_push_at INTEGER, "
            "push_score REAL, push_salience REAL, alert_id INTEGER, decided_at INTEGER NOT NULL)",
            "CREATE INDEX IF NOT EXISTS event_attention_push_idx ON event_attention(last_push_at)",
            "CREATE INDEX IF NOT EXISTS event_attention_decided_idx ON event_attention(decided_at)",
            "CREATE TABLE IF NOT EXISTS event_judgements ("
            "event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, "
            "importance INTEGER NOT NULL CHECK(importance BETWEEN 1 AND 5), interrupt INTEGER NOT NULL CHECK(interrupt IN (0,1)), "
            "headline_zh TEXT NOT NULL, reason_zh TEXT NOT NULL, model TEXT NOT NULL, prompt_version INTEGER NOT NULL, "
            "report_count INTEGER NOT NULL, publishers INTEGER NOT NULL, strongest REAL NOT NULL, judged_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS event_judge_calls ("
            "id INTEGER PRIMARY KEY, purpose TEXT NOT NULL CHECK(purpose IN ('push','digest','trial')), budget_day TEXT NOT NULL, "
            "status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed')), events INTEGER NOT NULL, model TEXT, "
            "input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER, error TEXT, created_at INTEGER NOT NULL)",
            "CREATE INDEX IF NOT EXISTS event_judge_calls_day_idx ON event_judge_calls(budget_day,purpose)",
            "CREATE TABLE IF NOT EXISTS event_feedback ("
            "event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, actor TEXT NOT NULL, "
            "verdict TEXT NOT NULL CHECK(verdict IN ('important','unimportant','should_push','should_not_push')), "
            "created_at INTEGER NOT NULL, PRIMARY KEY(event_id,actor))",
            "CREATE TABLE IF NOT EXISTS news_models ("
            "kind TEXT PRIMARY KEY, payload_json TEXT NOT NULL, examples INTEGER NOT NULL, trained_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS attention_settings ("
            "id INTEGER PRIMARY KEY CHECK(id=1), payload_json TEXT NOT NULL, revision INTEGER NOT NULL, "
            "updated_by TEXT NOT NULL, updated_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS attention_state (name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL)",
        ):
            connection.execute(statement)
        connection.execute("PRAGMA user_version=30")


class SQLiteAttention:
    """Feature repository; the caller owns policy, this class owns SQL."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    # --- small durable state ------------------------------------------------
    def get_state(self, name: str) -> str | None:
        row = self.connection.execute("SELECT value FROM attention_state WHERE name=?", (name,)).fetchone()
        return str(row[0]) if row is not None else None

    def get_state_time(self, name: str) -> int | None:
        row = self.connection.execute("SELECT updated_at FROM attention_state WHERE name=?", (name,)).fetchone()
        return int(row[0]) if row is not None else None

    def set_state(self, name: str, value: str, now: int) -> None:
        if self.get_state(name) == value:
            return  # a loop that has nothing new to say writes nothing
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO attention_state(name,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (name, value, now))

    # --- assessment ---------------------------------------------------------
    def reassess_backlog(self, source_ids: Sequence[str], assess: Callable[[Mapping[str, Any]], InformationAnalysis],
                         *, limit: int) -> int:
        """Assess a bounded newest-first batch that predates schema 30."""
        if not 1 <= limit <= 1000 or not source_ids:
            return 0
        rows = self.connection.execute(
            "SELECT id,source_id,publisher,title,summary,published_at,source_tier,importance,urgency,relevance,confidence,"
            "region,topic,handling,attributes_json FROM observations INDEXED BY observations_unassessed_idx "
            "WHERE salience IS NULL AND source_id IN (SELECT value FROM json_each(?)) ORDER BY id DESC LIMIT ?",
            (json.dumps(list(source_ids)), limit),
        ).fetchall()
        updates = []
        for row in rows:
            item = dict(row)
            try:
                attributes = json.loads(item.pop("attributes_json"))
            except (TypeError, ValueError):
                attributes = {}
            item["attributes"] = attributes if isinstance(attributes, dict) else {}
            result = assess(item)
            handling = "immediate" if item["handling"] == "immediate" else result.handling
            updates.append((result.importance, result.urgency, result.topic, handling, result.salience,
                            assessment_json(result), int(row["id"])))
        with self.database.unit_of_work():
            self.connection.executemany(
                "UPDATE observations SET importance=?,urgency=?,topic=?,handling=?,salience=?,"
                "assessment_json=json_patch(COALESCE(assessment_json,'{}'),COALESCE(?,'{}')) WHERE id=?", updates)
        return len(updates)

    # --- first look at headlines -------------------------------------------------
    def list_untriaged(self, *, since: int, limit: int) -> list[Headline]:
        """Newest first: in a backlog the latest news matters most."""
        return [Headline(int(row["id"]), str(row["publisher"]), str(row["title"])) for row in self.connection.execute(
            "SELECT id,publisher,title FROM observations INDEXED BY observations_fetched_idx WHERE fetched_at>=? AND triage IS NULL "
            "AND salience IS NOT NULL AND published_at>=? AND COALESCE(json_extract(assessment_json,'$.baseline'),0)=0 "
            "AND COALESCE(json_extract(attributes_json,'$.notification_eligible'),1)!=0 ORDER BY id DESC LIMIT ?", (since, since - 86400, limit))]

    def save_grades(self, grades: Mapping[int, Grade], *, now: int) -> list[str]:
        """Record the grades and let the good ones in; returns the events that
        already hold such a report and should be decided again."""
        lifted: list[int] = []
        with self.database.unit_of_work():
            for identifier, grade in grades.items():
                floor = REVIEWED_SALIENCE if grade.value >= 4 else KEPT_SALIENCE if grade.value == 3 else 0.0
                row = self.connection.execute("SELECT salience,handling,assessment_json FROM observations WHERE id=?", (identifier,)).fetchone()
                if row is None:
                    continue
                details = decode_assessment(row["assessment_json"])
                higher = grade.value >= 3 and float(row["salience"] or 0.0) < floor
                # The rules read "after", "sees" and "demand" as talk about the future.
                happened = grade.value >= 4 and grade.happened and (
                    details.get("realized") is False or details.get("kind") not in {KIND_EVENT, KIND_DATA})
                if happened:
                    details.update(kind=KIND_EVENT, realized=True)
                if higher or happened:
                    details["reasons"] = [*details.get("reasons", ()), "AI 初筛认为重要"][-8:] if grade.value >= 4 else details.get("reasons", [])
                    lifted.append(identifier)
                self.connection.execute(
                    "UPDATE observations SET triage=?,salience=MAX(salience,?),handling=CASE WHEN handling='archive' AND ? THEN 'digest' "
                    "ELSE handling END,assessment_json=?,attributes_json=CASE WHEN ?='' THEN attributes_json ELSE json_set(attributes_json,'$.subject',?) END "
                    "WHERE id=?", (grade.value, floor, int(grade.value >= 3), json.dumps(details, ensure_ascii=False, separators=(",", ":")),
                                   grade.subject, grade.subject, identifier))
        return [str(row[0]) for row in self.connection.execute(
            "SELECT DISTINCT e.event_key FROM event_reports r JOIN events e ON e.id=r.event_id "
            "WHERE r.observation_id IN (SELECT value FROM json_each(?))", (json.dumps(lifted),))]

    def subjects(self, observation_ids: Collection[int]) -> dict[int, str]:
        """What the first look took each headline to be about, where it said so."""
        return {int(row[0]): str(row[1]) for row in self.connection.execute(
            "SELECT id,json_extract(attributes_json,'$.subject') FROM observations WHERE id IN (SELECT value FROM json_each(?)) "
            "AND json_extract(attributes_json,'$.subject') IS NOT NULL", (json.dumps(list(observation_ids)),))}

    def sections(self, event_keys: Collection[str]) -> dict[str, str]:
        """The part of the news each event belongs to."""
        found: dict[str, tuple[list[str], list[str]]] = {}
        for row in self.connection.execute(
                "SELECT e.event_key,r.title,json_extract(o.attributes_json,'$.subject') FROM events e JOIN event_reports r ON r.event_id=e.id "
                "JOIN observations o ON o.id=r.observation_id WHERE e.event_key IN (SELECT value FROM json_each(?))", (json.dumps(list(event_keys)),)):
            titles, subjects = found.setdefault(str(row[0]), ([], []))
            titles.append(str(row[1]))
            subjects.append(str(row[2] or ""))
        return {key: news_section(titles[:12], subjects) for key, (titles, subjects) in found.items()}

    # --- event pool support ---------------------------------------------------
    def list_recent_event_reports(self, since: int, *, after_id: int = 0, limit: int = 20000) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT er.id AS report_id,e.event_key,er.observation_id AS id,er.source_id,o.external_id,o.publisher,er.source_tier,er.published_at,"
            "er.title,er.summary,o.region,o.salience,json_extract(o.assessment_json,'$.kind') AS kind "
            "FROM event_reports er JOIN events e ON e.id=er.event_id JOIN observations o ON o.id=er.observation_id "
            "WHERE er.published_at>=? AND er.id>? ORDER BY er.published_at DESC,er.id DESC LIMIT ?", (since, after_id, limit))
        return [dict(row) for row in rows][::-1]

    def list_recent_titles(self, since: int, *, limit: int = 12000) -> list[str]:
        return [str(row[0]) for row in self.connection.execute(
            "SELECT title FROM observations WHERE published_at>=? AND handling!='archive' ORDER BY id DESC LIMIT ?", (since, limit))]

    def event_adjustment_marker(self) -> int:
        """Changes whenever reports moved between events."""
        return int(self.connection.execute("SELECT COALESCE(MAX(id),0) FROM event_review_audit").fetchone()[0])

    def merged_event_keys(self, event_key: str, *, limit: int = 40) -> list[str]:
        """An event and the events that were merged into it."""
        return [event_key, *(str(row[0]) for row in self.connection.execute(
            "SELECT old.event_key FROM event_aliases a JOIN events old ON old.id=a.event_id JOIN events target ON target.id=a.target_id "
            "WHERE target.event_key=? ORDER BY a.event_id DESC LIMIT ?", (event_key, limit)))]

    def list_leading_events(self, *, since: int, limit: int) -> list[tuple[str, tuple[str, ...], int]]:
        """The weightiest live events, best first, with up to three headlines; Chinese ones, which compare best, first."""
        result = []
        for row in self.connection.execute(
                "SELECT e.id,e.event_key,e.title,j.headline_zh,(SELECT COUNT(*) FROM event_reports r WHERE r.event_id=e.id) AS reports "
                "FROM events e LEFT JOIN event_judgements j ON j.event_id=e.id "
                "WHERE e.last_seen_at>=? AND e.status!='closed' ORDER BY e.score DESC,e.id DESC LIMIT ?", (since, limit)).fetchall():
            if not row["reports"]:
                continue
            titles = [str(item[0]) for item in self.connection.execute(
                "SELECT title FROM event_reports WHERE event_id=? ORDER BY published_at DESC,id DESC LIMIT 4", (row["id"],))]
            result.append((str(row["event_key"]), tuple(dict.fromkeys(filter(None, [row["headline_zh"], str(row["title"]), *titles])))[:3], int(row["reports"])))
        return result

    def event_report_high_water(self) -> int:
        return int(self.connection.execute("SELECT COALESCE(MAX(id),0) FROM event_reports").fetchone()[0])

    def reset_recent_events(self, since: int, now: int) -> int:
        """Release recent, machine-made groupings so they can be projected again.

        Digest items, human preferences, editorial choices, audits, aliases and
        verified occurrences pin an event: those containers are kept.
        """
        pinned = (
            "SELECT event_id FROM event_editorial UNION SELECT event_id FROM event_preferences "
            "UNION SELECT event_id FROM event_aliases UNION SELECT target_id FROM event_aliases "
            "UNION SELECT event_id FROM event_review_audit_events UNION SELECT event_id FROM event_occurrences"
        )
        with self.database.unit_of_work():
            released = self.connection.execute(
                f"DELETE FROM event_reports WHERE published_at>=? AND event_id NOT IN ({pinned})", (since,)).rowcount
            self.connection.execute(
                "DELETE FROM events WHERE last_seen_at>=? AND NOT EXISTS (SELECT 1 FROM event_reports r WHERE r.event_id=events.id) "
                f"AND id NOT IN ({pinned}) AND NOT EXISTS (SELECT 1 FROM digest_items d WHERE d.event_id=events.id)", (since,))
            self.connection.execute(
                "UPDATE events SET status='closed',updated_at=? WHERE last_seen_at>=? AND status!='closed' "
                "AND NOT EXISTS (SELECT 1 FROM event_reports r WHERE r.event_id=events.id)", (now, since))
        return int(released)

    # --- attention -----------------------------------------------------------------
    def load_settings(self) -> tuple[AttentionSettings, int]:
        row = self.connection.execute("SELECT payload_json,revision FROM attention_settings WHERE id=1").fetchone()
        return (AttentionSettings(), 0) if row is None else (AttentionSettings.from_json(str(row[0])), int(row[1]))

    def save_settings(self, settings: AttentionSettings, *, expected_revision: int, actor: str, now: int) -> int:
        if not actor.strip() or len(actor) > 128:
            raise ValueError("attention settings actor is invalid")
        with self.database.unit_of_work():
            row = self.connection.execute("SELECT revision FROM attention_settings WHERE id=1").fetchone()
            current = int(row[0]) if row is not None else 0
            if current != expected_revision:
                raise AttentionConflict("推送策略已被其他人修改，请刷新后重试")
            self.connection.execute(
                "INSERT INTO attention_settings(id,payload_json,revision,updated_by,updated_at) VALUES(1,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET payload_json=excluded.payload_json,revision=excluded.revision,"
                "updated_by=excluded.updated_by,updated_at=excluded.updated_at",
                (json.dumps(settings.to_payload(), ensure_ascii=False, sort_keys=True), current + 1, actor, now))
            self.connection.execute(
                "INSERT INTO config_audit(revision_id,actor,action,details_json,created_at) VALUES(NULL,?,?,?,?)",
                (actor, "attention.settings", json.dumps(settings.to_payload(), ensure_ascii=False), now))
        return current + 1

    def list_changed_events(self, *, limit: int = 40, watermark: str = "report_watermark") -> tuple[list[str], int]:
        """Events that received reports after a durable high-water mark."""
        mark = self.get_state(watermark)
        high = int(self.connection.execute("SELECT COALESCE(MAX(id),0) FROM event_reports").fetchone()[0])
        if mark is None:
            # Enabling the engine must not notify about everything already known.
            return [], high
        rows = self.connection.execute(
            "SELECT er.id,e.event_key FROM event_reports er JOIN events e ON e.id=er.event_id WHERE er.id>? ORDER BY er.id LIMIT 400",
            (int(mark),)).fetchall()
        keys: list[str] = []
        reached = int(mark)
        for row in rows:
            key = str(row["event_key"])
            if key not in keys:
                if len(keys) == limit:
                    break
                keys.append(key)
            reached = int(row["id"])
        return keys, reached if rows else high

    def list_attention_reports(self, event_key: str, *, since: int, limit: int = 200) -> list[AttentionReport]:
        rows = self.connection.execute(
            "SELECT o.id,o.title,o.summary,o.url,o.publisher,o.source_id,er.source_tier,o.published_at,o.fetched_at,o.salience,"
            "o.importance,o.assessment_json,json_extract(o.attributes_json,'$.notification_eligible') AS eligible "
            "FROM event_reports er JOIN events e ON e.id=er.event_id JOIN observations o ON o.id=er.observation_id "
            "WHERE e.event_key=? AND o.published_at>=? ORDER BY o.published_at DESC,o.id DESC LIMIT ?", (event_key, since, limit))
        result = []
        for row in rows:
            details = decode_assessment(row["assessment_json"])
            hint = details.get("rule_hint")
            result.append(AttentionReport(
                observation_id=int(row["id"]), title=str(row["title"]), summary=str(row["summary"]), url=str(row["url"]),
                publisher=str(row["publisher"]), source_id=str(row["source_id"]), source_tier=str(row["source_tier"]),
                published_at=int(row["published_at"]), fetched_at=int(row["fetched_at"]),
                salience=report_salience(row["salience"], int(row["importance"])),
                kind=str(details.get("kind") or "event"), realized=details.get("realized") is not False,
                reasons=tuple(str(item) for item in details.get("reasons", ()) if isinstance(item, str)),
                rule_hint=str(hint) if isinstance(hint, str) else None,
                notifiable=row["eligible"] not in (0, False) and details.get("baseline") is not True,
                casualties=details["casualties"] if type(details.get("casualties")) is int else 0,
            ))
        return result

    def list_events_needing_review(self, *, since: int, until: int | None = None, limit: int = 24) -> list[str]:
        """Held events a model would have been asked about, had one answered.
        ``until`` spaces repeated questions about an event no model answers."""
        return [str(row[0]) for row in self.connection.execute(
            "SELECT e.event_key FROM event_attention a JOIN events e ON e.id=a.event_id "
            "WHERE a.needs_review=1 AND a.decided_at>=? AND a.decided_at<=? ORDER BY a.score DESC,a.event_id DESC LIMIT ?",
            (since, 2**62 if until is None else until, limit))]

    def list_events_to_follow(self, *, since: int, now: int, wait: int, retry: int, limit: int = 12) -> list[str]:
        """Events the reader was told about that have newer reports nobody has read yet."""
        return [str(row[0]) for row in self.connection.execute(
            "SELECT e.event_key FROM event_attention a JOIN events e ON e.id=a.event_id LEFT JOIN event_judgements j ON j.event_id=e.id "
            "WHERE a.last_push_at>=? AND a.decided_at<=? AND (a.outcome='hold' OR (MAX(a.last_push_at,COALESCE(j.judged_at,0))<=? "
            "AND EXISTS (SELECT 1 FROM event_reports r JOIN observations o ON o.id=r.observation_id WHERE r.event_id=e.id "
            "AND o.fetched_at>MAX(a.last_push_at,COALESCE(j.judged_at,0))))) ORDER BY a.last_push_at DESC LIMIT ?",
            (since, now - retry, now - wait, limit))]

    def transfer_decisions(self, sources: Sequence[str], target: str) -> None:
        """After a merge the surviving event remembers that the reader was told.
        Part of the caller's merge transaction."""
        row = self.connection.execute("SELECT id FROM events WHERE event_key=?", (target,)).fetchone()
        if row is None:
            raise ValueError("event no longer exists")
        keys = json.dumps([key for key in sources if key != target])
        self.connection.execute(
            "INSERT INTO event_attention(event_id,outcome,score,priority,publishers,reasons_json,headline,first_push_at,last_push_at,"
            "push_score,push_salience,alert_id,decided_at) SELECT ?,a.outcome,a.score,a.priority,a.publishers,a.reasons_json,a.headline,"
            "a.first_push_at,a.last_push_at,a.push_score,a.push_salience,a.alert_id,a.decided_at FROM event_attention a "
            "JOIN events e ON e.id=a.event_id WHERE e.event_key IN (SELECT value FROM json_each(?)) AND a.last_push_at IS NOT NULL "
            "ORDER BY a.last_push_at DESC LIMIT 1 ON CONFLICT(event_id) DO UPDATE SET first_push_at=COALESCE("
            "MIN(event_attention.first_push_at,excluded.first_push_at),excluded.first_push_at),"
            "push_score=CASE WHEN COALESCE(event_attention.last_push_at,0)<excluded.last_push_at THEN excluded.push_score ELSE event_attention.push_score END,"
            "push_salience=CASE WHEN COALESCE(event_attention.last_push_at,0)<excluded.last_push_at THEN excluded.push_salience ELSE event_attention.push_salience END,"
            "alert_id=CASE WHEN COALESCE(event_attention.last_push_at,0)<excluded.last_push_at THEN excluded.alert_id ELSE event_attention.alert_id END,"
            "last_push_at=MAX(COALESCE(event_attention.last_push_at,0),excluded.last_push_at)", (int(row[0]), keys))
        # The newest word of the reader and of the review speaks for the whole event.
        self.connection.execute(
            "INSERT INTO event_feedback(event_id,actor,verdict,created_at) SELECT ?,f.actor,f.verdict,f.created_at FROM event_feedback f "
            "JOIN events e ON e.id=f.event_id WHERE e.event_key IN (SELECT value FROM json_each(?)) ORDER BY f.created_at "
            "ON CONFLICT(event_id,actor) DO UPDATE SET verdict=excluded.verdict,created_at=excluded.created_at "
            "WHERE excluded.created_at>event_feedback.created_at", (int(row[0]), keys))
        self.connection.execute("DELETE FROM event_feedback WHERE event_id IN (SELECT id FROM events WHERE event_key IN (SELECT value FROM json_each(?)))", (keys,))
        self.connection.execute(
            "UPDATE OR IGNORE event_judgements SET event_id=? WHERE event_id=(SELECT j.event_id FROM event_judgements j JOIN events e ON e.id=j.event_id "
            "WHERE e.event_key IN (SELECT value FROM json_each(?)) ORDER BY j.judged_at DESC LIMIT 1)", (int(row[0]), keys))
        self.database.briefs.merge(sources, target)
        # The merged shells own no reports any more and must not be decided again.
        self.connection.execute(
            "DELETE FROM event_attention WHERE event_id IN (SELECT id FROM events WHERE event_key IN (SELECT value FROM json_each(?)))", (keys,))

    def add_rule_hint(self, observation_id: int, rule_id: str) -> None:
        """Remember a broad rule match without letting it notify by itself."""
        self.connection.execute(
            "UPDATE observations SET assessment_json=json_set(COALESCE(assessment_json,'{}'),'$.rule_hint',?) WHERE id=?",
            (rule_id, observation_id))

    def list_recent_pushes(self, since: int, *, event_key: str | None = None) -> list[RecentPush]:
        return [RecentPush(str(row["event_key"]), int(row["last_push_at"]), float(row["push_score"] or 0.0), 0.0,
                           float(row["push_salience"] or 60.0), max(1, int(row["times"])))
                for row in self.connection.execute(
                    "SELECT e.event_key,a.last_push_at,a.push_score,a.push_salience,(SELECT COUNT(*) FROM alerts x WHERE x.event_key=e.event_key "
                    "AND x.created_at>=a.last_push_at-86400) AS times FROM event_attention a JOIN events e ON e.id=a.event_id "
                    "WHERE a.last_push_at>=? AND (? IS NULL OR e.event_key=?) ORDER BY a.last_push_at DESC LIMIT 200",
                    (since, event_key, event_key))]

    def last_push(self, event_key: str) -> RecentPush | None:
        """The event's own latest push, however long ago: it is still known."""
        push = next((push for push in self.list_recent_pushes(0, event_key=event_key)), None)
        if push is None:
            return None
        toll = self.connection.execute(
            "SELECT MAX(COALESCE(json_extract(o.assessment_json,'$.casualties'),0)) FROM event_reports r JOIN observations o ON o.id=r.observation_id "
            "JOIN events e ON e.id=r.event_id WHERE e.event_key=? AND r.published_at<=?", (event_key, push.pushed_at)).fetchone()[0]
        return replace(push, toll=int(toll or 0))

    def story_push(self, event_keys: Sequence[str], since: int) -> RecentPush | None:
        """The latest push about these events or one the model called the same matter, counted as one story."""
        keys = {*event_keys, *(str(row[0]) for row in self.connection.execute(
            "SELECT e.event_key FROM event_judgements j JOIN events e ON e.id=j.event_id JOIN event_attention a ON a.event_id=e.id "
            "WHERE a.last_push_at>=? AND j.same_as IN (SELECT value FROM json_each(?))", (since, json.dumps(list(event_keys)))))}
        pushes = [push for key in keys if (push := self.last_push(key)) is not None and push.pushed_at >= since]
        if not pushes:
            return None
        latest = max(pushes, key=lambda push: push.pushed_at)
        day = [push for push in pushes if push.pushed_at > latest.pushed_at - 86400]
        return replace(latest, times=sum(push.times for push in day), salience=max(push.salience for push in pushes), toll=max(push.toll for push in pushes))

    def told_recently(self, since: int, *, limit: int = 24) -> list[tuple[str, int, str]]:
        """What was pushed lately, newest first, one line per event; also what a
        subscription told directly, such as a market that fell."""
        rows: dict[str, tuple[str, int, str]] = {}
        for row in self.connection.execute(
                "SELECT COALESCE(a.event_key,e.event_key) AS event_key,a.created_at,a.title FROM alerts a "
                "LEFT JOIN event_reports r ON a.event_key IS NULL AND r.observation_id=a.observation_id LEFT JOIN events e ON e.id=r.event_id "
                "WHERE COALESCE(a.event_key,e.event_key) IS NOT NULL AND a.created_at>=? "
                "AND a.status IN ('pending','sending','delivered') ORDER BY a.created_at DESC", (since,)):
            rows.setdefault(str(row[0]), (str(row[0]), int(row[1]), str(row[2]).removeprefix("续报：")))
        return list(rows.values())[:limit]

    def direct_alert(self, event_key: str, since: int) -> RecentPush | None:
        """A subscription rule may already have told the reader about this event."""
        row = self.connection.execute(
            "SELECT a.created_at,a.priority,o.salience FROM alerts a JOIN event_reports er ON er.observation_id=a.observation_id "
            "JOIN observations o ON o.id=a.observation_id JOIN events e ON e.id=er.event_id WHERE e.event_key=? AND a.created_at>=? "
            "AND a.status IN ('pending','sending','delivered') ORDER BY a.created_at DESC LIMIT 1", (event_key, since)).fetchone()
        if row is None:
            return None
        # As strong as the report that was told: its own weight is no new development.
        return RecentPush(event_key, int(row[0]), 88.0 if int(row[1]) >= 5 else 70.0, 1.0, salience=max(60.0, float(row[2] or 0.0)))

    def record_decision(self, event_key: str, decision: AttentionDecision, *, now: int, topic: str,
                        title: str = "", message: str = "", event_url: str = "", needs_review: bool = False) -> int | None:
        """Persist one decision and, for a push, its outbox row in the same transaction."""
        with self.database.unit_of_work():
            row = self.connection.execute("SELECT id FROM events WHERE event_key=?", (event_key,)).fetchone()
            if row is None:
                return None
            event_id = int(row[0])
            alert_id: int | None = None
            if decision.outcome == "push":
                assert decision.priority is not None
                pushes = int(self.connection.execute(
                    "SELECT COUNT(*) FROM alerts WHERE rule_id=? AND (event_key=? OR incident_key=?)",
                    (ATTENTION_RULE_ID, event_key, f"attention:{event_key}")).fetchone()[0])
                candidate = AlertCandidate(
                    rule_id=ATTENTION_RULE_ID, dedupe_key=f"attention:{event_key}:{pushes + 1}", title=title, message=message,
                    priority=decision.priority, tags=("rotating_light",) if decision.priority >= 5 else ("newspaper",),
                    click_url=event_url or decision.headline.url, topic=topic, confidence=min(1.0, decision.score / 100.0),
                    evidence=decision.reasons, incident_key=f"attention:{event_key}", category="news", event_key=event_key, wakes=decision.wakes,
                )
                if self.database._insert_alert(candidate, decision.headline.observation_id, now):
                    alert_id = int(self.connection.execute(
                        "SELECT id FROM alerts WHERE dedupe_key=?", (candidate.dedupe_key,)).fetchone()[0])
                    self.connection.execute(
                        "UPDATE observations SET handling='immediate' WHERE id=?", (decision.headline.observation_id,))
                else:
                    decision = replace(decision, outcome="hold", priority=None, reasons=(*decision.reasons, "新闻通知已关闭，没有发送"))
            self.connection.execute(
                "INSERT INTO event_attention(event_id,outcome,score,priority,publishers,reasons_json,headline,first_push_at,last_push_at,"
                "push_score,push_salience,alert_id,decided_at,needs_review) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET "
                "outcome=excluded.outcome,score=excluded.score,priority=COALESCE(excluded.priority,event_attention.priority),"
                "publishers=excluded.publishers,reasons_json=excluded.reasons_json,headline=excluded.headline,"
                "first_push_at=COALESCE(event_attention.first_push_at,excluded.first_push_at),"
                "last_push_at=COALESCE(excluded.last_push_at,event_attention.last_push_at),"
                "push_score=COALESCE(excluded.push_score,event_attention.push_score),"
                "push_salience=COALESCE(excluded.push_salience,event_attention.push_salience),"
                "alert_id=COALESCE(excluded.alert_id,event_attention.alert_id),decided_at=excluded.decided_at,needs_review=excluded.needs_review",
                (event_id, decision.outcome, decision.score, decision.priority, decision.publishers,
                 json.dumps(list(decision.reasons), ensure_ascii=False), decision.headline.title[:500],
                 now if alert_id is not None else None, now if alert_id is not None else None,
                 decision.score if alert_id is not None else None,
                 decision.headline.salience if alert_id is not None else None, alert_id, now, int(needs_review)))
        return alert_id

    def list_decisions(self, *, since: int, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT e.event_key,a.*,j.importance AS ai_importance,j.interrupt AS ai_interrupt,j.headline_zh,j.reason_zh,"
            "(SELECT f.verdict FROM event_feedback f WHERE f.event_id=a.event_id ORDER BY f.created_at DESC LIMIT 1) AS verdict "
            "FROM event_attention a JOIN events e ON e.id=a.event_id LEFT JOIN event_judgements j ON j.event_id=a.event_id "
            "WHERE a.decided_at>=? ORDER BY (a.last_push_at IS NOT NULL) DESC,a.score DESC,a.event_id DESC LIMIT ?", (since, limit))
        result = []
        for row in rows:
            item = dict(row)
            item.pop("event_id")
            item["reasons"] = json.loads(item.pop("reasons_json"))
            result.append(item)
        return result

    def decision_totals(self, *, since: int) -> dict[str, int]:
        return {str(row[0]): int(row[1]) for row in self.connection.execute(
            "SELECT outcome,COUNT(*) FROM event_attention WHERE decided_at>=? GROUP BY outcome", (since,))}

    def event_insights(self, event_keys: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Decision, review and feedback shown beside events in the browser."""
        rows = self.connection.execute(
            "SELECT e.event_key,a.outcome,a.score,a.reasons_json,a.last_push_at,j.importance,j.headline_zh,j.reason_zh,f.verdict "
            "FROM events e LEFT JOIN event_attention a ON a.event_id=e.id LEFT JOIN event_judgements j ON j.event_id=e.id "
            "LEFT JOIN event_feedback f ON f.event_id=e.id AND f.created_at=(SELECT MAX(created_at) FROM event_feedback WHERE event_id=e.id) "
            "WHERE e.event_key IN (SELECT value FROM json_each(?)) GROUP BY e.id", (json.dumps(list(event_keys)),))
        return {str(row["event_key"]): {
            "outcome": row["outcome"], "score": row["score"], "reasons": json.loads(row["reasons_json"]) if row["reasons_json"] else [],
            "pushed_at": row["last_push_at"], "ai_importance": row["importance"], "headline_zh": row["headline_zh"],
            "reason_zh": row["reason_zh"], "feedback": row["verdict"],
        } for row in rows}

    def unassessed_count(self) -> int:
        """News reports still waiting; host, market and mail items never get a score."""
        return int(self.connection.execute(
            "SELECT COUNT(*) FROM observations INDEXED BY observations_unassessed_idx WHERE salience IS NULL "
            "AND source_id NOT IN (SELECT source_id FROM source_runtime WHERE kind NOT IN (SELECT value FROM json_each(?)))",
            (json.dumps(sorted(NEWS_SOURCE_KINDS)),)).fetchone()[0])

    # --- model review ----------------------------------------------------------------
    def save_judgements(self, judgements: Mapping[str, EventJudgement], *, counts: Mapping[str, tuple[int, int, float]],
                        model: str, prompt_version: int, now: int, newest: Mapping[str, int] | None = None) -> None:
        with self.database.unit_of_work():
            self.database.briefs.record(judgements, at=newest or {}, publishers={key: row[1] for key, row in counts.items()}, now=now)
            for key, item in judgements.items():
                reports, publishers, strongest = counts.get(key, (1, 1, 0.0))
                self.connection.execute(
                    "INSERT INTO event_judgements(event_id,importance,interrupt,headline_zh,reason_zh,model,prompt_version,report_count,"
                    "publishers,strongest,judged_at,news_zh,change,certainty,same_as,wake) SELECT id,?,?,?,?,?,?,?,?,?,?,?,?,?,?,? FROM events WHERE event_key=? "
                    "ON CONFLICT(event_id) DO UPDATE SET news_zh=excluded.news_zh,change=excluded.change,certainty=excluded.certainty,"
                    "same_as=excluded.same_as,wake=excluded.wake,"
                    "importance=excluded.importance,interrupt=excluded.interrupt,headline_zh=excluded.headline_zh,reason_zh=excluded.reason_zh,"
                    "model=excluded.model,prompt_version=excluded.prompt_version,report_count=excluded.report_count,"
                    "publishers=excluded.publishers,strongest=excluded.strongest,judged_at=excluded.judged_at",
                    (item.importance, int(item.interrupt), item.headline_zh, item.reason_zh, model, prompt_version, reports,
                     publishers, strongest, now, item.news_zh, item.change, item.certainty, item.same_as, int(item.wake), key))

    def get_judgements(self, event_keys: Sequence[str]) -> dict[str, StoredJudgement]:
        rows = self.connection.execute(
            "SELECT e.event_key,j.* FROM event_judgements j JOIN events e ON e.id=j.event_id "
            "WHERE e.event_key IN (SELECT value FROM json_each(?))", (json.dumps(list(event_keys)),))
        return {str(row["event_key"]): StoredJudgement(
            EventJudgement(int(row["importance"]), bool(row["interrupt"]), str(row["headline_zh"]), str(row["reason_zh"]),
                           str(row["news_zh"]), int(row["change"]), str(row["certainty"]), row["same_as"], bool(row["wake"])),
            int(row["report_count"]), int(row["publishers"]), int(row["judged_at"]), float(row["strongest"])) for row in rows}

    # --- reader feedback ---------------------------------------------------------------
    def save_feedback(self, event_key: str, actor: str, verdict: str, now: int) -> None:
        if verdict not in FEEDBACK_VERDICTS or not actor.strip() or len(actor) > 128:
            raise ValueError("event feedback is invalid")
        with self.database.unit_of_work():
            changed = self.connection.execute(
                "INSERT INTO event_feedback(event_id,actor,verdict,created_at) SELECT id,?,?,? FROM events WHERE event_key=? "
                "ON CONFLICT(event_id,actor) DO UPDATE SET verdict=excluded.verdict,created_at=excluded.created_at",
                (actor, verdict, now, event_key)).rowcount
            if changed != 1:
                raise ValueError("event no longer exists")

    def recent_opinions(self, *, limit: int = 12) -> list[tuple[str, str]]:
        """What the reader said about earlier decisions, for the next ones."""
        words = {"important": "重要", "unimportant": "不重要", "should_push": "该推", "should_not_push": "不该推"}
        return [(str(row["headline"]), words[str(row["verdict"])]) for row in self.connection.execute(
            "SELECT COALESCE(j.headline_zh,e.title) AS headline,f.verdict FROM event_feedback f JOIN events e ON e.id=f.event_id "
            "LEFT JOIN event_judgements j ON j.event_id=e.id ORDER BY f.created_at DESC LIMIT ?", (limit,))]

    def feedback_summary(self, *, since: int) -> dict[str, int]:
        return {str(row[0]): int(row[1]) for row in self.connection.execute(
            "SELECT verdict,COUNT(*) FROM event_feedback WHERE created_at>=? GROUP BY verdict", (since,))}

    # --- learned prior ----------------------------------------------------------
    def list_coverage_examples(self, since: int, until: int, *, limit: int = 60000) -> list[tuple[str, int]]:
        """Newspaper headlines with the number of publishers that ran the event."""
        if until <= since:
            return []
        rows = self.connection.execute(
            "WITH coverage AS (SELECT er.event_id,COUNT(DISTINCT LOWER(TRIM(o.publisher))) AS publishers "
            "FROM event_reports er JOIN observations o ON o.id=er.observation_id "
            "WHERE er.published_at>=? AND er.published_at<? GROUP BY er.event_id) "
            "SELECT er.title,c.publishers FROM event_reports er JOIN coverage c ON c.event_id=er.event_id "
            "WHERE er.published_at>=? AND er.published_at<? AND er.source_tier='secondary' ORDER BY er.id DESC LIMIT ?",
            (since, until, since, until, limit))
        return [(str(row[0]), int(row[1])) for row in rows]

    def save_news_model(self, kind: str, payload: str, examples: int, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO news_models(kind,payload_json,examples,trained_at) VALUES(?,?,?,?) ON CONFLICT(kind) DO UPDATE "
                "SET payload_json=excluded.payload_json,examples=excluded.examples,trained_at=excluded.trained_at",
                (kind, payload, examples, now))

    def get_news_model(self, kind: str) -> tuple[str, int] | None:
        row = self.connection.execute("SELECT payload_json,trained_at FROM news_models WHERE kind=?", (kind,)).fetchone()
        return (str(row[0]), int(row[1])) if row is not None else None

    # --- retention ----------------------------------------------------------------
    def cleanup(self, cutoff: int) -> int:
        """Remove event shells whose evidence already left the retention window."""
        self.database.briefs.cleanup(cutoff)
        removed = self.connection.execute(
            "DELETE FROM events WHERE last_seen_at<? AND NOT EXISTS (SELECT 1 FROM event_reports r WHERE r.event_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM digest_items d WHERE d.event_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM event_aliases a WHERE a.event_id=events.id OR a.target_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM event_review_audit_events x WHERE x.event_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM event_editorial c WHERE c.event_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM event_preferences p WHERE p.event_id=events.id) "
            "AND NOT EXISTS (SELECT 1 FROM event_feedback f WHERE f.event_id=events.id)", (cutoff,)).rowcount
        return int(removed)


def assessment_json(analysis: InformationAnalysis) -> str | None:
    if analysis.salience is None:
        return None
    return json.dumps({
        "kind": analysis.kind, "realized": analysis.realized, "casualties": analysis.casualties,
        "reasons": list(analysis.reasons)[:8],
    }, ensure_ascii=False, separators=(",", ":"))
