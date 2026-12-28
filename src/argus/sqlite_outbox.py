"""SQLite store for messages to the owner and the incidents they belong to."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import Any

from .models import AlertCandidate, OutboxMessage
from .util import sanitize_error


class OutboxStore:
    """Part of ``Database``: the queue between everything that has news and the phone."""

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
        incident_id: int | None = None
        if candidate.incident_key:
            incident_id = self._upsert_incident(candidate, observation_id, now)
            if muted:
                return False
            semantic_news = candidate.incident_kind == "event" and candidate.incident_key.startswith("news-event:")
            persistent_weather = candidate.incident_kind == "event" and candidate.incident_key.startswith("weather-event:")
            if semantic_news:
                existing = self.connection.execute(
                    """
                    SELECT MAX(a.priority) AS max_priority FROM alerts a
                    WHERE a.incident_id = ? AND a.topic = ? AND a.created_at >= ?
                      AND a.status IN ('pending', 'sending', 'delivered')
                    """,
                    (incident_id, candidate.topic, now - 21600),
                ).fetchone()
                if existing is not None and existing["max_priority"] is not None and int(existing["max_priority"]) >= candidate.priority:
                    return False
            elif persistent_weather:
                # JMA republishes the same warning through several bulletin
                # types and at regular intervals.  A stable weather identity
                # already includes hazard, severity and normalized area, so
                # the same sequence is suppressed indefinitely.  A changed
                # severity/area/hazard gets a new identity and is notified.
                existing = self.connection.execute(
                    """
                    SELECT MAX(a.priority) AS max_priority FROM alerts a
                    WHERE a.incident_id = ? AND a.topic = ?
                      AND a.status IN ('pending', 'sending', 'delivered')
                    """,
                    (incident_id, candidate.topic),
                ).fetchone()
                if existing is not None and existing["max_priority"] is not None and int(existing["max_priority"]) >= candidate.priority:
                    return False
            else:
                existing = self.connection.execute(
                    "SELECT 1 FROM alerts WHERE rule_id = ? AND incident_key = ? AND created_at >= ? LIMIT 1",
                    (candidate.rule_id, candidate.incident_key, now - 1800),
                ).fetchone()
                if existing is not None and not candidate.recovery:
                    return False
        if muted:
            return False
        cursor = self.connection.execute(
            """
            INSERT OR IGNORE INTO alerts(
                observation_id, incident_id, reminder_id, reminder_occurrence_id, rule_id, dedupe_key, topic, title, message,
                priority, confidence, evidence_json, incident_key, tags_json, click_url,
                status, next_attempt_at, created_at, notification_category, routing_revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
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
            ),
        )
        return cursor.rowcount == 1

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
            source_ids: list[str] = []
            if observation_id is not None:
                source_row = self.connection.execute(
                    "SELECT source_id FROM observations WHERE id = ?", (observation_id,)
                ).fetchone()
                if source_row:
                    source_ids.append(str(source_row["source_id"]))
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
                    json.dumps(source_ids, ensure_ascii=False),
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
        max_attempts: int,
        max_age_seconds: int,
    ) -> str:
        """Return the durable state selected for a failed delivery."""
        with self.unit_of_work():
            row = self.connection.execute(
                "SELECT attempts, COALESCE(retry_started_at, created_at) AS retry_started_at FROM alerts WHERE id = ? AND status = 'sending'",
                (alert_id,),
            ).fetchone()
            if row is None:
                return "missing"
            expired = now - int(row["retry_started_at"]) >= max_age_seconds
            exhausted = int(row["attempts"]) >= max_attempts
            status = "pending" if retryable and not expired and not exhausted else "dead"
            self.connection.execute(
                """
                UPDATE alerts
                SET status = ?, next_attempt_at = ?, lease_until = NULL,
                    last_error = ?, failure_kind = ?, dead_at = ?
                WHERE id = ? AND status = 'sending'
                """,
                (
                    status,
                    next_attempt_at,
                    sanitize_error(error),
                    failure_kind[:64],
                    now if status == "dead" else None,
                    alert_id,
                ),
            )
        return status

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
                SET status = 'pending', attempts = 0, next_attempt_at = ?, retry_started_at = ?,
                    lease_until = NULL, last_error = NULL, failure_kind = NULL, dead_at = NULL
                WHERE id = ? AND status IN ('dead', 'cancelled')
                """,
                (now, now, alert_id),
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
            title="Argus 测试通知",
            message="采集、规则、SQLite outbox 与 ntfy 通知链路已就绪。",
            priority=3,
            tags=("test_tube", "white_check_mark"),
            click_url="",
            topic=topic,
        )
        with self.connection:
            return self._insert_alert(candidate, None, now)
