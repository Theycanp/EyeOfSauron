from __future__ import annotations

import unittest
from datetime import date

from argus.solar import solar_day, solar_position
from argus.weather_blend import Blend, ForecastMember, blend, precipitation_phase, weather_date
from weather_helpers import DAY, HOUR, MIDNIGHT, ZONE, at, member, readings


def temperature(result: Blend, moment: int) -> float:
    return next(hour.temperature for hour in result.hours if hour.at == moment) or 0.0


class BlendTests(unittest.TestCase):
    def test_each_model_loses_its_own_recent_error(self) -> None:
        members = [member("cold", bias=-4), member("warm", bias=2), member("fair")]
        result = blend(members, readings(), zone=ZONE, now=at(0, 6))
        tomorrow = result.days[1]
        # Ten days of history leave about a sixth of the error in place on purpose.
        self.assertAlmostEqual(-5, tomorrow.low, delta=0.5)
        self.assertAlmostEqual(5, tomorrow.high, delta=0.5)
        bias = {skill.name: skill.low_bias for skill in result.skills}
        self.assertLess(bias["cold"], -3)
        self.assertGreater(bias["warm"], 1.5)

    def test_models_that_were_right_lately_count_more(self) -> None:
        erratic = {day: (-5 + (6 if day % 2 else -6), 5) for day in range(-10, 0)}
        members = [member("steady", by_day={1: (-10, 5), 2: (-10, 5)}), member("erratic", by_day={**erratic, 1: (4, 5), 2: (4, 5)})]
        result = blend(members, readings(), zone=ZONE, now=at(0, 6))
        self.assertLess(result.days[1].low, -8)

    def test_without_readings_models_are_averaged_uncorrected(self) -> None:
        result = blend([member("a", bias=-2), member("b", bias=2)], {}, zone=ZONE, now=at(0, 6))
        self.assertAlmostEqual(-5, result.days[1].low, delta=0.1)
        self.assertEqual([0, 0], [skill.days for skill in result.skills])

    def test_share_of_wet_models_is_the_probability(self) -> None:
        rain = {at(1, 14): 2.0, at(1, 15): 1.0}
        members = [member("a", rain=rain), member("b", rain={at(1, 16): 1.0}), member("c"), member("d", rain=rain)]
        tomorrow = blend(members, readings(), zone=ZONE, now=at(0, 6)).days[1]
        self.assertEqual(75, tomorrow.wet_probability)
        self.assertAlmostEqual(1.8, tomorrow.precipitation, delta=0.1)
        self.assertEqual((at(1, 14), at(1, 17)), (tomorrow.wet_from, tomorrow.wet_until))
        self.assertGreaterEqual(tomorrow.weather_code or 0, 61)

    def test_cold_enough_rain_is_snow(self) -> None:
        self.assertEqual(["snow", "sleet", "rain", "rain"], [precipitation_phase(value) for value in (1.5, 2.0, 3.1, None)])
        rain = {at(1, 8): 2.0}
        cold = blend([member(name, low=-8, high=0, rain=rain) for name in "abc"], readings(low=-8, high=0), zone=ZONE, now=at(0, 6))
        self.assertEqual(100, cold.days[1].snow_probability)
        self.assertEqual(2.0, cold.days[1].snow_amount)
        self.assertGreaterEqual(cold.days[1].weather_code or 0, 71)
        warm = blend([member(name, low=8, high=15, rain=rain) for name in "abc"], readings(low=8, high=15), zone=ZONE, now=at(0, 6))
        self.assertEqual(0, warm.days[1].snow_probability)

    def test_present_reading_moves_the_next_hours_and_fades(self) -> None:
        now = at(0, 9)
        plain = blend([member("a")], readings(until=now), zone=ZONE, now=now)
        shifted = blend([member("a")], readings(until=now), zone=ZONE, now=now, current=temperature(plain, now) + 4)
        change = {hour: temperature(shifted, at(0, hour)) - temperature(plain, at(0, hour)) for hour in (9, 15, 33)}
        self.assertAlmostEqual(4, change[9], delta=0.1)
        self.assertLess(change[15], 1.6)
        self.assertLess(change[33], 0.2)

    def test_today_keeps_the_low_already_measured(self) -> None:
        now = at(0, 9)
        seen = {**readings(), **{at(0, hour): (-11.0 if hour == 7 else 0.0) for hour in range(9)}}
        self.assertEqual(-11.0, blend([member("a")], seen, zone=ZONE, now=now).days[0].low)

    def test_hours_already_measured_show_the_reading(self) -> None:
        now = at(0, 9.8)
        result = blend([member("a")], {**readings(), at(0, 9): 7.5}, zone=ZONE, now=now, current=8.0)
        self.assertEqual(7.5, temperature(result, at(0, 9)))
        self.assertAlmostEqual(8.0, temperature(result, at(0, 10)), delta=0.5)

    def test_the_night_belongs_to_the_day_before_it(self) -> None:
        self.assertEqual([date(2026, 12, 27), date(2026, 12, 28), date(2026, 12, 28)],
                         [weather_date(at(0, 5.9), ZONE), weather_date(at(0, 6), ZONE), weather_date(at(1, 5.9), ZONE)])
        result = blend([member(name, rain={at(1, 2): 3.0}) for name in "abc"], readings(), zone=ZONE, now=at(0, 9))
        self.assertEqual([100, 0], [day.wet_probability for day in result.days[:2]])

    def test_gusts_are_scaled_to_station_gusts_per_model(self) -> None:
        result = blend([member("gfs_seamless", gust=50), member("other", gust=50)], readings(), zone=ZONE, now=at(0, 6))
        self.assertAlmostEqual(50 * (1.13 + 1.35) / 2, result.days[1].wind_gust or 0, delta=0.1)

    def test_a_member_without_past_days_is_judged_by_its_forecasts_on_record(self) -> None:
        full = member("qweather", bias=3, past=0)
        record = {date.fromordinal(date(2026, 12, 28).toordinal() - back): (-2.0, 8.0) for back in range(1, 11)}
        result = blend([full, member("a")], readings(), zone=ZONE, now=at(0, 6), on_record={"qweather": record})
        skill = next(skill for skill in result.skills if skill.name == "qweather")
        self.assertGreaterEqual(skill.days, 9)
        self.assertAlmostEqual(2.5, skill.low_bias, delta=0.1)
        self.assertAlmostEqual(-5, result.days[1].low, delta=0.5)

    def test_partial_days_and_missing_values_do_not_break_the_blend(self) -> None:
        short = ForecastMember("short", member("short").hours[: 24 * 11 + 5])
        result = blend([short, member("a", days=3)], readings(), zone=ZONE, now=at(0, 6))
        self.assertEqual(["2026-12-28", "2026-12-29"], [day.date for day in result.days])
        self.assertEqual((), blend([], readings(), zone=ZONE, now=at(0, 6)).days)


