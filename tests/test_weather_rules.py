from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date

from argus.weather import AirHour, AirQuality, WeatherAlertSettings
from argus.weather_rules import (
    WeatherMemory, early_notices, evening_notice, find_hazards, nowcast_notice, observe, official_covers,
    official_notices, today_notices,
)
from weather_helpers import HOUR, ZONE, at, nowcast, outlook, warning

TODAY = date(2026, 12, 28)
SETTINGS = WeatherAlertSettings()
SILENT_NIGHTS = WeatherAlertSettings(quiet_enabled=True)
PLACE = "东城"
PLAIN = [outlook(f"2026-12-{day}") for day in (28, 29, 30, 31)]


def days(**changes: dict[str, object]):  # type: ignore[no-untyped-def]
    """``d1=dict(...)`` changes tomorrow, ``d2`` the day after."""
    return [replace(day, **changes.get(f"d{index}", {})) for index, day in enumerate(PLAIN)]


def hazards(items, past=None, air=None, settings=SETTINGS):  # type: ignore[no-untyped-def]
    return find_hazards(items, past or {}, settings, ZONE, TODAY, air)


def confirmed(items):  # type: ignore[no-untyped-def]
    memory = WeatherMemory()
    observe(memory, items, at(0, 9))
    observe(memory, items, at(0, 9.5))
    return memory


WET = dict(wet_probability=90, precipitation=4.0, heavy_amount=6.0, wet_from=at(1, 14), wet_until=at(1, 19), weather_code=61)
COLD = dict(low=-14.0, high=-4.0)


class HazardTests(unittest.TestCase):
    def test_a_plain_day_has_none(self) -> None:
        self.assertEqual([], hazards(PLAIN))

    def test_cold_compares_whole_days_and_names_the_drop(self) -> None:
        found = hazards(days(d1=COLD))
        self.assertEqual(["cold"], [item.kind for item in found])
        self.assertEqual(2, found[0].level)
        self.assertIn("降 9℃", found[0].detail)
        self.assertIn("-14℃", found[0].phrase)
        # The same temperatures a day later are no longer a drop.
        self.assertEqual(1, len(hazards(days(d1=COLD, d2=COLD, d3=COLD))))

    def test_distant_drops_have_to_be_larger(self) -> None:
        change = dict(low=-10.5, high=0.0)
        self.assertEqual(1, len(hazards(days(d1=change, d2=change, d3=change))))
        self.assertEqual([], hazards(days(d2=change, d3=change)))

    def test_two_day_slide_counts(self) -> None:
        found = hazards(days(d1=dict(low=-9.5), d2=dict(low=-14.5), d3=dict(low=-14.5)))
        self.assertEqual(["2026-12-30"], [item.date for item in found])
        self.assertIn("两天前", found[0].detail)

    def test_today_is_compared_with_the_measured_yesterday(self) -> None:
        found = hazards(PLAIN, past={"2026-12-27": (3.0, 14.0)})
        self.assertEqual(["2026-12-28"], [item.date for item in found])

    def test_relief_from_heat_is_not_a_cold_wave(self) -> None:
        found = hazards(days(d0=dict(low=26, high=38), d1=dict(low=20, high=27), d2=dict(low=20, high=27), d3=dict(low=20, high=27)))
        self.assertEqual([("heat", 2), ("cold", 1)], [(item.kind, item.level) for item in found])

    def test_rain_grades_by_agreement_and_amount(self) -> None:
        def rain(**values: object):  # type: ignore[no-untyped-def]
            return hazards(days(d0=dict(low=10, high=20), d1={**WET, "low": 10, "high": 20, **values},
                                d2=dict(low=10, high=20), d3=dict(low=10, high=20)))
        self.assertEqual([], rain(wet_probability=30))
        self.assertEqual((0, "可能有雨"), (rain(wet_probability=50)[0].level, rain(wet_probability=50)[0].phrase))
        self.assertEqual((1, "可能有雨"), (rain(wet_probability=65)[0].level, rain(wet_probability=65)[0].phrase))
        self.assertEqual((1, "有雨"), (rain()[0].level, rain()[0].phrase))
        self.assertIn("14–19 点", rain()[0].detail)
        self.assertIn("概率约 80%", rain()[0].detail)
        self.assertEqual(2, rain(precipitation=15.0, heavy_amount=22.0)[0].level)
        self.assertEqual(3, rain(precipitation=40.0, heavy_amount=60.0)[0].level)

    def test_snow_and_ice_are_named(self) -> None:
        found = hazards(days(d1={**WET, "snow_probability": 90, "snow_amount": 4.0}))
        self.assertEqual(("snow", 2, "有中雪"), (found[0].kind, found[0].level, found[0].phrase))
        self.assertIn("路面可能结冰", found[0].detail)

    def test_wind_and_haze(self) -> None:
        self.assertEqual([1, 2, 3], [hazards(days(d1=dict(wind_gust=gust)))[0].level for gust in (52, 67, 92)])
        self.assertIn("8–9 级", hazards(days(d1=dict(wind_gust=67)))[0].phrase)
        air = AirQuality(at(0, 9), 60, "良", hours=tuple(AirHour(at(1, hour), 230, "重度污染") for hour in range(8, 13)))
        self.assertEqual([("air", 2, "2026-12-29")], [(item.kind, item.level, item.date) for item in hazards(PLAIN, air=air)])
        spike = replace(air, hours=(AirHour(at(1, 9), 230, ""), AirHour(at(1, 10), 60, ""), AirHour(at(1, 11), 60, "")))
        self.assertEqual([], hazards(PLAIN, air=spike))


