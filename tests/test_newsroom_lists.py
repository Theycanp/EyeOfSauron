"""Chinese newsrooms without a feed: what the reader makes of their public pages."""
from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime

from argus.config import parse_source_config
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.news_rollout import AUDIT_ADDITIONS, plan_audit
from argus.official_list import _READERS, OfficialListCollector
from argus.provider_validation import INDEX_FORMATS
from argus.rss import FeedError


def read(entry: str, feed: str, payload: str):  # type: ignore[no-untyped-def]
    raw = NEWS_SOURCE_CATALOG.source_template(entry, feed, f"{entry}_{feed}", enabled=True, user_confirmed=True)
    return OfficialListCollector(parse_source_config(raw)).parse_payload(payload.encode())


class NewsroomListTests(unittest.TestCase):
    def test_every_format_the_settings_allow_has_a_reader(self) -> None:
        self.assertEqual(INDEX_FORMATS, set(_READERS))

    def test_zaobao_page_gives_headlines_dated_by_day(self) -> None:
        card = ('<li><a aria-label="{0}" href="/news/china/story20261228-{1}"></a><a href="/news/china/story20261228-{1}"><h3>{0}</h3></a>'
                '<div class="timestamp"></div></li>')
        items = read("zaobao", "china", "<ul>" + card.format("海南省长督导物流园整改：查清谁在通风报信", 10212598)
                     + card.format("中国AI法草案提请人大常委会会议初次审议", 10212467)
                     + '<a href="/news/world/story20261228-10212000">日本处决两死囚 其中一人杀害19名残障者</a><a href="/news/china/">更多中国新闻报道</a></ul>')
        self.assertEqual(["海南省长督导物流园整改：查清谁在通风报信", "中国AI法草案提请人大常委会会议初次审议"], sorted((item.title for item in items), reverse=True))
        self.assertTrue(all(item.attributes["published_date_only"] for item in items))
        self.assertEqual("https://www.zaobao.com.sg/news/china/story20261228-10212467", min(item.url or "" for item in items))

    def test_huanqiu_list_and_page_give_the_minute(self) -> None:
        rolling = json.dumps({"list": [
            {"aid": "4Ubi0q5gBXQ", "title": "莫桑比克北部发生恐怖袭击致至少34人死亡", "summary": "当地警方28日通报。", "ctime": "1798415087283",
             "host": "world.huanqiu.com"}, {"aid": ""}, {}]}, ensure_ascii=False)
        [item] = read("huanqiu", "world", rolling)
        self.assertEqual(("莫桑比克北部发生恐怖袭击致至少34人死亡", "当地警方28日通报。"), (item.title, item.summary))
        self.assertEqual(datetime.fromtimestamp(1798415087, UTC), (item.published_at or datetime.min).replace(microsecond=0))
        self.assertNotIn("published_date_only", item.attributes)
        field = '<textarea class="item-{}">{}</textarea>'.format
        page = "".join('<div class="item">' + "".join(field(*pair) for pair in item) + "</div>" for item in (
            (("aid", "4UblKnrrkS4"), ("addltype", "article"), ("title", "水果店6个苹果卖2178元，门店回应"), ("cnf-host", "society.huanqiu.com"), ("time", "1798417731094")),
            (("aid", "4UblKnrrkS5"), ("title", "没有时间的条目不会借用邻居的时间"), ("cnf-host", "society.huanqiu.com"), ("time", "")),
            (("aid", "4UblKnrrkS6"), ("title", "指向别的网站的条目不会被收下"), ("cnf-host", "example.com"), ("time", "1798417731094"))))
        self.assertEqual(["https://society.huanqiu.com/article/4UblKnrrkS4"], [item.url for item in read("huanqiu", "society", page)])

    def test_sina_list_keeps_the_first_paragraph(self) -> None:
        payload = json.dumps({"result": {"data": [
            {"url": "https://finance.sina.com.cn/tech/2026-12-28/doc-inkfr1.shtml", "title": "金蝶紧急要求关停银企直联支付服务", "ctime": "1798428023",
             "intro": "新浪科技讯\u3000近日，有媒体爆料称……"},
            {"url": "https://example.com/doc-1.shtml", "title": "别的网站上的内容", "ctime": "1798428023"}]}})
        [item] = read("sina_technology", "roll", payload)
        self.assertEqual(datetime.fromtimestamp(1798428023, UTC), item.published_at)
        self.assertTrue(item.summary.startswith("新浪科技讯 近日"))

    def test_a_changed_page_is_an_error_and_not_an_empty_list(self) -> None:
        for entry, feed, payload in (("sina_technology", "roll", '{"result":{"status":{"code":11}}}'), ("huanqiu", "world", '{"code":1}'),
                                     ("huanqiu", "society", "<html><p>维护中</p></html>"), ("zaobao", "china", "<html></html>")):
            with self.subTest(entry=entry, feed=feed), self.assertRaises(FeedError):
                read(entry, feed, payload)

    def test_the_audit_adds_them_once_and_leaves_an_owner_choice_alone(self) -> None:
        planned, changes = plan_audit({"sources": [], "rules": []})
        added = {f"{entry}_{feed}" for entry, feed, _ in AUDIT_ADDITIONS}
        self.assertLessEqual(added, {item["id"] for item in changes["added"]})
        next(item for item in planned["sources"] if item["id"] == "zaobao_china")["enabled"] = False
        again, changes = plan_audit(planned)
        self.assertEqual([], changes["added"])
        self.assertEqual(planned, again)


if __name__ == "__main__":
    unittest.main()
