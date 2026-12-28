"""Market moves: read without a key, told only when they are unusual, and few at a time."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

from argus.attention import EventJudgement
from argus.config import ConfigError, _parse_rule, parse_source_config
from argus.database import Database
from argus.events import PersistedEvent
from argus.market_moves import Memory, gather, load_memory, market_context, priority, summary, title
from argus.market_watch import DEFAULT_WATCH, GROUP_NAMES, Reading, is_plausible, lookup, signed_change
from argus.models import Observation, Quote, SourceState
from argus.news_rollout import plan_audit
from argus.quotes import QuoteCollector, QuoteError, market_of, parse_watch, quote_group, quote_text, read_bond, read_quote
from argus.rules import RuleSet

BONDS = (Path(__file__).parent / "fixtures" / "markets" / "cnbc-quotes.json").read_text()
SHANGHAI = "1~上证指数~000001~{price}~3500.00~3548.47~1~0~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~~20261228103412~0~0~"
US = "200~标普500~.INX~7430.93~7378.44~7396.35~1~0~0~1~0~0~0~0~0~0~0~0~0~1~0~0~0~0~0~0~0~0~0~~2026-12-24 13:41:06~52.49~0.71~"
NOW = datetime(2026, 12, 28, 2, 35, tzinfo=UTC)
AT = int(NOW.timestamp())
HOUR = 3600


class Service:
    """Answers like the three quote services; ``prices`` holds what they say now."""

    def __init__(self) -> None:
        self.shanghai, self.coin, self.paths = 3500.0, 50000.0, []
        self.down: set[str] = set()
        self.yields: dict[str, str] = {}

    def open(self, request: Any, timeout: float) -> BytesIO:
        self.paths.append(request.full_url)
        if any(name in request.full_url for name in self.down):
            raise OSError("unreachable")
        if "coinbase" in request.full_url:
            body = json.dumps({"open": "50000", "last": str(self.coin)}).encode()
        elif "cnbc" in request.full_url:
            answer = json.loads(BONDS)
            for row in answer["FormattedQuoteResult"]["FormattedQuote"]:
                row["last"] = self.yields.get(row["symbol"], row["last"])
            body = json.dumps(answer).encode()
        else:
            body = (f'v_sh000001="{SHANGHAI.format(price=self.shanghai)}";\nv_usINX="{US}";\nv_hf_XAU="3602.33,-0.95,3602.33,3602.53,3643.07,'
                    f'3601.88,10:33:00,3636.76,3637.83,0,0,0,2026-12-28,伦敦金";').encode("gb18030")
        response = BytesIO(body)
        response.headers = Message()  # type: ignore[attr-defined]
        return response


class QuoteTests(unittest.TestCase):
    def setUp(self) -> None:
        plan, _ = plan_audit({})
        self.raw, self.rule = plan["sources"][-1], plan["rules"][0]
        self.source = parse_source_config(self.raw)
        self.service = Service()
        self.cursor: str | None = "{}"

    def read(self, now: datetime = NOW, *, first: bool = False):  # type: ignore[no-untyped-def]
        with patch("argus.quotes.datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            result = QuoteCollector(self.source, self.service).fetch(SourceState("q", not first, None, None, None, None, 0, False, None, self.cursor))
        self.cursor = result.cursor
        return result

    def database(self) -> Database:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(Path(directory.name) / "state.db")
        self.addCleanup(database.close)
        database.sync_source_runtime([(self.source.id, "quotes", True, 300)], {self.source.id}, config_revision=1, now=0)
        return database

    # --- reading -------------------------------------------------------------------
    def test_each_market_has_its_own_layout(self) -> None:
        self.assertEqual((3555.5, 3500.0), read_quote("sh000001", SHANGHAI.format(price=3555.5))[:2])
        price, before, at = read_quote("usINX", US)
        self.assertEqual((7430.93, 7378.44, datetime(2026, 12, 24, 18, 41, 6, tzinfo=UTC).timestamp()), (price, before, at))
        price, before, _ = read_quote("gzN225", "N225~日经225指数~2026-12-28 10:30:01~60009.54~-235.28~-0.39~AP~")
        self.assertAlmostEqual(-0.39, (price / before - 1) * 100, 2)
        self.assertEqual(3636.76, read_quote("hf_XAU", "3602.33,-0.95,1,1,1,1,10:33:00,3636.76,1,0,0,0,2026-12-28,x")[1])
        self.assertEqual(6.6808, read_quote("whUSDCNY", "310~美元人民币~USDCNY~6.6846~0~20261228103335~6.6808~6.6855~")[1])
        for body in ("", "1~x~y~0~0", SHANGHAI.format(price=0)):
            with self.assertRaises((ValueError, IndexError)):
                read_quote("sh000001", body)

    def test_bonds_carry_a_percent_sign_and_their_own_clock(self) -> None:
        rows = {row["symbol"]: row for row in json.loads(BONDS)["FormattedQuoteResult"]["FormattedQuote"]}
        self.assertEqual((5.02, 5.032, datetime(2026, 12, 28, 5, 8, 48, tzinfo=UTC).timestamp()), read_bond(rows["US10Y"]))
        self.assertEqual(datetime(2026, 12, 28, 5, 8, 43, tzinfo=UTC).timestamp(), read_bond(rows["JP10Y"])[2])
        # A bare date is the close of that day in New York.
        self.assertEqual((14.82, 14.82, datetime(2026, 12, 24, 21, 15, tzinfo=UTC).timestamp()), read_bond(rows[".VIX"]))
        with self.assertRaises(ValueError):
            read_bond({**rows["US10Y"], "last": "UNCH"})

    def test_the_source_in_production_reads_the_whole_list_as_it_is(self) -> None:
        self.assertEqual({}, self.raw["settings"])
        self.assertEqual((15, 262144), (self.source.request_timeout_seconds, self.source.max_response_bytes))
        self.assertEqual(DEFAULT_WATCH, QuoteCollector(self.source).watch)
        groups = {name: sum(item.group == key for item in DEFAULT_WATCH) for key, name in GROUP_NAMES.items()}
        self.assertEqual({"股指": 8, "巨头": 10, "国债收益率": 8, "汇率与商品": 6, "情绪": 1, "自选": 0}, groups)
        self.read()
        self.assertEqual(3, len(self.service.paths))
        self.assertIn("usNVDA", self.service.paths[0])
        self.assertIn("symbols=US2Y%7CUS10Y%7C", self.service.paths[1])

    def test_ordinary_days_are_stored_but_say_nothing(self) -> None:
        self.service.shanghai = 3570
        result = self.read()
        self.assertEqual((), result.observations)
        self.assertEqual(["上证", "标普500", "2年期美债", "10年期美债"], [item.name for item in result.quotes[:4]])
        self.assertEqual(2.0, result.quotes[0].change_percent)
        self.assertAlmostEqual(-1.2, result.quotes[3].change_percent)  # basis points
        self.assertIn("沪深300", result.warnings[0])
        self.assertIn(" 等 ", result.warnings[0])

    def test_each_service_may_fail_alone_but_not_all(self) -> None:
        for down, lost, kept in (("cnbc", "10年期美债", "sh000001"), ("gtimg", "上证", "US10Y"), ("coinbase", "比特币", "sh000001")):
            with self.subTest(down=down):
                self.service.down = {down}
                result = self.read()
                self.assertNotIn(lost, [item.name for item in result.quotes])
                self.assertIn(kept, [item.symbol for item in result.quotes])
                self.assertTrue(result.warnings)
        self.service.down = {"cnbc", "gtimg", "coinbase"}
        with self.assertRaises(QuoteError) as caught:
            self.read()
        self.assertTrue(caught.exception.retryable)

    def test_a_price_no_market_can_have_is_no_reading(self) -> None:
        for name, price, reference, plausible in (("sh000001", 35.5, 3550.0, False), ("usNVDA", 100.0, 141.0, True), ("usNVDA", 1.4, 141.0, False),
                                                  ("US10Y", 50.2, 5.02, False), ("US10Y", 5.6, 5.02, True), (".VIX", 82.0, 14.0, True)):
            with self.subTest(name=name, price=price):
                self.assertEqual(plausible, is_plausible(Reading(lookup(name), price, reference, AT)))

    def test_the_yuan_as_money_is_not_the_yuan_as_a_currency(self) -> None:
        words = re.compile(lookup("whUSDCNY").words, re.IGNORECASE | re.ASCII)
        for text, found in (("人民币汇率创逾一个月最大涨幅", True), ("离岸人民币跌破6.7", True), ("Yuan falls to weakest since March", True),
                            ("农业银行：拟向中国互联网投资基金出资50亿元人民币", False), ("BYD to invest 5 billion yuan in Hungary", False)):
            with self.subTest(text=text):
                self.assertEqual(found, words.search(text) is not None)

    def test_what_was_told_survives_a_reading_that_misses_it(self) -> None:
        self.service.yields = {"US10Y": "5.2%"}
        self.assertEqual(1, len(self.read().observations))
        self.service.down = {"cnbc"}
        self.read()
        self.service.down = set()
        self.assertEqual((), self.read(NOW + timedelta(hours=4)).observations)

    def test_own_symbols_extend_or_change_the_list(self) -> None:
        watch = parse_watch(["usNFLX|奈飞|10%", "sh000001|上证|2", "US10Y|十年美债|12"])
        self.assertEqual(len(DEFAULT_WATCH) + 1, len(watch))
        self.assertEqual(("上证", 2.0, "indices", "A股"), (watch[0].name, watch[0].threshold, watch[0].group, watch[0].market))
        self.assertEqual(("own", "美元"), (watch[-1].group, watch[-1].unit))
        self.assertEqual(1, Reading(next(item for item in watch if item.code == "US10Y"), 5.12, 5.0, AT).level)
        parse_source_config({**self.raw, "settings": {"watch": ["usNVDA|英伟达|8", "US5Y|5年期美债|20"]}})
        for entry in ("英伟达", "usNVDA|英伟达|", "usNVDA|英伟达|0", "https://x|y|3", "usNVDA||3"):
            with self.subTest(entry=entry), self.assertRaisesRegex(ConfigError, "代码\\|名称\\|幅度"):
                parse_source_config({**self.raw, "settings": {"watch": [entry]}})

    # --- telling -------------------------------------------------------------------
    def test_a_large_move_is_told_once_for_each_step(self) -> None:
        self.service.shanghai = 3500 * 0.96
        told, = self.read().observations
        self.assertEqual("上证指数跌 4.0%", told.title)
        self.assertEqual(4, told.attributes["notification_priority"])
        self.assertEqual((), self.read().observations)
        self.service.shanghai = 3500 * 0.975
        self.assertEqual((), self.read().observations)
        self.service.shanghai = 3500 * 0.96
        self.assertEqual((), self.read(NOW + timedelta(hours=2)).observations)
        self.service.shanghai = 3500 * 0.925
        worse, = self.read().observations
        self.assertEqual(5, worse.attributes["notification_priority"])
        self.service.shanghai = 3500 * 1.04
        self.assertEqual("上证指数涨 4.0%", self.read(NOW + timedelta(hours=4)).observations[0].title)

    def test_a_coin_without_sessions_is_not_told_again_at_midnight(self) -> None:
        self.service.coin = 44000
        self.assertEqual("比特币跌 12.0%", self.read().observations[0].title)
        self.assertEqual((), self.read(datetime(2026, 12, 28, 16, 5, tzinfo=UTC)).observations)
        self.service.coin = 49000
        self.read()
        self.service.coin = 45000
        self.assertEqual(1, len(self.read(datetime(2026, 12, 28, 16, 5, tzinfo=UTC)).observations))

    def test_the_first_look_and_old_prices_are_not_news(self) -> None:
        self.service.shanghai = 3300
        self.assertEqual((), self.read(first=True).observations)
        self.assertEqual((), self.read().observations)
        self.cursor = "{}"
        self.assertEqual((), self.read(datetime(2026, 12, 30, tzinfo=UTC)).observations)

    def test_the_cursor_of_the_released_version_still_loads(self) -> None:
        """v0.33 stored the told moves alone; the same fall must not be told twice after the upgrade."""
        self.cursor = '{"sh000001": [3500.0, -1.0], "BTC-USD": [-1.0, 1.0]}'
        self.service.shanghai = 3500 * 0.96
        self.assertEqual((), self.read().observations)
        self.assertEqual((3500.0, -1.0), load_memory(self.cursor).told["sh000001"])
        for broken in ("", "[]", "x", '{"told": 3}', '{"sh000001": ["a", 1]}'):
            with self.subTest(cursor=broken):
                self.assertEqual({}, load_memory(broken).told)

    def test_yields_move_in_basis_points(self) -> None:
        self.service.yields = {"US10Y": "5.18%"}
        self.assertEqual((), self.read().observations)  # 14.8 basis points
        self.service.yields = {"US10Y": "5.192%"}
        told, = self.read().observations
        self.assertEqual("美国10年期国债收益率升 16 个基点，至 5.19%", told.title)
        self.assertIn("10年期美债收益率 5.19%（升 16 个基点）", told.summary)

    def test_prices_are_kept_for_display_and_a_move_reaches_the_phone(self) -> None:
        database = self.database()
        rules = RuleSet.from_config((_parse_rule(self.rule, 0),), "eos")
        database.record_source_success(self.source.id, self.read(first=True), rules, AT, "eos")
        self.service.shanghai = 3500 * 0.925
        result = self.read()
        annotated = replace(result, observations=tuple(replace(item, attributes={**item.attributes, "source_kind": "quotes"}) for item in result.observations))
        self.assertEqual(1, database.record_source_success(self.source.id, annotated, rules, AT + 300, "eos").queued_alerts)
        latest = database.markets.latest()
        self.assertEqual(["sh000001", "usINX", "US2Y", "US10Y"], [item["symbol"] for item in latest[:4]])
        self.assertEqual(["sh000001"], [item["symbol"] for item in latest if item["unusual"]])
        alert = database.list_alerts()[0]
        # The message speaks for itself: no name of a rule before it, no source below it.
        self.assertEqual("上证指数跌 7.5%", alert["title"])
        self.assertEqual("news", alert["notification_category"])
        stored = database.connection.execute("SELECT priority,message FROM alerts").fetchone()
        self.assertEqual(5, stored["priority"])
        self.assertEqual("上证指数 3,238（跌 7.5%）。\n其他：10年期美债 5.02%（-1 基点），美元指数 106.3（+0.2%）。", stored["message"])

    def test_a_service_that_fails_once_does_not_take_its_prices_with_it(self) -> None:
        database = self.database()
        rules = RuleSet.from_config((), "eos")
        database.record_source_success(self.source.id, self.read(first=True), rules, AT, "eos")
        self.service.down = {"gtimg"}
        database.record_source_success(self.source.id, self.read(), rules, AT + 300, "eos")
        found = {item["symbol"]: item["fetched_at"] for item in database.markets.latest()}
        self.assertEqual((AT, AT + 300), (found["sh000001"], found["US10Y"]))
        database.record_source_success(self.source.id, self.read(), rules, AT + 90000, "eos")
        self.assertNotIn("sh000001", [item["symbol"] for item in database.markets.latest()], "nobody has read it for a day")

    # --- for other pages -------------------------------------------------------------
    def test_a_stored_price_can_be_written_grouped_and_placed(self) -> None:
        def row(code: str, price: float, change: float) -> dict[str, Any]:
            return {"symbol": code, "name": lookup(code).label, "price": price, "change_percent": change}

        self.assertEqual("纳斯达克 23,456（-1.3%）", quote_text(row("usIXIC", 23456.2, -1.31)))
        self.assertEqual("10年期美债 5.02%（+16 基点）", quote_text(row("US10Y", 5.02, 16.0)))
        self.assertEqual("恐慌指数 14.8", quote_text(row(".VIX", 14.82, -3.0)))
        self.assertEqual("美元兑人民币 6.68（0.0%）", quote_text(row("whUSDCNY", 6.6844, 0.04)))
        self.assertEqual("0 基点", signed_change("US10Y", -0.4))
        self.assertEqual(["indices", "giants", "yields", "rates", "mood", "own"],
                         [quote_group(code) for code in ("usINX", "r_hk00700", "JP30Y", "BTC-USD", ".VIX", "usNFLX")])
        self.assertEqual(
            {"cn": ["sh000001", "sh000300", "CN10Y"], "hk": ["r_hkHSI", "r_hkHSTECH", "r_hk00700", "r_hk09988"], "jp": ["gzN225", "JP10Y", "JP30Y"],
             "eu": ["DE10Y", "UK10Y"], "global": ["gzKS11", "whUSDCNY", "whUSDJPY", ".DXY", "hf_OIL", "hf_XAU", "BTC-USD"]},
            {market: [item.code for item in DEFAULT_WATCH if market_of(item.code) == market] for market in ("cn", "hk", "jp", "eu", "global")})
        self.assertEqual("us", market_of("usNFLX"))


def reading(code: str, change: float, *, at: int = AT, before: float = 100.0) -> Reading:
    """An instrument that moved by so many percent, or basis points."""
    item = lookup(code)
    return Reading(item, before + change / 100 if item.group == "yields" else before * (1 + change / 100), before, at)


class GatherTests(unittest.TestCase):
    """A crash is one or two messages, not ten."""

    def told(self, memory: Memory, now: int, *moves: tuple[str, float]) -> tuple[list[str], Memory]:
        found, memory = gather([reading(code, change, at=now) for code, change in moves], memory, now)
        return [item.item.code for item in found], memory

    def test_later_crossings_wait_an_hour_and_go_out_together(self) -> None:
        first, memory = self.told(Memory(), AT, ("usNVDA", -10.5))
        self.assertEqual(["usNVDA"], first)
        held, memory = self.told(memory, AT + 600, ("usNVDA", -10.5), ("usAAPL", -7))
        self.assertEqual([], held)
        held, memory = self.told(memory, AT + 1800, ("usNVDA", -10.5), ("usAAPL", -7), ("usTSM", -9.2))
        self.assertEqual([], held)
        self.assertEqual([], self.told(memory, AT + HOUR - 60, ("usNVDA", -10.5), ("usAAPL", -7), ("usTSM", -9.2))[0])
        together, memory = self.told(memory, AT + HOUR, ("usNVDA", -10.5), ("usAAPL", -7), ("usTSM", -9.2))
        self.assertEqual(["usAAPL", "usTSM"], together)
        # The hour begins again with every message.
        self.assertEqual([], self.told(memory, AT + 2 * HOUR - 60, ("usNVDA", -10.5), ("usAAPL", -7), ("usTSM", -9.2), ("usMSFT", -7))[0])
        self.assertEqual(["usMSFT"], self.told(memory, AT + 2 * HOUR, ("usNVDA", -10.5), ("usAAPL", -7), ("usTSM", -9.2), ("usMSFT", -7))[0])

    def test_a_move_that_is_gone_when_the_hour_is_over_is_not_told(self) -> None:
        _, memory = self.told(Memory(), AT, ("usNVDA", -10.5))
        _, memory = self.told(memory, AT + 600, ("usAAPL", -7))
        self.assertEqual([], self.told(memory, AT + 3600, ("usAAPL", -5))[0])
        self.assertEqual(["usAAPL"], self.told(memory, AT + 3900, ("usAAPL", -7))[0])

    def test_twice_the_threshold_breaks_through_once(self) -> None:
        _, memory = self.told(Memory(), AT, ("usINX", -3.6))
        doubled, memory = self.told(memory, AT + 300, ("usINX", -3.6), ("usNVDA", -20))
        self.assertEqual(["usNVDA"], doubled)
        another, memory = self.told(memory, AT + 600, ("usINX", -3.6), ("usNVDA", -20), ("usTSLA", -24))
        self.assertEqual([], another)  # one more company says nothing new
        index, memory = self.told(memory, AT + 900, ("usINX", -7), ("usNVDA", -20), ("usTSLA", -24))
        self.assertEqual(["usINX", "usTSLA"], index)

    def test_the_index_of_another_market_breaks_through(self) -> None:
        _, memory = self.told(Memory(), AT, ("gzN225", -4.6))
        seoul, memory = self.told(memory, AT + 300, ("gzN225", -4.6), ("gzKS11", -5), ("JP10Y", -9))
        self.assertEqual(["gzKS11", "JP10Y"], seoul)
        self.assertEqual([], self.told(memory, AT + 600, ("gzN225", -4.6), ("gzKS11", -5), ("whUSDJPY", -3))[0])
        self.assertEqual(["r_hkHSI"], self.told(memory, AT + 600, ("gzN225", -4.6), ("gzKS11", -5), ("r_hkHSI", -5))[0])

    def test_a_company_that_was_told_does_not_name_its_market(self) -> None:
        _, memory = self.told(Memory(), AT, ("usNVDA", -10.5))
        self.assertEqual(["usINX"], self.told(memory, AT + 300, ("usNVDA", -10.5), ("usINX", -3.6))[0])

    def test_what_repeats_the_index_joins_a_message_but_makes_none(self) -> None:
        _, memory = self.told(Memory(), AT, ("usINX", -3.6), ("US10Y", 17))
        later = AT + 5 * HOUR
        echoes = (("usINX", -3.6), ("US10Y", 17), ("usIXIC", -4.6), ("usAAPL", -7), (".VIX", 0), ("US30Y", 16))
        self.assertEqual([], self.told(memory, later, *echoes)[0])
        # The other direction, a doubled fall and another country are news; the echoes come along.
        self.assertEqual(["usIXIC", "US30Y", "usTSLA", "usAAPL"], self.told(memory, later, *echoes, ("usTSLA", 13))[0])
        self.assertEqual("usIXIC", self.told(memory, later, ("usINX", -3.6), ("usIXIC", -9))[0][0])
        self.assertEqual(["DE10Y"], self.told(memory, later, ("US10Y", 17), ("DE10Y", 17))[0])

    def test_a_market_that_closed_does_not_come_along_hours_later(self) -> None:
        _, memory = self.told(Memory(), AT, ("usINX", -3.6))
        now = AT + 5 * HOUR
        found, _ = gather([reading("usINX", -3.6), reading("usAAPL", -7), reading("gzN225", -5, at=now)], memory, now)
        self.assertEqual(["gzN225"], [item.item.code for item in found])

    def test_a_grave_message_quiets_the_next_hour_only(self) -> None:
        _, memory = self.told(Memory(), AT, ("sh000300", -8))
        self.assertEqual([], self.told(memory, AT + 600, ("sh000300", -8), ("usNVDA", -21))[0])
        told, memory = self.told(memory, AT + HOUR, ("sh000300", -8), ("usNVDA", -10.5))
        self.assertEqual((["usNVDA"], 1), (told, memory.gravity))
        self.assertEqual(memory, load_memory(memory.dump()))

    def test_fear_is_told_at_its_marks_and_once_in_a_session(self) -> None:
        def vix(price: float, before: float, memory: Memory, now: int) -> tuple[list[Reading], Memory]:
            return gather([Reading(lookup(".VIX"), price, before, now)], memory, now)

        self.assertEqual([], vix(29.9, 22, Memory(), AT)[0])
        self.assertEqual([], vix(33, 31, Memory(), AT)[0])  # it closed above the mark already
        found, memory = vix(31.2, 22.1, Memory(), AT)
        self.assertEqual("恐慌指数升破 30，现为 31.2", title(found))
        self.assertEqual(4, priority(found))
        self.assertIn("恐慌指数 31.2（上次收盘 22.1）", summary(found, found, AT))
        _, memory = vix(20, 22.1, memory, AT + 3 * HOUR)
        self.assertEqual([], vix(31, 22.1, memory, AT + 5 * HOUR)[0])
        found, memory = vix(41, 22.1, memory, AT + 5 * HOUR)
        self.assertEqual(("恐慌指数升破 40，现为 41.0", 5), (title(found), priority(found)))

    def test_the_title_names_indices_first_then_yields_giants_and_the_rest(self) -> None:
        moves = [reading(code, change) for code, change in (("hf_XAU", 4), ("usNVDA", -10.1), ("US10Y", -20), ("usIXIC", -4.6), ("usINX", -4))]
        found, _ = gather(moves, Memory(), AT)
        self.assertEqual(["usINX", "usIXIC", "US10Y", "usNVDA", "hf_XAU"], [item.item.code for item in found])
        self.assertEqual("标普500跌 4.0%，纳斯达克跌 4.6%，10年期美债收益率降 20 个基点 等 5 项", title(found))
        self.assertEqual("纳斯达克跌 4.6%，英伟达跌 10.1%", title(gather([moves[1], moves[3]], Memory(), AT)[0]))

    def test_three_indices_at_once_are_grave(self) -> None:
        falls = [reading("r_hkHSI", -5), reading("gzN225", -5), reading("gzKS11", -5)]
        self.assertEqual((4, 5), (priority(falls[:2]), priority(falls)))
        self.assertEqual((5, 4), (priority([reading("usINX", -7)]), priority([reading("usNVDA", -25)])))

    def test_the_rest_of_the_picture_is_one_line_of_this_day(self) -> None:
        now = AT
        moves = [reading("usNVDA", -10.1, before=150.0), reading("r_hk00700", -9.5, before=400.0)]
        others = [reading("usIXIC", -2.12), reading("r_hkHSI", -1), reading("gzN225", 1, at=now - 90000), reading("usAAPL", -1),
                  Reading(lookup("US10Y"), 4.98, 5.02, now), Reading(lookup(".VIX"), 24.31, 18, now), Reading(lookup(".DXY"), 106.3, 106.3, now)]
        first, second = summary(moves, [*moves, *others], now).split("\n")
        self.assertEqual("英伟达 134.8 美元（跌 10.1%）；腾讯 362.0 港元（跌 9.5%）。", first)
        self.assertEqual("其他：纳斯达克 -2.1%，恒指 -1.0%；10年期美债 4.98%（-4 基点），恐慌指数 24.3，美元指数 106.3（0.0%）。", second)


class MarketContextTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(Path(directory.name) / "state.db")
        self.addCleanup(self.database.close)

    def event(self, key: str, headline: str, *, importance: int = 3, topic: str = "economy", age: int = HOUR, chinese: str = "") -> None:
        self.database.save_event(PersistedEvent(
            key, key, headline, "", float(importance), importance, 3, 3, 0.8, AT - age, AT - age, topics=(topic,), created_at=AT - age, updated_at=AT - age))
        if chinese:
            self.database.attention.save_judgements(
                {key: EventJudgement(importance, False, chinese, "")}, counts={key: (1, 1, 50.0)}, model="test", prompt_version=1, now=AT)

    def move(self, *codes: str) -> str:
        observation = Observation("market_quotes", "市场行情", "market_quotes", "move", NOW, "标题", "第一行。\n第二行。", "", attributes={
            "symbols": list(codes), "names": [lookup(code).name for code in codes]})
        return market_context(self.database, observation, AT).summary

    def test_headlines_that_name_what_moved_stand_below(self) -> None:
        self.event("chip", "Nvidia delays its next chip", chinese="英伟达推迟下一代芯片", topic="technology")
        self.event("rain", "Amazon rainforest burns", importance=5)
        self.event("rates", "Fed raises rates", importance=5, chinese="美联储加息 25 个基点")
        self.assertEqual("第一行。\n第二行。\n同时段的新闻：英伟达推迟下一代芯片", self.move("usNVDA"))
        self.assertEqual("第一行。\n第二行。", self.move("usAMZN"))

    def test_indices_and_yields_stand_beside_the_weightiest_economic_news(self) -> None:
        self.event("small", "A bank opens a branch", importance=2)
        self.event("war", "Missiles hit a capital", importance=5, topic="conflict")
        self.event("jobs", "Payrolls fall sharply", importance=4, chinese="美国非农就业意外减少")
        self.event("rates", "Fed raises rates", importance=5)
        self.event("old", "Default of a large country", importance=5, age=13 * HOUR)
        self.event("chip", "Meta发布新芯片", importance=3, topic="technology")
        self.assertIn("\n同时段的新闻：Fed raises rates；美国非农就业意外减少", self.move("usINX"))
        # Two at most, and the one that names a company that moved comes first.
        self.assertTrue(self.move("US10Y", "usMETA").endswith("同时段的新闻：Meta发布新芯片；Fed raises rates"))

    def test_without_news_nothing_is_claimed(self) -> None:
        self.assertEqual("第一行。\n第二行。", self.move("usINX"))
        self.event("rates", "Fed raises rates", importance=5)
        self.assertNotIn("原因", self.move("usINX"))


class ServiceContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_message_on_the_phone_carries_the_news_beside_the_move(self) -> None:
        from argus.models import FeedFetchResult
        from argus.service import ArgusService
        from helpers import production_config
        with tempfile.TemporaryDirectory() as directory:
            plan, _ = plan_audit({})
            source = parse_source_config(plan["sources"][-1])
            config = replace(production_config(Path(directory)), sources=(source,))
            database = Database(config.service.database_path)
            self.addCleanup(database.close)
            now = int(datetime.now(UTC).timestamp())
            database.save_event(PersistedEvent(
                "rates", "rates", "Fed raises rates", "", 5.0, 5, 3, 3, 0.8, now, now, topics=("economy",), created_at=now, updated_at=now))
            moved = Reading(lookup("usINX"), 96.0, 100.0, now)

            class Collector:
                result = FeedFetchResult((), None, None, quotes=(Quote("usINX", "标普500", 96.0, -4.0, now, 3.5),))

                def fetch(self, state: SourceState) -> FeedFetchResult:
                    return self.result

            collector = Collector()
            service = ArgusService(config, database, {source.id: collector}, RuleSet.from_config((_parse_rule(plan["rules"][0], 0),), "eos"), None)
            self.assertTrue(await service.poll_source_once(source.id))
            observation = QuoteCollector(source)._observation([moved], [moved], datetime.now(UTC))
            collector.result = replace(collector.result, observations=(observation,))
            self.assertTrue(await service.poll_source_once(source.id))
            message = database.connection.execute("SELECT message FROM alerts").fetchone()[0]
            self.assertTrue(message.endswith("同时段的新闻：Fed raises rates"), message)
            # A fault in looking for news must not cost the message itself.
            collector.result = replace(collector.result, observations=(replace(observation, external_id="next", attributes={
                **observation.attributes, "incident_key": "next"}),))
            with patch("argus.service.market_context", side_effect=RuntimeError), self.assertLogs("argus", "ERROR"):
                self.assertTrue(await service.poll_source_once(source.id))
            self.assertEqual(2, database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