class WordingTests(unittest.TestCase):
    def detail(self, **values: object) -> tuple[str, str]:
        [item] = hazards(days(d1=dict(low=15, high=22, wet_from=at(1, 14), wet_until=at(1, 19), weather_code=63, wet_probability=95, **values),
                              d0=dict(low=15, high=22), d2=dict(low=15, high=22), d3=dict(low=15, high=22)))
        return item.phrase, item.detail

    def test_title_and_text_name_the_same_grade(self) -> None:
        phrase, detail = self.detail(precipitation=49.0, heavy_amount=69.0)
        self.assertEqual("可能有暴雨", phrase)
        self.assertIn("大雨，可能到暴雨，约 49–69 毫米", detail)

    def test_an_even_chance_is_not_a_fact(self) -> None:
        phrases = [hazards(days(d1=dict(wet_probability=share, snow_probability=share, precipitation=0.6, snow_amount=0.6, heavy_amount=0.8)))[0].phrase
                   for share in (55, 90)]
        self.assertEqual(["可能有小雪", "有小雪"], phrases)

    def test_one_provider_gives_no_probability(self) -> None:
        self.assertNotIn("概率", self.detail(precipitation=4.0, heavy_amount=6.0, models=1)[1])

    def test_rain_that_turns_to_snow_says_so(self) -> None:
        self.assertIn("后期可能转成雪", self.detail(precipitation=6.0, heavy_amount=8.0, snow_probability=60, snow_amount=1.0)[1])


