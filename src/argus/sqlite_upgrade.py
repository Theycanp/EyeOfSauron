"""Schema 34: one place for the changes of the 2026-12-28 audit.

Every step is repeatable, runs inside one transaction and lives with the
module that owns its tables.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .database import Database


def _steps() -> tuple[Callable[[sqlite3.Connection], None], ...]:
    from .sqlite_briefs import create_brief_tables
    from .sqlite_content import create_content_url_index
    from .sqlite_ingest import create_ingest_tables
    from .sqlite_markets import create_market_tables
    from .sqlite_preferences import create_preferences_table

    return (create_preferences_table, create_brief_tables, create_ingest_tables, create_content_url_index, create_market_tables)


def upgrade_34(database: Database) -> None:
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 34:
            return
        for step in _steps():
            step(connection)
        connection.execute("PRAGMA user_version=34")
