"""What comes next: read politely, told in Chinese, and never mistaken for news."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
from datetime import UTC, datetime, timedelta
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
from argus.config import ConfigError, parse_source_config
from argus.database import Database
from argus.http_fetch import FetchError
from argus.models import AgendaEntry, FeedFetchResult, Quote, SourceState
from argus.provider_validation import validate_provider_configuration
from argus.rules import RuleSet

FIXTURES = Path(__file__).parent / "fixtures" / "markets"
CALENDAR_BODY = (FIXTURES / "economic-calendar.json").read_bytes()
EARNINGS_BODY = (FIXTURES / "earnings.json").read_bytes()
BEIJING = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 28, 5, 10, tzinfo=UTC)
AT = int(NOW.timestamp())


def at(text: str) -> int:
    """A moment by the clock of the reader."""
    return int(datetime.fromisoformat(text).replace(tzinfo=BEIJING).timestamp())


def line(title: str, when: str, *, country: str = "美国", grade: int = 4, kind: str = "FD", forecast: str = "", previous: str = "", unit: str = "%") -> dict[str, Any]:
    """A row as the calendar writes it."""
    return {"title": title, "country": country, "public_date": at(when), "importance": grade, "calendar_type": kind, "unit": unit,
            "actual": "", "forecast": forecast, "previous": previous}


def rows(*entries: dict[str, Any]) -> tuple[AgendaEntry, ...]:
    return read_calendar(json.dumps({"data": {"items": entries}}).encode())


def company(name: str, when: str, *, session: str = "", weight: int = 4, place: int = 0) -> AgendaEntry:
    return AgendaEntry(at(when), EARNINGS, f"{name}财报", name, weight=weight, place=place, session=session)


class Service:
    """Answers like the two calendars."""

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.refuse: dict[str, int] = {}
        self.calendar = CALENDAR_BODY

    def open(self, request: Any, timeout: float) -> BytesIO:
        self.requests.append(request)
        for word, status in self.refuse.items():
            if word in request.full_url:
                raise urllib.error.HTTPError(request.full_url, status, "", Message(), None)
        response = BytesIO(self.calendar if "macrodatas" in request.full_url else EARNINGS_BODY if "country=US" in request.full_url
                           else json.dumps({"data": {"fields": ["code"], "items": []}}).encode())
        response.headers = Message()  # type: ignore[attr-defined]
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
        titles = [entry.title for entry in read_calendar(CALENDAR_BODY)]
        self.assertLessEqual({"美国财政部拍卖440亿美元7年期国债", "美联储公布12月会议纪要", "中国官方制造业PMI", "跨年休市：A股1月1日至3日休市、港股、美日韩1月1日休市"}, set(titles))
        self.assertFalse([title for title in titles if "库存" in title or "Alexa" in title or "机器人开发者" in title or "MDC" in title], titles)
        kept = rows(
            line("11月CPI同比", "2027-01-13 21:30"), line("出口同比", "2027-01-01 08:00", country="韩国", grade=3), line("CPI同比", "2027-01-05 08:00", country="韩国"),
            line("11月零售库存环比", "2027-01-05 21:30", grade=2), line("特斯拉年度股东大会", "2027-01-06 05:00", kind="FE"),
            line("英伟达将参加瑞银活动", "2027-01-06 12:02", kind="FE", grade=3), line("小米发布会", "2027-01-06 19:00", kind="FE"),
            line("12月议息会议前，美联储静默期开始", "2027-01-06 00:00", kind="FE"))
        self.assertEqual(["美国11月CPI同比", "韩国CPI同比", "特斯拉年度股东大会"], [entry.title for entry in kept])
        for broken in (b'{"data":{"items":[]}}', b"[]", b"<html>"):
            with self.subTest(body=broken), self.assertRaises((ValueError, KeyError, TypeError)):
                read_calendar(broken)

    def test_only_the_largest_companies_report_here(self) -> None:
        entries = {entry.subject: entry for entry in read_earnings(EARNINGS_BODY)}
        self.assertLessEqual({"谷歌", "微软", "亚马逊", "苹果"}, set(entries))
        self.assertFalse({"英特尔", "辉瑞制药", "Coinbase"} & set(entries))
        self.assertEqual((at("2026-10-29 04:01"), ""), (entries["谷歌"].at, entries["谷歌"].session))
        self.assertEqual((at("2026-10-30 05:00"), "after"), (entries["亚马逊"].at, entries["亚马逊"].session), "the day is Beijing's, the close New York's")
        with self.assertRaises((KeyError, TypeError)):
            read_earnings(b'{"data": null}')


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
        self.assertEqual({CALENDAR, EARNINGS}, set(result.agenda))
        self.assertTrue(all(result.agenda.values()))
        calendar, america, hongkong = self.service.asked()
        self.assertIn(f"start={at('2026-12-28 00:00')}&end={AT + 8 * 86400}", calendar, "holidays stand at midnight")
        self.assertIn("country=US", america)
        self.assertIn("country=HK", hongkong)

    def test_the_calendars_are_asked_no_more_than_they_change(self) -> None:
        self.fetch()
        self.service.asked()
        self.assertTrue(self.fetch(NOW + timedelta(minutes=20)).not_modified)  # a restart
        self.assertEqual([], self.service.asked())
        self.assertEqual([CALENDAR], list(self.fetch(NOW + timedelta(hours=2)).agenda))
        self.assertEqual(1, len(self.service.asked()))
        self.fetch(NOW + timedelta(hours=24))
        self.assertEqual(3, len(self.service.asked()))

    def test_one_calendar_may_fail_and_is_asked_again(self) -> None:
        self.service.refuse = {"report/list": 503}
        result = self.fetch()
        self.assertEqual([CALENDAR], list(result.agenda))
        self.assertEqual(("财报日期暂时读不到",), result.warnings)
        self.service.refuse = {"macrodatas": 429}
        result = self.fetch(NOW + timedelta(hours=2))
        self.assertEqual([EARNINGS], list(result.agenda))
        self.assertEqual(("经济日历暂时读不到",), result.warnings)
        with self.assertRaises(FetchError) as caught:
            self.fetch(NOW + timedelta(hours=4))
        self.assertEqual(429, caught.exception.status)
        self.service.refuse, self.service.calendar = {}, b"<html>maintenance</html>"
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
        earnings = (company("微软", "2026-12-30 05:00", session="after"),)
        save_agenda(self.database, {CALENDAR: rows(line("12月CPI同比", "2026-12-29 21:30")), EARNINGS: earnings}, AT)
        self.assertEqual(["美国12月CPI同比", "微软财报"], [entry.title for entry in upcoming(self.database, AT, 72)])
        save_agenda(self.database, {CALENDAR: rows(line("12月PPI同比", "2026-12-29 21:30"))}, AT)
        self.assertEqual(["美国12月PPI同比", "微软财报"], [entry.title for entry in upcoming(self.database, AT, 72)])
        self.assertEqual(["美国12月PPI同比"], [entry.title for entry in upcoming(self.database, AT, 36)])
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
        result = FeedFetchResult((), None, None, agenda={CALENDAR: rows(line("12月CPI同比", "2026-12-29 21:30"))})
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
            line("1月9日当周首次申请失业救济人数(万人)", "2027-01-13 21:30", grade=3, forecast="18.9", previous="18.1", unit="万人"),
            line("12月CPI同比", "2027-01-13 21:30", forecast="3.4", previous="3.6"), line("12月核心CPI同比", "2027-01-13 21:30", forecast="3.1", previous="3.2"),
            line("GDP同比", "2027-01-13 21:30", country="英国", previous="1.1"))}, AT)
        self.assertEqual([
            "21:30 美国：12月CPI同比 预期 3.4%，前值 3.6%；12月核心CPI同比 预期 3.1%；1月9日当周首次申请失业救济人数 预期 18.9 万人", "21:30 英国：GDP同比 前值 1.1%"],
            self.lines("2027-01-13 20:00", "2027-01-14 20:00"))

    def test_the_time_is_said_as_a_reader_in_the_evening_says_it(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(
            *(line("CPI同比", when) for when in ("2027-01-27 21:30", "2027-01-28 03:00", "2027-01-28 09:30", "2027-01-29 21:30")),
            line("跨年休市", "2027-01-29 00:00", kind="FE")), EARNINGS: (company("苹果", "2027-01-28 05:00", session="after"), company("腾讯", "2027-01-28 12:00", session="day"))}, AT)
        self.assertEqual(["21:30 美国：CPI同比", "凌晨 03:00 美国：CPI同比", "凌晨美股收盘后 苹果公布财报", "明天 09:30 美国：CPI同比", "明天 腾讯公布财报", "周五 跨年休市",
                          "周五 21:30 美国：CPI同比"], self.lines("2027-01-27 20:00", "2027-01-30 20:00"))
        self.assertIn("今天 跨年休市", self.lines("2027-01-29 08:00", "2027-01-29 20:00"), "the morning still says it")
        self.assertIn("今天 跨年休市", self.lines("2027-01-29 15:00", "2027-01-29 20:00"), "and the afternoon")
        self.assertEqual(["周五 21:30 美国：CPI同比".replace("周五 ", "")], self.lines("2027-01-29 20:00", "2027-01-29 23:00"))

    def test_what_happens_at_eight_is_in_the_digest_of_eight(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(line("央行政策利率", "2027-02-04 20:00", country="英国", forecast="4.25")),
                                    EARNINGS: (company("摩根大通", "2027-02-04 21:00", session="before"),)}, AT)
        self.assertEqual(["20:00 英国：央行政策利率 预期 4.25%", "今天美股开盘前 摩根大通公布财报"],
                         agenda_lines(self.database, at("2027-02-04 20:00") + 7, at("2027-02-05 20:00"), BEIJING))

    def test_with_more_than_fits_the_weightiest_stay_in_their_order(self) -> None:
        save_agenda(self.database, {CALENDAR: rows(
            line("ISM非制造业指数", "2027-01-27 21:00", grade=3), line("JOLTS职位空缺", "2027-01-27 22:00", grade=3), line("CPI同比", "2027-01-27 23:00"),
            line("FOMC利率决策(上限)", "2027-01-28 03:00"))}, AT)
        self.assertEqual(["23:00 美国：CPI同比", "凌晨 03:00 美国：FOMC利率决策(上限)"], self.lines("2027-01-27 20:00", "2027-01-28 20:00", 2))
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