class TimingTests(unittest.TestCase):
    def test_evening_message_only_when_tomorrow_needs_one_and_once(self) -> None:
        memory = WeatherMemory()
        self.assertIsNone(evening_notice([], PLAIN, memory, SETTINGS, PLACE, ZONE, at(0, 20)))
        self.assertEqual("", memory.evening_date)
        items = days(d1={**WET, "low": 1.0, "high": 9.0})
        notice = evening_notice(hazards(items), items, memory, SETTINGS, PLACE, ZONE, at(0, 20.6))
        assert notice is not None
        self.assertEqual("明天有雨 · 东城", notice.title)
        self.assertIn("气温 1~9℃", notice.message)
        self.assertEqual(3, notice.priority)
        self.assertIsNone(evening_notice(hazards(items), items, memory, SETTINGS, PLACE, ZONE, at(0, 20.7)))

    def test_rain_later_tonight_is_part_of_the_evening_message(self) -> None:
        mild = {"low": 5, "high": 12}
        items = days(d0={**WET, **mild, "wet_from": at(1, 1), "wet_until": at(1, 5)}, d1=mild, d2=mild, d3=mild)
        notice = evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6))
        assert notice is not None
        self.assertEqual("今晚有雨 · 东城", notice.title)
        self.assertIn("1–5 点", notice.message)

    def test_evening_message_is_not_sent_late_or_when_switched_off(self) -> None:
        items = days(d1=WET)
        self.assertIsNone(evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 23.5)))
        off = replace(SETTINGS, evening_enabled=False)
        self.assertIsNone(evening_notice(hazards(items), items, WeatherMemory(), off, PLACE, ZONE, at(0, 21)))

    def test_evening_reminder_of_what_was_announced_early_does_not_ring_louder(self) -> None:
        items = days(d1=COLD, d2=COLD, d3=COLD)
        first = evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6))
        memory = confirmed(hazards(items))
        # Shortly before and at the evening message there is no separate early one.
        for hour in (18, 20.6):
            self.assertEqual([], early_notices(hazards(items), memory, SETTINGS, PLACE, ZONE, at(0, hour)))
        early_notices(hazards(items), memory, SETTINGS, PLACE, ZONE, at(0, 10))
        again = evening_notice(hazards(items), items, memory, SETTINGS, PLACE, ZONE, at(0, 20.6))
        assert first is not None and again is not None
        self.assertEqual((4, 3), (first.priority, again.priority))

    def test_continuing_heat_is_not_repeated_every_evening(self) -> None:
        hot = dict(low=26.0, high=35.5)
        items = days(d0=hot, d1=hot, d2=hot, d3=hot)
        self.assertIsNone(evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6)))
        hotter = days(d0=hot, d1=dict(low=27.0, high=38.0), d2=hot, d3=hot)
        self.assertIsNotNone(evening_notice(hazards(hotter), hotter, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6)))

    def test_early_message_needs_two_forecasts_and_comes_once(self) -> None:
        items = hazards(days(d2=COLD, d3=COLD))
        memory = WeatherMemory()
        observe(memory, items, at(0, 9))
        self.assertEqual([], early_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 9)))
        observe(memory, items, at(0, 9.5))
        self.assertEqual([], early_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 23.5)))
        sent = early_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 9.5))
        self.assertEqual(["后天（周三）降温 9℃，最低 -14℃ · 东城"], [notice.title for notice in sent])
        self.assertEqual(4, sent[0].priority)
        self.assertEqual([], early_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 10)))

    def test_front_shifting_by_a_day_is_the_same_event_and_growth_is_not(self) -> None:
        memory = confirmed(hazards(days(d2=COLD, d3=COLD)))
        early_notices(hazards(days(d2=COLD, d3=COLD)), memory, SETTINGS, PLACE, ZONE, at(0, 10))
        shifted = hazards(days(d3=COLD))
        for step in (10.5, 11, 11.5):
            observe(memory, shifted, at(0, step))
        self.assertEqual([], early_notices(shifted, memory, SETTINGS, PLACE, ZONE, at(0, 11.5)))
        severe = hazards(days(d2=dict(low=-19.0, high=-8.0), d3=dict(low=-19.0, high=-8.0)))
        for step in (12, 12.5, 13):
            observe(memory, severe, at(0, step))
        sent = early_notices(severe, memory, SETTINGS, PLACE, ZONE, at(0, 13))
        self.assertEqual([(4, 3)], [(notice.priority, notice.level) for notice in sent])
        self.assertIn("更强", sent[0].message)

    def test_heavy_rain_three_days_out_waits(self) -> None:
        heavy = {**WET, "precipitation": 15.0, "heavy_amount": 25.0, "low": 10, "high": 20}
        mild = dict(low=10, high=20)
        far = hazards(days(d0=mild, d1=mild, d2=mild, d3=heavy))
        self.assertEqual([], early_notices(far, confirmed(far), SETTINGS, PLACE, ZONE, at(0, 10)))
        near = hazards(days(d0=mild, d1=mild, d2=heavy, d3=mild))
        self.assertEqual(1, len(early_notices(near, confirmed(near), SETTINGS, PLACE, ZONE, at(0, 10))))

    def test_official_warning_replaces_our_own_for_tomorrow(self) -> None:
        items = hazards(days(d1=dict(wind_gust=70)))
        self.assertEqual([], early_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 10), {"wind": 2}))

    def test_a_milder_official_warning_does_not_hide_our_severe_one(self) -> None:
        items = hazards(days(d0={**WET, "precipitation": 40.0, "heavy_amount": 60.0, "wet_from": at(0, 15), "low": 10, "high": 20}))
        self.assertEqual(3, items[0].level)
        self.assertEqual(1, len(today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 10), {"rain": 1, "thunder": 2})))
        self.assertEqual([], today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 10), {"rain": 3}))

    def test_yesterdays_wind_does_not_hide_todays(self) -> None:
        items = hazards(days(d0=dict(wind_gust=70)))
        memory = confirmed(items)
        memory.told["wind:2026-12-27"] = {"level": 2, "at": at(-1, 7), "kind": "wind", "date": "2026-12-27"}
        self.assertEqual(1, len(today_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 10))))

    def test_several_days_are_one_message(self) -> None:
        hot = dict(low=26.0, high=38.0)
        items = hazards(days(d0=dict(low=20, high=30), d1=hot, d2=hot, d3={**hot, "wind_gust": 70}))
        sent = early_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 10))
        self.assertEqual(["明天（周二）高温 38℃，之后还有 · 东城"], [notice.title for notice in sent])
        self.assertIn("周四（12月31日）：阵风", sent[0].message)

    def test_near_rain_is_told_here_when_the_minute_forecast_is_away(self) -> None:
        items = hazards(days(d0={**WET, "wet_from": at(0, 15), "wet_until": at(0, 18), "low": 5, "high": 12}))
        self.assertEqual(1, len(today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 14.5), minute_rain=None)))

    def test_before_the_morning_message_only_severe_weather_is_told(self) -> None:
        snow = {**WET, "wet_from": at(1, 3), "wet_until": at(1, 6), "snow_probability": 100}
        for amount, count in ((3.0, 0), (12.0, 1)):
            items = hazards(days(d0={**snow, "snow_amount": amount, "precipitation": amount}))
            with self.subTest(amount=amount):
                self.assertEqual(count, len(today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(1, 1), minimum_level=3)))

    def test_evening_time_close_to_midnight_still_works(self) -> None:
        items = days(d1=WET)
        late = replace(SETTINGS, evening_time="23:59")
        self.assertIsNotNone(evening_notice(hazards(items), items, WeatherMemory(), late, PLACE, ZONE, at(0, 23.99)))

    def test_same_day_change_is_told_once_and_not_what_was_told_already(self) -> None:
        items = hazards(days(d0={**WET, "wet_from": at(0, 15), "wet_until": at(0, 18), "low": 5, "high": 12}))
        memory = confirmed(items)
        sent = today_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 10))
        self.assertEqual(["今天有雨 · 东城"], [notice.title for notice in sent])
        self.assertEqual([], today_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 11)))
        told = confirmed(items)
        told.tell(items[0], at(0, 7), "daily")
        self.assertEqual([], today_notices(items, told, SETTINGS, PLACE, ZONE, at(0, 10)))
        # Within the hour the minute forecast is better informed.
        self.assertEqual([], today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 14.5), minute_rain=2.0))

    def test_the_hours_after_midnight_carry_their_date(self) -> None:
        """Rain on the 30th from one to five belongs to the weather day of the 29th."""
        late = {**WET, "wet_from": at(2, 1), "wet_until": at(2, 5), "low": 5, "high": 12}
        items = days(d0=dict(low=5, high=12), d1=late)
        notice = evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6))
        assert notice is not None
        self.assertEqual("明天夜里有雨 · 东城", notice.title)
        self.assertIn("30 日凌晨 1–5 点，小雨", notice.message)

    def test_a_gale_that_comes_a_day_early_is_told(self) -> None:
        items = hazards(days(d0=dict(wind_gust=80)))
        memory = confirmed(items)
        memory.told["wind:2026-12-29"] = {"level": 2, "at": at(-1, 20), "kind": "wind", "date": "2026-12-29"}
        self.assertEqual(1, len(today_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 10))))

    def test_one_snowfall_across_six_in_the_morning_is_told_once(self) -> None:
        snow = dict(wet_probability=95, snow_probability=95, precipitation=0.6, snow_amount=0.6, heavy_amount=0.8, weather_code=71)
        items = days(d0={**snow, "wet_from": at(1, 5), "wet_until": at(1, 6)}, d1={**snow, "wet_from": at(1, 6), "wet_until": at(1, 10)})
        memory = confirmed(hazards(items))
        memory.told["snow:2026-12-29"] = {"level": 1, "at": at(0, 20.5), "kind": "snow", "date": "2026-12-29"}
        self.assertEqual([], today_notices(hazards(items), memory, SETTINGS, PLACE, ZONE, at(0, 21.6)))
        [notice] = today_notices(hazards(items), confirmed(hazards(items)), SETTINGS, PLACE, ZONE, at(0, 21.6))
        self.assertEqual("今晚有小雪 · 东城", notice.title)

    def test_one_degree_more_is_no_change(self) -> None:
        for high, count in ((35.0, 0), (38.0, 1)):
            items = hazards(days(d0=dict(low=26, high=high)))
            self.assertEqual(count, len(today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 12))), high)

    def test_light_snow_the_radar_does_not_see_is_told(self) -> None:
        items = hazards(days(d0=dict(wet_probability=95, snow_probability=95, precipitation=0.8, snow_amount=0.8, heavy_amount=1.0,
                                     weather_code=71, wet_from=at(0, 11), wet_until=at(0, 14))))
        for seen, count in ((0.1, 1), (0.6, 0)):
            self.assertEqual(count, len(today_notices(items, confirmed(items), SETTINGS, PLACE, ZONE, at(0, 10.5), minute_rain=seen)), seen)

    def test_perhaps_is_no_promise(self) -> None:
        items = days(d1={**COLD, "wet_probability": 40, "precipitation": 0.4, "heavy_amount": 0.6})
        notice = evening_notice(hazards(items), items, WeatherMemory(), SETTINGS, PLACE, ZONE, at(0, 20.6))
        assert notice is not None
        self.assertEqual(("cold:2026-12-29",), notice.claims)

    def test_rain_told_twice_already_is_no_evening_message(self) -> None:
        mild = {"low": 5, "high": 12}
        items = days(d0={**WET, **mild, "wet_from": at(0, 22), "wet_until": at(1, 1)}, d1=mild, d2=mild, d3=mild)
        memory = WeatherMemory()
        memory.tell(hazards(items)[0], at(0, 14), "today")
        self.assertIsNone(evening_notice(hazards(items), items, memory, SETTINGS, PLACE, ZONE, at(0, 20.6)))

    def test_memory_survives_a_restart_and_ignores_the_old_format(self) -> None:
        items = hazards(days(d2=COLD, d3=COLD))
        memory = confirmed(items)
        early_notices(items, memory, SETTINGS, PLACE, ZONE, at(0, 10))
        again = WeatherMemory.load(memory.dump())
        self.assertEqual([], early_notices(items, again, SETTINGS, PLACE, ZONE, at(0, 11)))
        self.assertEqual({}, WeatherMemory.load('{"wind": {"active": false, "priority": 4}}').told)
        self.assertEqual({}, WeatherMemory.load("not json").told)
        again.prune(date(2027, 1, 20), at(23, 0))
        self.assertEqual({}, again.told)


