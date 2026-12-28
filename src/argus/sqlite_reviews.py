"""Weekly and monthly reviews, and the ledger that outlives the reports.

Raw reports leave after ninety days. What a later look back needs is far less:
the events that weighed something with a few dated headlines, how often each
subject was written about in a week, and the closing prices (``market_history``).
Those three are kept for good, together some ten megabytes a year.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .database import Database

KINDS = ("weekly", "monthly")


def create_review_tables(connection: sqlite3.Connection) -> None:
    for statement in (
        "CREATE TABLE IF NOT EXISTS reviews (review_key TEXT PRIMARY KEY, period_start INTEGER NOT NULL, period_end INTEGER NOT NULL, "
        "written INTEGER NOT NULL CHECK(written IN (0,1)), payload_json TEXT NOT NULL, published_at INTEGER NOT NULL)",
        "CREATE TABLE IF NOT EXISTS event_ledger (event_key TEXT PRIMARY KEY, title TEXT NOT NULL, headline TEXT NOT NULL, reason TEXT NOT NULL, "
        "importance INTEGER NOT NULL, score REAL NOT NULL, publishers INTEGER NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, "
        "reports_json TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS event_ledger_time_idx ON event_ledger(first_at)",
        "CREATE TABLE IF NOT EXISTS topic_weeks (week INTEGER NOT NULL, term TEXT NOT NULL, reports INTEGER NOT NULL, PRIMARY KEY(week,term)) WITHOUT ROWID",
    ):
        connection.execute(statement)


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    event_key: str
    title: str
    headline: str
    reason: str
    importance: int
    score: float
    publishers: int
    first_at: int
    last_at: int
    # (when, publisher, headline), oldest first
    reports: tuple[tuple[int, str, str], ...]


class SQLiteReviews:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    # Reviews
    def save(self, key: str, start: int, end: int, payload: Mapping[str, Any], *, written: bool, now: int) -> bool:
        """Part of the caller's transaction. True for the first version; the time of publication stays that of the first."""
        known = self.connection.execute("SELECT 1 FROM reviews WHERE review_key=?", (key,)).fetchone()
        self.connection.execute(
            "INSERT INTO reviews(review_key,period_start,period_end,written,payload_json,published_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(review_key) DO UPDATE SET written=excluded.written,payload_json=excluded.payload_json",
            (key, start, end, int(written), json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now))
        return known is None

    def get(self, key: str) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM reviews WHERE review_key=?", (key,)).fetchone()
        return None if row is None else {
            **json.loads(row["payload_json"]), "digest_key": row["review_key"], "kind": str(row["review_key"]).partition(":")[0],
            "period_start": row["period_start"], "period_end": row["period_end"], "written": bool(row["written"]), "published_at": row["published_at"]}

    def dates(self) -> dict[str, list[str]]:
        """The last day of every review, newest first, by its kind."""
        found: dict[str, list[str]] = {}
        for (key,) in self.connection.execute("SELECT review_key FROM reviews ORDER BY SUBSTR(review_key,-10) DESC"):
            kind, _, day = str(key).partition(":")
            found.setdefault(kind, []).append(day)
        return found

    def page(self, kind: str, *, limit: int, before: str | None) -> tuple[list[dict[str, Any]], int]:
        """The same rows as the list of the digests: what each says in short."""
        total = int(self.connection.execute("SELECT COUNT(*) FROM reviews WHERE review_key LIKE ?||':%'", (kind,)).fetchone()[0])
        rows = []
        for row in self.connection.execute(
                "SELECT review_key,payload_json,published_at FROM reviews WHERE review_key LIKE ?1||':%' AND (?2 IS NULL OR SUBSTR(review_key,-10)<?2) "
                "ORDER BY review_key DESC LIMIT ?3", (kind, before, limit)):
            payload = json.loads(row["payload_json"])
            rows.append({"digest_key": row["review_key"], "date": str(row["review_key"])[-10:], "title": payload["lead"],
                         "headlines": [item["title"] for item in payload["points"] or payload["events"]][:5], "generated_at": row["published_at"]})
        return rows, total

    def latest(self, since: int) -> dict[str, Any] | None:
        """The newest review of the last days, a month before a week."""
        row = self.connection.execute(
            "SELECT review_key FROM reviews WHERE published_at>=? ORDER BY review_key LIKE 'monthly:%' DESC,published_at DESC LIMIT 1", (since,)).fetchone()
        return self.get(str(row[0])) if row is not None else None

    # The ledger
    def keep_events(self, entries: Iterable[LedgerEntry]) -> None:
        """Part of the caller's transaction. An event may still grow, so the last look wins."""
        self.connection.executemany(
            "INSERT OR REPLACE INTO event_ledger(event_key,title,headline,reason,importance,score,publishers,first_at,last_at,reports_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            [(item.event_key, item.title, item.headline, item.reason, item.importance, round(item.score, 1), item.publishers, item.first_at, item.last_at,
              json.dumps(item.reports, ensure_ascii=False, separators=(",", ":"))) for item in entries])

    def counted_weeks(self) -> set[int]:
        return {int(row[0]) for row in self.connection.execute("SELECT week FROM topic_weeks WHERE term=''")}

    def keep_week(self, week: int, reports: int, terms: Mapping[str, int]) -> None:
        """Part of the caller's transaction. The empty term counts all reports of the week."""
        self.connection.executemany("INSERT OR REPLACE INTO topic_weeks(week,term,reports) VALUES(?,?,?)", [(week, "", reports), *(
            (week, term, count) for term, count in terms.items() if term)])

    def weeks(self, weeks: Sequence[int]) -> dict[int, dict[str, int]]:
        found: dict[int, dict[str, int]] = {week: {} for week in weeks}
        for row in self.connection.execute(
                "SELECT week,term,reports FROM topic_weeks WHERE week IN (SELECT value FROM json_each(?))", (json.dumps(list(weeks)),)):
            found[int(row[0])][str(row[1])] = int(row[2])
        return found
