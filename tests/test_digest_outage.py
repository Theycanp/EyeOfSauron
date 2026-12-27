"""A daily digest while the shared model gateway has nothing to give."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from argus.ai_models import AiUnavailable
from argus.attention import EventJudgement
from argus.config import DigestConfig
from argus.database import Database, _digest_message
from argus.digest import DigestDocument, DigestScheduler
from argus.digest_selection import TECHNOLOGY_PLACES, is_technology, select_digest_clusters
from argus.hot_boards import HotEntry
from argus.models import FeedFetchResult, Observation
from argus.rules import RuleSet
from argus.social_topics import DigestTopic, SocialVerdict

from test_attention import cluster

EVENING = int(datetime(2026, 12, 28, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())


class _Writer:
    """A digest writer behind a gateway that answers from ``ready_at`` on."""

    def __init__(self, ready_at: int) -> None:
        self.ready_at, self.now, self.asked = ready_at, 0, 0
        self.last_attempts: list[dict[str, object]] = []

    def prepare(self) -> None:
        if self.now < self.ready_at:
            raise AiUnavailable("resting", "所有已配置的模型都在暂停中")

    def summarize(self, document: DigestDocument) -> str:
        self.asked += 1
        return "模型写的综述，概括了当天的主要变化。"


class DigestOutageTests(unittest.TestCase):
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

    def evening(self, ready_at: int, until: int) -> tuple[_Writer, DigestScheduler]:
        writer = _Writer(ready_at)
        config = DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai", notify=True, api_summary=True)
        scheduler = DigestScheduler(config, self.database, topic="eos", summarizer=writer)  # type: ignore[arg-type]
        for now in range(EVENING, until + 1, 60):
            writer.now = now
            asyncio.run(scheduler.process_once_async(now))
        return writer, scheduler

    def test_waiting_for_the_gateway_uses_up_no_attempt(self) -> None:
        writer, _ = self.evening(EVENING + 4 * 3600, EVENING + 4 * 3600 + 900)
        self.assertEqual(1, writer.asked)
        published = self.database.get_digest("daily:2026-12-28", published_only=True)
        assert published is not None
        self.assertEqual("api", published.generation_kind)
        self.assertEqual("succeeded", self.database.get_digest_retry("daily:2026-12-28").status)  # type: ignore[union-attr]
        titles = [row[0] for row in self.database.connection.execute("SELECT title FROM alerts WHERE rule_id LIKE 'digest%'")]
        self.assertEqual(2, len(titles))

    def test_an_evening_without_any_model_ends_at_the_deadline(self) -> None:
        writer, _ = self.evening(EVENING + 10 * 3600, EVENING + 5 * 3600 + 600)
        self.assertEqual(0, writer.asked)
        self.assertEqual("failed", self.database.get_digest_retry("daily:2026-12-28").status)  # type: ignore[union-attr]
        self.assertEqual("algorithm", self.database.get_digest("daily:2026-12-28", published_only=True).generation_kind)  # type: ignore[union-attr]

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
        draft = scheduler._prepare(EVENING)
        assert draft is not None
        self.database.save_digest(draft)
        again = scheduler._prepare(EVENING + 60)
        assert again is not None
        self.assertEqual(1, len(again.social))


class DigestPresentationTests(unittest.TestCase):
    def test_phone_text_keeps_the_public_topics(self) -> None:
        topic = DigestTopic(1, "超市用猪肉冒充牛腱子出售", "", "食品药品", 4, "CN", 50.0, (), "", 1)
        document = DigestDocument("daily:x", 1, 1, 2, "Asia/Shanghai", "t", "重" * 4000, "api", (), (), 3, social=(topic,) * 10)
        message = _digest_message(document)
        self.assertLess(len(message.encode()), 4000)
        self.assertEqual(10, message.count("· 超市"))
        self.assertIn("全文见日报", message)

    @staticmethod
    def choose(clusters, limit):  # type: ignore[no-untyped-def]
        return select_digest_clusters(clusters, region_weights={}, quality_weights={}, judgements={}, included=set(), max_items=limit)

    def test_technology_keeps_its_places_on_a_crowded_day(self) -> None:
        def words(prefix: str, number: int) -> str:
            return " ".join(f"{prefix}{chr(97 + number % 26)}{chr(97 + number // 26)}{letter}" for letter in "qwrty")
        news = [cluster(f"n{number}", words("k", number), 4.0) for number in range(230)]
        technology = [cluster(f"t{number}", f"Nvidia {words('z', number)}", 1.9) for number in range(12)]
        chosen = self.choose([*news, *technology], 50)
        self.assertEqual((50, TECHNOLOGY_PLACES), (len(chosen), sum(is_technology(item) for item in chosen)))
        weak = [cluster(f"t{number}", f"Nvidia {words('z', number)}", 0.5) for number in range(12)]
        self.assertEqual(0, sum(is_technology(item) for item in self.choose([*news, *weak], 50)))

    def test_dismissed_technology_earns_no_place(self) -> None:
        items = [cluster(f"n{number}", f"Quake {number} hits town{number}", 3.5) for number in range(6)] + [cluster("t", "Nvidia opens a gift shop", 1.9)]
        opinion = {"t": EventJudgement(2, False, "英伟达开设礼品店", "")}
        keep = {"t": EventJudgement(3, False, "英伟达开设礼品店", "")}
        for judgements, expected in ((opinion, False), (keep, True), ({}, True)):
            chosen = select_digest_clusters(items, region_weights={}, quality_weights={}, judgements=judgements, included=frozenset(), max_items=50)
            self.assertEqual(expected, "t" in {item.cluster_key for item in chosen}, judgements)

    def test_borrowed_technical_words_are_not_technology(self) -> None:
        for title in ("Rockets fired from Gaza hit southern Israel", "火箭弹袭击致以色列三人死亡", "Satellite images show damage at Iranian nuclear site",
                      "Man hacked to death in Delhi", "Amazon rainforest fires reach record"):
            self.assertFalse(is_technology(cluster("a", title, 3.0)), title)
        for title in ("SpaceX launches rocket with 60 satellites", "Hackers drain $80 million from crypto exchange", "Amazon cloud outage hits banks"):
            self.assertTrue(is_technology(cluster("a", title, 3.0)), title)



if __name__ == "__main__":
    unittest.main()
