from __future__ import annotations

import unittest
from datetime import date

from argus.calendar_zh import calendar_context, festivals, holidays_known, is_workday, lunar_date, lunar_name


class CalendarTests(unittest.TestCase):
    def test_days_carry_the_names_people_use(self) -> None:
        for day, expected in (
            (date(2026, 12, 28), "农历2026年冬月二十"), (date(2025, 7, 30), "农历2025年闰六月初六"), (date(2025, 6, 30), "农历2025年六月初六"),
            (date(2026, 2, 16), "农历2025年腊月廿九"), (date(2026, 2, 17), "农历2026年正月初一"), (date(2025, 1, 14), "农历2024年腊月十五"),
        ):
            with self.subTest(day=day):
                self.assertEqual(expected, calendar_context(day)["lunar"])
        self.assertEqual(["初一", "初十", "十一", "十九", "二十", "廿一", "廿九", "三十"],
                         [lunar_name(5, day)[2:] for day in (1, 10, 11, 19, 20, 21, 29, 30)])

    def test_festivals_on_their_published_days(self) -> None:
        # 除夕 is the last day of the year, the 29th or the 30th.
        for day, expected in (
            (date(2024, 2, 9), ["除夕"]), (date(2025, 1, 28), ["除夕"]), (date(2026, 2, 16), ["除夕"]), (date(2027, 2, 5), ["除夕"]),
            (date(2025, 1, 22), ["小年"]), (date(2026, 2, 10), ["小年"]), (date(2026, 9, 25), ["中秋节"]),
            (date(2020, 4, 4), ["清明"]), (date(2022, 4, 5), ["清明"]), (date(2024, 4, 4), ["清明"]), (date(2027, 4, 5), ["清明"]),
            (date(2021, 12, 21), ["冬至"]), (date(2022, 12, 22), ["冬至"]), (date(2026, 12, 22), ["冬至"]), (date(2028, 12, 21), ["冬至"]),
            (date(2025, 8, 29), ["七夕"]), (date(2020, 10, 1), ["国庆节", "中秋节"]), (date(2026, 12, 28), []), (date(2026, 4, 4), []),
        ):
            with self.subTest(day=day):
                self.assertEqual(expected, festivals(day))
        self.assertEqual("节日：除夕。", calendar_context(date(2027, 2, 5))["festivals"])
        self.assertEqual("", calendar_context(date(2026, 12, 28))["festivals"])

    def test_festival_of_a_leap_month_is_not_repeated(self) -> None:
        self.assertEqual((2028, 5, 5, True), lunar_date(date(2028, 6, 27)))
        self.assertEqual([], festivals(date(2028, 6, 27)))
        self.assertEqual(["端午节"], festivals(date(2028, 5, 28)))

    def test_working_days_follow_the_published_plan(self) -> None:
        for day, expected in (
            (date(2026, 10, 1), False), (date(2026, 10, 10), True), (date(2026, 2, 23), False), (date(2026, 2, 24), True),
            (date(2027, 1, 1), False), (date(2027, 1, 31), True), (date(2027, 6, 9), False), (date(2027, 6, 10), True),
            (date(2027, 9, 26), True), (date(2027, 10, 9), True), (date(2027, 10, 10), False),
        ):
            with self.subTest(day=day):
                self.assertEqual(expected, is_workday(day))
        # Nobody has announced 2028 yet: Monday to Friday until then.
        self.assertFalse(holidays_known(2028))
        self.assertTrue(is_workday(date(2028, 10, 2)))
        self.assertFalse(is_workday(date(2028, 10, 1)))


if __name__ == "__main__":
    unittest.main()
