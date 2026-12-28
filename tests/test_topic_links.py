"""A hot topic and the news about the same matter know of each other."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

from argus.ai_models import KIND_NETWORK, AiUnavailable
from argus.event_linker import LinkAnswer, LinkQuestion
from argus.event_pool import EventPoolProjector
from argus.models import HotEntry
from argus.social_topics import SocialVerdict, one_per_event
from argus.topic_links import LOOK_AGAIN, TopicLinker

from test_attention import NOW, EngineFixture


class Judge:
    """Says yes to every candidate whose headline contains one of the words."""

    def __init__(self, *words: str, fails: bool = False) -> None:
        self.words, self.fails, self.questions = words, fails, []  # type: ignore[var-annotated]

    def ready(self) -> bool:
        return True

    async def same_events(self, questions: Sequence[LinkQuestion]) -> tuple[Mapping[str, LinkAnswer], str]:
        self.questions.extend(questions)
        if self.fails:
            raise AiUnavailable(KIND_NETWORK, "down")
        return {question.event_key: LinkAnswer(frozenset(
            item.event_key for item in question.candidates if any(word in title for title in item.titles for word in self.words)))
            for question in questions}, "model"


class TopicLinkTests(EngineFixture):
    def setUp(self) -> None:
        super().setUp()
        self.social = self.database.social
        self.pool = EventPoolProjector(self.database)

    def topic(self, title: str, headline: str = "", *, value: int = 4, at: int = NOW) -> int:
        for step in (0, 60):
            self.social.record_board("知乎热榜", "CN", 1.0, [HotEntry(3, title, "", "https://board.example/1")], at + step)
        found = next(item for item in self.social.list_unjudged(since=0, limit=99) if item.title == title)
        self.social.save_verdict(found.topic_id, SocialVerdict(True, "公共安全", value, headline or title, "关系到每个行人"), model="m", now=at + 60)
        return found.topic_id

    def link(self, judge: Judge | None, at: int = NOW + 120) -> int:
        self.pool.project_pending(now=at, since=0, until=at + 1, limit=200)
        return asyncio.run(TopicLinker(self.social, self.pool, judge).process_once(at))

    def test_a_model_decides_among_the_events_words_nominate(self) -> None:
        self.arrive("杭州一辆汽车冲撞斑马线行人 多人受伤", "联合早报")
        self.arrive("杭州地铁新线路开通运营", "环球网", at=NOW + 1)
        crash, other = self.topic("杭州延安路斑马线发生汽车撞人事故"), self.topic("上海水果店六个苹果标价两千元")
        judge = Judge("冲撞")
        self.assertEqual(2, self.link(judge))
        event = next(row[0] for row in self.database.connection.execute("SELECT event_key FROM events WHERE title LIKE '%冲撞%'"))
        self.assertEqual({crash: event}, self.social.linked_events([crash, other]))
        self.assertEqual({event: 1}, self.social.media_count([event]))
        self.assertEqual({event: crash}, {key: item.topic_id for key, item in self.social.topics_of_events(0).items()})
        self.assertEqual([str(crash)], [question.event_key for question in judge.questions], "nothing nominated, nothing asked")

    def test_it_is_looked_at_again_because_the_reporting_follows_the_talk(self) -> None:
        crash = self.topic("杭州延安路斑马线发生汽车撞人事故")
        judge = Judge("冲撞")
        self.link(judge)
        self.arrive("杭州一辆汽车冲撞斑马线行人 多人受伤", "联合早报", at=NOW + 300)
        self.assertEqual(0, self.link(judge, NOW + 600))
        self.link(judge, NOW + 120 + LOOK_AGAIN)
        self.assertIn(crash, self.social.linked_events([crash]))
        self.assertEqual(0, self.link(judge, NOW + 200 + 2 * LOOK_AGAIN), "a link that stands is not asked again")

    def test_without_a_model_only_the_same_words_count_and_the_rest_waits(self) -> None:
        self.arrive("杭州延安路斑马线发生汽车撞人事故", "联合早报")
        self.arrive("合肥一外卖站点两年十八起事故 负责人被采取强制措施", "环球网", at=NOW + 1)
        same, similar = self.topic("杭州延安路斑马线发生汽车撞人事故"), self.topic("合肥外卖站发生十八起事故")
        self.link(Judge(fails=True))
        self.assertEqual([same], list(self.social.linked_events([same, similar])))
        self.link(Judge("合肥"), NOW + 180)
        self.assertEqual({same, similar}, set(self.social.linked_events([same, similar])), "a failed call is no answer")

    def test_a_merged_event_keeps_its_topic(self) -> None:
        self.arrive("杭州延安路斑马线发生汽车撞人事故", "联合早报")
        self.arrive("浙江警方通报一起交通肇事案", "环球网", at=NOW + 1)
        crash = self.topic("杭州延安路斑马线发生汽车撞人事故")
        self.link(None)
        keys = [str(row[0]) for row in self.database.connection.execute("SELECT event_key FROM events ORDER BY id")]
        target = self.database.merge_same_events(keys, actor="ai", reason="same", now=NOW + 200)
        self.assertEqual({crash: target}, self.social.linked_events([crash]))

    def test_one_matter_has_one_place_on_a_page(self) -> None:
        first, second, third = self.topic("甲地斑马线发生撞人事故"), self.topic("甲地一辆汽车冲向人群"), self.topic("乙地学校食堂退费")
        topics = {item.topic_id: item for item in self.social.list_topics(since=0)}
        ordered = [topics[key] for key in (first, second, third)]
        links = {first: "crash", second: "crash"}
        self.assertEqual([first, third], [item.topic_id for item in one_per_event(ordered, links)])
        self.assertEqual([third], [item.topic_id for item in one_per_event(ordered, links, told={"crash"})])

