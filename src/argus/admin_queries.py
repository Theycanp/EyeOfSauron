"""Reads that only the console needs, and the withdrawal of an opinion.

Each method answers one page with one or a few bounded statements. Decisions
about what is worth showing belong to ``admin_views``.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from .notifications import CATEGORIES

# An alert belongs to the event it was sent for, or to the event its report was
# filed under. Events merged since then are followed to the surviving one.
_ALERT_EVENT = (
    "(SELECT COALESCE(t.event_key,e.event_key) FROM events e LEFT JOIN event_aliases x ON x.event_id=e.id "
    "LEFT JOIN events t ON t.id=x.target_id WHERE e.event_key=CASE WHEN a.incident_key LIKE 'attention:%' "
    "THEN SUBSTR(a.incident_key,11) ELSE (SELECT f.event_key FROM event_reports r JOIN events f ON f.id=r.event_id "
    "WHERE r.observation_id=a.observation_id LIMIT 1) END)"
)
_MESSAGE = (
    "SELECT a.id,a.title,a.message,a.notification_category AS category,a.priority,a.status,a.created_at,a.delivered_at,"
    f"a.click_url,a.rule_id,a.reminder_occurrence_id,{_ALERT_EVENT} AS event_key FROM alerts a "
)
_SENT = "('pending','sending','delivered')"

# A digest is named by its kind and the last day it covers, ``daily:2026-12-27``.
DIGEST_KINDS = ("daily", "weekly", "monthly", "yearly")


class ConsoleQueries:
    def __init__(self, database: Any) -> None:
        self.database = database

    @property
    def connection(self) -> sqlite3.Connection:
        connection: sqlite3.Connection = self.database.connection
        return connection

    def _rows(self, sql: str, parameters: Sequence[Any] | Mapping[str, Any] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(sql, parameters)]

    # --- messages ------------------------------------------------------------
    def messages(self, *, limit: int, before_id: int | None = None, category: str | None = None,
                 text: str = "") -> tuple[list[dict[str, Any]], int]:
        """Newest first, with the number of messages the filter matches in all."""
        if category is not None and category not in CATEGORIES:
            raise ValueError("message category is invalid")
        clauses: list[str] = ["1"]
        values: list[Any] = []
        if category is not None:
            clauses.append("a.notification_category=?")
            values.append(category)
        if text:
            pattern = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            clauses.append("(a.title LIKE ? ESCAPE '\\' OR a.message LIKE ? ESCAPE '\\')")
            values += [pattern, pattern]
        where = " AND ".join(clauses)
        total = int(self.connection.execute(f"SELECT COUNT(*) FROM alerts a WHERE {where}", values).fetchone()[0])
        if before_id is not None:
            where += " AND a.id<?"
            values.append(before_id)
        return self._rows(f"{_MESSAGE} WHERE {where} ORDER BY a.id DESC LIMIT ?", [*values, limit]), total

    def recent_pushes(self, since: int) -> list[dict[str, Any]]:
        return self._rows(f"{_MESSAGE} WHERE a.created_at>=? AND a.notification_category IN ('news','weather') "
                          "AND a.status!='cancelled' ORDER BY a.id DESC LIMIT 50", (since,))

    def alert_event_key(self, alert_id: int) -> str | None:
        row = self.connection.execute(f"SELECT {_ALERT_EVENT} FROM alerts a WHERE a.id=?", (alert_id,)).fetchone()
        return str(row[0]) if row is not None and row[0] is not None else None

    # --- events ----------------------------------------------------------------
    def considered_events(self, since: int) -> list[dict[str, Any]]:
        """Recent events the attention engine weighed, with the model's opinion if there is one."""
        return self._rows(
            "SELECT e.event_key,e.last_seen_at,a.outcome,a.score,a.headline,a.publishers,a.reasons_json,a.last_push_at,"
            "j.importance,j.interrupt,j.headline_zh,j.reason_zh FROM event_attention a JOIN events e ON e.id=a.event_id "
            "LEFT JOIN event_judgements j ON j.event_id=a.event_id WHERE a.decided_at>=? AND e.last_seen_at>=? "
            "ORDER BY a.score DESC LIMIT 2000", (since, since))

    def event(self, event_key: str) -> dict[str, Any] | None:
        rows = self._rows(
            "SELECT e.id,e.event_key,e.title,j.headline_zh FROM events e LEFT JOIN event_judgements j ON j.event_id=e.id "
            "WHERE e.event_key=?", (event_key,))
        return rows[0] if rows else None

    def event_reports(self, event_id: int, limit: int = 200) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT r.observation_id,o.publisher,r.title,r.url,r.published_at,r.source_tier='primary' AS official "
            "FROM event_reports r JOIN observations o ON o.id=r.observation_id WHERE r.event_id=? "
            "ORDER BY r.published_at DESC,r.id DESC LIMIT ?", (event_id, limit))

    def event_pushes(self, event_id: int, event_keys: Sequence[str]) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT a.id,a.title,COALESCE(a.delivered_at,a.created_at) AS at FROM alerts a "
            f"WHERE a.status IN {_SENT} AND (a.incident_key IN (SELECT 'attention:'||value FROM json_each(?)) "
            "OR a.observation_id IN (SELECT observation_id FROM event_reports WHERE event_id=?)) ORDER BY a.id DESC LIMIT 50",
            (json.dumps(list(event_keys)), event_id))

    def event_verdict(self, event_id: int) -> str | None:
        row = self.connection.execute(
            "SELECT verdict FROM event_feedback WHERE event_id=? ORDER BY created_at DESC LIMIT 1", (event_id,)).fetchone()
        return str(row[0]) if row is not None else None

    def withdraw_verdict(self, event_key: str) -> None:
        """Forget the reader's opinion about one event."""
        with self.database.unit_of_work():
            self.connection.execute(
                "DELETE FROM event_feedback WHERE event_id=(SELECT id FROM events WHERE event_key=?)", (event_key,))

    # --- digests ---------------------------------------------------------------
    def digests(self, *, limit: int, before: str | None = None, kind: str = "daily") -> tuple[list[dict[str, Any]], int]:
        """Published digests of one kind, newest first, without their contents."""
        total = int(self.connection.execute(
            "SELECT COUNT(*) FROM digests WHERE status='published' AND digest_key LIKE ?||':%'", (kind,)).fetchone()[0])
        rows = self._rows(
            "SELECT id,digest_key,title,SUBSTR(digest_key,-10) AS date,COALESCE(published_at,created_at) AS generated_at "
            "FROM digests WHERE status='published' AND digest_key LIKE ?3||':%' AND (?1 IS NULL OR SUBSTR(digest_key,-10)<?1) ORDER BY date DESC LIMIT ?2",
            (before, limit, kind))
        for row in rows:
            row["headlines"] = [str(item[0]) for item in self.connection.execute(
                "SELECT title FROM digest_items WHERE digest_id=? ORDER BY position LIMIT 5", (row.pop("id"),))]
        return rows, total

    def digest_dates(self) -> dict[str, list[str]]:
        """The last day of every published digest, newest first, by its kind: all a calendar needs."""
        dates: dict[str, list[str]] = {}
        for (key,) in self.connection.execute("SELECT digest_key FROM digests WHERE status='published' ORDER BY SUBSTR(digest_key,-10) DESC"):
            kind, _, day = str(key).partition(":")
            if kind in DIGEST_KINDS:
                dates.setdefault(kind, []).append(day)
        return dates

    # --- sources ---------------------------------------------------------------
    def sources(self) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT r.source_id,r.kind,r.configured_enabled AS enabled,COALESCE(c.consecutive_failures,0) AS failures,"
            "CASE WHEN c.consecutive_failures>0 THEN COALESCE(c.outage_started_at,c.last_success_at,r.registered_at) END "
            "AS failing_since FROM source_runtime r LEFT JOIN collector_state c ON c.source_id=r.source_id ORDER BY r.source_id")

    def source_results(self, since: int) -> dict[str, dict[str, int]]:
        """What each source delivered since then and how far it got."""
        result: dict[str, dict[str, int]] = {}
        for sql in (
            # Without an assessment the importance is only the default of its source.
            "SELECT source_id,COUNT(*) AS collected,SUM(salience IS NOT NULL AND importance>=4) AS notable,MAX(published_at) AS last_item_at "
            "FROM observations WHERE fetched_at>=? GROUP BY source_id",
            "SELECT s.value AS source_id,COUNT(DISTINCT i.id) AS digest FROM digests d JOIN digest_items i ON i.digest_id=d.id, "
            "json_each(i.source_ids_json) s WHERE d.status='published' AND d.period_end>=? GROUP BY s.value",
            "SELECT o.source_id,COUNT(*) AS pushed FROM alerts a JOIN observations o ON o.id=a.observation_id "
            "WHERE a.created_at>=? AND a.status='delivered' GROUP BY o.source_id",
        ):
            for row in self._rows(sql, (since,)):
                result.setdefault(str(row.pop("source_id")), {}).update(row)
        return result

    def board_results(self, since: int) -> dict[str, dict[str, int]]:
        """The same for hot lists, which bring topics instead of articles."""
        result: dict[str, dict[str, int]] = {str(row.pop("board")): row for row in self._rows(
            "SELECT b.board,COUNT(DISTINCT t.id) AS collected,COUNT(DISTINCT CASE WHEN t.state='accepted' AND t.value>=3 THEN t.id END) "
            "AS notable,MAX(b.last_seen_at) AS last_item_at FROM hot_topic_boards b JOIN hot_topics t ON t.id=b.topic_id "
            "WHERE b.last_seen_at>=? GROUP BY b.board", (since,))}
        for row in self._rows(
                "SELECT json_extract(b.value,'$.name') AS board,COUNT(*) AS digest FROM digest_social s JOIN digests d ON d.id=s.digest_id, "
                "json_each(s.payload_json) t,json_each(t.value,'$.boards') b WHERE d.status='published' AND d.period_end>=? GROUP BY 1", (since,)):
            result.setdefault(str(row["board"]), {})["digest"] = row["digest"]
        return result

    # --- state -------------------------------------------------------------------
    def engine(self) -> dict[str, Any]:
        rows = self._rows("SELECT state,heartbeat_at,applied_revision FROM engine_runtime WHERE id=1")
        return rows[0] if rows else {"state": "offline", "heartbeat_at": None, "applied_revision": None}

    def delivery(self, *, lost_since: int, stuck_before: int) -> dict[str, Any]:
        """Messages that wait, that wait because sending fails, and that were given up lately."""
        return self._rows(
            "SELECT COALESCE(SUM(status IN ('pending','sending')),0) AS pending,"
            "COALESCE(SUM(status='dead' AND COALESCE(dead_at,created_at)>=:lost),0) AS lost,"
            "COALESCE(SUM(status='pending' AND attempts>0 AND COALESCE(retry_started_at,created_at)<:stuck),0) AS stuck,"
            "MIN(CASE WHEN status='pending' AND attempts>0 AND COALESCE(retry_started_at,created_at)<:stuck "
            "THEN COALESCE(retry_started_at,created_at) END) AS stuck_since FROM alerts",
            {"lost": lost_since, "stuck": stuck_before})[0]

    def open_host_problems(self) -> list[str]:
        """The first line of what was reported about this machine and is still so."""
        return [str(row["message"]).split("\n", 1)[0] for row in self._rows(
            "SELECT a.message FROM incidents i JOIN alerts a ON a.id=(SELECT MAX(id) FROM alerts WHERE incident_id=i.id) "
            "WHERE i.kind='stateful' AND i.status='open' AND i.incident_key NOT LIKE 'system:source%' "
            "AND a.notification_category='system' ORDER BY i.last_seen_at DESC LIMIT 5")]

    def weather_updated_at(self, subscription_id: str) -> int | None:
        row = self.connection.execute(
            "SELECT last_success_at FROM weather_state WHERE subscription_id=?", (subscription_id,)).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else None

    def digest_failure_days(self) -> int:
        row = self.connection.execute("SELECT consecutive_failures FROM digest_failure_state WHERE id=1").fetchone()
        return int(row[0]) if row is not None else 0

    def next_reminders(self, limit: int) -> list[dict[str, Any]]:
        return self._rows(
            "SELECT id,title,message,next_run_at FROM reminders WHERE enabled=1 AND next_run_at IS NOT NULL "
            "ORDER BY next_run_at,id LIMIT ?", (limit,))
