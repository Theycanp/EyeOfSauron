"""SQLite store for reminders, for each time one was due, and for the buttons under it."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Mapping
from zoneinfo import ZoneInfo

from .models import AlertCandidate, OutboxMessage
from .reminder_rules import (
    ReminderError, ReminderRule, advance_note, day_label, describe_rule, next_time, next_times, parse_rule,
)
from .reminders import EMPTY_TITLE, ReminderSpec, title_from
from .sqlite_outbox import OutboxStore

if TYPE_CHECKING:
    from .persistence import SQLiteUnitOfWork

# Later than this is not "on time" any more, and the message says so.
LATE_SECONDS = 300
TOKEN_SECONDS = 7 * 86400
SNOOZE_MINUTES = (10, 60)
MAX_SNOOZE_MINUTES = 1440


def extend_reminders(connection: sqlite3.Connection) -> None:
    for table, columns in (("reminders", ("rule_json TEXT",)),
                           ("reminder_occurrences", ("snoozed_until INTEGER", "closed_reason TEXT"))):
        present = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column.split()[0] not in present:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS reminder_tokens (token_hash TEXT PRIMARY KEY, "
        "occurrence_id INTEGER NOT NULL REFERENCES reminder_occurrences(id) ON DELETE CASCADE, "
        "created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, used_at INTEGER)")
    connection.execute("CREATE INDEX IF NOT EXISTS reminder_tokens_occurrence_idx ON reminder_tokens(occurrence_id)")


def _rule_of(row: Mapping[str, Any]) -> ReminderRule:
    """``rule_json`` holds only what the two original columns cannot express.

    v0.32 sees such a reminder as a single one at its next time, and an edit
    made there wins because it leaves a daily time behind.
    """
    if row["schedule_kind"] == "daily":
        return ReminderRule("daily", time=str(row["daily_time"]))
    if row["rule_json"]:
        try:
            return parse_rule(json.loads(row["rule_json"]))
        except (ValueError, TypeError, AttributeError):
            pass
    return ReminderRule("once", at=int(row["run_at"]))


def _columns(rule: ReminderRule, following: int | None, now: int) -> tuple[str, int | None, str | None, str | None]:
    """Kind, moment, daily time and rule as stored."""
    if rule.kind == "daily" and rule.every == 1:
        return "daily", None, rule.time, None
    if rule.kind == "once":
        return "once", rule.at, None, None
    return "once", following or now, None, json.dumps(rule.payload(), ensure_ascii=False)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class ReminderStore(OutboxStore):
    """Part of ``Database``: reminders, and the messages they put into the queue."""

    connection: sqlite3.Connection

    if TYPE_CHECKING:
        def unit_of_work(self) -> SQLiteUnitOfWork: ...

    def _record_reminder_audit(self, reminder_id: str, action: str, actor: str, now: int,
                               details: Mapping[str, Any] | None = None) -> None:
        self.connection.execute(
            "INSERT INTO reminder_audit(reminder_id, action, actor, details_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (reminder_id, action[:64], actor[:128], json.dumps(dict(details or {}), ensure_ascii=False, sort_keys=True), now))

    # Reading

    _SELECT = (
        "SELECT r.*,"
        "(SELECT status FROM alerts a WHERE a.reminder_id=r.id ORDER BY a.id DESC LIMIT 1) AS last_delivery_status,"
        "(SELECT last_error FROM alerts a WHERE a.reminder_id=r.id ORDER BY a.id DESC LIMIT 1) AS last_delivery_error "
        "FROM reminders r ")

    @staticmethod
    def _decode_reminder(row: sqlite3.Row) -> dict[str, Any]:
        """A row for the page: the rule as data and in words, and the next three times."""
        item = dict(row)
        rule = _rule_of(item)
        zone = ZoneInfo(str(item["timezone"]))
        del item["rule_json"]
        try:
            item["tags"] = json.loads(item.pop("tags_json"))
        except (TypeError, ValueError):
            item["tags"] = []
        following = item["next_run_at"]
        return {
            **item, "enabled": bool(item["enabled"]), "ack_enabled": bool(item["ack_enabled"]),
            "repeat_max_attempts": int(item["repeat_max_attempts"] or 0),
            "schedule_kind": rule.kind, "run_at": rule.at if rule.kind == "once" else None,
            "daily_time": rule.time if rule.kind == "daily" else None,
            "rule": rule.payload(), "schedule": describe_rule(rule, zone, int(item["updated_at"])),
            "next_times": [] if following is None else [int(following), *next_times(rule, zone, int(following), 2)],
        }

    def get_reminder(self, reminder_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(self._SELECT + "WHERE r.id=?", (reminder_id,)).fetchone()
        return self._decode_reminder(row) if row is not None else None

    def list_reminders(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            self._SELECT + "ORDER BY (r.next_run_at IS NULL), r.next_run_at, r.updated_at DESC, r.id LIMIT ?",
            (max(1, min(int(limit), 1000)),))
        return [self._decode_reminder(row) for row in rows]

    def list_open_occurrences(self, now: int, limit: int = 50) -> list[dict[str, Any]]:
        """Reminders that rang and still wait for the owner: unconfirmed or put off."""
        return [dict(row) for row in self.connection.execute(
            "SELECT o.id,o.reminder_id,o.title,o.message,o.scheduled_for,o.repeat_count,o.next_repeat_at,o.snoozed_until "
            "FROM reminder_occurrences o JOIN reminders r ON r.id=o.reminder_id WHERE o.acknowledged_at IS NULL "
            "AND (o.snoozed_until IS NOT NULL OR (o.ack_enabled=1 AND (o.next_repeat_at IS NOT NULL OR o.scheduled_for>?))) "
            "ORDER BY o.scheduled_for DESC, o.id DESC LIMIT ?", (now - TOKEN_SECONDS, max(1, min(int(limit), 200))))]

    def get_reminder_occurrence(self, occurrence_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT id,reminder_id,scheduled_for,acknowledged_at,repeat_count,next_repeat_at,snoozed_until,closed_reason,"
            "title,message,ack_enabled FROM reminder_occurrences WHERE id=?", (occurrence_id,)).fetchone()
        return {**dict(row), "ack_enabled": bool(row["ack_enabled"])} if row is not None else None

    # Changing

    def _close_occurrences(self, condition: str, parameters: tuple[Any, ...], reason: str, now: int) -> int:
        return self.connection.execute(
            "UPDATE reminder_occurrences SET acknowledged_at=?,next_repeat_at=NULL,snoozed_until=NULL,closed_reason=? "
            f"WHERE acknowledged_at IS NULL AND {condition}", (now, reason, *parameters)).rowcount

    def _drop_pending(self, condition: str, parameters: tuple[Any, ...]) -> int:
        return self.connection.execute(f"DELETE FROM alerts WHERE status='pending' AND {condition}", parameters).rowcount

    def upsert_reminder(self, reminder: ReminderSpec, actor: str, now: int) -> dict[str, Any]:
        following = next_time(reminder.rule, ZoneInfo(reminder.timezone), now)
        kind, run_at, daily_time, rule_json = _columns(reminder.rule, following, now)
        values = {
            "title": reminder.title, "message": reminder.message, "schedule_kind": kind, "run_at": run_at,
            "daily_time": daily_time, "rule_json": rule_json, "timezone": reminder.timezone,
            "next_run_at": following if reminder.enabled else None, "enabled": int(reminder.enabled), "priority": reminder.priority,
            "tags_json": json.dumps(reminder.tags, ensure_ascii=False), "ack_enabled": int(reminder.ack_enabled),
            "repeat_interval_seconds": reminder.repeat_interval_seconds, "repeat_max_attempts": reminder.repeat_max_attempts,
            "updated_at": now, "completed_at": None,
        }
        with self.unit_of_work():
            existing = self.connection.execute("SELECT * FROM reminders WHERE id=?", (reminder.id,)).fetchone()
            cancelled = 0
            if existing is None:
                self.connection.execute(
                    f"INSERT INTO reminders(id,created_at,{','.join(values)}) VALUES(?,?,{','.join('?' * len(values))})",
                    (reminder.id, now, *values.values()))
            else:
                if _rule_of(existing).kind == "once":
                    # A new time for a single reminder replaces the message of the old one.
                    cancelled = self._drop_pending("reminder_id=?", (reminder.id,))
                # Today's message of a repeated reminder is due whatever tomorrow's says.
                self._close_occurrences(
                    "reminder_id=? AND id NOT IN (SELECT reminder_occurrence_id FROM alerts WHERE reminder_id=? "
                    "AND status='pending' AND reminder_occurrence_id IS NOT NULL)", (reminder.id, reminder.id), "edited", now)
                self.connection.execute(
                    f"UPDATE reminders SET {','.join(f'{name}=?' for name in values)} WHERE id=?", (*values.values(), reminder.id))
            self._record_reminder_audit(
                reminder.id, "create" if existing is None else "update", actor, now, {"cancelled_pending": cancelled})
        result = self.get_reminder(reminder.id)
        assert result is not None
        return result

    def set_reminder_enabled(self, reminder_id: str, enabled: bool, actor: str, now: int) -> dict[str, Any]:
        with self.unit_of_work():
            row = self.connection.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
            if row is None:
                raise ReminderError("没有这条提醒")
            following = next_time(_rule_of(row), ZoneInfo(str(row["timezone"])), now) if enabled else None
            if enabled and following is None:
                raise ReminderError("提醒的时间已经过去了，请先改时间再启用")
            cancelled = 0
            if not enabled:
                cancelled = self._drop_pending("reminder_id=?", (reminder_id,))
                self._close_occurrences("reminder_id=?", (reminder_id,), "stopped", now)
            self.connection.execute(
                "UPDATE reminders SET enabled=?,next_run_at=?,updated_at=?,completed_at=CASE WHEN ? THEN NULL ELSE completed_at END "
                "WHERE id=?", (int(enabled), following, now, int(enabled), reminder_id))
            self._record_reminder_audit(
                reminder_id, "enable" if enabled else "disable", actor, now, {"cancelled_pending": cancelled})
        result = self.get_reminder(reminder_id)
        assert result is not None
        return result

    def delete_reminder(self, reminder_id: str, actor: str, now: int) -> bool:
        with self.unit_of_work():
            if self.connection.execute("SELECT 1 FROM reminders WHERE id=?", (reminder_id,)).fetchone() is None:
                return False
            cancelled = self._drop_pending("reminder_id=?", (reminder_id,))
            self._close_occurrences("reminder_id=?", (reminder_id,), "deleted", now)
            self._record_reminder_audit(reminder_id, "delete", actor, now, {"cancelled_pending": cancelled})
            self.connection.execute("DELETE FROM reminders WHERE id=?", (reminder_id,))
        return True

    # Confirming and putting off

    def _confirm(self, occurrence_id: int, reminder_id: str, actor: str, now: int) -> None:
        if self._close_occurrences("id=?", (occurrence_id,), "confirmed", now):
            self._drop_pending("reminder_occurrence_id=?", (occurrence_id,))
            self._record_reminder_audit(reminder_id, "acknowledge", actor, now, {"occurrence_id": occurrence_id})

    def acknowledge_reminder_occurrence(self, occurrence_id: int, actor: str, now: int) -> dict[str, Any] | None:
        """Stop the repeats of one occurrence; asking again changes nothing."""
        with self.unit_of_work():
            row = self.connection.execute(
                "SELECT reminder_id FROM reminder_occurrences WHERE id=?", (occurrence_id,)).fetchone()
            if row is None:
                return None
            self._confirm(occurrence_id, str(row[0]), actor, now)
        return self.get_reminder_occurrence(occurrence_id)

    def _spend_token(self, token: str, now: int) -> sqlite3.Row | None:
        """The occurrence a button belongs to; the same button never works twice."""
        if not isinstance(token, str) or not 20 <= len(token) <= 128:
            return None
        row: sqlite3.Row | None = self.connection.execute(
            "SELECT o.id,o.reminder_id,o.acknowledged_at FROM reminder_tokens t JOIN reminder_occurrences o ON o.id=t.occurrence_id "
            "WHERE t.token_hash=? AND t.used_at IS NULL AND t.expires_at>?", (_hash(token), now)).fetchone()
        if row is not None:
            self.connection.execute("UPDATE reminder_tokens SET used_at=? WHERE token_hash=?", (now, _hash(token)))
        return row

    def acknowledge_by_token(self, token: str, now: int) -> bool:
        """For the button 已收到; True when the reminder is settled now."""
        with self.unit_of_work():
            row = self._spend_token(token, now)
            if row is None:
                return False
            self._confirm(int(row["id"]), str(row["reminder_id"]), "notification", now)
        return True

    def snooze_by_token(self, token: str, minutes: int, now: int) -> bool:
        """For the buttons 10 分钟后 and 1 小时后; False when there is nothing left to put off."""
        if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_SNOOZE_MINUTES:
            return False
        with self.unit_of_work():
            row = self._spend_token(token, now)
            if row is None or row["acknowledged_at"] is not None:
                return False
            self._drop_pending("reminder_occurrence_id=?", (row["id"],))
            self.connection.execute(
                "UPDATE reminder_occurrences SET snoozed_until=?,next_repeat_at=NULL WHERE id=?", (now + minutes * 60, row["id"]))
            self._record_reminder_audit(
                str(row["reminder_id"]), "snooze", "notification", now, {"occurrence_id": int(row["id"]), "minutes": minutes})
        return True

    def claim_due_alert(self, now: int, lease_seconds: int) -> OutboxMessage | None:
        """A reminder gets its buttons at the moment it is sent, so that only their hash is ever stored."""
        alert = super().claim_due_alert(now, lease_seconds)
        if alert is None or not alert.rule_id.startswith("reminder."):
            return alert
        base_url, page, _ = alert.click_url.partition("/#/")
        row = self.connection.execute("SELECT reminder_occurrence_id FROM alerts WHERE id=?", (alert.id,)).fetchone()
        if not page or row is None or row[0] is None:
            return alert
        token = secrets.token_urlsafe(24)
        with self.connection:
            self.connection.execute("INSERT INTO reminder_tokens(token_hash,occurrence_id,created_at,expires_at) VALUES(?,?,?,?)",
                                    (_hash(token), int(row[0]), now, now + TOKEN_SECONDS))
        address = f"{base_url}/api/reminder-actions/{token}"
        return replace(alert, actions=(
            {"label": "已收到", "url": f"{address}/done", "method": "POST"},
            *({"label": f"{minutes} 分钟后" if minutes < 60 else f"{minutes // 60} 小时后",
               "url": f"{address}/snooze/{minutes}", "method": "POST"} for minutes in SNOOZE_MINUTES)))

    # Ringing

    def enqueue_due_reminders(self, now: int, topic: str, limit: int = 100, click_base_url: str = "") -> int:
        """Queue what is due: first times, repeats of unconfirmed ones, and those that were put off."""
        limit = max(1, min(int(limit), 1000))
        due = "enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?"
        again = "o.acknowledged_at IS NULL AND (o.snoozed_until<=? OR (o.snoozed_until IS NULL AND o.next_repeat_at<=? AND r.ack_enabled=1))"
        joined = "reminder_occurrences o JOIN reminders r ON r.id=o.reminder_id"
        # Asked every second; the write lock is only taken when there is something to do.
        if self.connection.execute(f"SELECT EXISTS(SELECT 1 FROM reminders WHERE {due}) OR EXISTS(SELECT 1 FROM {joined} WHERE {again})",
                                   (now, now, now)).fetchone()[0] == 0:
            return 0
        queued = 0
        with self.unit_of_work():
            for row in self.connection.execute(f"SELECT * FROM reminders WHERE {due} ORDER BY next_run_at,id LIMIT ?", (now, limit)).fetchall():
                rule, zone = _rule_of(row), ZoneInfo(str(row["timezone"]))
                scheduled_for = int(row["next_run_at"])
                # "Every two hours" simply goes on after a gap; anything else is still wanted.
                if rule.kind != "every" or now - scheduled_for < LATE_SECONDS:
                    queued += self._ring(row, rule, zone, scheduled_for, now, topic, click_base_url)
                following = next_time(rule, zone, now)
                kind, run_at, _, _ = _columns(rule, following, now)
                self.connection.execute(
                    "UPDATE reminders SET enabled=?,next_run_at=?,run_at=?,last_enqueued_at=?,completed_at=?,updated_at=? WHERE id=?",
                    (int(following is not None), following, run_at, now, now if following is None else None, now, row["id"]))
            for occurrence in self.connection.execute(
                    f"SELECT o.*,r.priority,r.tags_json,r.repeat_max_attempts FROM {joined} WHERE {again} "
                    "ORDER BY COALESCE(o.snoozed_until,o.next_repeat_at),o.id LIMIT ?", (now, now, limit)).fetchall():
                put_off = occurrence["snoozed_until"] is not None
                count = int(occurrence["repeat_count"]) + (not put_off)
                maximum = int(occurrence["repeat_max_attempts"] or 0)
                if put_off or not maximum or count <= maximum:
                    queued += self._queue_reminder(
                        occurrence, int(occurrence["id"]), str(occurrence["title"]), str(occurrence["message"]), now, topic, click_base_url,
                        suffix=f":s{occurrence['snoozed_until']}" if put_off else f":r{count}", repeat=not put_off)
                else:
                    count = maximum
                self.connection.execute(
                    "UPDATE reminder_occurrences SET repeat_count=?,next_repeat_at=NULL,snoozed_until=NULL WHERE id=?",
                    (count, occurrence["id"]))
        return queued

    def _ring(self, row: sqlite3.Row, rule: ReminderRule, zone: ZoneInfo, scheduled_for: int, now: int, topic: str,
              click_base_url: str) -> int:
        reminder_id = str(row["id"])
        # Only the newest one still counts: yesterday's unconfirmed reminder must
        # not keep ringing beside today's.
        self._close_occurrences("reminder_id=?", (reminder_id,), "newer", now)
        self._drop_pending("reminder_id=?", (reminder_id,))
        moment = datetime.fromtimestamp(scheduled_for, zone)
        late = (f"原定 {day_label(moment.date())} {moment:%H:%M}，当时系统离线，现在补上。"
                if now - scheduled_for >= LATE_SECONDS else "")
        message = "\n".join(part for part in (str(row["message"]), advance_note(rule, scheduled_for, zone), late) if part)
        title = title_from(str(row["message"])) if row["title"] == EMPTY_TITLE else str(row["title"])
        self.connection.execute(
            "INSERT OR IGNORE INTO reminder_occurrences(reminder_id,title,message,ack_enabled,scheduled_for,created_at) "
            "VALUES(?,?,?,?,?,?)", (reminder_id, title, message, row["ack_enabled"], scheduled_for, now))
        occurrence = self.connection.execute(
            "SELECT id,reminder_id,scheduled_for FROM reminder_occurrences WHERE reminder_id=? AND scheduled_for=?",
            (reminder_id, scheduled_for)).fetchone()
        return self._queue_reminder({**dict(row), **dict(occurrence)}, int(occurrence["id"]), title, message, now, topic, click_base_url)

    def _queue_reminder(self, item: Mapping[str, Any], occurrence_id: int, title: str, message: str, now: int, topic: str,
                        click_base_url: str, *, suffix: str = "", repeat: bool = False) -> int:
        candidate = AlertCandidate(
            rule_id="reminder.manual.repeat" if repeat else "reminder.manual", category="reminders",
            dedupe_key=f"reminder:{item['reminder_id']}:{item['scheduled_for']}{suffix}",
            title=title, message=message, priority=int(item["priority"]), tags=tuple(json.loads(item["tags_json"])),
            click_url=f"{click_base_url.rstrip('/')}/#/reminders?occurrence={occurrence_id}" if click_base_url else "",
            topic=topic, confidence=1.0, evidence=(f"scheduled_for:{item['scheduled_for']}", *([f"repeat{suffix}"] if repeat else [])))
        return int(self._insert_alert(
            candidate, None, now, reminder_id=str(item["reminder_id"]), reminder_occurrence_id=occurrence_id))
