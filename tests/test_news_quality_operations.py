from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path

from argus.database import Database

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "operations" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NewsQualityOperationsTests(unittest.TestCase):
    def test_polling_plan_respects_operator_values_and_is_idempotent(self) -> None:
        module = load("activate_news_quality")
        payload = {"sources": [{"id": "new_york_times_world", "poll_interval_seconds": 900},
                               {"id": "channel_news_asia_news", "poll_interval_seconds": 1200},
                               {"id": "other", "poll_interval_seconds": 900}]}
        planned, changed = module.plan_sources(payload)
        self.assertEqual(["new_york_times_world"], changed)
        self.assertEqual([300, 1200, 900], [item["poll_interval_seconds"] for item in planned["sources"]])
        self.assertEqual(900, payload["sources"][0]["poll_interval_seconds"])
        self.assertEqual([], module.plan_sources(planned)[1])

    def test_downgrade_previews_then_restores_schema_29(self) -> None:
        module = load("downgrade_attention_schema")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            database = Database(path)
            database.connection.execute(
                "INSERT INTO observations(source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,"
                "attributes_json,salience) VALUES('ft','FT','ft','1',100,100,'Fed raises rates','','','{}',70)")
            database.connection.commit()
            database.close()
            audit = load("downgrade_audit_schema")
            self.assertFalse(audit.downgrade(path, apply=False)["applied"])
            self.assertEqual(33, audit.downgrade(path, apply=True)["schema"])
            weather = load("downgrade_weather_schema")
            self.assertFalse(weather.downgrade(path, apply=False)["applied"])
            self.assertEqual(32, weather.downgrade(path, apply=True)["schema"])
            self.assertFalse(module.downgrade(path, apply=False)["applied"])
            self.assertTrue(module.downgrade(path, apply=True)["applied"])
            connection = sqlite3.connect(path)
            self.assertEqual(29, connection.execute("PRAGMA user_version").fetchone()[0])
            self.assertNotIn("salience", {row[1] for row in connection.execute("PRAGMA table_info(observations)")})
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM observations").fetchone()[0])
            self.assertEqual([], connection.execute("SELECT name FROM sqlite_master WHERE name LIKE '%attention%'").fetchall())
            connection.close()
            with self.assertRaises(RuntimeError):
                module.downgrade(path, apply=True)
            upgraded = Database(path)
            self.assertEqual(1, upgraded.attention.unassessed_count())
            upgraded.close()


if __name__ == "__main__":
    unittest.main()
