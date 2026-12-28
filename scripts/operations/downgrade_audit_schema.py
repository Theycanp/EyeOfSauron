#!/usr/bin/env python3
"""Return a stopped schema 34 database to schema 33 (v0.32.x).

Schema 34 only adds tables and columns that v0.32 ignores, so nothing is lost:
the version number goes back and a later upgrade picks the data up again. Only
settings that v0.32 would refuse to read are taken out. Both
services must be stopped, and a verified backup must exist, before this is run
with ``--apply``. For anything older, run ``downgrade_weather_schema.py`` next.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
from pathlib import Path


def downgrade(path: Path, *, apply: bool) -> dict[str, object]:
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != 34:
            raise RuntimeError(f"expected schema 34, found {version}")
        if not apply:
            return {"schema": version, "applied": False}
        row = connection.execute("SELECT payload_json FROM ai_settings WHERE id=1").fetchone()
        if row is not None:
            settings = json.loads(row[0])
            settings.pop("triage_headlines", None)
            settings.get("models", {}).pop("triage", None)
            connection.execute("UPDATE ai_settings SET payload_json=? WHERE id=1", (json.dumps(settings, ensure_ascii=False, sort_keys=True),))
        connection.execute("PRAGMA user_version=33")
        return {"schema": 33, "applied": True}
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
