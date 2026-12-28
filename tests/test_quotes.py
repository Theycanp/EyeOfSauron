"""Market moves: read without a key, told only when they are unusual."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

from argus.config import ConfigError, _parse_rule, parse_source_config
from argus.database import Database
from argus.models import SourceState
from argus.news_rollout import plan_audit
from argus.quotes import DEFAULT_WATCH, QuoteCollector, QuoteError, parse_watch, read_quote
from argus.rules import RuleSet

SHANGHAI = "1~上证指数~000001~{price}~3500.00~3548.47~1~0~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~0.00~0~~20261228103412~0~0~"
US = "200~标普500~.INX~7430.93~7378.44~7396.35~1~0~0~1~0~0~0~0~0~0~0~0~0~1~0~0~0~0~0~0~0~0~0~~2026-12-24 13:41:06~52.49~0.71~"
NOW = datetime(2026, 12, 28, 2, 35, tzinfo=UTC)


class Service:
    """Answers like the two quote services; ``prices`` holds what they say now."""

    def __init__(self) -> None:
        self.shanghai, self.coin, self.paths = 3500.0, 50000.0, []
        self.coin_down = False

    def open(self, request: Any, timeout: float) -> BytesIO:
        self.paths.append(request.full_url)
        if "coinbase" in request.full_url:
            if self.coin_down:
                raise OSError("unreachable")
            body = json.dumps({"open": "50000", "last": str(self.coin)}).encode()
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

    def test_ordinary_days_are_stored_but_say_nothing(self) -> None:
        self.service.shanghai = 3570
        result = self.read()
        self.assertEqual((), result.observations)
        self.assertEqual(["上证指数", "标普500", "黄金", "比特币"], [item.name for item in result.quotes])
        self.assertEqual(2.0, result.quotes[0].change_percent)
        self.assertIn("沪深300", result.warnings[0])
        self.assertEqual(2, len(self.service.paths))

    def test_a_large_move_is_told_once_for_each_step(self) -> None:
        self.service.shanghai = 3500 * 0.965
        told, = self.read().observations
        self.assertEqual("上证指数跌 3.5%", told.title)
        self.assertIn("标普500 +0.7%", told.summary)
        self.assertEqual((), self.read().observations)
        self.service.shanghai = 3500 * 0.975
        self.assertEqual((), self.read().observations)
        self.service.shanghai = 3500 * 0.965
        self.assertEqual((), self.read().observations)
        self.service.shanghai = 3500 * 0.93
        worse, = self.read().observations
        self.assertEqual(5, worse.importance)
        self.service.shanghai = 3500 * 1.035
        self.assertEqual("上证指数涨 3.5%", self.read().observations[0].title)

    def test_a_coin_without_sessions_is_not_told_again_at_midnight(self) -> None:
        self.service.coin = 44000
        self.assertEqual("比特币跌 12.0%", self.read().observations[0].title)
        self.assertEqual((), self.read(datetime(2026, 12, 28, 16, 5, tzinfo=UTC)).observations)
        self.service.coin = 49000
        self.read()
        self.service.coin = 45000
        self.assertEqual(1, len(self.read().observations))

    def test_the_first_look_and_old_prices_are_not_news(self) -> None:
        self.service.shanghai = 3300
        self.assertEqual((), self.read(first=True).observations)
        self.assertEqual((), self.read().observations)
        self.cursor = "{}"
        self.assertEqual((), self.read(datetime(2026, 12, 30, tzinfo=UTC)).observations)

    def test_one_service_may_fail_but_not_both(self) -> None:
        self.service.coin_down = True
        self.assertIn("比特币", self.read().warnings[0])
        with patch.object(self.service, "open", side_effect=OSError), self.assertRaises(QuoteError):
            self.read()

    def test_own_symbols_extend_or_change_the_list(self) -> None:
        watch = parse_watch(["usNVDA|英伟达|8%", "sh000001|上证|2"])
        self.assertEqual(len(DEFAULT_WATCH) + 1, len(watch))
        self.assertEqual(("上证", 2.0), (watch[0].name, watch[0].threshold))
        parse_source_config({**self.raw, "settings": {"watch": ["usNVDA|英伟达|8"]}})
        for entry in ("英伟达", "usNVDA|英伟达|", "usNVDA|英伟达|0", "https://x|y|3", "usNVDA||3"):
            with self.subTest(entry=entry), self.assertRaisesRegex(ConfigError, "代码\\|名称\\|幅度"):
                parse_source_config({**self.raw, "settings": {"watch": [entry]}})

    def test_prices_are_kept_for_display_and_a_move_reaches_the_phone(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(Path(directory.name) / "state.db")
        self.addCleanup(database.close)
        database.sync_source_runtime([(self.source.id, "quotes", True, 300)], {self.source.id}, config_revision=1, now=0)
        rules = RuleSet.from_config((_parse_rule(self.rule, 0),), "eos")
        now = int(NOW.timestamp())
        database.record_source_success(self.source.id, self.read(first=True), rules, now, "eos")
        self.service.shanghai = 3300
        result = self.read()
        annotated = replace(result, observations=tuple(replace(item, attributes={**item.attributes, "source_kind": "quotes"}) for item in result.observations))
        self.assertEqual(1, database.record_source_success(self.source.id, annotated, rules, now + 300, "eos").queued_alerts)
        latest = database.markets.latest()
        self.assertEqual(["sh000001", "usINX", "hf_XAU", "BTC-USD"], [item["symbol"] for item in latest])
        self.assertEqual([True, False, False, False], [item["unusual"] for item in latest])
        alert = database.list_alerts()[0]
        self.assertEqual("市场大幅波动：上证指数跌 5.7%", alert["title"])
        self.assertEqual("news", alert["notification_category"])


if __name__ == "__main__":
    unittest.main()
