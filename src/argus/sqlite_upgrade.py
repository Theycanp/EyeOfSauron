"""Schema 34: one place for the changes of the 2026-12-28 audit.

Every step is repeatable, runs inside one transaction and lives with the
module that owns its tables.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from .database import Database


def empty_retired_tables(connection: sqlite3.Connection) -> None:
    """Rows of features that were removed: copies of the rule result that nothing
    read, and the work queue of a fact extractor that found 18 facts in 63,614
    reports. The tables stay, so v0.32 can still open the database."""
    for table in ("analysis_runs", "event_fact_jobs"):
        connection.execute(f"DELETE FROM {table}")


def _steps() -> tuple[Callable[[sqlite3.Connection], None], ...]:
    from .sqlite_ai import extend_ai
    from .sqlite_briefs import create_brief_tables
    from .sqlite_content import create_content_url_index
    from .sqlite_ingest import create_ingest_tables
    from .sqlite_markets import create_market_tables
    from .sqlite_operations import create_operations_tables
    from .sqlite_outbox import extend_alerts
    from .sqlite_preferences import create_preferences_table
    from .sqlite_reminders import extend_reminders
    from .sqlite_social import extend_social

    return (create_preferences_table, create_brief_tables, extend_alerts, extend_ai, extend_social, create_operations_tables, extend_reminders,
            create_ingest_tables, create_content_url_index, create_market_tables, empty_retired_tables)


def upgrade_34(database: Database) -> None:
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 34:
            return
        for step in _steps():
            step(connection)
        connection.execute("PRAGMA user_version=34")