class NowcastTests(unittest.TestCase):
    def notice(self, memory, now, wet, **values):  # type: ignore[no-untyped-def]
        phase = values.pop("phase", "rain")
        return nowcast_notice(nowcast(now, wet, phase), memory, values.pop("settings", SETTINGS), PLACE, ZONE, now, **values)

    def test_message_says_when_how_much_and_how_long(self) -> None:
        now = at(0, 15)
        notice = self.notice(WeatherMemory(), now, {10: 0.2, 15: 0.3, 20: 0.2}, temperature=12)
        assert notice is not None
        self.assertEqual("约 10 分钟后下雨 · 东城", notice.title)
        self.assertIn("15:10 前后开始，中雨，预计 15:25 前后停", notice.message)

    def test_distant_echo_needs_confirmation_by_a_second_run_or_the_models(self) -> None:
        now, wet = at(0, 15), {40: 0.2, 45: 0.3}
        memory = WeatherMemory()
        self.assertIsNone(self.notice(memory, now, wet))
        self.assertIsNotNone(self.notice(memory, now + 300, {35: 0.2, 40: 0.3}))
        self.assertIsNotNone(self.notice(WeatherMemory(), now, wet, model_share=60))
        self.assertIsNone(self.notice(WeatherMemory(), now, {90: 0.5}))

    def test_weak_echo_without_any_model_is_ignored_and_a_strong_one_is_not(self) -> None:
        now = at(0, 15)
        self.assertIsNone(self.notice(WeatherMemory(), now, {10: 0.15, 15: 0.15, 20: 0.1}, model_share=0))
        self.assertIsNotNone(self.notice(WeatherMemory(), now, {10: 0.15, 15: 0.15, 20: 0.1}, model_share=40))
        self.assertIsNotNone(self.notice(WeatherMemory(), now, {10: 0.15, 15: 0.15, 20: 0.1}, model_share=0, raining=True))
        self.assertIsNotNone(self.notice(WeatherMemory(), now, {10: 0.9, 15: 1.2}, model_share=0))

    def test_one_message_per_spell_with_a_pause_allowed(self) -> None:
        memory, now = WeatherMemory(), at(0, 10)
        self.assertIsNotNone(self.notice(memory, now, {5: 0.3, 10: 0.3}))
        self.assertIsNone(self.notice(memory, now + 1800, {0: 0.3, 5: 0.3}, raining=True))
        self.assertIsNone(self.notice(memory, now + HOUR, {}))
        self.assertIsNone(self.notice(memory, now + 2 * HOUR, {10: 0.3, 15: 0.3}))
        self.assertIsNone(self.notice(memory, now + 4 * HOUR, {}))
        self.assertIsNotNone(self.notice(memory, now + 5 * HOUR, {10: 0.3, 15: 0.3}))

    def test_turning_heavy_is_a_new_message(self) -> None:
        memory, now = WeatherMemory(), at(0, 10)
        self.notice(memory, now, {5: 0.15, 10: 0.2})
        notice = self.notice(memory, now + 1200, {0: 0.1, 20: 1.8, 25: 2.0}, raining=True, temperature=20)
        assert notice is not None
        self.assertIn("雨要变大", notice.title)
        self.assertEqual(4, notice.priority)

    def test_a_downpour_after_rain_says_when(self) -> None:
        memory, now = WeatherMemory(), at(0, 15)
        self.assertIsNotNone(self.notice(memory, now, {5: 0.75, 10: 0.75}, temperature=20))
        notice = self.notice(memory, now + 600, {0: 0.75, 5: 0.75, 80: 1.8, 85: 1.8}, raining=True, temperature=20)
        assert notice is not None
        self.assertEqual("约 80 分钟后雨要变大 · 东城", notice.title)
        self.assertIn("短时强降雨", notice.message)

    def test_rain_that_began_unannounced_is_mentioned_only_while_it_is_new(self) -> None:
        self.assertIn("正在下雨", self.notice(WeatherMemory(), at(0, 10), {0: 0.3, 5: 0.3}, raining=True).title)
        memory = WeatherMemory(rain={"raining_since": at(0, 9)})
        self.assertIsNone(self.notice(memory, at(0, 10), {0: 0.3, 5: 0.3}, raining=True))

    def test_heavy_rain_minutes_after_light_rain_has_its_own_key(self) -> None:
        memory, now = WeatherMemory(), at(0, 15)
        first = self.notice(memory, now, {5: 0.15, 10: 0.2})
        second = self.notice(memory, now + 300, {5: 1.8, 10: 2.0}, temperature=20)
        self.assertNotEqual(first.key, second.key)

    def test_a_shower_that_ended_does_not_make_the_next_one_present(self) -> None:
        notice = self.notice(WeatherMemory(), at(0, 15), {45: 0.3, 50: 0.3}, model_share=60)
        self.assertEqual("约 45 分钟后下雨 · 东城", notice.title)

    def test_yesterdays_rain_does_not_hide_todays(self) -> None:
        memory = WeatherMemory()
        self.notice(memory, at(0, 10), {0: 0.3, 5: 0.3}, raining=True)
        self.assertIsNone(self.notice(memory, at(0, 14), {}))
        self.assertIsNotNone(self.notice(memory, at(1, 10), {0: 0.3, 5: 0.3}, raining=True))

    def test_light_rain_is_silent_only_in_silent_nights_and_snow_never(self) -> None:
        night = at(0, 2)
        light = {5: 0.1, 10: 0.1, 15: 0.1}
        self.assertEqual([3, 2], [self.notice(WeatherMemory(), night, light, temperature=8, settings=settings).priority for settings in (SETTINGS, SILENT_NIGHTS)])
        snow = self.notice(WeatherMemory(), night, {5: 0.2, 10: 0.2}, temperature=-3, phase="snow")
        self.assertEqual(4, snow.priority)
        self.assertIn("下雪", snow.title)
        self.assertIn("结冰", snow.message)


