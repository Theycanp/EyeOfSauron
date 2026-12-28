"""What gets into a digest: review before printing, public topics, places for technology."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from argus.attention import EventJudgement
from argus.config import DigestConfig
from argus.database import Database
from argus.digest import DigestWindow
from argus.digest_schedule import DigestScheduler
from argus.digest_selection import PLACES, section_of, select_digest_clusters
from argus.hot_boards import HotEntry
from argus.models import FeedFetchResult, Observation
from argus.news_assessment import news_section
from argus.rules import RuleSet
from argus.social_topics import SocialVerdict

from test_attention import cluster

EVENING = int(datetime(2026, 12, 28, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())


class DigestReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "state.db")
        item = Observation(
            source_id="ft", publisher="FT", dedupe_scope="ft", external_id="1", published_at=datetime.fromtimestamp(EVENING - 7200, UTC),
            title="Bank of Japan raises rates to 31-year high", summary="", url="https://x.test/1",
            attributes={"source_kind": "rss", "source_tier": "secondary"})
        self.database.record_source_success("ft", FeedFetchResult((item,), None, None), RuleSet(()), EVENING - 7000, "eos")

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def test_chosen_items_are_read_once_more_before_printing(self) -> None:
        scheduler = DigestScheduler(DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai"), self.database, topic="eos")
        asked: list[tuple[str, ...]] = []

        async def review(keys, since, now):  # type: ignore[no-untyped-def]
            asked.append(tuple(keys))
            self.database.attention.save_judgements(
                {key: EventJudgement(4, False, "日本央行加息至31年来最高", "影响全球资金") for key in keys}, counts={}, model="m", prompt_version=1, now=now)

        scheduler.item_reviewer = review
        document = asyncio.run(scheduler.process_once_async(EVENING))
        assert document is not None
        self.assertEqual([tuple(item.cluster_key for item in document.items)], asked)
        self.assertEqual("日本央行加息至31年来最高", document.items[0].title)
        asyncio.run(scheduler.process_once_async(EVENING + 60))
        self.assertEqual(1, len(asked))

    def test_topics_of_an_unpublished_draft_are_still_news(self) -> None:
        self.database.social.record_board("百度", "CN", 1.0, [HotEntry(1, "超市用猪肉冒充牛腱子出售")], EVENING - 3600)
        self.database.social.save_verdict(1, SocialVerdict(True, "食品药品", 4, "超市用猪肉冒充牛腱子", ""), model="m", now=EVENING - 3500)
        scheduler = DigestScheduler(DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai"), self.database, topic="eos")
        window = DigestWindow(EVENING - 86400, EVENING)
        for minute in range(2):
            draft = scheduler.builder.build(digest_key="daily:2026-12-28", window=window, timezone="Asia/Shanghai", created_at=EVENING + minute, title="日报")
            self.assertEqual(1, len(draft.social))
            self.database.save_digest(draft)

    def test_a_bare_headline_borrows_the_text_of_another_report(self) -> None:
        item = Observation(
            source_id="cna", publisher="CNA", dedupe_scope="cna", external_id="2", published_at=datetime.fromtimestamp(EVENING - 7100, UTC),
            title="Bank of Japan raises rates to 31-year high", summary="The policy rate goes to 1.25 percent, the governor said.", url="https://x.test/2",
            attributes={"source_kind": "rss", "source_tier": "secondary"})
        self.database.record_source_success("cna", FeedFetchResult((item,), None, None), RuleSet(()), EVENING - 7000, "eos")
        self.database.record_source_success("cna", FeedFetchResult((item,), None, None), RuleSet(()), EVENING - 6900, "eos")
        scheduler = DigestScheduler(DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai"), self.database, topic="eos")
        document = asyncio.run(scheduler.process_once_async(EVENING))
        assert document is not None
        self.assertEqual("The policy rate goes to 1.25 percent, the governor said.", document.items[0].summary)


class DigestSelectionTests(unittest.TestCase):
    @staticmethod
    def choose(clusters, limit):  # type: ignore[no-untyped-def]
        return select_digest_clusters(clusters, region_weights={}, judgements={}, max_items=limit)

    def test_technology_keeps_its_places_on_a_crowded_day(self) -> None:
        def words(prefix: str, number: int) -> str:
            return " ".join(f"{prefix}{chr(97 + number % 26)}{chr(97 + number // 26)}{letter}" for letter in "qwrty")
        news = [cluster(f"n{number}", words("k", number), 4.0) for number in range(230)]
        technology = [cluster(f"t{number}", f"Nvidia {words('z', number)}", 1.9) for number in range(12)]
        chosen = self.choose([*news, *technology], 50)
        self.assertEqual((50, PLACES["technology"]), (len(chosen), sum(section_of(item) == "technology" for item in chosen)))
        weak = [cluster(f"t{number}", f"Nvidia {words('z', number)}", 0.5) for number in range(12)]
        self.assertEqual(0, sum(section_of(item) == "technology" for item in self.choose([*news, *weak], 50)))

    def test_the_markets_have_places_too_and_the_first_look_decides_what_belongs_there(self) -> None:
        def words(prefix: str, number: int) -> str:
            return " ".join(f"{prefix}{chr(97 + number % 26)}{chr(97 + number // 26)}{letter}" for letter in "qwrty")
        news = [cluster(f"n{number}", words("k", number), 4.0) for number in range(60)]
        markets = [replace(cluster(f"m{number}", words("z", number), 2.3), section="markets") for number in range(12)]
        chosen = self.choose([*news, *markets], 50)
        self.assertEqual((50, PLACES["markets"]), (len(chosen), sum(section_of(item) == "markets" for item in chosen)))
        self.assertEqual("markets", section_of(cluster("a", "美国核心PCE物价指数同比3.4%，高于预期", 3.0)))
        self.assertEqual("news", news_section(["Bank robbery suspect shot"], ["other", "markets", ""]), "a tie belongs nowhere")
        self.assertEqual("markets", news_section(["Quake hits town"], ["markets", "markets", "other", ""]))

    def test_a_double_does_not_cost_other_subjects_their_place(self) -> None:
        first = cluster("a", "Nvidia unveils Rubin GPU for data centres", 2.25)
        others = [cluster("b", "Nvidia unveils Rubin GPU for data centres in Taipei", 2.2),
                  cluster("c", "OpenAI releases open source speech model", 2.15), cluster("d", "Apple antitrust App Store ruling software fees", 2.1)]
        news = [cluster(f"n{number}", f"Quake {number} hits town{number}", 3.5) for number in range(8)]
        chosen = {item.cluster_key for item in self.choose([*news, first, *others], 50)}
        self.assertLessEqual({"a", "c", "d"}, chosen)
        self.assertNotIn("b", chosen)

    def test_dismissed_technology_earns_no_place(self) -> None:
        items = [cluster(f"n{number}", f"Quake {number} hits town{number}", 3.5) for number in range(6)] + [cluster("t", "Nvidia opens a gift shop", 1.9)]
        opinion = {"t": EventJudgement(2, False, "英伟达开设礼品店", "")}
        keep = {"t": EventJudgement(3, False, "英伟达开设礼品店", "")}
        for judgements, expected in ((opinion, False), (keep, True), ({}, True)):
            chosen = select_digest_clusters(items, region_weights={}, judgements=judgements, max_items=50)
            self.assertEqual(expected, "t" in {item.cluster_key for item in chosen}, judgements)

    def test_borrowed_technical_words_are_not_technology(self) -> None:
        for title in ("Rockets fired from Gaza hit southern Israel", "火箭弹袭击致以色列三人死亡", "Satellite images show damage at Iranian nuclear site",
                      "Man hacked to death in Delhi", "Amazon rainforest fires reach record"):
            self.assertFalse(section_of(cluster("a", title, 3.0)) == "technology", title)
        for title in ("SpaceX launches rocket with 60 satellites", "Hackers drain $80 million from crypto exchange", "Amazon cloud outage hits banks"):
            self.assertTrue(section_of(cluster("a", title, 3.0)) == "technology", title)



if __name__ == "__main__":
    unittest.main()
