"""SQLite store for messages to the owner and the incidents they belong to."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .delivery import (
    CHANNEL_FAULTS, GAP_WORTH_TELLING, absence_message, channel_gap_message, morning_message, night_priority, useful_until,
)
from .models import AlertCandidate, OutboxMessage
from .sqlite_preferences import last_quiet_span, within_quiet_hours
from .util import sanitize_error

if TYPE_CHECKING:
    from .notifications import NotificationRouter
    from .persistence import SQLiteUnitOfWork
    from .sqlite_preferences import SQLitePreferences

_OUTAGE = "delivery_outage"
_MORNING = "morning_news"
MORNING_SECONDS = 3 * 3600
SAME_STATE_SECONDS = 1800


def extend_alerts(connection: sqlite3.Connection) -> None:
    present = {str(row[1]) for row in connection.execute("PRAGMA table_info(alerts)")}
    for name, definition in (("valid_until", "INTEGER"), ("event_key", "TEXT"), ("actions_json", "TEXT")):
        if name not in present:
            connection.execute(f"ALTER TABLE alerts ADD COLUMN {name} {definition}")
    connection.execute("CREATE INDEX IF NOT EXISTS alerts_event_key_idx ON alerts(event_key) WHERE event_key IS NOT NULL")


class OutboxStore:
    """Part of ``Database``: the queue between everything that has news and the phone."""

    connection: sqlite3.Connection
    notification_router: NotificationRouter | None
    zone: ZoneInfo

    if TYPE_CHECKING:
        def unit_of_work(self) -> SQLiteUnitOfWork: ...
        @property
        def preferences(self) -> SQLitePreferences: ...

    def _insert_alert(
        self,
        candidate: AlertCandidate,
        observation_id: int | None,
        now: int,
        reminder_id: str | None = None,
        reminder_occurrence_id: int | None = None,
    ) -> bool:
        routing_revision = None
        muted = False
        if self.notification_router is not None:
            route = self.notification_router.resolve(candidate)
            candidate = replace(candidate, topic=route.topic, category=route.category)
            routing_revision = route.revision
            muted = route.topic is None
        if within_quiet_hours(now, self.zone, *self.preferences.quiet_hours()):
            candidate = replace(candidate, priority=night_priority(candidate.category, candidate.priority, wakes=candidate.wakes))
        incident_id: int | None = None
        if candidate.incident_key:
            before = self.connection.execute(
                "SELECT status FROM incidents WHERE incident_key=?", (candidate.incident_key,)).fetchone()
            incident_id = self._upsert_incident(candidate, observation_id, now)
            if not muted and self._already_told(candidate, incident_id, None if before is None else str(before[0]), now):
                return False
        if muted:
            return False
        cursor = self.connection.execute(
            """
            INSERT INTO alerts(
                observation_id, incident_id, reminder_id, reminder_occurrence_id, rule_id, dedupe_key, topic, title, message,
                priority, confidence, evidence_json, incident_key, tags_json, click_url,
                status, next_attempt_at, created_at, notification_category, routing_revision,
                valid_until, event_key, actions_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dedupe_key) DO NOTHING
            """,
            (
                observation_id,
                incident_id,
                reminder_id,
                reminder_occurrence_id,
                candidate.rule_id,
                candidate.dedupe_key,
                candidate.topic,
                candidate.title,
                candidate.message,
                candidate.priority,
                candidate.confidence,
                json.dumps(candidate.evidence, ensure_ascii=False),
                candidate.incident_key,
                json.dumps(candidate.tags, ensure_ascii=False),
                candidate.click_url,
                now,
                now,
                candidate.category,
                routing_revision,
                useful_until(candidate.rule_id, now),
                candidate.event_key,
                json.dumps(candidate.actions, ensure_ascii=False) if candidate.actions else None,
            ),
        )
        return cursor.rowcount == 1

    def _already_told(self, candidate: AlertCandidate, incident_id: int, before: str | None, now: int) -> bool:
        """Whether this message would repeat what the owner knows."""
        if candidate.incident_kind == "stateful":
            if candidate.recovery:
                return before != "open"
            # Broken again after "recovered" is news, however soon it happens.
            # So is the same trouble grown worse, which its title says.
            return before == "open" and self.connection.execute(
                "SELECT 1 FROM alerts WHERE rule_id=? AND incident_key=? AND title=? AND created_at>=? LIMIT 1",
                (candidate.rule_id, candidate.incident_key, candidate.title, now - SAME_STATE_SECONDS)).fetchone() is not None
        if candidate.event_key is not None:
            return False  # the policy that follows this event knows what was told, and keeps its own distance
        if candidate.incident_key is not None and candidate.incident_key.startswith("news-event:"):
            strongest = self.connection.execute(
                "SELECT MAX(priority) FROM alerts WHERE incident_id=? AND topic=? AND created_at>=? "
                "AND status IN ('pending','sending','delivered')", (incident_id, candidate.topic, now - 21600)).fetchone()[0]
            return strongest is not None and int(strongest) >= candidate.priority
        return not candidate.recovery and self.connection.execute(
            "SELECT 1 FROM alerts WHERE rule_id=? AND incident_key=? AND created_at>=? LIMIT 1",
            (candidate.rule_id, candidate.incident_key, now - SAME_STATE_SECONDS)).fetchone() is not None

    def _upsert_incident(
        self,
        candidate: AlertCandidate,
        observation_id: int | None,
        now: int,
    ) -> int:
        """Create or update the durable event or stateful incident."""
        assert candidate.incident_key
        if candidate.incident_kind not in {"event", "stateful"}:
            raise ValueError(f"unsupported incident kind: {candidate.incident_kind}")
        status = (
            "recorded"
            if candidate.incident_kind == "event"
            else "recovered" if candidate.recovery else "open"
        )
        row = self.connection.execute(
            "SELECT * FROM incidents WHERE incident_key = ?",
            (candidate.incident_key,),
        ).fetchone()
        if row is None:
            first_source: list[str] = []
            if observation_id is not None:
                source_row = self.connection.execute(
                    "SELECT source_id FROM observations WHERE id = ?", (observation_id,)
                ).fetchone()
                if source_row:
                    first_source.append(str(source_row["source_id"]))
            self.connection.execute(
                """
                INSERT INTO incidents(
                    incident_key, kind, status, first_seen_at, last_seen_at, recovered_at,
                    confidence, evidence_json, source_ids_json, observation_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.incident_key,
                    candidate.incident_kind,
                    status,
                    now,
                    now,
                    now if status == "recovered" else None,
                    candidate.confidence,
                    json.dumps(list(candidate.evidence), ensure_ascii=False),
                    json.dumps(first_source, ensure_ascii=False),
                    1 if observation_id is not None else 0,
                    now,
                ),
            )
            return int(self.connection.execute("SELECT last_insert_rowid()").fetchone()[0])
        try:
            evidence = set(json.loads(row["evidence_json"]))
        except (TypeError, ValueError):
            evidence = set()
        evidence.update(candidate.evidence)
        try:
            source_ids = set(json.loads(row["source_ids_json"]))
        except (TypeError, ValueError):
            source_ids = set()
        if observation_id is not None:
            source_row = self.connection.execute(
                "SELECT source_id FROM observations WHERE id = ?", (observation_id,)
            ).fetchone()
            if source_row:
                source_ids.add(str(source_row["source_id"]))
        recovered_at = now if status == "recovered" else None
        self.connection.execute(
            """
            UPDATE incidents SET kind = ?, status = ?, last_seen_at = ?, recovered_at = ?,
                confidence = MAX(confidence, ?), evidence_json = ?, source_ids_json = ?,
                observation_count = observation_count + ?, updated_at = ?
            WHERE id = ?
            """,
            (
                candidate.incident_kind,
                status,
                now,
                recovered_at,
                candidate.confidence,
                json.dumps(sorted(evidence), ensure_ascii=False),
                json.dumps(sorted(source_ids), ensure_ascii=False),
                1 if observation_id is not None else 0,
                now,
                int(row["id"]),
            ),
        )
        return int(row["id"])

    def claim_due_alert(self, now: int, lease_seconds: int) -> OutboxMessage | None:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute(
                "UPDATE alerts SET status='dead',dead_at=?,lease_until=NULL,failure_kind='expired' WHERE valid_until<=? "
                "AND (status='pending' OR (status='sending' AND lease_until<=?))", (now, now, now))
            row = self.connection.execute(
                """
                SELECT * FROM alerts
                WHERE (status = 'pending' AND next_attempt_at <= ?)
                   OR (status = 'sending' AND lease_until <= ?)
                ORDER BY priority DESC, created_at ASC, id ASC
                LIMIT 1
                """,
                (now, now),
            ).fetchone()
            if row is None:
                self.connection.commit()
                return None
            attempts = int(row["attempts"]) + 1
            self.connection.execute(
                """
                UPDATE alerts
                SET status = 'sending', attempts = ?, lease_until = ?, last_error = NULL
                WHERE id = ?
                """,
                (attempts, now + lease_seconds, row["id"]),
            )
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        try:
            tags = tuple(json.loads(row["tags_json"]))
        except (TypeError, ValueError, KeyError):
            tags = ()
        try:
            evidence = tuple(json.loads(row["evidence_json"]))
        except (TypeError, ValueError, KeyError):
            evidence = ()
        try:
            actions = tuple(item for item in json.loads(row["actions_json"] or "[]") if isinstance(item, dict))
        except (TypeError, ValueError):
            actions = ()
        return OutboxMessage(
            id=int(row["id"]),
            topic=str(row["topic"]),
            title=str(row["title"]),
            message=str(row["message"]),
            priority=int(row["priority"]),
            tags=tags,
            click_url=str(row["click_url"]),
            attempts=attempts,
            observation_id=(
                int(row["observation_id"]) if row["observation_id"] is not None else None
            ),
            incident_id=int(row["incident_id"]) if row["incident_id"] is not None else None,
            confidence=float(row["confidence"]),
            evidence=evidence,
            created_at=int(row["created_at"]),
            rule_id=str(row["rule_id"]),
            category=str(row["notification_category"]),
            routing_revision=row["routing_revision"],
            event_key=row["event_key"],
            actions=actions,
        )

    def mark_delivered(self, alert_id: int, now: int) -> None:
        with self.connection:
            row = self.connection.execute(
                "SELECT reminder_id, reminder_occurrence_id FROM alerts WHERE id = ? AND status = 'sending'",
                (alert_id,),
            ).fetchone()
            updated = self.connection.execute(
                """
                UPDATE alerts
                SET status = 'delivered', delivered_at = ?, lease_until = NULL,
                    last_error = NULL, failure_kind = NULL, dead_at = NULL
                WHERE id = ? AND status = 'sending'
                """,
                (now, alert_id),
            )
            if updated.rowcount == 1 and row is not None and row["reminder_id"]:
                self.connection.execute(
                    "UPDATE reminders SET last_delivered_at = ? WHERE id = ?",
                    (now, row["reminder_id"]),
                )
                if row["reminder_occurrence_id"] is not None:
                    self.connection.execute(
                        """
                        UPDATE reminder_occurrences
                        SET next_repeat_at = ? + (
                            SELECT repeat_interval_seconds FROM reminders
                            WHERE id = reminder_occurrences.reminder_id
                        )
                        WHERE id = ? AND acknowledged_at IS NULL
                          AND EXISTS (
                            SELECT 1 FROM reminders r
                            WHERE r.id = reminder_occurrences.reminder_id
                              AND r.ack_enabled = 1 AND r.repeat_interval_seconds IS NOT NULL
                              AND (r.repeat_max_attempts = 0 OR
                                   reminder_occurrences.repeat_count < r.repeat_max_attempts)
                          )
                        """,
                        (now, row["reminder_occurrence_id"]),
                    )

    def mark_delivery_failure(
        self,
        alert_id: int,
        now: int,
        next_attempt_at: int,
        error: BaseException | str,
        *,
        retryable: bool,
        failure_kind: str,
    ) -> str:
        """Keep trying while the message is of use; give up only on one the server refuses."""
        with self.unit_of_work():
            row = self.connection.execute(
                "SELECT valid_until FROM alerts WHERE id = ? AND status = 'sending'", (alert_id,)).fetchone()
            if row is None:
                return "missing"
            expired = row["valid_until"] is not None and next_attempt_at >= int(row["valid_until"])
            status = "pending" if retryable and not expired else "dead"
            self.connection.execute(
                "UPDATE alerts SET status=?,next_attempt_at=?,lease_until=NULL,last_error=?,failure_kind=?,dead_at=? "
                "WHERE id=? AND status='sending'",
                (status, next_attempt_at, sanitize_error(error), "expired" if retryable and expired else failure_kind[:64],
                 now if status == "dead" else None, alert_id))
            if failure_kind in CHANNEL_FAULTS and self.preferences.get(_OUTAGE) is None:
                self.preferences.set(_OUTAGE, {"since": now}, "engine", now)
        return status

    def report_channel_recovery(self, topic: str, now: int) -> bool:
        """After the phone could not be reached: say for how long and what is lost."""
        outage = self.preferences.get(_OUTAGE)
        if not isinstance(outage, dict):
            return False
        since = int(outage.get("since", now))
        with self.unit_of_work():
            self.connection.execute("DELETE FROM preferences WHERE name=?", (_OUTAGE,))
            expired = [str(row[0]) for row in self.connection.execute(
                "SELECT title FROM alerts WHERE status='dead' AND failure_kind='expired' AND dead_at>=? "
                "AND notification_category!='system' ORDER BY priority DESC,created_at", (since,))]
            if not expired and now - since < GAP_WORTH_TELLING:
                return False
            title, message = channel_gap_message(since, now, expired, self.zone)
            return self._insert_alert(AlertCandidate(
                rule_id="system.channel_recovery", category="system", dedupe_key=f"channel-recovery:{since}", title=title,
                message=message, priority=3, tags=("satellite",), click_url="", topic=topic), None, now)

    def queue_morning_news(self, topic: str, now: int) -> bool:
        """News of the night lies silent in the drawer; the morning names it once."""
        span = last_quiet_span(now, self.zone, *self.preferences.quiet_hours())
        if span is None or now - span[1] > MORNING_SECONDS or self.preferences.get(_MORNING) == span[1]:
            return False
        with self.unit_of_work():
            self.preferences.set(_MORNING, span[1], "engine", now)
            titles = [str(row[0]) for row in self.connection.execute(
                "SELECT title FROM alerts WHERE notification_category='news' AND priority<=2 AND rule_id NOT LIKE 'digest.%' AND rule_id!='market.brief' AND created_at>=? "
                "AND created_at<? AND status IN ('pending','sending','delivered') ORDER BY confidence DESC,created_at", span)]
            if not titles:
                return False
            title, message = morning_message(titles)
            return self._insert_alert(AlertCandidate(
                rule_id="attention.morning", category="news", dedupe_key=f"morning:{span[1]}", title=title, message=message, priority=3,
                tags=("sunrise",), click_url="", topic=topic), None, now)

    def report_absence(self, start: int, end: int, now: int, *, topic: str, detail: str = "") -> bool:
        """EOS itself was off; without a word the silence looks like a quiet day."""
        title, message = absence_message(start, end, self.zone, detail=detail)
        with self.unit_of_work():
            return self._insert_alert(AlertCandidate(
                rule_id="system.absence", category="system", dedupe_key=f"absence:{start}", title=title, message=message,
                priority=3, tags=("zzz",), click_url="", topic=topic), None, now)

    @staticmethod
    def _decode_alert(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for field in ("tags_json", "evidence_json"):
            try:
                item[field[:-5]] = json.loads(item.pop(field))
            except (TypeError, ValueError):
                item[field[:-5]] = []
        return item

    def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._decode_alert(row) if row is not None else None

    def list_alerts(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        valid = {"pending", "sending", "delivered", "dead", "cancelled"}
        if status is not None and status not in valid:
            raise ValueError("invalid alert status")
        limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if before_id is not None:
            clauses.append("id < ?")
            params.append(int(before_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self.connection.execute(
            f"SELECT * FROM alerts {where} ORDER BY id DESC LIMIT ?", params
        )
        return [self._decode_alert(row) for row in rows]

    def retry_alert(self, alert_id: int, now: int) -> bool:
        with self.connection:
            updated = self.connection.execute(
                """
                UPDATE alerts
                SET status = 'pending', attempts = 0, next_attempt_at = ?, retry_started_at = ?, valid_until = ?,
                    lease_until = NULL, last_error = NULL, failure_kind = NULL, dead_at = NULL
                WHERE id = ? AND status IN ('dead', 'cancelled')
                """,
                (now, now, now + 86400, alert_id),
            )
        return updated.rowcount == 1

    def cancel_alert(self, alert_id: int, now: int) -> bool:
        with self.connection:
            updated = self.connection.execute(
                """
                UPDATE alerts
                SET status = 'cancelled', lease_until = NULL, dead_at = ?,
                    failure_kind = 'cancelled', last_error = 'cancelled by administrator'
                WHERE id = ? AND status = 'pending'
                """,
                (now, alert_id),
            )
        return updated.rowcount == 1

    def discard_alert(self, alert_id: int) -> bool:
        with self.connection:
            deleted = self.connection.execute(
                "DELETE FROM alerts WHERE id = ? AND status IN ('dead', 'cancelled')",
                (alert_id,),
            )
        return deleted.rowcount == 1

    def enqueue_test_alert(self, topic: str, now: int) -> bool:
        candidate = AlertCandidate(
            rule_id="system.test", category="system",
            dedupe_key=f"system-test:{now}",
            title="EOS 测试通知",
            message="收到这条，说明通知能正常发到手机。",
            priority=3,
            tags=("test_tube", "white_check_mark"),
            click_url="",
            topic=topic,
        )
        with self.connection:
            return self._insert_alert(candidate, None, now)
