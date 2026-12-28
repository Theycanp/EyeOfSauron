"""Settings that belong to the owner and not to one module, such as the quiet hours."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .database import Database

QUIET_DEFAULT = ("23:00", "07:00")
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


def create_preferences_table(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE IF NOT EXISTS preferences (name TEXT PRIMARY KEY, value_json TEXT NOT NULL, "
                       "updated_at INTEGER NOT NULL, updated_by TEXT NOT NULL)")
    connection.execute(  # until schema 34 only the weather messages had quiet hours
        "INSERT OR IGNORE INTO preferences(name,value_json,updated_at,updated_by) SELECT 'quiet_hours',"
        "json_array(json_extract(settings_json,'$.quiet_start'),json_extract(settings_json,'$.quiet_end')),updated_at,updated_by "
        "FROM weather_alert_settings WHERE json_extract(settings_json,'$.quiet_start') IS NOT NULL LIMIT 1")


def within_quiet_hours(at: int, zone: ZoneInfo, start: str, end: str) -> bool:
    """Equal times switch the quiet hours off; a span may run over midnight."""
    clock = datetime.fromtimestamp(at, zone).strftime("%H:%M")
    return start != end and (start <= clock < end if start < end else clock >= start or clock < end)


def last_quiet_span(now: int, zone: ZoneInfo, start: str, end: str) -> tuple[int, int] | None:
    """The quiet hours that ended most recently, today or yesterday; None while they last."""
    if start == end or within_quiet_hours(now, zone, start, end):
        return None
    local = datetime.fromtimestamp(now, zone)
    hour, minute = map(int, end.split(":"))
    ended = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if ended > local:
        ended -= timedelta(days=1)
    hour, minute = map(int, start.split(":"))
    began = ended.replace(hour=hour, minute=minute)
    if began >= ended:
        began -= timedelta(days=1)
    return int(began.timestamp()), int(ended.timestamp())


class SQLitePreferences:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(self, name: str, default: Any = None) -> Any:
        row = self.database.connection.execute("SELECT value_json FROM preferences WHERE name=?", (name,)).fetchone()
        return default if row is None else json.loads(row[0])

    def set(self, name: str, value: Any, actor: str, now: int) -> None:
        with self.database.unit_of_work() if not self.database.connection.in_transaction else _Joined():
            self.database.connection.execute(
                "INSERT INTO preferences(name,value_json,updated_at,updated_by) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "value_json=excluded.value_json,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                (name, json.dumps(value, ensure_ascii=False), now, actor))

    def quiet_setting(self) -> tuple[bool, str, str]:
        """The owner's choice. Off until switched on: what is urgent at night
        should ring at night."""
        saved = self.get("quiet_hours")
        if not (isinstance(saved, list) and len(saved) == 2 and all(isinstance(item, str) and _CLOCK.fullmatch(item) for item in saved)):
            saved = QUIET_DEFAULT
        return self.get("quiet_enabled") is True, saved[0], saved[1]

    def quiet_hours(self) -> tuple[str, str]:
        """The hours that hold now; equal times while they are switched off."""
        enabled, start, end = self.quiet_setting()
        return (start, end) if enabled else (start, start)

    def set_quiet_hours(self, start: str, end: str, actor: str, now: int, *, enabled: bool = True) -> None:
        if not _CLOCK.fullmatch(start) or not _CLOCK.fullmatch(end):
            raise ValueError("quiet hours must be written as HH:MM")
        self.set("quiet_hours", [start, end], actor, now)
        self.set("quiet_enabled", enabled, actor, now)


class _Joined:
    """The caller's transaction already covers the write."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: object) -> None:
        return None
