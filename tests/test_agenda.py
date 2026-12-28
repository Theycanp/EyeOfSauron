"""What comes next: read politely, told in Chinese, and never mistaken for news."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from argus.adapters import build_collector
from argus.agenda import (
    CALENDAR, EARNINGS, MAX_ENTRIES, AgendaCollector, agenda_lines, agenda_source, market_line, read_calendar, read_earnings, releases, save_agenda, upcoming,
)
from argus.agenda_names import figure, name_company, name_release
from argus.config import ConfigError, parse_source_config
from argus.database import Database
from argus.http_fetch import FetchError
from argus.models import AgendaEntry, FeedFetchResult, Quote, SourceState
from argus.provider_validation import validate_provider_configuration
from argus.rules import RuleSet

FIXTURES = Path(__file__).parent / "fixtures" / "markets"
CALENDAR_BODY = (FIXTURES / "economic-calendar.json").read_bytes()
EARNINGS_BODY = (FIXTURES / "earnings-2027-01-27.json").read_bytes()
NO_EARNINGS = b'{"data":{"asOf":"Sat, Jan 2, 2027","headers":null,"rows":null},"message":null,"status":{"rCode":200}}'
BEIJING = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 28, 5, 10, tzinfo=UTC)
AT = int(NOW.timestamp())


def at(text: str) -> int:
    """A moment by the clock of the reader."""
    return int(datetime.fromisoformat(text).replace(tzinfo=BEIJING).timestamp())


def release(title: str, when: str, *, country: str = "USD", impact: str = "High", forecast: str = "", previous: str = "") -> dict[str, str]:
    """A row as the calendar writes it."""
    return {"title": title, "country": country, "date": datetime.fromtimestamp(at(when), ZoneInfo("America/New_York")).isoformat(),
            "impact": impact, "forecast": forecast, "previous": previous}


def rows(*entries: dict[str, str]) -> tuple[AgendaEntry, ...]:
    return read_calendar(json.dumps(entries).encode())


class Service:
    """Answers like the two calendars."""

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.refuse: dict[str, int] = {}
        self.calendar = CALENDAR_BODY

    def open(self, request: Any, timeout: float) -> BytesIO:
        self.requests.append(request)
        for host, status in self.refuse.items():
            if host in request.full_url:
                raise urllib.error.HTTPError(request.full_url, status, "", Message(), None)
        if "faireconomy" in request.full_url:
            if request.get_header("If-none-match") == 'W/"one"':
                raise urllib.error.HTTPError(request.full_url, 304, "", Message(), None)
            response = BytesIO(self.calendar)
        else:
            response = BytesIO(EARNINGS_BODY if "2026-12-30" in request.full_url else NO_EARNINGS)
        response.headers = Message()  # type: ignore[attr-defined]
        response.headers["ETag"] = 'W/"one"'  # type: ignore[attr-defined]
        return response

    def asked(self) -> list[str]:
        found = [request.full_url for request in self.requests]
        self.requests = []
        return found


class DatabaseCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(Path(directory.name) / "state.db")
        self.addCleanup(self.database.close)

    def lines(self, since: str, until: str, limit: int = 8) -> list[str]:
        return agenda_lines(self.database, at(since), at(until), BEIJING, limit)


class ReadingTests(unittest.TestCase):
    def test_only_what_moves_markets_is_kept(self) -> None:
        self.assertEqual(["美联储会议纪要"], [entry.title for entry in read_calendar(CALENDAR_BODY)])
        kept = rows(
            release("Retail Sales m/m", "2027-01-14 21:30"), release("Retail Sales m/m", "2027-01-14 21:30", country="CAD"),
            release("Cash Rate", "2027-02-02 11:30", country="AUD", impact="Medium"), release("CPI m/m", "2027-01-13 21:30", impact="Low"),
            release("CPI m/m", "2027-01-13 15:00", impact="Low", country="GBP"), release("FOMC Member Barkin Speaks", "2027-01-13 23:00", impact="Low"),
            release("Final GDP q/q", "2027-01-28 21:30", impact="Medium"), release("Main Refinancing Rate", "2027-01-21 21:15", country="EUR", impact="Low"),
            release("Bank Holiday", "2027-01-01 21:00", impact="Holiday"))
        self.assertEqual(["美国零售销售月率", "澳大利亚央行利率决议", "美国 CPI 月率", "美国 GDP 终值季率", "欧洲央行利率决议"], [entry.title for entry in kept])
        for broken in (b"[]", b"{}", b"<html>"):
            with self.subTest(body=broken), self.assertRaises(ValueError):
                read_calendar(broken)

    def test_only_the_largest_companies_report_here(self) -> None:
        entries = read_earnings(EARNINGS_BODY, date(2027, 1, 27))
        self.assertEqual([("微软", "unknown"), ("Meta", "unknown"), ("特斯拉", "unknown"), ("阿斯麦", "before")],
                         [(entry.subject, entry.session) for entry in entries])
        self.assertEqual(datetime(2027, 1, 27, 13, 0, tzinfo=UTC).timestamp(), entries[3].at)
        # Two kinds of Alphabet shares are one report, and an answer without rows is an ordinary Saturday.
        self.assertEqual(["谷歌", "微软", "SK 海力士"], [entry.subject for entry in read_earnings((FIXTURES / "earnings-2026-10-28.json").read_bytes(), date(2026, 10, 28))])
        self.assertEqual((), read_earnings(NO_EARNINGS, date(2027, 1, 2)))
        with self.assertRaises((KeyError, TypeError)):
            read_earnings(b'{"data": null}', date(2027, 1, 2))

    def test_names_and_figures_are_chinese(self) -> None:
        for country, title, expected in (
                ("USD", "Core CPI m/m", "美国核心 CPI 月率"), ("JPY", "Tokyo Core CPI y/y", "日本东京核心 CPI 年率"),
                ("USD", "Core Retail Sales m/m", "美国核心零售销售月率"), ("EUR", "German Prelim CPI m/m", "德国 CPI 初值月率"),
                ("USD", "Unemployment Rate", "美国非农就业失业率"), ("GBP", "Unemployment Rate", "英国失业率"),
                ("JPY", "Monetary Policy Statement", "日本央行利率决议"), ("USD", "Fed Chair Smith Speaks", "美联储主席讲话"),
                ("CNY", "Beige Book of Something", "中国 Beige Book of Something")):
            with self.subTest(title=title):
                self.assertEqual(expected, name_release(country, title).title)
        self.assertEqual(["18.9 万", "701 万", "-1457 亿", "5000", "0.3%", "49.3", ""], [figure(text) for text in ("189K", "7.01M", "-145.7B", "5K", "0.3%", "49.3", "")])
        self.assertEqual(["英伟达", "Newcomer"], [name_company("NVDA", "NVIDIA Corporation"), name_company("NEWC", "Newcomer Holdings, Inc. ")])


class CollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = Service()
        self.collector = AgendaCollector(parse_source_config(agenda_source()), self.service)
        self.state = SourceState("market_agenda", True, None, None, None, None, 0, False, None, None)

    def fetch(self, now: datetime = NOW) -> FeedFetchResult:
        with patch("argus.agenda.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            result = self.collector.fetch(self.state)
        self.state = SourceState("market_agenda", True, result.etag, result.last_modified, None, None, 0, False, None, result.cursor)
        return result

    def test_both_calendars_are_read_and_bring_no_reports(self) -> None:
        result = self.fetch()
        self.assertEqual((), result.observations)
        self.assertEqual({CALENDAR: 1, EARNINGS: 4}, {name: len(entries) for name, entries in result.agenda.items()})
        days = [url.rsplit("=", 1)[1] for url in self.service.asked()[1:]]
        # Today in New York and the week after it, without the days nobody reports on.
        self.assertEqual(["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"], days)

    def test_the_calendars_are_asked_no_more_than_they_change(self) -> None:
        self.fetch()
        self.service.asked()
        self.assertTrue(self.fetch(NOW + timedelta(minutes=20)).not_modified)  # a restart
        self.assertEqual([], self.service.asked())
        result = self.fetch(NOW + timedelta(hours=2))
        self.assertEqual('W/"one"', self.service.requests[0].get_header("If-none-match"))
        self.assertEqual(1, len(self.service.asked()))
        self.assertEqual(({}, 'W/"one"'), (dict(result.agenda), result.etag))
        self.fetch(NOW + timedelta(hours=24))
        self.assertEqual(7, len(self.service.asked()))

    def test_one_calendar_may_fail_and_is_asked_again(self) -> None:
        self.service.refuse = {"nasdaq": 503}
        result = self.fetch()
        self.assertEqual([CALENDAR], list(result.agenda))
        self.assertEqual(("财报日期暂时读不到",), result.warnings)
        self.service.refuse = {"faireconomy": 429}
        result = self.fetch(NOW + timedelta(hours=2))
        self.assertEqual([EARNINGS], list(result.agenda))
        self.assertEqual(("经济日历暂时读不到",), result.warnings)
        with self.assertRaises(FetchError) as caught:
            self.fetch(NOW + timedelta(hours=4))
        self.assertEqual(429, caught.exception.status)
        self.service.refuse, self.service.calendar = {}, b"<html>maintenance</html>"
        self.state = SourceState("market_agenda", True, None, None, None, None, 0, False, None, self.state.cursor)
        with self.assertRaises(FetchError):
            self.fetch(NOW + timedelta(hours=6))


class ConfigurationTests(unittest.TestCase):
    def test_the_source_passes_validation_and_loads(self) -> None:
        raw = agenda_source()
        result = validate_provider_configuration(
            kind="agenda", url=None, allowed_hosts=(), settings=raw["settings"], enabled=True, max_response_bytes=raw["max_response_bytes"], location="sources[0].settings")
        self.assertEqual({}, dict(result.credential_refs))
        source = parse_source_config(raw)
        self.assertEqual(("market_agenda", 7200, 1), (source.id, source.poll_interval_seconds, source.request_attempts))
        self.assertIsInstance(build_collector(source), AgendaCollector)
        with self.assertRaises(ConfigError):
            parse_source_config({**raw, "settings": {"country": "US"}})


class StoreTests(DatabaseCase):
    def test_a_good_reading_replaces_its_own_part_only(self) -> None:
        earnings = read_earnings(EARNINGS_BODY, date(2026, 12, 30))
        save_agenda(self.database, {CALENDAR: read_calendar(CALENDAR_BODY), EARNINGS: earnings}, AT)
        self.assertEqual(["阿斯麦财报", "美联储会议纪要", "微软财报", "Meta 财报", "特斯拉财报"], [entry.title for entry in upcoming(self.database, AT, 72)])
        save_agenda(self.database, {CALENDAR: rows(release("CPI y/y", "2026-12-29 21:30"))}, AT)
        self.assertEqual(["美国 CPI 年率", "阿斯麦财报", "微软财报", "Meta 财报", "特斯拉财报"], [entry.title for entry in upcoming(self.database, AT, 72)])
        self.assertEqual(["美国 CPI 年率"], [entry.title for entry in upcoming(self.database, AT, 36)])
        save_agenda(self.database, {EARNINGS: ()}, AT)
        self.assertEqual(1, len(self.database.preferences.get("agenda")))

    def test_the_store_is_bounded_and_survives_strange_rows(self) -> None:
        many = tuple(AgendaEntry(AT + number, CALENDAR, str(number), str(number)) for number in range(-90000, 300 * 600, 600))
        save_agenda(self.database, {CALENDAR: many}, AT)
        self.assertEqual(MAX_ENTRIES, len(self.database.preferences.get("agenda")))
        self.database.preferences.set("agenda", [{"at": AT, "later": 1}, 3, {"at": AT + 60, "part": CALENDAR, "title": "x", "subject": "x", "added_later": 1}], "engine", AT)
        self.assertEqual(["x"], [entry.title for entry in upcoming(self.database, AT, 1)])
        self.database.preferences.set("agenda", {"other": 1}, "engine", AT)
        self.assertEqual([], upcoming(self.database, AT, 1))

    def test_reading_leaves_no_report_event_or_alarm(self) -> None:
        source = parse_source_config(agenda_source())
        database = self.database
        database.sync_source_runtime([(source.id, "agenda", True, 7200)], {source.id}, config_revision=1, now=0)
        result = FeedFetchResult((), None, None, agenda={CALENDAR: read_calendar(CALENDAR_BODY)})
        database.record_source_success(source.id, result, RuleSet.from_config((), "eos"), AT, "eos")
        self.assertEqual(1, len(upcoming(database, AT, 72)))
        for days in range(1, 9):
            self.assertFalse(database.record_source_failure(source.id, FetchError("server returned HTTP 503", kind="http_503", status=503), 3, "eos", AT + days * 86400))
        self.assertEqual([0, 0, 0], [database.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ("observations", "events", "alerts")])
        # The last good calendar stays, and the console says what is wrong once it lasts.
        self.assertEqual(1, len(upcoming(database, AT, 72)))
        self.assertEqual([], database.source_problems(AT + 2 * 86400))
        self.assertIn("读不到", database.source_problems(AT + 8 * 86400)[0]["text"])

    def test_a_failing_calendar_is_not_counted_among_failing_newsrooms(self) -> None:
        names = [f"news_{number}" for number in range(5)]
        self.database.sync_source_runtime([(name, "rss", True, 300) for name in names] + [("market_agenda", "agenda", True, 7200)],
                                          {*names, "market_agenda"}, config_revision=1, now=0)
        for later in (0, 600, 1200, 5000):
            for name in ("market_agenda", *names):
                self.database.record_source_failure(name, FetchError("request timed out", kind="timed_out"), 3, "eos", AT + later)
        self.assertEqual(0, self.database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])


class LineTests(DatabaseCase):
    def test_the_figures_of_one_minute_are_one_line(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(
            release("Core CPI m/m", "2027-01-13 21:30", forecast="0.3%", previous="0.2%"), release("CPI m/m", "2027-01-13 21:30", previous="0.1%"),
            release("CPI y/y", "2027-01-13 21:30", forecast="3.4%", previous="3.6%"), release("Core CPI y/y", "2027-01-13 21:30", forecast="3.1%", previous="3.2%"),
            release("Unemployment Claims", "2027-01-13 21:30", forecast="189K", previous="181K"))}, AT)
        self.assertEqual([
            "21:30 美国 CPI：同比预期 3.4%，前值 3.6%；环比前值 0.1%；核心同比预期 3.1%；核心环比预期 0.3%",
            "21:30 美国初请失业金人数：预期 18.9 万，前值 18.1 万"], self.lines("2027-01-13 20:00", "2027-01-14 20:00"))

    def test_a_decision_is_one_line_with_its_rate(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(
            release("FOMC Statement", "2027-01-28 03:00"), release("Federal Funds Rate", "2027-01-28 03:00", forecast="4.75%", previous="5.00%"),
            release("FOMC Press Conference", "2027-01-28 03:30"))}, AT)
        self.assertEqual(["凌晨 03:00 美联储利率决议：预期 4.75%，前值 5.00%", "凌晨 03:30 美联储主席记者会"], self.lines("2027-01-27 20:00", "2027-01-28 20:00"))

    def test_the_time_is_said_as_a_reader_in_the_evening_says_it(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(*(release("CPI y/y", when) for when in (
            "2027-01-27 21:30", "2027-01-28 05:59", "2027-01-28 09:30", "2027-01-29 21:30"))), EARNINGS: read_earnings(EARNINGS_BODY, date(2027, 1, 27))}, AT)
        self.assertEqual(["今天美股开盘前 阿斯麦公布财报", "21:30 美国 CPI", "今晚 微软、Meta、特斯拉公布财报", "凌晨 05:59 美国 CPI", "明天 09:30 美国 CPI", "周五 21:30 美国 CPI"],
                         self.lines("2027-01-27 20:00", "2027-01-30 20:00"))
        self.assertIn("明晚 微软、Meta、特斯拉公布财报", self.lines("2027-01-26 20:00", "2027-01-28 20:00"))
        after = AgendaEntry(at("2027-01-28 05:05"), EARNINGS, "苹果财报", "苹果", session="after")
        save_agenda(self.database, {CALENDAR: (), EARNINGS: (after,)}, AT)
        self.assertEqual(["凌晨美股收盘后 苹果公布财报"], self.lines("2027-01-27 20:00", "2027-01-28 20:00"))

    def test_with_more_than_fits_the_weightiest_stay_in_their_order(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(
            release("ISM Services PMI", "2027-01-27 21:00"), release("JOLTS Job Openings", "2027-01-27 22:00"), release("CPI y/y", "2027-01-27 23:00"),
            release("Federal Funds Rate", "2027-01-28 03:00"))}, AT)
        self.assertEqual(["23:00 美国 CPI", "凌晨 03:00 美联储利率决议"], self.lines("2027-01-27 20:00", "2027-01-28 20:00", 2))
        self.assertEqual([], self.lines("2027-02-27 20:00", "2027-02-28 20:00"))

    def test_many_companies_of_one_evening_are_counted(self) -> None:
        entries = [AgendaEntry(AT, EARNINGS, name, name, place=place, session="after") for place, name in enumerate("甲乙丙丁戊己")]
        self.assertEqual("甲、乙、丙、丁、戊等 6 家公布财报", releases(entries)[0].text)


class MarketLineTests(DatabaseCase):
    def setUp(self) -> None:
        super().setUp()
        self.database.sync_source_runtime([("market_quotes", "quotes", True, 300)], {"market_quotes"}, config_revision=1, now=0)

    def record(self, now: int, quoted: int) -> None:
        self.database.markets.record("market_quotes", [
            Quote("sh000300", "沪深300", 3899.4, -0.1, quoted, 3.7), Quote("r_hkHSI", "恒指", 22462.3, -1.0, quoted, 4.5),
            Quote("r_hkHSTECH", "恒生科技", 3525.1, -2.7, quoted, 7.5), Quote("usINX", "标普500", 7430.9, 0.7, now - 40 * 3600, 3.5),
            Quote("US10Y", "10年期美债", 5.02, -1.2, now - 60, 16), Quote("whUSDCNY", "美元兑人民币", 6.6844, 0.05, now - 60, 0.9)], now)

    def test_the_day_is_one_line(self) -> None:
        now = at("2026-12-28 20:00")
        self.assertEqual("", market_line(self.database, now))
        self.record(now, at("2026-12-28 16:08"))
        self.assertEqual("恒指 22,462（-1.0%）· 恒生科技 3,525（-2.7%）· 沪深300 3,899（-0.1%）· 10年期美债 5.02% · 美元兑人民币 6.68",
                         market_line(self.database, now))

    def test_there_is_no_line_on_a_day_without_trading_or_with_old_prices(self) -> None:
        now = at("2026-12-27 20:00")
        self.record(now, at("2026-12-25 16:08"))
        self.assertEqual("", market_line(self.database, now))
        self.record(now, now - 3600)
        self.assertEqual("", market_line(self.database, now + 7 * 3600))


if __name__ == "__main__":
    unittest.main()
