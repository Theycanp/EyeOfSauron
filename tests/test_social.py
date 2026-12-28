"""Hot lists, the choice of socially significant topics, and their digest section."""

from __future__ import annotations

import asyncio
import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from argus.ai_gateway import ChatAnswer, ModelRouter
from argus.ai_models import ModelError
from argus.database import Database
from argus.event_pool import EventPoolProjector
from argus.digest import DigestBuilder, DigestWindow
from argus.hot_boards import BOARD_FORMATS, HotBoardCollector, parse_board
from argus.models import HotEntry, SourceState
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.config import parse_source_config
from argus.provider_validation import HOT_BOARD_FORMATS
from argus.rss import FeedError
from argus.social_topics import (
    GROUP_PROMPT, SocialDesk, SocialVerdict, incident_without_model, mix_regions, parse_social, present_topic, same_phrase, select_for_digest, topic_shape,
)

NOW = 1_800_000_000
WORDS = [chr(0x5000 + 2 * number) + chr(0x5001 + 2 * number) for number in range(40)]
TRENDS = '''<?xml version="1.0"?><rss xmlns:ht="https://trends.google.com/trending/rss"><channel><item><title>county council</title>
<ht:news_item><ht:news_item_title>Council members questioned over trips</ht:news_item_title><ht:news_item_url>https://news.example/1</ht:news_item_url></ht:news_item></item></channel></rss>'''


class BoardParsingTests(unittest.TestCase):
    def test_every_format_yields_clean_ranked_entries(self) -> None:
        samples = {
            "baidu": '<html><!--s-data:' + json.dumps({"data": {"cards": [{"content": [
                {"word": "置顶的宣传标题", "isTop": True}, {"word": "超市用猪肉冒充牛肉", "desc": "当地通报<b>详情</b>", "url": "https://www.baidu.com/s?wd=1"}]}]}}) + '--></html>',
            "toutiao": {"data": [{"Title": "超市用猪肉冒充牛肉", "Url": "https://www.toutiao.com/trending/1/?a=b"}]},
            "zhihu": {"data": [{"target": {"title": "超市用猪肉冒充牛肉", "excerpt": "当地通报详情", "url": "https://api.zhihu.com/questions/9"}}]},
            "douyin": {"word_list": [{"word": "超市用猪肉冒充牛肉"}]},
            "tieba": {"data": {"bang_topic": {"topic_list": [{"topic_name": "超市用猪肉冒充牛肉", "topic_desc": "x", "topic_url": "https://tieba.baidu.com/h?a=1&amp;b=2"}]}}},
            "thepaper": {"data": {"hotNews": [{"name": "超市用猪肉冒充牛肉", "contId": 7}]}},
            "tencent": {"idlist": [{"newslist": [{"title": "无阅读量的说明"}, {"title": "读得少的一条", "readCount": 3, "url": "https://view.inews.qq.com/a/2"},
                                                  {"title": "超市用猪肉冒充牛肉", "readCount": 900, "url": "https://view.inews.qq.com/a/1"}]}]},
            "bluesky": {"topics": [{"displayName": "Deportees overpower guards", "description": "On a plane", "link": "/profile/x/feed/1"}]},
            "google_trends": TRENDS,
            "rss_rank": "<rss><channel><item><title>Fourth clubgoer found dead</title><link>https://www.nytimes.com/1</link></item></channel></rss>",
        }
        self.assertEqual(set(samples), set(BOARD_FORMATS))
        self.assertEqual(HOT_BOARD_FORMATS, set(BOARD_FORMATS))
        for name, sample in samples.items():
            first = parse_board((sample if isinstance(sample, str) else json.dumps(sample)).encode(), name)[0]
            self.assertEqual(1, first.rank, name)
            self.assertTrue(first.url.startswith("https://"), name)
            self.assertNotIn("<", first.title + first.detail)
        self.assertEqual("超市用猪肉冒充牛肉", parse_board(json.dumps(samples["tencent"]).encode(), "tencent")[0].title)
        self.assertEqual("https://www.zhihu.com/question/9", parse_board(json.dumps(samples["zhihu"]).encode(), "zhihu")[0].url)

    def test_changed_layouts_fail_visibly(self) -> None:
        self.assertEqual("正常的一条标题", parse_board('{"data":[{"Title":null},{"Title":"正常的一条标题"}]}'.encode(), "toutiao")[0].title)
        for payload, name in ((b"<html></html>", "baidu"), (b"{}", "toutiao"), (b'{"data":[]}', "zhihu"), (b"nope", "douyin"), (b"\xff", "tieba")):
            with self.assertRaises(FeedError, msg=name):
                parse_board(payload, name)

    def test_catalogue_entry_builds_a_collector(self) -> None:
        raw = NEWS_SOURCE_CATALOG.source_template("hot_douyin", "board", "hot_douyin_board", enabled=True, user_confirmed=True)

        response = io.BytesIO('{"word_list":[{"word":"学校饭卡清零"},{"word":"大地震"}]}'.encode())
        response.headers = {"Content-Encoding": ""}  # type: ignore[attr-defined]
        opener = type("Opener", (), {"open": lambda self, request, timeout: response})()
        collector = HotBoardCollector(parse_source_config(raw), opener, lambda *args, **kwargs: [(0, 0, 0, "", ("1.1.1.1", 443))])
        result = collector.fetch(SourceState("x", False, None, None, None, None, 0, False, None))
        self.assertEqual((), result.observations)
        self.assertEqual(["学校饭卡清零", "大地震"], [entry.title for entry in result.hot_entries])