class HoursTests(unittest.TestCase):
    def test_a_wet_day_without_a_wet_hour_still_has_a_time(self) -> None:
        drizzle = {at(1, 13) + HOUR * number: 0.12 for number in range(5)}
        members = [member(name, days=3, rain=drizzle) for name in ("a", "b", "c")]
        day = next(item for item in blend(members, readings(), zone=ZONE, now=at(0, 9)).days if item.date == "2026-12-29")
        self.assertEqual(3, day.models)
        self.assertIsNotNone(day.wet_from)
        self.assertTrue(at(1, 13) <= (day.wet_from or 0) < (day.wet_until or 0) <= at(1, 18))


class SolarTests(unittest.TestCase):
    def test_sun_times_match_published_beijing_times(self) -> None:
        sun = solar_day(MIDNIGHT + 12 * HOUR, 39.904, 116.407)
        self.assertAlmostEqual(at(0, 7 + 36 / 60), sun.sunrise or 0, delta=60)
        self.assertAlmostEqual(at(0, 16 + 56 / 60), sun.sunset or 0, delta=60)
        self.assertAlmostEqual(26.8, sun.noon_elevation, delta=0.1)
        self.assertAlmostEqual(180, solar_position(sun.noon_at, 39.904, 116.407)[1], delta=0.2)

    def test_polar_day_has_no_sunrise(self) -> None:
        sun = solar_day(MIDNIGHT - 190 * DAY + 12 * HOUR, 80, 116)
        self.assertIsNone(sun.sunrise)
        self.assertIsNone(sun.sunset)


if __name__ == "__main__":
    unittest.main()
