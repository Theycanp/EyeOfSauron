from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from argus.database import Database
from argus.weather import AirHour, AirQuality, ProviderDay
from argus.weather_engine import RETRY_FIRST, WeatherEngine
from weather_helpers import DAY, HOUR, at, current, curve, member, nowcast, warning


class Forecast:
    def __init__(self) -> None:
        self.members: Any = tuple(member(name) for name in ("ecmwf_ifs", "icon", "gfs"))
        self.calls = 0
        self.air_calls = 0

    def fetch_members(self, subscription: Any) -> Any:
        self.calls += 1
        if isinstance(self.members, Exception):
            raise self.members
        return self.members

    def fetch_air_quality(self, subscription: Any) -> AirQuality:
        self.air_calls += 1
        return AirQuality(at(0, 9), 180, "中度污染", scale="us", source="Open-Meteo")


class Local:
    """A provider whose replies can be replaced one by one; an exception is raised."""

    def __init__(self, clock: Any) -> None:
        self.clock = clock
        self.replies: dict[str, Any] = {}
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        if not name.startswith(("fetch_", "resolve_")):
            raise AttributeError(name)

        def reply(*args: Any) -> Any:
            self.calls.append(name)
            now = self.clock()
            value = self.replies.get(name)
            if isinstance(value, Exception):
                raise value
            if value is not None:
                return value(now) if callable(value) else value
            return {
                "fetch_current": lambda: current(now, curve(now, -5, 5), text="晴", precipitation=0.0, wind_speed=10.0),
                "fetch_minutely": lambda: nowcast(now, {}), "fetch_alerts": lambda: (),
                "fetch_hourly": lambda: member("qweather", past=0, days=3),
                "fetch_daily": lambda: (ProviderDay("2026-12-28", -5, 5, 0, "晴", "晴", 2.0, moon_phase="满月"),),
                "fetch_air_quality": lambda: AirQuality(now, 32, "优"),
                "resolve_station": lambda: "101010700",
                "fetch_history": lambda: tuple(
                    current(moment, curve(moment, -5, 5), precipitation=0.0)
                    for moment in range(_midnight(args[-1]), _midnight(args[-1]) + DAY, HOUR)),
            }[name]()
        return reply