class TopicPolicyTests(unittest.TestCase):
    def test_one_headline_shortened_differently_is_one_topic(self) -> None:
        shape = topic_shape
        self.assertTrue(same_phrase(shape("江西省委原常委任珠峰被查"), shape("任珠峰被查 江西省委原常委")))
        self.assertTrue(same_phrase(shape("湖北一超市用猪肉冒充牛腱"), shape("湖北一超市用猪肉冒充牛腱出售")))
        for left, right in (("上海出租车司机辱骂乘客", "上海近7000人赶考网约车证"), ("广西一医院原院长被查", "广东一医院原院长被查"),
                            ("男子坠楼身亡 警方通报", "女子坠楼身亡 警方通报"), ("四川宜宾发生5.1级地震", "四川宜宾发生3.2级地震"),
                            ("Man arrested after fatal stabbing in London", "Man arrested after fatal stabbing in Leeds")):
            self.assertFalse(same_phrase(shape(left), shape(right)), left)

    def test_rule_without_a_model_prefers_incidents_over_entertainment(self) -> None:
        for title in ("上海出租车司机辱骂乘客抢手机，警方通报", "病死猪流入冷库？官方回应", "博士生持刀伤人 校方通报", "Restaurant worker found dead, two arrested"):
            self.assertTrue(incident_without_model(title, ""), title)
        for title in ("演员张磊回应争议", "山东队夺冠", "想老得慢一点蛋白质要吃够", "Patriots vs. Jets"):
            self.assertFalse(incident_without_model(title, ""), title)


class _Transport:
    def __init__(self, answer: object) -> None:
        self.answer, self.asked = answer, 0
        self.groups: object = []

    def chat(self, model, system, user, *, max_tokens, timeout):  # type: ignore[no-untyped-def]
        if system == GROUP_PROMPT:
            self.table = json.loads(user)["topics"]
            return ChatAnswer(json.dumps({"groups": self.groups}), 10, 5)
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return ChatAnswer(json.dumps(self.answer(json.loads(user)), ensure_ascii=False), 10, 5)  # type: ignore[operator]


class SocialDeskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "state.db")
        self.store = self.database.social

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def read(self, board: str, *titles: str, at: int = NOW, region: str = "CN", detail: str = "") -> int:
        return self.store.record_board(board, region, 1.0, [HotEntry(rank, title, detail, "https://x.test/") for rank, title in enumerate(titles, 1)], at)

    def desk(self, answer: object) -> SocialDesk:
        self.transport = _Transport(answer)
        return SocialDesk(self.store, ModelRouter(self.transport, self.database.ai, defaults={"social": ("m",)}, clock=lambda: NOW))  # type: ignore[arg-type]

    @staticmethod
    def accept_all(payload):  # type: ignore[no-untyped-def]
        return {"topics": [{"id": item["id"], "social": "猪肉" in item["t"] or "司机" in item["t"], "category": "食品药品", "value": 4,
                            "title_zh": item["t"], "why_zh": "触及食品安全", "same": None} for item in payload["topics"]]}

    def test_readings_accumulate_and_lists_agree_on_a_topic(self) -> None:
        self.assertEqual(2, self.read("百度", "湖北一超市用猪肉冒充牛腱", "演员回应"))
        self.assertEqual(0, self.read("知乎", "湖北一超市用猪肉冒充牛腱出售", at=NOW + 600))
        self.read("百度", "演员回应", "湖北一超市用猪肉冒充牛腱", at=NOW + 7200)
        self.assertEqual(2, asyncio.run(self.desk(self.accept_all).process_once(NOW + 7200)))
        topic, = self.store.list_topics(since=NOW)
        self.assertEqual({"百度": (1, 2, 2), "知乎": (1, 1, 1)}, {item.board: (item.best_rank, item.last_rank, item.sightings) for item in topic.boards})
        self.assertGreater(topic.heat, 60)
        self.assertEqual({"accepted": 1, "rejected": 1}, self.store.totals(since=0))
        self.assertEqual(0, asyncio.run(self.desk(self.accept_all).process_once(NOW + 7300)))

    def test_a_single_low_reading_is_not_worth_a_question(self) -> None:
        self.read("百度", *(WORDS[number] * 3 for number in range(30)))
        waiting = self.store.list_unjudged(since=0, limit=50)
        self.assertEqual(12, len(waiting))

    def test_same_matter_is_merged_and_keeps_every_list(self) -> None:
        self.read("百度", "超市用猪肉冒充牛腱子出售")
        asyncio.run(self.desk(self.accept_all).process_once(NOW))
        self.read("头条", "卤牛腱竟是猪肉做的 当地立案", at=NOW + 60)

        def same(payload):  # type: ignore[no-untyped-def]
            answer = self.accept_all(payload)
            answer["topics"][0]["same"] = payload["known"][0]["k"]
            return answer

        asyncio.run(self.desk(same).process_once(NOW + 60))
        topic, = self.store.list_topics(since=0)
        self.assertEqual({"百度", "头条"}, {item.board for item in topic.boards})
        self.read("头条", "卤牛腱竟是猪肉做的 当地立案", at=NOW + 120)
        self.assertEqual(1, len(self.store.list_topics(since=0)))

    def test_the_whole_table_is_looked_over_for_doubles(self) -> None:
        self.read("百度", "央视曝光猪肉冒充牛腱", "卤牛腱竟是猪肉做的 当地立案", "出租车司机辱骂乘客")
        desk = self.desk(self.accept_all)
        self.transport.groups = [[1, 2], [2, 3], [3], [7, 1], "x"]
        asyncio.run(desk.process_once(NOW))
        self.assertEqual(["央视曝光猪肉冒充牛腱", "卤牛腱竟是猪肉做的 当地立案", "出租车司机辱骂乘客"], [item["t"] for item in self.transport.table])
        kept, other = self.store.list_topics(since=0)
        self.assertEqual("央视曝光猪肉冒充牛腱", kept.title)
        # A double that was printed under its own number counts as printed.
        draft = DigestBuilder(self.database).build(digest_key="daily:1", window=DigestWindow(NOW - 80000, NOW + 100), title="日报",
                                                   timezone="Asia/Shanghai", created_at=NOW + 100)
        self.database.publish_digest("daily:1", self.database.save_digest(draft).version, NOW + 100)
        self.store.merge(kept.topic_id, other.topic_id)
        self.assertEqual({other.topic_id}, self.store.published_topic_ids(since=0))
        # Not at every new topic: the table is read once in half an hour.
        self.read("头条", "另一家超市用猪肉冒充羊肉", at=NOW + 60)
        self.transport.table = None
        asyncio.run(desk.process_once(NOW + 60))
        self.assertIsNone(self.transport.table)

    def test_outage_waits_then_uses_the_rule_and_says_so(self) -> None:
        self.read("百度", "出租车司机辱骂乘客 警方通报", "某歌手演唱会")
        desk = self.desk(ModelError("quota", "empty"))
        self.assertEqual(0, asyncio.run(desk.process_once(NOW + 60)))
        self.assertEqual(2, asyncio.run(desk.process_once(NOW + 4 * 3600)))
        topic, = self.store.list_topics(since=0)
        self.assertIsNone(topic.judged_by)
        self.assertIn("未经 AI", topic.reason_zh)

    def test_a_topic_no_model_answers_is_not_asked_for_ever(self) -> None:
        self.read("百度", "某地学生餐费争议 校方通报", "湖北一超市用猪肉冒充牛腱")

        def careless(payload):  # type: ignore[no-untyped-def]
            answer = self.accept_all(payload)
            answer["topics"] = [row for row in answer["topics"] if "猪肉" in row["title_zh"]]
            answer["topics"] = [{**row, "value": "4"} for row in answer["topics"]]
            return answer

        desk = self.desk(careless)
        for step in range(8):
            asyncio.run(desk.process_once(NOW + 60 * step))
        self.assertLessEqual(self.transport.asked, 6)
        self.assertEqual([], self.store.list_unjudged(since=0, limit=5))
        self.assertEqual({"m", None}, {item.judged_by for item in self.store.list_topics(since=0)})

    def test_answers_are_checked_row_by_row(self) -> None:
        self.read("百度", "话题甲的标题", "话题乙的标题", "话题丙的标题")
        topics = self.store.list_unjudged(since=0, limit=9)
        verdicts = parse_social(json.dumps({"topics": [
            {"id": 1, "social": True, "category": "编造的类别", "value": 5, "title_zh": "甲", "why_zh": "", "same": 9},
            {"id": 2, "social": True, "value": 7, "title_zh": "乙", "why_zh": ""}, {"id": 3, "social": False}, {"id": 8, "social": False}]}), topics, [])
        self.assertEqual({topics[0].topic_id, topics[2].topic_id}, set(verdicts))
        self.assertEqual(("其他社会议题", None), (verdicts[topics[0].topic_id].category, verdicts[topics[0].topic_id].same_known))
        with self.assertRaises(ModelError):
            parse_social('{"topics":[]}', topics, [])

    def test_digest_freezes_topics_and_does_not_repeat_them(self) -> None:
        self.read("百度", "超市用猪肉冒充牛腱子出售", "美国餐馆华人厨师遇害 嫌疑人被捕")
        for topic, value in zip(self.store.list_unjudged(since=0, limit=9), (4, 5), strict=True):
            self.store.save_verdict(topic.topic_id, SocialVerdict(True, "食品药品", value, topic.title, "原因"), model="m", now=NOW)
        builder = DigestBuilder(self.database)
        first = builder.build(digest_key="daily:1", window=DigestWindow(NOW - 80000, NOW + 100), title="日报", timezone="Asia/Shanghai", created_at=NOW + 100)
        self.assertEqual([("美国餐馆华人厨师遇害 嫌疑人被捕", "INTL"), ("超市用猪肉冒充牛腱子出售", "CN")],
                         sorted(((item.title, item.region) for item in first.social), key=lambda item: item[1], reverse=True))
        self.assertIn("2 个社会热点", first.summary)
        saved = self.database.publish_digest("daily:1", self.database.save_digest(first).version, NOW + 100)
        self.store.save_verdict(first.social[0].topic_id, SocialVerdict(True, "食品药品", 3, "后来改了", ""), model="m", now=NOW)
        self.assertEqual(first.social, self.database.get_digest("daily:1", saved.version).social)  # type: ignore[union-attr]
        self.database.enqueue_digest_notification(saved, topic="eos-news", click_url="", now=NOW + 101)
        self.assertIn("· 超市用猪肉冒充牛腱子出售", self.database.connection.execute("SELECT message FROM alerts").fetchone()[0])
        second = builder.build(digest_key="daily:2", window=DigestWindow(NOW - 100, NOW + 80000), title="日报", timezone="Asia/Shanghai", created_at=NOW + 80000)
        self.assertEqual((), second.social)

    def test_selection_balances_home_and_abroad(self) -> None:
        self.read("百度", *(WORDS[number] * 3 for number in range(9)))
        self.read("纽约时报", *(f"{name * 2} {name * 3} {name * 4} {name * 5}" for name in "abcdefghi"), region="INTL")
        topics = [replace(item, value=4) for item in self.store.list_unjudged(since=0, limit=40)]
        chosen = select_for_digest([*topics, replace(topics[0], topic_id=999, value=2)])
        self.assertEqual((6, 4), (sum(present_topic(item).region == "CN" for item in chosen), sum(present_topic(item).region == "INTL" for item in chosen)))
        self.assertEqual(["CN", "INTL", "CN", "INTL", "CN", "CN", "INTL", "CN", "INTL", "CN"], [present_topic(item).region for item in chosen])

    def test_home_and_abroad_are_read_through_each_other(self) -> None:
        self.read("百度", *(WORDS[number] * 3 for number in range(9)))
        self.read("纽约时报", *(f"{name * 2} {name * 3} {name * 4} {name * 5}" for name in "abc"), region="INTL")
        topics = self.store.list_unjudged(since=0, limit=40)
        home, abroad = ([item for item in topics if present_topic(item).region == region] for region in ("CN", "INTL"))
        mixed = mix_regions([*home, *abroad])
        self.assertEqual([0, 4, 8], [mixed.index(item) - 1 for item in abroad], "spread over the list, the first right after the first from home")
        self.assertEqual(home, [item for item in mixed if item in home], "each side keeps its order")
        self.assertEqual(home, mix_regions(home))

    def test_a_refused_topic_that_grows_is_judged_again(self) -> None:
        self.read("百度", "某地通报一起事件")
        refuse = lambda payload: {"topics": [{"id": item["id"], "social": False} for item in payload["topics"]]}  # noqa: E731
        asyncio.run(self.desk(refuse).process_once(NOW))
        self.assertEqual([], self.store.list_unjudged(since=0, limit=9))
        self.read("百度", "某地通报一起事件", at=NOW + 3 * 3600, detail="警方通报：一超市用病死猪肉加工食品出售，已流入多所学校食堂，涉案人员被控制，当地启动问责。")
        self.assertEqual(1, len(self.store.list_unjudged(since=0, limit=9)))
        asyncio.run(self.desk(refuse).process_once(NOW + 3 * 3600))
        self.read("百度", "某地通报一起事件", at=NOW + 9 * 3600)
        self.assertEqual([], self.store.list_unjudged(since=0, limit=9), "nothing more is known")

    def test_a_verdict_of_the_rule_is_replaced_once_a_model_answers(self) -> None:
        self.read("百度", "老师建议取消作业登顶热搜 校方回应", "北京地铁列车追尾 警方通报")
        asyncio.run(self.desk(ModelError("quota", "empty")).process_once(NOW + 4 * 3600))
        self.assertEqual({"accepted": 2}, self.store.totals(since=0))
        answer = lambda payload: {"topics": [{"id": item["id"], "social": "追尾" in item["t"], "category": "交通出行", "value": 5,  # noqa: E731
                                              "title_zh": item["t"], "why_zh": "", "same": None} for item in payload["topics"]]}
        for scope in ("m", "gateway"):
            self.database.ai.record_success(scope, NOW)
        asyncio.run(self.desk(answer).process_once(NOW + 5 * 3600))
        self.assertEqual({"accepted": 1, "rejected": 1}, self.store.totals(since=0))

    def test_public_danger_on_the_lists_reaches_the_news_side_once(self) -> None:
        def answer(category: str):  # type: ignore[no-untyped-def]
            return lambda payload: {"topics": [{"id": item["id"], "social": True, "category": category, "value": 5, "title_zh": item["t"], "why_zh": "",
                                                "same": None} for item in payload["topics"]]}
        self.read("百度", "北京地铁东城线两列车追尾 102人受伤")
        asyncio.run(self.desk(answer("交通出行")).process_once(NOW))
        self.read("知乎", "某公司裁员补偿引争议", at=NOW + 60)
        asyncio.run(self.desk(answer("劳动就业")).process_once(NOW + 60))
        rows = self.database.connection.execute("SELECT * FROM observations").fetchall()
        self.assertEqual(["北京地铁东城线两列车追尾 102人受伤"], [row["title"] for row in rows])
        self.assertEqual("热榜（百度）", rows[0]["publisher"])
        EventPoolProjector(self.database).project_pending(now=NOW + 120)
        self.assertEqual(1, len(self.database.list_events()))

    def test_retention_drops_chatter_first(self) -> None:
        self.read("百度", "超市用猪肉冒充牛腱子出售", "某歌手演唱会")
        asyncio.run(self.desk(self.accept_all).process_once(NOW))
        self.store.cleanup(NOW - 86400, NOW + 8 * 86400)
        self.assertEqual({"accepted": 1}, self.store.totals(since=0))
        self.store.cleanup(NOW + 86400, NOW + 90 * 86400)
        self.assertEqual({}, self.store.totals(since=0))


if __name__ == "__main__":
    unittest.main()
