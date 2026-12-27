"""Collection details that decide whether news arrives in time."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argus.analysis import analyze_observation
from argus.attention import AttentionReport, AttentionSettings, decide_attention
from argus.config import parse_source_config
from argus.database import Database
from argus.models import FeedFetchResult, Observation, SourceState
from argus.news_assessment import (
    ReportSignal, assess_news, corroboration_points, event_salience, independent_voices, technology_subject,
)
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.news_text import extract_features, normalize_text
from argus.news_rollout import COVERAGE_FASTER, COVERAGE_RETIRED, COVERAGE_SELECTION, plan_coverage
from argus.official_list import OfficialListCollector
from argus.regions import region_of_countries
from argus.rss import FeedError, RssCollector, parse_feed
from argus.rules import RuleSet
from argus.service import ArgusService, first_seen_time

from helpers import production_config

NOW = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)


def source(entry: str, feed: str):  # type: ignore[no-untyped-def]
    return parse_source_config(NEWS_SOURCE_CATALOG.source_template(entry, feed, f"{entry}_{feed}", enabled=True, user_confirmed=True))


class OfficialDateTests(unittest.TestCase):
    def published(self, entry: str, page: str):  # type: ignore[no-untyped-def]
        return {item.title: (item.published_at, bool(item.attributes.get("published_date_only")))
                for item in OfficialListCollector(source(entry, "announcements")).parse_payload(page.encode())}

    def test_address_stamp_time_element_and_text_beside_the_link(self) -> None:
        self.assertEqual({"货币政策委员会召开例会": (datetime(2026, 12, 25, 10, 3, 21, tzinfo=UTC), False)}, self.published(
            "china_pboc", '<a href="/goutongjiaoliu/113456/113469/2026122518032163180/index.html">货币政策委员会召开例会</a><span>2026-12-25</span>'))
        self.assertEqual({"公布外汇市场交易数据": (datetime(2026, 12, 24, 16, tzinfo=UTC), True)}, self.published(
            "china_safe", '<dt><a href="/safe/2026/1225/28300.html">公布外汇市场交易数据</a></dt><dd>2026-12-25</dd>'))
        self.assertEqual({"Treasury Issues Final Rule": (datetime(2026, 12, 23, 18, 30, tzinfo=UTC), False)}, self.published(
            "us_treasury", '<time datetime=2026-12-23T18:30:00Z>December 23</time><h3><a href=/news/press-releases/sb0721/>Treasury Issues Final Rule</a></h3>'))
        self.assertEqual({"Sanctions on Shipping Network": (datetime(2026, 12, 24, 15, tzinfo=UTC), False)}, self.published(
            "us_treasury", '<time datetime="2026-12-24T15:00:00Z"></time><span><a href="/news/press-releases/statements-remarks">Statements and Remarks</a></span>'
            '<h3><a href="/news/press-releases/sb0722/" title="Sanctions on\x01Shipping Network">x</a></h3>'))
        self.assertEqual({"Call with Foreign Minister": (datetime(2026, 12, 24, 5, tzinfo=UTC), True)}, self.published(
            "us_state_department", '<a href="https://www.state.gov/releases/2026/12/call/">Call with Foreign Minister</a><span>December 24, 2026</span>'))

    def test_a_day_without_a_time_counts_from_first_sight(self) -> None:
        midnight = datetime(2026, 12, 27, 16, 0, tzinfo=UTC)  # 28 December in Beijing
        self.assertEqual(NOW, first_seen_time(midnight, NOW))
        self.assertEqual(midnight + timedelta(days=1, seconds=-1), first_seen_time(midnight, NOW + timedelta(days=3)))
        self.assertEqual(NOW, first_seen_time(NOW + timedelta(hours=5), NOW))


class FeedTests(unittest.TestCase):
    def feed(self, *dates: str, tag: str = "pubDate") -> bytes:
        items = "".join(f"<item><title>Notice {index}</title><guid>{index}</guid><{tag}>{date}</{tag}></item>" for index, date in enumerate(dates))
        return (f'<rss xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:a10="http://www.w3.org/2005/Atom"><channel>{items}</channel></rss>').encode()

    def test_one_fixed_clock_time_is_not_a_time(self) -> None:
        config = source("al_jazeera", "all")
        fixed = parse_feed(self.feed(*(f"2026-12-{day}T12:00:00Z" for day in (20, 21, 22, 23, 23, 24))), config)
        self.assertTrue(all(item.attributes.get("published_date_only") for item in fixed))
        real = parse_feed(self.feed(*(f"2026-12-{day}T1{day % 5}:0{day % 7}:00Z" for day in (20, 21, 22, 23, 24, 25))), config)
        self.assertFalse(any(item.attributes.get("published_date_only") for item in real))

    def test_fixed_time_survives_summer_time_and_one_exception(self) -> None:
        dates = [f"2026-10-{day}T00:00:00-04:00" for day in range(20, 28)] + [f"2026-11-0{day}T00:00:00-05:00" for day in range(2, 8)]
        config = source("al_jazeera", "all")
        self.assertTrue(all(item.attributes.get("published_date_only") for item in parse_feed(self.feed(*dates), config)))
        self.assertTrue(any(item.attributes.get("published_date_only") for item in parse_feed(self.feed(*dates, "2026-11-08T13:22:10-05:00"), config)))

    def test_namespaced_dates_are_read(self) -> None:
        for tag in ("dc:date", "a10:updated"):
            item, = parse_feed(self.feed("2026-12-24T08:55:00+01:00", tag=tag), source("al_jazeera", "all"))
            self.assertEqual((datetime(2026, 12, 24, 7, 55, tzinfo=UTC), False), (item.published_at, item.attributes["published_at_inferred"]))

    def test_unchanged_feed_is_trusted_only_while_its_newest_item_is_recent(self) -> None:
        config = source("al_jazeera", "all")
        headers: list[dict[str, str]] = []

        class Opener:
            def open(self, request, timeout):  # type: ignore[no-untyped-def]
                import io
                import urllib.error
                from email.message import Message
                headers.append({name.lower(): value for name, value in request.header_items()})
                raise urllib.error.HTTPError(request.full_url, 304, "", Message(), io.BytesIO())

        collector = RssCollector(config, Opener(), lambda *args, **kwargs: [(0, 0, 0, "", ("1.1.1.1", 443))])
        now = int(datetime.now(UTC).timestamp())
        state = SourceState("x", True, '"tag"', None, None, None, 0, False, None, cursor=str(now - 3600))
        result = collector.fetch(state)
        self.assertEqual((True, state.cursor, '"tag"'), (result.not_modified, result.cursor, headers[0]["if-none-match"]))
        with self.assertRaisesRegex(FeedError, "stale"):
            collector.fetch(replace(state, cursor=str(now - 9 * 86400)))
        with self.assertRaises(FeedError):
            collector.fetch(replace(state, cursor=None))
        self.assertNotIn("if-none-match", headers[2])

    def test_only_serious_disaster_alerts_are_kept(self) -> None:
        body = ("<rss><channel>" + "".join(f"<item><title>{level} earthquake in X</title><guid>{level}</guid><pubDate>2026-12-27T01:0{index}:00Z</pubDate></item>"
                                          for index, level in enumerate(("Green", "Orange", "Red"))) + "</channel></rss>").encode()
        self.assertEqual(["Orange earthquake in X", "Red earthquake in X"], [item.title for item in parse_feed(body, source("gdacs", "alerts"))])


class FirstPollTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.config = production_config(Path(self.temp.name))
        self.database = Database(self.config.service.database_path)

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def ingest(self, title: str, identifier: str, **attributes: object) -> None:
        item = Observation(source_id="new", publisher="BBC", dedupe_scope="bbc", external_id=identifier, published_at=NOW, title=title, summary="",
                           url="https://x.test/", attributes={"source_kind": "rss", "source_tier": "secondary", **attributes})
        self.database.record_source_success("new", FeedFetchResult((item,), None, None), RuleSet(()), int(NOW.timestamp()) + 60, "eos-news")

    def test_what_a_new_source_already_carried_is_never_pushed(self) -> None:
        title = "Bank of Japan raises rates to 31-year high"
        self.ingest(title, "1")
        self.ingest(f"{title}, yen jumps", "2")
        from argus.event_pool import EventPoolProjector
        projector = EventPoolProjector(self.database)
        projector.project_pending(now=int(NOW.timestamp()) + 60)
        reports = [report for (key,) in self.database.connection.execute("SELECT event_key FROM events")
                   for report in self.database.attention.list_attention_reports(key, since=0)]
        self.assertEqual({title: False, f"{title}, yen jumps": True}, {report.title: report.notifiable for report in reports})

    def test_undated_items_of_the_first_poll_stay_out_of_the_day(self) -> None:
        self.ingest("Japan automakers log record China investment deficit", "1", published_at_inferred=True)
        self.ingest("Chip maker Rapidus wins $5bn order from IBM", "2", published_at_inferred=True)
        rows = dict(self.database.connection.execute("SELECT external_id,handling FROM observations").fetchall())
        self.assertEqual("archive", rows["1"])
        self.assertNotEqual("archive", rows["2"])

    def test_later_analysis_keeps_collection_facts(self) -> None:
        self.ingest("Bank of Japan raises rates to 31-year high", "1")
        with self.database.unit_of_work():
            self.database.attention.add_rule_hint(1, "global_breaking")
        work, = self.database.claim_analysis_observations(int(NOW.timestamp()) + 90, limit=5, lease_seconds=60)
        self.database.save_analysis_result(1, work.lease_token, analyze_observation(work.observation), (), processing_state="analyzed", now=int(NOW.timestamp()) + 91)
        stored = json.loads(self.database.connection.execute("SELECT assessment_json FROM observations").fetchone()[0])
        self.assertEqual(("global_breaking", True, "event"), (stored["rule_hint"], stored["baseline"], stored["kind"]))

    def test_outage_messages_are_proportionate(self) -> None:
        start = int(NOW.timestamp())
        for index in range(3):
            self.assertFalse(self.database.record_source_failure("one", "down", 3, "eos", start + index * 120, min_outage_seconds=3600))
        self.assertTrue(self.database.record_source_failure("one", "down", 3, "eos", start + 3700, min_outage_seconds=3600))
        self.database.sync_source_runtime([(f"s{number}", "rss", True, 60) for number in range(12)] + [("fed", "rss", True, 60)],
                                          {f"s{number}" for number in range(12)}, config_revision=None, now=start)
        for number in range(12):
            for index in range(4):
                self.database.record_source_failure(f"s{number}", "down", 3, "eos", start + index * 1300, min_outage_seconds=3600)
        titles = [row[0] for row in self.database.connection.execute("SELECT title FROM alerts WHERE rule_id='system.source_failure' ORDER BY id")]
        self.assertEqual(1, titles.count("Argus 多个数据源同时异常"))
        self.assertLessEqual(len(titles), 7)
        # Feeds that have been gone for long do not disguise a new outage.
        later = start + 5 * 86400
        for index in range(4):
            self.database.record_source_failure("fed", "down", 3, "eos", later + index * 1300, min_outage_seconds=3600)
        self.assertIn("fed", self.database.connection.execute("SELECT message FROM alerts ORDER BY id DESC LIMIT 1").fetchone()[0])
        for number in range(12):
            self.database.record_source_success(f"s{number}", FeedFetchResult((), None, None), RuleSet(()), later + 9000, "eos")
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(*) FROM alerts WHERE title='Argus 多个数据源已恢复'").fetchone()[0])

    def test_service_reads_a_hot_board_into_topics(self) -> None:
        from argus.models import HotEntry
        raw = NEWS_SOURCE_CATALOG.source_template("hot_zhihu", "board", "hot_zhihu_board", enabled=True, user_confirmed=True)
        board = parse_source_config(raw)
        collector = type("Collector", (), {"fetch": lambda self, state: FeedFetchResult((), None, None, hot_entries=(HotEntry(1, "学校饭卡余额清零"),))})()
        service = ArgusService(replace(self.config, sources=(board,)), self.database, {board.id: collector}, RuleSet(()), None)
        self.assertTrue(asyncio.run(service.poll_source_once(board.id)))
        self.assertEqual(["知乎热榜"], [item.board for item in self.database.social.list_unjudged(since=0, limit=5)[0].boards])


class JudgementTests(unittest.TestCase):
    def test_reprints_are_half_a_confirmation(self) -> None:
        wire = "Boko Haram kills 56 Chadian soldiers amid surge in violence"
        self.assertEqual(1.0, independent_voices([("CNA", wire), ("CNA", "Chad mourns soldiers")]))
        self.assertEqual(2.0, independent_voices([("CNA", wire), ("ST", wire), ("Hindu", wire + " - Reuters")]))
        self.assertEqual(3.0, independent_voices([("CNA", wire), ("BBC", "Chad says dozens of troops died in Islamist raid"), ("AJ", "Attack on Lake Chad base leaves army reeling")]))
        self.assertEqual([0.0, 4.5, 9.0, 24.0, 24.0], [corroboration_points(value) for value in (1, 1.5, 2, 5, 30)])
        same = [ReportSignal(50, name, 0, title=wire) for name in "abc"]
        apart = [ReportSignal(50, name, 0, title=f"{name * 4} {name * 5} {name * 6} {name * 7}") for name in "abc"]
        self.assertLess(event_salience(same)[0], event_salience(apart)[0])

    def test_reprints_alone_do_not_lower_the_push_line(self) -> None:
        def reports(*titles: str) -> list[AttentionReport]:
            return [AttentionReport(index, title, "", "", f"P{index}", "s", "secondary", 1000, 1000, 40.0, "event", True) for index, title in enumerate(titles)]
        wire = "Boko Haram kills 56 Chadian soldiers amid surge in violence"
        self.assertNotEqual("push", decide_attention(reports(wire, wire, wire), now=1100, settings=AttentionSettings()).outcome)
        self.assertEqual("push", decide_attention(reports(wire, "Chad says dozens of troops died in raid", "Islamist attack on Lake Chad base leaves army reeling"),
                                                  now=1100, settings=AttentionSettings()).outcome)

    def test_words_that_only_look_like_an_attack(self) -> None:
        for title in ("New Zealand strike early as Australia take shelter in rain-hit Melbourne test", "Rail strike halts trains across UK and France",
                      "Seoul court acquits ex-JCS chief over alleged role in 2024 martial law bid",
                      "Ousted Bangladesh PM Hasina reaffirms return plan, government dismisses it"):
            self.assertLess(assess_news(title).salience, 30, title)
        for title in ("US strikes early Saturday hit Iran nuclear sites", "Russian strikes early Thursday hit Kyiv", "Israeli strikes late Sunday hit Beirut suburbs",
                      "Russia launches nationwide strikes on Ukraine", "Generals declare martial law in Bolivia, shut court"):
            self.assertGreaterEqual(assess_news(title).salience, 60, title)
        for title in ("Pakistan army stages coup, dissolves supreme court", "International Criminal Court condemns invasion of Ukraine",
                      "North Korea fires missile in fourth test this month", "韓国大統領辞任", "Gaza hospital strike kills 20", "Israel strikes Lebanon after rocket fire", "Bank of Canada Governor Tiff Macklem to step down in June 2027",
                      "North Korea conducts first test of new missile", "哈馬斯證實組織領導層成員死於以軍空襲", "Cameroon: Many killed in Tiakola concert crush"):
            self.assertGreaterEqual(assess_news(title).salience, 34, title)

    def test_names_of_sides_are_not_found_inside_other_words(self) -> None:
        def countries(title: str) -> set[str]:
            return {token for token in extract_features(title).tokens if token.startswith("c:")}
        for title in ("多部门出台措施以方便外籍人员来华支付", "双方讨论完美方案", "不得以军事手段解决"):
            self.assertEqual(set(), countries(title) - {"c:cn"}, title)
        self.assertEqual({"c:il", "c:lb"}, countries("以军空袭黎巴嫩南部"))
        self.assertEqual({"c:us"}, countries("美方回应出口限制"))
        self.assertEqual("第10回労働政策審議会", normalize_text("第10回労働政策審議会"))
        self.assertEqual("商务部将公布对美国贸易调查结论", normalize_text("商務部將公布對美國貿易調查結論"))
        extract_features("Number " + "9" * 320)

    def test_region_follows_the_story_not_the_desk(self) -> None:
        def region(title: str, tier: str = "secondary", desk: str = "EUROPE") -> str:
            return analyze_observation(Observation(
                source_id="bbc", publisher="BBC", dedupe_scope="bbc", external_id="1", published_at=NOW, title=title, summary="", url="",
                attributes={"source_kind": "rss", "region": desk, "source_tier": tier})).region
        self.assertEqual(["AFRICA", "MIDDLE_EAST", "CN", "EUROPE"], [region(title) for title in (
            "At least 21 killed in Cameroon stadium crush", "Israel strikes Lebanon", "US and China extend trade truce", "Storm batters coast")])
        self.assertEqual("US", region("Statement on talks with China", "primary", "US"))
        self.assertEqual("GLOBAL", region_of_countries((), "GLOBAL"))

    def test_technology_subjects(self) -> None:
        for title in ("Nvidia Shares Tumble", "Trump set to impose export controls on AI chips", "华为发布新一代智能体", "Hackers stole payment data at Nexi"):
            self.assertTrue(technology_subject(title), title)
        for title in ("US intel shows Russia preparing offensive", "Orchestra conductor dies in Vienna", "Jean-Claude Juncker warns EU", "Apple harvest falls in Poland",
                      "媒体曝光医院管理漏洞", "地方财政开源节流", "Fish and chips prices rise", "Zelenskyy said talks go on", "Air strike kills nine", "日本央行加息"):
            self.assertFalse(technology_subject(title), title)


class CoveragePlanTests(unittest.TestCase):
    def test_plan_is_idempotent_and_respects_the_operator(self) -> None:
        current = {"sources": [{"id": "ft_world", "url": "a", "poll_interval_seconds": 300}, {"id": "china_mfa_announcements", "url": "b", "poll_interval_seconds": 1200},
                               {"id": COVERAGE_RETIRED[0], "url": "c", "enabled": True}, {"id": "bbc_world", "url": "d", "enabled": False}], "rules": [1]}
        planned, changes = plan_coverage(current)
        self.assertEqual((["ft_world"], [COVERAGE_RETIRED[0]]), (changes["faster"], changes["retired"]))
        self.assertEqual(len(COVERAGE_SELECTION) - 1, len(changes["added"]))
        by_id = {item["id"]: item for item in planned["sources"]}
        self.assertEqual((COVERAGE_FASTER["ft_world"][1], 1200, False), (
            by_id["ft_world"]["poll_interval_seconds"], by_id["china_mfa_announcements"]["poll_interval_seconds"], by_id["bbc_world"]["enabled"]))
        self.assertEqual([1], planned["rules"])
        self.assertEqual({"added": [], "faster": [], "retired": []}, plan_coverage(planned)[1])
        for raw in changes["added"]:
            parse_source_config(raw)


if __name__ == "__main__":
    unittest.main()
