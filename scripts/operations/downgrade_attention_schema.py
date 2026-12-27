#!/usr/bin/env python3
"""Return a stopped schema 30, 31 or 32 database to schema 29.

Only structures introduced since schema 29 are removed. Observations, events,
digests, alerts, configuration and accounts are untouched. Both services must be
stopped, and a verified backup must exist, before this is run with ``--apply``.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sqlite3
from pathlib import Path

TABLES = ("event_attention", "event_judgements", "event_judge_calls", "event_feedback", "news_models",
          "attention_settings", "attention_state", "ai_settings", "ai_models", "ai_health", "ai_calls", "event_link_checks",
          "digest_social", "hot_topic_boards", "hot_topics")
INDEXES = ("observations_unassessed_idx", "event_reports_published_idx")
COLUMNS = ("salience", "assessment_json")


def downgrade(path: Path, *, apply: bool) -> dict[str, object]:
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version not in {30, 31, 32}:
            raise RuntimeError(f"expected schema 30 to 32, found {version}")
        plan: dict[str, object] = {"schema": version, "observations": connection.execute("SELECT COUNT(*) FROM observations").fetchone()[0]}
        if not apply:
            return {**plan, "applied": False}
        connection.execute("BEGIN IMMEDIATE")
        try:
            for index in INDEXES:
                connection.execute(f"DROP INDEX IF EXISTS {index}")
            for table in TABLES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            for column in COLUMNS:
                connection.execute(f"ALTER TABLE observations DROP COLUMN {column}")
            connection.execute("PRAGMA user_version=29")
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        check = connection.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"database check failed after downgrade: {check}")
        return {**plan, "schema": 29, "applied": True}
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--lock", type=Path, help="service lock file; refuses to run while the engine holds it")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    descriptor = None
    if args.lock is not None:
        descriptor = os.open(args.lock, os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("argus is still running; stop argus and argus-admin first") from exc
    try:
        print(downgrade(args.database, apply=args.apply))
    finally:
        if descriptor is not None:
            os.close(descriptor)


if __name__ == "__main__":
    main()