class OfficialTests(unittest.TestCase):
    def send(self, memory, now, *alerts, settings=SETTINGS):  # type: ignore[no-untyped-def]
        return official_notices(alerts, memory, settings, PLACE, ZONE, now)

    def ready(self) -> WeatherMemory:
        return WeatherMemory(alerts_ready=True)

    def test_first_look_reports_only_fresh_severe_warnings(self) -> None:
        now = at(0, 10)
        memory = WeatherMemory()
        sent = self.send(memory, now, warning("a", now - HOUR), warning("b", now - HOUR, color="orange", kind="暴雪"),
                         warning("c", now - 7 * HOUR, color="red", kind="寒潮"))
        self.assertEqual(["暴雪橙色预警 · 东城"], [notice.title for notice in sent])
        self.assertTrue(memory.alerts_ready)

    def test_colours_set_the_priority_and_blue_is_quiet_at_night(self) -> None:
        now = at(0, 10)
        got = {color: self.send(self.ready(), now, warning("a", now, color=color))[0].priority
               for color in ("blue", "yellow", "orange", "red")}
        self.assertEqual({"blue": 3, "yellow": 4, "orange": 5, "red": 5}, got)
        self.assertEqual([3, 2], [self.send(self.ready(), at(0, 3), warning("a", at(0, 3), color="blue"), settings=settings)[0].priority
                                  for settings in (SETTINGS, SILENT_NIGHTS)])

    def test_same_warning_from_city_and_district_is_told_once_until_both_end(self) -> None:
        memory, now = self.ready(), at(0, 10)
        city, district = warning("city", now, sender="北京市气象台"), warning("district", now + 1200)
        self.assertEqual(1, len(self.send(memory, now, city)))
        self.assertEqual([], self.send(memory, now + 1200, city, district))
        self.assertEqual({"wind": 2}, official_covers(memory, now + 1200))
        self.assertEqual([], self.send(memory, now + HOUR, district, warning("x", now + HOUR, message="cancel", supersedes=("city",))))
        self.assertEqual({"wind": 2}, official_covers(memory, now + HOUR))
        end = self.send(memory, now + 2 * HOUR, warning("y", now + 2 * HOUR, message="cancel", supersedes=("district",)))
        self.assertEqual(["大风预警已解除 · 东城"], [notice.title for notice in end])
        self.assertEqual([], self.send(memory, now + 3 * HOUR, warning("z", now + 3 * HOUR, message="cancel", supersedes=("district",))))

    def test_lightning_and_rainstorm_are_different_warnings(self) -> None:
        memory, now = self.ready(), at(0, 14)
        self.send(memory, now, warning("a", now, kind="雷电黄色预警"))
        sent = self.send(memory, now + 1800, warning("a", now, kind="雷电黄色预警"), warning("b", now + 1800, kind="暴雨黄色预警"))
        self.assertEqual(["暴雨黄色预警 · 东城"], [notice.title for notice in sent])
        self.assertEqual({"thunder": 2, "rain": 2}, official_covers(memory, now + 1800))

    def test_a_warning_not_told_covers_nothing(self) -> None:
        memory = WeatherMemory()
        self.assertEqual([], self.send(memory, at(0, 10), warning("a", at(0, 9))))
        self.assertEqual({}, official_covers(memory, at(0, 10)))

    def test_renewal_after_the_end_is_news(self) -> None:
        memory, now = self.ready(), at(0, 10)
        self.send(memory, now, warning("a", now, hours=6))
        sent = self.send(memory, now + 7 * HOUR, warning("b", now + 7 * HOUR, message="update", supersedes=("a",)))
        self.assertEqual(["大风黄色预警 · 东城"], [notice.title for notice in sent])

    def test_upgrade_downgrade_and_end(self) -> None:
        memory, now = self.ready(), at(0, 10)
        self.send(memory, now, warning("a", now))
        up = self.send(memory, now + HOUR, warning("b", now + HOUR, color="orange", message="update", supersedes=("a",)))
        self.assertIn("升级", up[0].title)
        same = self.send(memory, now + 2 * HOUR, warning("c", now + 2 * HOUR, color="orange", message="update", supersedes=("b",)))
        self.assertEqual([], same)
        down = self.send(memory, now + 3 * HOUR, warning("d", now + 3 * HOUR, color="blue", message="update", supersedes=("c",)))
        self.assertEqual(("大风预警降为蓝色 · 东城", 2), (down[0].title, down[0].priority))
        end = self.send(memory, now + 4 * HOUR, warning("e", now + 4 * HOUR, message="cancel", supersedes=("d",)))
        self.assertEqual(("大风预警已解除 · 东城", 2), (end[0].title, end[0].priority))
        self.assertEqual({}, official_covers(memory, now + 4 * HOUR))

    def test_missing_from_the_list_is_not_an_end_and_repeats_are_silent(self) -> None:
        memory, now = self.ready(), at(0, 10)
        self.send(memory, now, warning("a", now))
        self.assertEqual([], self.send(memory, now + 300))
        self.assertEqual({}, official_covers(memory, now + 300))
        self.assertEqual([], self.send(memory, now + 600, warning("a", now)))

    def test_warning_carried_over_from_the_old_version_gets_its_name(self) -> None:
        now = at(0, 10)
        memory = WeatherMemory(alerts_ready=True, alerts={"w": {
            "kind": "earlier", "level": 2, "active": False, "announced": True, "expires": now + HOUR, "title": "天气预警"}})
        self.assertEqual([], self.send(memory, now, warning("w", now - HOUR)))
        self.assertEqual("大风黄色预警", memory.alerts["w"]["title"])
        self.assertEqual({"wind": 2}, official_covers(memory, now))

    def test_expired_stale_and_future_messages_are_ignored(self) -> None:
        memory, now = self.ready(), at(0, 10)
        self.assertEqual([], self.send(
            memory, now, warning("old", now - 24 * HOUR), warning("future", now + HOUR),
            warning("cancel", now - 7 * HOUR, message="cancel")))


if __name__ == "__main__":
    unittest.main()
