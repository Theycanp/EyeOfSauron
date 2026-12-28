"""The small line beside every price, and the readings it is drawn from."""
from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from argus.database import Database
from argus.market_course import day_course, mood, month_course, price_tile
from argus.models import Quote


def at(day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp())


def row(symbol: str, price: float, change: float, quoted_at: int, threshold: float = 3.5) -> dict[str, object]:
    return {"symbol": symbol, "name": symbol, "price": price, "change_percent": change, "threshold": threshold, "quoted_at": quoted_at, "unusual": False}


class CourseTests(unittest.TestCase):
    def test_an_open_exchange_has_come_as_far_as_its_clock(self) -> None:
        # 恒生指数 rings from 09:30 to 16:10 in Hong Kong; at 11:30 two of six hours and forty minutes are over.
        readings = [(at(28, 1, 30), 22_600.0), (at(28, 2, 30), 22_500.0), (at(28, 3, 30), 22_400.0)]
        course = day_course("r_hkHSI", 22_400.0, -1.3, 4.5, at(28, 3, 30), readings, at(28, 3, 32))
        self.assertEqual((0, 30), (course.points[0][0], course.points[-1][0]))
        over = day_course("r_hkHSI", 22_400.0, -1.3, 4.5, at(28, 3, 30), readings, at(28, 9))
        self.assertEqual(100, over.points[-1][0], "a short day fills the picture once it is over")

    def test_only_the_day_of_the_price_is_drawn(self) -> None:
        # New York closed on Thursday; on Monday morning its last session is still the day shown.
        readings = [(at(23, 20), 7_300.0), (at(24, 14, 35), 7_390.0), (at(24, 16), 7_420.0), (at(24, 18), 7_431.0)]
        course = day_course("usINX", 7_431.0, 0.7, 3.5, at(24, 18), readings, at(28, 10))
        self.assertEqual(3, len(course.points))
        self.assertTrue(all(height > course.base for _, height in course.points[1:]))

    def test_a_quiet_day_looks_quiet(self) -> None:
        readings = [(at(28, 2, minute), 100.0 + minute / 1000) for minute in range(0, 50, 5)]
        calm = day_course("sh000001", 100.045, 0.045, 3.5, at(28, 2, 45), readings, at(28, 2, 46))
        heights = [height for _, height in calm.points]
        self.assertLess(max(heights) - min(heights), 12)
        self.assertLess(calm.heat, 0.2)

    def test_what_trades_around_the_clock_shows_what_was_read_of_the_last_day(self) -> None:
        readings = [(at(27, 5), 161.0), (at(27, 23), 161.9), (at(28, 4), 162.3), (at(28, 10), 162.9)]
        course = day_course("whUSDJPY", 162.9, 0.6, 2.2, at(28, 10), readings, at(28, 10))
        self.assertEqual((0, 100), (course.points[0][0], course.points[-1][0]))
        self.assertEqual(3, len(course.points))

    def test_yields_are_measured_in_basis_points_and_warmth_by_what_is_rare(self) -> None:
        japan = day_course("JP10Y", 2.81, 10, 9, at(28, 6), [], at(28, 6))
        self.assertEqual((1.0, ()), (japan.heat, japan.points))
        self.assertEqual({"change": "+10 基点", "direction": 1}, {name: japan.payload("JP10Y")[name] for name in ("change", "direction")})
        self.assertLess(day_course("usTSLA", 400.0, 5, 12, at(24, 18), [], at(28, 6)).heat, 0.7)

    def test_a_move_written_as_nothing_has_no_direction(self) -> None:
        self.assertEqual(0, day_course("US10Y", 5.02, -0.3, 16, at(28, 6), [], at(28, 6)).payload("US10Y")["direction"])
        self.assertEqual(0, day_course("sh000300", 3900.0, 0.04, 3.7, at(28, 6), [], at(28, 6)).payload("sh000300")["direction"])

    def test_a_month_needs_closes_to_show(self) -> None:
        closes = [(at(day, 7), 3_600.0 - day * 2) for day in range(1, 28)]
        course = month_course("sh000001", 3_540.0, 3.5, at(28, 7), closes)
        assert course is not None
        self.assertEqual("-1.6%", course.payload("sh000001")["change"])
        self.assertEqual((0, 100), (course.points[0][0], course.points[-1][0]))
        self.assertIsNone(month_course("sh000001", 3_540.0, 3.5, at(28, 7), closes[-5:]))

    def test_fear_has_a_word_and_a_place(self) -> None:
        self.assertEqual([("平静", 0), ("正常", 18), ("紧张", 25), ("恐慌", 50), ("极度恐慌", 100)],
                         [(state["word"], state["position"]) for state in map(mood, (9.5, 17.1, 20.0, 30.0, 61.0))])
        tile = price_tile(row(".VIX", 17.09, 15.3, at(28, 10), 30), [], at(28, 10, 5))
        self.assertEqual(("17.1", True, "正常"), (tile["price"], tile["live"], tile["mood"]["word"]))
        self.assertFalse(price_tile(row("usINX", 7_431.0, 0.7, at(24, 18)), [], at(28, 10))["live"])

    def test_after_the_bell_nothing_is_live_however_fresh_its_time(self) -> None:
        hong_kong = lambda moment: price_tile(row("r_hkHSI", 22_384.0, -1.4, moment), [], moment + 120)["live"]  # noqa: E731
        self.assertEqual([True, False], [hong_kong(at(28, 3)), hong_kong(at(28, 10))])


class HistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state.db"
        self.database = Database(self.path)
        self.addCleanup(lambda: self.database.close())

    def read(self, moment: int, price: float) -> None:
        with self.database.unit_of_work():
            self.database.markets.record("quotes", [Quote("sh000001", "上证", price, 0.1, moment, 3.5)], moment + 60)

    def test_every_reading_for_a_week_then_one_price_a_day(self) -> None:
        for day in (10, 11, 27):
            for hour in (2, 4, 7):
                self.read(at(day, hour), 3_500.0 + day + hour / 10)
        self.read(at(27, 7), 3_527.7)
        with self.database.unit_of_work():
            self.assertEqual(4, self.database.markets.thin(at(28, 12)))
            self.assertEqual(0, self.database.markets.thin(at(28, 12)))
        history = self.database.markets.history(0)["sh000001"]
        self.assertEqual([(at(10, 7), 3_510.7), (at(11, 7), 3_511.7)], history[:2])
        self.assertEqual(3, len([moment for moment, _ in history if moment >= at(27, 0)]))
        self.assertEqual(3, len(self.database.markets.history(at(27, 0))["sh000001"]))

    def test_a_database_of_the_same_schema_gets_the_table(self) -> None:
        self.database.connection.execute("DROP TABLE market_history")
        self.database.close()
        self.database = Database(self.path)
        self.read(at(27, 7), 3_527.7)
        self.assertEqual([(at(27, 7), 3_527.7)], self.database.markets.history(0)["sh000001"])


if __name__ == "__main__":
    unittest.main()
