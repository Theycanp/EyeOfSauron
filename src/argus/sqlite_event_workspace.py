"""SQLite adapter for joining events without losing evidence, and for their ageing."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any, Sequence

from .news_assessment import ReportSignal, event_salience, importance_from_salience
from .event_identity import SAME_QUAKE_SECONDS
from .events import EVENT_CLOSED_SECONDS, EVENT_QUIET_SECONDS, PersistedEventReport, event_lifecycle

if TYPE_CHECKING:
    from .database import Database


def migrate_event_workspace(database: Database) -> None:
    """Additive schema 18; keep migration and version bump in one transaction."""
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 18:
            return
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(digest_items)")}
        if "event_reports_json" not in columns:
            connection.execute("ALTER TABLE digest_items ADD COLUMN event_reports_json TEXT")
        statements = (
            "CREATE TABLE IF NOT EXISTS event_preferences (event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, actor TEXT NOT NULL, is_read INTEGER NOT NULL CHECK(is_read IN (0,1)), followed INTEGER NOT NULL CHECK(followed IN (0,1)), ignored INTEGER NOT NULL CHECK(ignored IN (0,1)), updated_at INTEGER NOT NULL, PRIMARY KEY(event_id, actor))",
            "CREATE TABLE IF NOT EXISTS event_editorial (event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, choice TEXT NOT NULL CHECK(choice IN ('include','exclude')), actor TEXT NOT NULL, reason TEXT NOT NULL, updated_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS event_aliases (event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, target_id INTEGER NOT NULL REFERENCES events(id), CHECK(event_id != target_id))",
            "CREATE TABLE IF NOT EXISTS event_review_audit (id INTEGER PRIMARY KEY, action TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, details_json TEXT NOT NULL, created_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS event_review_audit_events (audit_id INTEGER NOT NULL REFERENCES event_review_audit(id) ON DELETE CASCADE, event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, PRIMARY KEY(audit_id,event_id))",
            "CREATE INDEX IF NOT EXISTS event_review_audit_event_idx ON event_review_audit_events(event_id,audit_id DESC)",
            "CREATE INDEX IF NOT EXISTS events_lifecycle_idx ON events(status,last_seen_at,id)",
        )
        for statement in statements:
            connection.execute(statement)
        connection.execute("PRAGMA user_version=18")


class SQLiteEventWorkspace:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    def _id(self, key: str) -> int:
        if not isinstance(key, str) or not key or len(key) > 160:
            raise ValueError("event key is invalid")
        row = self.connection.execute("SELECT id FROM events WHERE event_key=?", (key,)).fetchone()
        if row is None:
            raise ValueError("event no longer exists")
        return int(row[0])

    @staticmethod
    def _metadata(actor: str, reason: str, now: int) -> None:
        if not actor.strip() or len(actor) > 128 or not reason.strip() or len(reason) > 1000 or now < 0:
            raise ValueError("event review metadata is invalid")

    def _audit(self, action: str, actor: str, reason: str, now: int,
               details: dict[str, Any], identifiers: Sequence[int]) -> None:
        cursor = self.connection.execute(
            "INSERT INTO event_review_audit(action,actor,reason,details_json,created_at) VALUES(?,?,?,?,?)",
            (action, actor, reason, json.dumps(details, ensure_ascii=False, sort_keys=True), now),
        )
        self.connection.executemany(
            "INSERT INTO event_review_audit_events(audit_id,event_id) VALUES(?,?)",
            [(cursor.lastrowid, value) for value in sorted(set(identifiers))],
        )

    def maintain_event_lifecycle(self, *, now: int, limit: int = 500) -> int:
        if now < 0 or not 1 <= limit <= 1000:
            raise ValueError("event lifecycle bounds are invalid")
        with self.database.unit_of_work():
            rows = self.connection.execute(
                "SELECT id,last_seen_at FROM events WHERE (status='active' AND last_seen_at<=?) OR "
                "(status='quiet' AND last_seen_at<=?) ORDER BY last_seen_at,id LIMIT ?",
                (now - EVENT_QUIET_SECONDS, now - EVENT_CLOSED_SECONDS, limit),
            ).fetchall()
            self.connection.executemany(
                "UPDATE events SET status=?,updated_at=? WHERE id=?",
                [(event_lifecycle(int(row["last_seen_at"]), now), now, row["id"]) for row in rows],
            )
            return len(rows)

    def _evidence(self, keys: Sequence[str], identifiers: Sequence[int]) -> list[PersistedEventReport]:
        """Every report of the events to join, or a reason why they cannot be one."""
        if not 2 <= len(keys) <= 20:
            raise ValueError("2 to 20 events can be joined at once")
        listed = json.dumps(list(identifiers))
        if self.connection.execute("SELECT 1 FROM event_aliases WHERE event_id IN (SELECT value FROM json_each(?))", (listed,)).fetchone():
            raise ValueError("an event was joined to another one already")
        reports = [report for key in keys for report in self.database.list_event_reports(key, limit=201)]
        if len(reports) > 200 or {report.event_key for report in reports} != set(keys):
            raise ValueError("joining needs 1 to 200 reports in every event")
        occurrences = self.connection.execute(
            "SELECT COALESCE(json_extract(ob.attributes_json,'$.first_published_at'),er.published_at) AS published_at,ro.occurrence_key,(SELECT json_extract(o.identity_json,'$.kind') FROM event_occurrences o "
            "WHERE o.occurrence_key=ro.occurrence_key) AS kind FROM event_report_occurrences ro "
            "JOIN event_reports er ON er.id=ro.report_id JOIN observations ob ON ob.id=er.observation_id "
            "WHERE er.event_id IN (SELECT value FROM json_each(?))", (listed,)).fetchall()
        moments = [int(row["published_at"]) for row in occurrences]
        if len({row["occurrence_key"] for row in occurrences}) > 1 and (
                any(row["kind"] != "earthquake" for row in occurrences) or max(moments) - min(moments) > SAME_QUAKE_SECONDS):
            raise ValueError("distinct verified occurrences cannot be joined")
        return reports

    def _freeze_digest_reports(self, identifiers: Sequence[int]) -> None:
        rows = self.connection.execute(
            "SELECT DISTINCT d.* FROM digests d JOIN digest_items di ON di.digest_id=d.id "
            "WHERE di.event_id IN (SELECT value FROM json_each(?)) AND di.event_reports_json IS NULL LIMIT 1001",
            (json.dumps(list(identifiers)),),
        ).fetchall()
        if len(rows) > 1000:
            raise ValueError("repair affects too many historical digests")
        for row in rows:
            digest = self.database._digest_from_row(row)
            for position, item in enumerate(digest.items):
                self.connection.execute(
                    "UPDATE digest_items SET event_reports_json=? WHERE digest_id=? AND position=? AND event_reports_json IS NULL",
                    (json.dumps([asdict(report) for report in item.reports], ensure_ascii=False), row["id"], position),
                )

    def _rebuild(self, event_key: str, now: int) -> None:
        identifier = self._id(event_key)
        reports = self.database.list_event_reports(event_key, limit=201)
        event = self.database.get_event(event_key)
        assert event is not None and reports
        rows = self.connection.execute(
            "SELECT o.*,json_extract(o.assessment_json,'$.kind') AS news_kind FROM observations o JOIN event_reports er ON er.observation_id=o.id WHERE er.event_id=?", (identifier,),
        ).fetchall()
        # Name the event after its clearest report, as the projector does; the
        # latest one is often a reaction. Unassessed evidence keeps the old order.
        clarity = {int(row["id"]): (float(row["salience"]) + (6.0 if row["news_kind"] in {None, "event", "data_release"} else 0.0)
                                    + (3.0 if row["source_tier"] == "primary" else 0.0)) for row in rows if row["salience"] is not None}
        representative = min(reports, key=lambda report: (
            -clarity.get(report.observation_id, 0.0) if len(clarity) == len(rows) else 0.0,
            report.source_tier != "primary", -report.published_at, report.observation_id))
        independent = len({report.publisher.strip().casefold() or report.source_id for report in reports})
        salience, _ = event_salience([
            ReportSignal(float(row["salience"]) if row["salience"] is not None else int(row["importance"]) * 20.0 - 14.0,
                         str(row["publisher"]), int(row["published_at"]),
                         str(row["news_kind"] or "event"), str(row["source_tier"]), str(row["title"])) for row in rows
        ])
        last = max(report.published_at for report in reports)
        self.database._save_event(replace(
            event, title=representative.title, summary=representative.summary or representative.title,
            score=round(salience / 20.0, 4), importance=importance_from_salience(salience), urgency=max(int(row["urgency"]) for row in rows),
            relevance=max(int(row["relevance"]) for row in rows), confidence=max(float(row["confidence"]) for row in rows),
            first_seen_at=min(report.published_at for report in reports), last_seen_at=last,
            regions=tuple(sorted({str(row["region"]) for row in rows})), topics=tuple(sorted({str(row["topic"]) for row in rows})),
            independent_source_count=independent, status=event_lifecycle(last, now), updated_at=now,
        ))
        self.connection.execute("UPDATE events SET first_seen_at=?,last_seen_at=? WHERE id=?",
                                (min(report.published_at for report in reports), last, identifier))
        self.connection.execute(
            "UPDATE event_reports SET is_representative=(id IN (SELECT id FROM (SELECT id,ROW_NUMBER() OVER(PARTITION BY source_id ORDER BY published_at DESC,id DESC) n FROM event_reports WHERE event_id=?) WHERE n=1)) WHERE event_id=?", (identifier, identifier),
        )

    def merge_same_events(self, event_keys: Sequence[str], *, actor: str, reason: str, now: int) -> str:
        """Join events and return the one that stays.

        Published digests keep the reports they showed, links to the joined
        events keep working, and the audit names the former event of every report.
        """
        self._metadata(actor, reason, now)
        with self.database.unit_of_work():
            keys = sorted(set(event_keys))
            identifiers = [self._id(key) for key in keys]
            reports = self._evidence(keys, identifiers)
            self._freeze_digest_reports(identifiers)
            # An official account names the event best, then the earliest one.
            target = min(reports, key=lambda item: (item.source_tier != "primary", item.published_at, item.observation_id)).event_key
            target_id = self._id(target)
            for identifier in identifiers:
                if identifier == target_id:
                    continue
                self.connection.execute("UPDATE event_reports SET event_id=? WHERE event_id=?", (target_id, identifier))
                self.connection.execute("UPDATE events SET status='closed',updated_at=? WHERE id=?", (now, identifier))
                self.connection.execute("UPDATE event_aliases SET target_id=? WHERE target_id=?", (target_id, identifier))
                self.connection.execute("INSERT INTO event_aliases(event_id,target_id) VALUES(?,?)", (identifier, target_id))
            self.connection.execute(
                "UPDATE event_occurrences SET event_id=? WHERE event_id IN (SELECT value FROM json_each(?))", (target_id, json.dumps(identifiers)))
            self.database.attention.transfer_decisions(keys, target)
            self._rebuild(target, now)
            self._audit("merge", actor, reason, now, {
                "event_keys": keys, "target_event_key": target,
                "reports": [{"observation_id": item.observation_id, "event_key": item.event_key} for item in sorted(reports, key=lambda item: item.observation_id)],
            }, identifiers)
            return target

    def cleanup_automatic_merges(self, cutoff: int) -> None:
        """Forget machine merges with the evidence they joined; people's stay."""
        self.connection.execute("DELETE FROM event_review_audit WHERE actor='ai' AND created_at<?", (cutoff,))
        self.connection.execute(
            "DELETE FROM event_aliases WHERE event_id IN (SELECT e.id FROM events e WHERE e.last_seen_at<? AND e.status='closed' "
            "AND NOT EXISTS (SELECT 1 FROM event_review_audit_events x WHERE x.event_id=e.id) "
            "AND NOT EXISTS (SELECT 1 FROM digest_items d WHERE d.event_id=e.id))", (cutoff,))
