"""SQLite store for how an event developed and what the owner was told about it.

A development is one dated answer to "what is new", written by the review that
reads every important event anyway. Together they are the event's timeline.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .database import Database


def create_brief_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS event_developments (id INTEGER PRIMARY KEY, event_key TEXT NOT NULL, at INTEGER NOT NULL, "
        "headline TEXT NOT NULL, text TEXT NOT NULL, change INTEGER NOT NULL CHECK(change BETWEEN 0 AND 3), "
        "certainty TEXT NOT NULL CHECK(certainty IN ('confirmed','claimed','disputed')), publishers INTEGER NOT NULL DEFAULT 1)")
    connection.execute("CREATE INDEX IF NOT EXISTS event_developments_idx ON event_developments(event_key,at)")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS event_continuations (event_key TEXT PRIMARY KEY, earlier_key TEXT NOT NULL, created_at INTEGER NOT NULL)")


class EventBriefs:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(self, event_key: str) -> dict[str, Any] | None:
        """What the console shows about one event; None while nobody reviewed it."""
        return None
