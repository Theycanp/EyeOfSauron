"""SQLite store for the latest market prices shown beside the news."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .models import Quote

if TYPE_CHECKING:
    from .database import Database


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
        """Part of the caller's transaction. Instruments no longer watched leave
        with the first poll that does not list them."""
        self.connection.execute("DELETE FROM market_quotes WHERE source_id=?", (source_id,))
        self.connection.executemany(
            "INSERT OR REPLACE INTO market_quotes(source_id,symbol,position,name,price,change_percent,threshold,quoted_at,fetched_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(source_id, item.symbol, position, item.name, item.price, item.change_percent, item.threshold, item.quoted_at, now)
             for position, item in enumerate(quotes)])

    def latest(self) -> list[dict[str, Any]]:
        """Watched instruments in their configured order; ``unusual`` marks a move
        beyond the instrument's own threshold."""
        return [{**dict(row), "unusual": abs(float(row["change_percent"])) >= float(row["threshold"])} for row in self.connection.execute(
            "SELECT q.symbol,q.name,q.price,q.change_percent,q.threshold,q.quoted_at,q.fetched_at FROM market_quotes q "
            "JOIN source_runtime r ON r.source_id=q.source_id AND r.configured_enabled=1 ORDER BY q.source_id,q.position")]
