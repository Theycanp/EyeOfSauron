"""The database of the last release goes up to this schema and back without losing anything."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from argus.database import SCHEMA_VERSION, Database

from test_news_quality_operations import load

ROOT = Path(__file__).resolve().parents[1]


class ReleaseUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "state.db"
        with sqlite3.connect(self.path) as connection:
            connection.executescript((ROOT / "tests/fixtures/state-v0.32.sql").read_text(encoding="utf-8"))
        connection.close()

    def test_status_never_upgrades_the_database(self) -> None:
        before = self.path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "schema is 33"):
            Database(self.path, read_only=True)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(["state.db"], [path.name for path in self.path.parent.iterdir()])
        with self.assertRaisesRegex(RuntimeError, "does not exist"):
            Database(self.path.with_name("missing.db"), read_only=True)

    def test_upgrade_keeps_what_the_owner_saved(self) -> None:
        database = Database(self.path)
        self.addCleanup(database.close)
        self.assertEqual(SCHEMA_VERSION, database.connection.execute("PRAGMA user_version").fetchone()[0])
        self.assertEqual("ok", database.connection.execute("PRAGMA integrity_check").fetchone()[0])
        self.assertEqual([], database.connection.execute("PRAGMA foreign_key_check").fetchall())
        reminders = {item["schedule_kind"]: item for item in database.list_reminders()}
        self.assertEqual({"kind": "daily", "time": "09:00", "every": 1, "start": ""}, reminders["daily"]["rule"])
        self.assertEqual("每天 09:00", reminders["daily"]["schedule"])
        self.assertEqual(reminders["once"]["next_run_at"], reminders["once"]["rule"]["at"])
        self.assertEqual((1, []), (database.status()["observations"], database.loop_health()))

    def test_previous_release_can_open_the_data_again(self) -> None:
        database = Database(self.path)
        spec = {"id": "rem_00000000000000aa", "text": "每周一 9 点 交周报"}
        from argus.reminders import parse_reminder
        database.upsert_reminder(parse_reminder(spec, 1_798_300_800), "test", 1_798_300_800)
        database.close()
        self.assertEqual(33, load("downgrade_audit_schema").downgrade(self.path, apply=True)["schema"])
        with sqlite3.connect(self.path) as connection:
            # v0.32 knows two kinds and takes the weekly one for a single reminder at its next time.
            row = connection.execute("SELECT schedule_kind,run_at=next_run_at,daily_time FROM reminders WHERE id=?", (spec["id"],)).fetchone()
        connection.close()
        self.assertEqual(("once", 1, None), row)
        again = Database(self.path)
        self.addCleanup(again.close)
        reminder = again.get_reminder(spec["id"])
        assert reminder is not None
        self.assertEqual("weekly", reminder["schedule_kind"])


if __name__ == "__main__":
    unittest.main()