def _midnight(day: Any) -> int:
    return at((day.toordinal() - 739978), 0)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "state.db")
        self.now = at(0, 6.5)
        self.forecast, self.local = Forecast(), Local(lambda: self.now)
        self.engine = self.make()

    async def asyncTearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def make(self, local: Any = "default") -> WeatherEngine:
        async def call(function: Any, *args: Any) -> Any:
            return function(*args)
        chosen = self.local if local == "default" else local
        self.database.record_weather_provider_availability("open_meteo", configured=True, now=self.now)
        self.database.record_weather_provider_availability("qweather", configured=chosen is not None, now=self.now)
        return WeatherEngine(self.database, self.forecast, chosen, topic="eos", click_url="", stop=asyncio.Event(),
                             clock=lambda: self.now, call=call)

    async def until(self, hour: float, *, step: int = 300) -> None:
        """Run the engine as time passes."""
        while self.now < at(0, hour):
            await self.engine.step()
            self.now += step
        self.now = at(0, hour)
        await self.engine.step()

    def sent(self) -> list[str]:
        return [f"{row[0].removeprefix('weather.')}:{row[1]}" for row in self.database.connection.execute(
            "SELECT rule_id,title FROM alerts ORDER BY id")]

    async def test_morning_message_is_on_time_and_sent_once(self) -> None:
        await self.until(6.95)
        self.assertEqual([], self.sent())
        self.now = at(0, 7)
        await self.engine.step()
        self.assertEqual(1, len(self.sent()))
        self.assertTrue(self.sent()[0].startswith("daily:今天 -5~5℃ 晴"))
        message = self.database.connection.execute("SELECT message FROM alerts").fetchone()[0]
        for expected in ("现在", "空气优（AQI 32）", "未来三天", "日出 07:36", "和风天气"):
            self.assertIn(expected, message)
        self.engine = self.make()
        await self.until(12, step=1200)
        self.assertEqual(1, len(self.sent()))

    async def test_late_start_still_reports_in_daytime_but_not_at_night(self) -> None:
        self.now = at(0, 15)
        await self.engine.step()
        self.assertEqual(1, len(self.sent()))
        self.now = at(1, 21)
        self.engine = self.make()
        await self.engine.step()
        self.assertEqual(1, len([item for item in self.sent() if item.startswith("daily")]))

    async def test_morning_message_waits_for_a_forecast_only_briefly(self) -> None:
        self.forecast.members = RuntimeError("down")
        self.now = at(0, 7)
        await self.engine.step()
        self.assertEqual([], self.sent())
        self.now = at(0, 7.2)
        await self.engine.step()
        self.assertEqual(1, len(self.sent()))

    async def test_history_is_filled_once_and_corrects_the_forecast(self) -> None:
        self.forecast.members = tuple(member(name, bias=-6) for name in "abc")
        await self.engine.step()
        self.assertEqual(10, self.local.calls.count("fetch_history"))
        low = self.database.weather.status(self.now)["latest"]["days"][1]["low"]
        self.assertGreater(low, -7)
        self.now += DAY // 2 + 600
        self.engine = self.make()
        await self.engine.step()
        self.assertEqual(10, self.local.calls.count("fetch_history"))

    async def test_failure_is_retried_soon_and_backs_off(self) -> None:
        self.local.replies["fetch_alerts"] = RuntimeError("timeout")
        times = []
        start = self.now
        for _ in range(400):
            before = self.local.calls.count("fetch_alerts")
            await self.engine.step()
            if self.local.calls.count("fetch_alerts") > before:
                times.append(self.now - start)
            self.now += 5
        self.assertEqual([0, RETRY_FIRST, RETRY_FIRST * 3, RETRY_FIRST * 7, RETRY_FIRST * 15], times[:5])
        self.assertEqual({300}, {b - a for a, b in zip(times[5:], times[6:])})
        channel = next(row for row in self.database.weather.channels() if row["kind"] == "alerts")
        self.assertIn("timeout", channel["last_error"])
        self.assertGreater(channel["consecutive_failures"], 5)

    async def test_requests_avoid_the_top_of_the_hour(self) -> None:
        self.now = at(0, 9.5)
        await self.engine.step()
        self.assertGreaterEqual(self.engine.clocks[("open_meteo", "forecast")].next_at % HOUR, 60)

    async def test_budget_stops_requests_without_counting_as_failure(self) -> None:
        self.database.update_weather_provider_policy("qweather", "minutely", enabled=True, interval_seconds=60, daily_budget=2,
                                                     actor="owner", now=self.now)
        for _ in range(10):
            await self.engine.step()
            self.now += 60
        self.assertEqual(2, self.local.calls.count("fetch_minutely"))
        self.assertIsNone(next(row for row in self.database.weather.channels() if row["kind"] == "minutely")["last_error"])

    async def test_switched_off_channel_makes_no_requests_until_switched_on(self) -> None:
        for enabled in (False, True):
            self.database.update_weather_provider_policy("qweather", "minutely", enabled=enabled, interval_seconds=300,
                                                         daily_budget=100, actor="owner", now=self.now)
            await self.engine.step()
            self.assertEqual(int(enabled), self.local.calls.count("fetch_minutely"))
            self.now += 5

    async def test_model_air_quality_is_only_a_stand_in(self) -> None:
        await self.until(9, step=600)
        self.assertEqual(0, self.forecast.air_calls)
        self.assertEqual(32, self.database.weather.status(self.now)["latest"]["air_quality"]["aqi"])
        self.engine = self.make(local=None)
        await self.engine.step()
        self.assertEqual(1, self.forecast.air_calls)

    async def test_works_without_the_local_provider(self) -> None:
        self.engine = self.make(local=None)
        self.now = at(0, 7.5)
        await self.engine.step()
        self.assertEqual(1, len(self.sent()))
        self.assertIn("模型估计", self.database.connection.execute("SELECT message FROM alerts").fetchone()[0])

    async def test_local_hourly_forecast_carries_on_when_the_models_are_away(self) -> None:
        self.forecast.members = RuntimeError("down")
        await self.until(9, step=600)
        latest = self.database.weather.status(self.now)["latest"]
        self.assertEqual(["qweather"], latest["sources"])
        self.assertEqual([], [item for item in self.sent() if item.startswith("outage")])

    async def test_going_blind_is_reported_once_and_so_is_recovery(self) -> None:
        await self.until(9, step=600)
        self.forecast.members = RuntimeError("down")
        for name in ("fetch_hourly", "fetch_alerts", "fetch_current", "fetch_minutely"):
            self.local.replies[name] = RuntimeError("down")
        await self.until(16, step=600)
        outages = [item for item in self.sent() if item.startswith("outage")]
        self.assertEqual(["outage:天气预报和官方预警已中断 3 小时"], outages)
        category = self.database.connection.execute("SELECT notification_category FROM alerts WHERE rule_id='weather.outage'").fetchone()[0]
        self.assertEqual("system", category)
        self.local.replies.clear()
        self.forecast.members = tuple(member(name) for name in "abc")
        await self.until(17, step=600)
        self.assertEqual(1, len([item for item in self.sent() if item.startswith("recovered")]))

    async def test_tomorrows_rain_comes_in_the_evening_and_the_minute_forecast_before_it_starts(self) -> None:
        rain = {at(1, 10): 2.0, at(1, 11): 2.0}
        self.forecast.members = tuple(member(name, low=5, high=15, rain=rain) for name in "abc")
        await self.until(20.6, step=1200)
        self.assertEqual("evening:明天有雨 · 北京邮电大学沙河校区", self.sent()[-1])
        self.now = at(1, 9.7)
        self.local.replies["fetch_minutely"] = lambda now: nowcast(now, {20: 0.3, 25: 0.3})
        await self.engine.step()
        self.assertTrue(any("分钟后下雨" in item for item in self.sent()))

    async def test_switch_for_changes_silences_everything_but_the_morning_message(self) -> None:
        place = self.database.weather.subscription()
        self.database.weather.update_subscription(
            {**{key: value for key, value in asdict(place).items() if key != "id"}, "alerts_enabled": False}, actor="owner", now=self.now)
        self.local.replies["fetch_alerts"] = lambda now: (warning("a", now, color="red"),)
        await self.until(7.2)
        self.assertEqual(["daily"], [item.split(":")[0] for item in self.sent()])

    async def test_minute_forecast_can_be_switched_off_alone(self) -> None:
        settings = asdict(self.database.weather.settings())
        self.database.weather.update_settings({**settings, "nowcast_enabled": False}, actor="owner", now=self.now)
        self.local.replies["fetch_minutely"] = lambda now: nowcast(now, {5: 1.5, 10: 1.5})
        self.local.replies["fetch_alerts"] = (warning("a", self.now, color="orange"),)
        self.database.connection.execute("UPDATE weather_state SET hazard_state_json='{\"version\":2,\"alerts_ready\":true}'")
        self.database.connection.commit()
        await self.engine.step()
        self.assertEqual(["official:大风橙色预警 · 北京邮电大学沙河校区"], self.sent())

    async def test_moving_refetches_everything_at_once(self) -> None:
        await self.engine.step()
        calls = self.forecast.calls
        place = self.database.weather.subscription()
        self.database.weather.update_subscription(
            {**{key: value for key, value in asdict(place).items() if key != "id"}, "latitude": 31.2, "longitude": 121.5},
            actor="owner", now=self.now)
        self.now += 2
        await self.engine.step()
        self.assertEqual(calls + 1, self.forecast.calls)
        self.assertEqual(20, self.local.calls.count("fetch_history"))

    async def test_evening_forecasts_go_on_record_once(self) -> None:
        await self.until(20.9, step=1200)
        rows = self.database.connection.execute("SELECT provider,COUNT(*) FROM weather_forecast_log GROUP BY provider").fetchall()
        self.assertEqual({"eos": 3, "qweather": 2, "single_model": 3}, {row[0]: row[1] for row in rows})

    async def test_bad_air_forecast_for_tomorrow(self) -> None:
        self.local.replies["fetch_air_quality"] = lambda now: AirQuality(
            now, 90, "良", hours=tuple(AirHour(at(1, hour), 240, "重度污染") for hour in range(6)))
        await self.until(20.6, step=1200)
        self.assertIn("空气重度污染", " ".join(self.sent()))

    async def test_loop_survives_an_unexpected_error_and_stops(self) -> None:
        self.engine.step = self._explode  # type: ignore[method-assign]
        self.engine._pause = self._stop_after_two  # type: ignore[method-assign]
        self.pauses = 0
        await asyncio.wait_for(self.engine.run(), timeout=5)
        self.assertGreaterEqual(self.pauses, 2)

    async def _explode(self) -> int:
        raise KeyError("unexpected")

    async def _stop_after_two(self, seconds: float) -> None:
        self.pauses += 1
        if self.pauses >= 2:
            self.engine.stop.set()


if __name__ == "__main__":
    unittest.main()
