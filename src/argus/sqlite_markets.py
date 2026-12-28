"""SQLite store for the latest market prices shown beside the news."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .market_watch import is_unusual
from .models import Quote

if TYPE_CHECKING:
    from .database import Database


_ECONOMIC = ("economy", "markets", "finance")


@dataclass(frozen=True, slots=True)
class RecentEvent:
    """An event of the last hours, as far as a market message needs it."""

    headline: str
    title: str
    importance: int
    economic: bool


def create_market_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS market_quotes ("
        "source_id TEXT NOT NULL, symbol TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL, price REAL NOT NULL, "
        "change_percent REAL NOT NULL, threshold REAL NOT NULL, quoted_at INTEGER NOT NULL, fetched_at INTEGER NOT NULL, "
        "PRIMARY KEY(source_id, symbol)) WITHOUT ROWID")


class SQLiteMarkets:
    """One row for each watched instrument; prices have no history here."""

    def __init__(self, database: Database) -> None:
        self.connection = database.connection

    def record(self, source_id: str, quotes: Sequence[Quote], now: int) -> None:
        """Part of the caller's transaction. A price that could not be read this time
        keeps its last reading and its time; an instrument nobody watches any
        more leaves a day later."""
        self.connection.execute("DELETE FROM market_quotes WHERE source_id=? AND fetched_at<?", (source_id, now - 86400))
        self.connection.executemany(
            "INSERT OR REPLACE INTO market_quotes(source_id,symbol,position,name,price,change_percent,threshold,quoted_at,fetched_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(source_id, item.symbol, position, item.name, item.price, item.change_percent, item.threshold, item.quoted_at, now)
             for position, item in enumerate(quotes)])

    def latest(self) -> list[dict[str, Any]]:
        """Watched instruments in their configured order. The change of a yield is
        in basis points, of everything else in percent."""
        rows = [dict(row) for row in self.connection.execute(
            "SELECT q.symbol,q.name,q.price,q.change_percent,q.threshold,q.quoted_at,q.fetched_at FROM market_quotes q "
            "JOIN source_runtime r ON r.source_id=q.source_id AND r.configured_enabled=1 ORDER BY q.source_id,q.position")]
        return [{**row, "unusual": is_unusual(row["symbol"], row["price"], row["change_percent"], row["threshold"])} for row in rows]

    def recent_events(self, since: int, *, limit: int = 400) -> list[RecentEvent]:
        """Events reported since then, the weightiest first, by their Chinese headline where one was written.

        ``economic`` is what the first look at the headlines said; the topic of the desk speaks for those it has not read.
        """
        return [RecentEvent(str(row["headline_zh"] or row["title"]), str(row["title"]), int(row["importance"]), bool(row["economic"]))
                for row in self.connection.execute(
                    "SELECT e.title,j.headline_zh,COALESCE(j.importance,e.importance) AS importance,"
                    "COALESCE((SELECT 2*SUM(json_extract(o.attributes_json,'$.subject')='markets')>COUNT(json_extract(o.attributes_json,'$.subject')) "
                    "FROM event_reports r JOIN observations o ON o.id=r.observation_id WHERE r.event_id=e.id),"
                    f"EXISTS(SELECT 1 FROM json_each(e.topics_json) WHERE value IN ({','.join('?' for _ in _ECONOMIC)}))) AS economic "
                    "FROM events e LEFT JOIN event_judgements j ON j.event_id=e.id WHERE e.last_seen_at>=? AND e.status!='closed' "
                    "ORDER BY COALESCE(j.importance,e.importance) DESC,e.score DESC,e.id DESC LIMIT ?", (*_ECONOMIC, since, limit))]
