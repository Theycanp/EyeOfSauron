"""Weather settings, storage, upgrade and the way back."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path

from argus.database import SCHEMA_VERSION, Database
from argus.weather import WeatherAlertSettings, WeatherError, WeatherNotice, wind_scale
from argus.weather_rules import WeatherMemory
from test_news_quality_operations import load
from weather_helpers import DAY, ZONE, at, current, outlook


class WeatherStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "weather.db"
        self.database = Database(self.path)
        self.store = self.database.weather
        self.place = self.store.subscription()

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def commit(self, *notices: WeatherNotice, now: int = at(0, 9), memory: WeatherMemory | None = None, **values: object) -> int:
        return self.store.commit(self.place, notices, memory or WeatherMemory(), now=now, topic="eos",  # type: ignore[arg-type]
                                 click_url="https://eos.example/#/weather", credit="数据：来源", **values)

    def alerts(self) -> list[sqlite3.Row]:
        return self.database.connection.execute("SELECT * FROM alerts ORDER BY id").fetchall()

    def test_default_place_and_short_name(self) -> None:
        self.assertEqual("北京", self.place.label)
        self.assertEqual("东城", replace(self.place, label="北京市 · 东城").place)

    def test_settings_are_validated_versioned_and_audited(self) -> None:
        settings = asdict(self.store.settings())
        self.assertEqual(asdict(WeatherAlertSettings()), settings)
        saved = self.store.update_settings({**settings, "evening_time": "21:00", "cold_drop": 8}, actor="owner", now=1)
        self.assertEqual(("21:00", 8, 2), (saved.evening_time, saved.cold_drop, saved.revision))
        self.assertEqual(saved, self.store.settings())
        for broken in ({**settings}, {**asdict(saved), "cold_drop": 2}, {**asdict(saved), "quiet_start": "25:00"},
                       {**asdict(saved), "evening_enabled": 1}, {**asdict(saved), "extra": 1}):
            with self.subTest(broken=broken), self.assertRaises(WeatherError):
                self.store.update_settings(broken, actor="owner", now=2)
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(*) FROM weather_subscription_audit").fetchone()[0])

    def test_quiet_hours_span_midnight(self) -> None:
        settings = WeatherAlertSettings(quiet_enabled=True)
        self.assertFalse(WeatherAlertSettings().quiet(at(0, 3), ZONE), "nights ring until the owner says otherwise")
        self.assertEqual([True, True, False, False], [settings.quiet(at(0, hour), ZONE) for hour in (23.5, 3, 7, 22.9)])
        daytime = replace(settings, quiet_start="12:00", quiet_end="14:00")
        self.assertEqual([True, False], [daytime.quiet(at(0, hour), ZONE) for hour in (13, 23.5)])

    def test_moving_forgets_what_belongs_to_the_old_place_and_renaming_does_not(self) -> None:
        self.store.record_observations(self.place, [current(at(0, 9), 3)])
        self.commit(WeatherNotice("daily", "daily:x", 0, "今天", "晴", 3), daily_date="2026-12-28", snapshot={"days": []})
        data = {key: value for key, value in asdict(self.place).items() if key != "id"}
        renamed = self.store.update_subscription({**data, "label": "家"}, actor="owner", now=1)
        self.assertEqual("2026-12-28", self.store.last_daily_date())
        self.assertEqual(1, len(self.store.temperatures("home", 0)))
        moved = self.store.update_subscription({**data, "latitude": 31.2, "longitude": 121.5, "revision": renamed.revision}, actor="owner", now=2)
        self.assertEqual("", self.store.last_daily_date())
        self.assertEqual({}, self.store.temperatures("home", 0))
        self.assertIsNone(self.store.status(at(0, 9))["latest"])
        self.assertEqual(3, moved.revision)
        self.assertEqual(0, self.commit(WeatherNotice("daily", "daily:y", 0, "旧地点", "晴", 3)))
        with self.assertRaises(WeatherError):
            self.store.update_subscription(data, actor="owner", now=3)

    def test_one_reading_an_hour_keeps_the_closest_and_the_most_rain(self) -> None:
        self.store.record_observations(self.place, [
            current(at(0, 8.75), 1, precipitation=0.0), current(at(0, 9), 2, precipitation=0.4), current(at(0, 9.3), 5, precipitation=0.1)])
        row = self.database.connection.execute("SELECT * FROM weather_observations").fetchall()
        self.assertEqual([(at(0, 9), 2.0, 0.4)], [(item["at"], item["temperature"], item["precipitation"]) for item in row])

    def test_missing_days_are_listed_for_backfill(self) -> None:
        now = at(0, 9)
        self.store.record_observations(self.place, [current(at(-2, hour), 1) for hour in range(24)])
        missing = self.store.days_missing_readings(self.place, now, days=3)
        self.assertEqual([date(2026, 12, 27), date(2026, 12, 25)], missing)

    def test_messages_and_state_are_written_together_or_not_at_all(self) -> None:
        memory = WeatherMemory(evening_date="2026-12-28")
        self.assertEqual(1, self.commit(WeatherNotice("evening", "evening:x", 1, "明天有雨", "• 小雨", 3, claims=("rain:2026-12-29",)), memory=memory))
        alert = self.alerts()[0]
        self.assertEqual(("weather.evening", "明天有雨", "• 小雨\n数据：来源", "weather"),
                         (alert["rule_id"], alert["title"], alert["message"], alert["notification_category"]))
        self.assertEqual("2026-12-28", self.store.memory().evening_date)
        self.database.connection.execute("DROP TABLE weather_notices")
        with self.assertRaises(sqlite3.OperationalError):
            self.commit(WeatherNotice("evening", "evening:y", 1, "明天有雪", "", 3), memory=WeatherMemory(evening_date="later"))
        self.assertEqual(1, len(self.alerts()))
        self.assertEqual("2026-12-28", self.store.memory().evening_date)

    def test_outcomes_come_from_readings(self) -> None:
        rain = {15: 0.6}
        self.store.record_observations(self.place, [
            current(at(day, hour), -2 if day < 1 else -12, precipitation=rain.get(hour, 0.0) if day == 1 else 0.0)
            for day in range(-1, 3) for hour in range(24)])
        self.commit(WeatherNotice("evening", "a", 1, "明天有雨，降温", "", 3, claims=("rain:2026-12-29", "cold:2026-12-29")), now=at(0, 20.6))
        self.commit(WeatherNotice("nowcast", "b", 1, "约 20 分钟后下雨", "", 3, starts_at=at(1, 9), ends_at=at(1, 10), claims=("rain:2026-12-29",)), now=at(1, 8.7))
        self.commit(WeatherNotice("early", "c", 2, "大风", "", 4, claims=("wind:2026-12-30",)), now=at(1, 9))
        outcome = {item["title"]: item["outcome"] for item in self.store.recent_notices(self.place, at(3, 0))}
        self.assertEqual({"明天有雨，降温": "true", "约 20 分钟后下雨": "false", "大风": None}, outcome)
        early = {item["title"]: item["outcome"] for item in self.store.recent_notices(self.place, at(1, 9))}
        self.assertIsNone(early["明天有雨，降温"])

    def test_accuracy_compares_forecasts_on_record_with_readings(self) -> None:
        self.store.record_observations(self.place, [
            current(at(day, hour), -5 if hour < 12 else 5, precipitation=1.0 if (day, hour) == (1, 15) else 0.0)
            for day in range(0, 4) for hour in range(24)])
        today = date(2026, 12, 28)
        days = [outlook("2026-12-29", low=-6.0, high=7.0, wet_probability=80), outlook("2026-12-30", low=-5.0, high=5.0, wet_probability=80)]
        self.store.log_forecast(self.place, "eos", days, today, at(0, 20))
        self.store.log_forecast(self.place, "eos", [replace(days[0], low=50.0)], today, at(0, 21))
        report = self.store.accuracy(self.place, at(3, 9))["providers"]
        self.assertEqual([(1, 1, 1.0, 2.0, 1, 0), (2, 1, 0.0, 0.0, 0, 1)],
                         [(row["lead_days"], row["days"], row["low"], row["high"], row["rain_hit"], row["rain_false"]) for row in report])
        self.assertEqual({date(2026, 12, 29): (-6.0, 7.0)}, self.store.logged_ranges("home", "eos", today))

    def test_test_message_repeats_the_current_morning_message(self) -> None:
        with self.assertRaises(WeatherError):
            self.store.enqueue_test(topic="eos", click_url="", now=at(0, 9))
        self.commit(snapshot={"preview": {"title": "今天 晴", "message": "现在 3℃"}})
        self.assertTrue(self.store.enqueue_test(topic="eos", click_url="", now=at(0, 9.5)))
        self.assertEqual("[测试] 今天 晴", self.alerts()[0]["title"])
        with self.assertRaises(WeatherError):
            self.store.enqueue_test(topic="eos", click_url="", now=at(0, 15))

    def test_old_readings_are_removed(self) -> None:
        self.store.record_observations(self.place, [current(at(-500, 9), 1), current(at(0, 9), 1)])
        self.store.cleanup(at(0, 10))
        self.assertEqual([at(0, 9)], list(self.store.temperatures("home", 0)))

    def test_wind_scale_boundaries(self) -> None:
        self.assertEqual([0, 5, 7, 8, 12], [wind_scale(speed) for speed in (0.5, 38, 61, 62, 130)])


class WeatherUpgradeTests(unittest.TestCase):
    def test_upgrade_keeps_place_switches_and_announced_warnings_and_can_be_undone(self) -> None:
        module = load("downgrade_weather_schema")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            Database(path).close()
            load("downgrade_audit_schema").downgrade(path, apply=True)
            self.assertEqual(32, module.downgrade(path, apply=True)["schema"])
            soon = at(0, 0) + 10 * 365 * DAY
            with sqlite3.connect(path) as connection:
                connection.execute("UPDATE weather_subscriptions SET label='家',revision=7")
                connection.execute("UPDATE weather_provider_policy SET enabled=0 WHERE provider='qweather' AND kind='minutely'")
                connection.execute("INSERT INTO weather_warning_messages VALUES('home','w1','w1',4,2,1,'alert',1,?)", (soon,))
            database = Database(path)
            try:
                self.assertEqual(SCHEMA_VERSION, database.connection.execute("PRAGMA user_version").fetchone()[0])
                self.assertEqual("家", database.weather.subscription().label)
                memory = database.weather.memory()
                self.assertTrue(memory.alerts_ready)
                self.assertEqual(["w1"], list(memory.alerts))
                enabled = {(row["provider"], row["kind"]): row["enabled"] for row in database.list_weather_provider_policies()}
                self.assertEqual(0, enabled[("qweather", "minutely")])
                self.assertEqual(1, enabled[("qweather", "current")])
                self.assertEqual([], database.connection.execute("PRAGMA foreign_key_check").fetchall())
            finally:
                database.close()
            load("downgrade_audit_schema").downgrade(path, apply=True)
            self.assertEqual({"applied": False, "schema": 33}, {key: module.downgrade(path, apply=False)[key] for key in ("applied", "schema")})
            self.assertTrue(module.downgrade(path, apply=True)["applied"])
            with sqlite3.connect(path) as connection:
                self.assertEqual("{}", connection.execute("SELECT hazard_state_json FROM weather_state").fetchone()[0])
                self.assertEqual(6, connection.execute("SELECT COUNT(*) FROM weather_provider_policy").fetchone()[0])
                self.assertEqual({"minutely", "alerts", "astronomy"}, {row[0] for row in connection.execute("SELECT kind FROM weather_provider_state")})
            with self.assertRaises(RuntimeError):
                module.downgrade(path, apply=True)

    def test_status_is_plain_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.db")
            try:
                status = json.loads(json.dumps(database.weather.status(at(0, 9))))
                self.assertEqual({"subscription", "settings", "latest", "last_success_at", "last_daily_date", "channels", "accuracy",
                                  "notices", "warnings"}, set(status))
            finally:
                database.close()


if __name__ == "__main__":
    unittest.main()
