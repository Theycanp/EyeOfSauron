"""The silent message at eight about what the night did to the markets."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from argus.attention import EventJudgement
from argus.models import Quote
from argus.market_brief import compose_brief, queue_market_brief

import test_attention as fixtures

ZONE = ZoneInfo("Asia/Shanghai")
MORNING = int(datetime(2026, 12, 23, 8, 5, tzinfo=ZONE).timestamp())  # a Wednesday


def row(symbol: str, name: str, price: float, percent: float, *, at: int = MORNING - 3 * 3600) -> dict[str, object]:
    return {"symbol": symbol, "name": name, "price": price, "change_percent": percent, "threshold": 3.0, "quoted_at": at, "fetched_at": MORNING}


QUOTES = [row("sh000001", "上证指数", 3554.0, -0.1, at=MORNING - 17 * 3600), row("usINX", "标普500", 6900.0, -0.6), row("usIXIC", "纳斯达克", 23456.0, -1.3),
          row("usNVDA", "英伟达", 141.8, -4.6), row("usAAPL", "苹果", 345.7, 0.9)]


class ComposeTests(fixtures.unittest.TestCase):
    def test_the_session_leads_and_only_giants_that_moved_are_named(self) -> None:
        title, text = compose_brief(QUOTES, [], ["21:30 美国 GDP"], now=MORNING, since=MORNING - 12 * 3600) or ("", "")
        self.assertEqual("隔夜美股：标普500 -0.6%，纳斯达克 -1.3%，英伟达 -4.6%", title)
        self.assertIn("23,456", text)
        self.assertNotIn("苹果", text)
        self.assertNotIn("上证", text, "yesterday's session was in the evening digest")
        self.assertTrue(text.endswith("今天要看\n· 21:30 美国 GDP"), text)

    def test_without_a_session_news_leads_and_an_empty_morning_is_silent(self) -> None:
        event = {"headline_zh": "日本央行意外加息", "reason_zh": "日元急升"}
        self.assertEqual(("市场早报：日本央行意外加息", "昨晚以来\n· 日本央行意外加息——日元急升"),
                         compose_brief([replace_time(item) for item in QUOTES], [event], [], now=MORNING, since=MORNING - 12 * 3600))
        self.assertIsNone(compose_brief([], [], [], now=MORNING, since=MORNING - 12 * 3600))


def replace_time(item: dict[str, object]) -> dict[str, object]:
    return {**item, "quoted_at": MORNING - 40 * 3600}


class QueueTests(fixtures.EngineFixture):
    def judged(self, title: str, headline: str, importance: int) -> str:
        self.arrive(title, "FT", at=MORNING - 5 * 3600)
        self.projector.project_pending(now=MORNING - 5 * 3600)
        key = str(self.database.connection.execute("SELECT e.event_key FROM events e JOIN event_reports r ON r.event_id=e.id WHERE r.title=?", (title,)).fetchone()[0])
        asyncio.run(self.engine.process_once(MORNING - 5 * 3600 + 60))
        self.database.attention.save_judgements({key: EventJudgement(importance, False, headline, "影响全球债市")}, counts={}, model="m", prompt_version=1,
                                                now=MORNING - 5 * 3600 + 60)
        return key

    def briefs(self) -> list[tuple[str, str, int]]:
        return [(str(item["title"]), str(item["message"]), int(item["priority"])) for item in self.database.list_alerts() if item["rule_id"] == "market.brief"]

    def test_grave_news_that_was_not_pushed_is_told_once_and_silently(self) -> None:
        self.judged("Treasury yields jump to 19-year high after weak bond auction", "美债收益率升至19年新高", 4)
        self.judged("Bank of Japan leaves interest rates unchanged as expected", "日经要闻一则", 3)
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING - 900), "too early")
        self.assertTrue(queue_market_brief(self.database, "eos-news", MORNING))
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING + 600))
        [(title, text, priority)] = self.briefs()
        self.assertEqual(("市场早报：美债收益率升至19年新高", 2), (title, priority))
        self.assertNotIn("日经", text)

    def quotes(self, at: int, percent: float, *, quoted: int | None = None) -> None:
        stamp = quoted or at - 60
        with self.database.unit_of_work():
            self.database.markets.record("market_quotes", [
                Quote("usINX", "标普500", 6900.0, percent, stamp, 3.5), Quote("usIXIC", "纳斯达克", 23456.0, percent, stamp, 4.5),
                Quote("US10Y", "10年期美债", 5.02, 12.0 if percent else 0.0, stamp, 16.0)], at)

    def watched(self) -> None:
        self.database.sync_source_runtime([("market_quotes", "quotes", True, 300)], {"market_quotes"}, config_revision=1, now=0)

    def test_the_session_is_told_as_it_closed(self) -> None:
        self.watched()
        close = int(datetime(2026, 12, 22, 16, 15, tzinfo=ZoneInfo("America/New_York")).timestamp())
        self.quotes(close - 3600, -0.2)
        self.assertFalse(queue_market_brief(self.database, "eos-news", close - 3600))
        self.quotes(close, -1.3)
        queue_market_brief(self.database, "eos-news", close)
        self.quotes(MORNING - 60, 0.0)  # bonds have begun a new day by now
        self.assertTrue(queue_market_brief(self.database, "eos-news", MORNING))
        [(title, text, _)] = self.briefs()
        self.assertEqual("隔夜美股：标普500 -1.3%，纳斯达克 -1.3%", title)
        self.assertIn("+12 基点", text)

    def test_after_a_night_off_it_waits_for_a_reading_instead_of_telling_the_evening(self) -> None:
        self.watched()
        self.judged("Treasury yields jump to 19-year high after weak bond auction", "美债收益率升至19年新高", 4)
        self.quotes(MORNING - 9 * 3600, 0.1)  # half an hour into trading, then EOS was off
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING))
        self.quotes(MORNING + 120, -1.3, quoted=MORNING - 3 * 3600)
        self.assertTrue(queue_market_brief(self.database, "eos-news", MORNING + 180))
        self.assertEqual("隔夜美股：标普500 -1.3%，纳斯达克 -1.3%", self.briefs()[0][0])

    def test_without_any_reading_the_news_goes_out_an_hour_later(self) -> None:
        self.watched()
        self.judged("Treasury yields jump to 19-year high after weak bond auction", "美债收益率升至19年新高", 4)
        self.quotes(MORNING - 9 * 3600, 0.1)
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING))
        self.assertTrue(queue_market_brief(self.database, "eos-news", MORNING + 3600))
        self.assertEqual("市场早报：美债收益率升至19年新高", self.briefs()[0][0])

    def test_what_a_digest_printed_is_not_repeated(self) -> None:
        key = self.judged("Treasury yields jump to 19-year high after weak bond auction", "美债收益率升至19年新高", 4)
        with patch.object(type(self.database.briefs), "printed", lambda *_, **__: {key: MORNING - 4 * 3600}):
            self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING))

    def test_the_owner_can_do_without_it_and_sunday_has_none(self) -> None:
        self.judged("Treasury yields jump to 19-year high after weak bond auction", "美债收益率升至19年新高", 4)
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING + 4 * 86400), "Sunday")
        settings, revision = self.database.attention.load_settings()
        self.database.attention.save_settings(replace(settings, market_brief=False), expected_revision=revision, actor="owner", now=MORNING)
        self.assertFalse(queue_market_brief(self.database, "eos-news", MORNING))


if __name__ == "__main__":
    fixtures.unittest.main()
