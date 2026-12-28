"""What arrives is new, revised, known or too old; what stays away is noticed."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from argus.config import parse_source_config
from argus.database import Database
from argus.event_pool import EventPoolProjector
from argus.http_fetch import FetchError
from argus.models import FeedFetchResult, HotEntry, Observation
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.rss import parse_feed
from argus.rules import RuleSet
from argus.source_watch import address_and_title, away_periods, failure_reason, item_identity, judge_silence, says_something_else

NOW = 1_798_400_000
HOUR, DAY = 3600, 86400


class IngestCase(unittest.TestCase):
    source, scope, tier = "wire", "wire", "secondary"

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(Path(directory.name) / "state.db")
        self.addCleanup(self.database.close)

    def item(self, identity: str, title: str, at: int = NOW, *, source: str = "", undated: bool = False, publisher: str = "CNA", **values):  # type: ignore[no-untyped-def]
        return Observation(source or self.source, publisher, self.scope, identity, datetime.fromtimestamp(at, UTC), title, "", f"https://example.com/{len(title)}",
                           attributes={"section": "World", "source_kind": "rss", "importance": 3, "source_tier": self.tier, "topic": "world",
                                       **({"published_at_inferred": True} if undated else {})}, source_tier=self.tier, **values)

    def poll(self, now: int, *items: Observation, source: str = "", rules: RuleSet = RuleSet(())):  # type: ignore[no-untyped-def]
        return self.database.record_source_success(source or self.source, FeedFetchResult(tuple(items), None, None), rules, now, "eos")

    def rows(self, columns: str = "title") -> list[tuple]:  # type: ignore[type-arg]
        return [tuple(row) for row in self.database.connection.execute(f"SELECT {columns} FROM observations ORDER BY id")]


class IdentityTests(IngestCase):
    def test_spellings_of_one_address(self) -> None:
        self.assertEqual("https://www.boj.or.jp/a.htm", item_identity(" http://www.boj.or.jp/a.htm"))
        self.assertEqual("https://www.gov.uk/x", item_identity("https://www.gov.uk/x#2026-12-23T10:00:00Z"))
        self.assertEqual("https://www.gov.uk/x#section", item_identity("https://www.gov.uk/x#section"))
        self.assertEqual("https://www.bbc.co.uk/news/articles/c1", item_identity("https://www.bbc.co.uk/news/articles/c1#3"))
        self.assertEqual("https://example.com/list#3", item_identity("https://example.com/list#3"))
        self.assertEqual("TQPLBXRKV2TC00", item_identity("TQPLBXRKV2TC00"))

    def test_http_and_https_are_one_item_also_for_rows_of_older_versions(self) -> None:
        self.poll(NOW)
        self.database.connection.execute(
            "INSERT INTO observations(source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json) "
            "VALUES('wire','CNA','wire','http://example.com/old',?,?,'Old spelling','','','{}'),"
            "('wire','CNA','wire','https://example.com/doc#2026-12-01T00:00:00Z',?,?,'Edited page','','','{}')", (NOW, NOW, NOW, NOW))
        self.database.connection.commit()
        report = self.poll(NOW + 60, self.item("https://example.com/old", "Old spelling"), self.item("http://example.com/new", "New page"),
                           self.item("https://example.com/new", "New page"), self.item("https://example.com/doc#2026-12-27T09:00:00Z", "Edited page"))
        self.assertEqual(1, report.inserted_observations)
        self.assertEqual("https://example.com/new", self.rows("external_id")[-1][0])
        self.assertEqual(0, self.poll(NOW + 120, self.item("https://example.com/new#2026-12-28T09:00:00Z", "New page")).inserted_observations)

    def test_entries_without_an_identifier_are_known_by_their_address(self) -> None:
        def feed(*rows: tuple[str, str]) -> tuple[Observation, ...]:
            body = "".join(f"<item><title>{title}</title><link>https://www.chinanews.com.cn/{link}</link></item>" for link, title in rows)
            raw = NEWS_SOURCE_CATALOG.source_template("china_news_service", "china", "wire", enabled=True, user_confirmed=True)
            return parse_feed(f"<rss><channel>{body}</channel></rss>".encode(), parse_source_config({**raw, "dedupe_scope": "wire"}))

        self.poll(NOW)
        first = feed(("a.shtml", "某地发生火灾 已致3人死亡"), ("b.shtml", "会议在京开幕"))
        # As an older version stored it.
        self.poll(NOW + 60, *(replace(item, external_id=address_and_title(item.url, item.title)) for item in first))
        self.assertEqual(0, self.poll(NOW + 120, *first).inserted_observations)
        self.poll(NOW + 180, *feed(("c.shtml", "某地发生地震 已致3人死亡")))
        self.assertEqual(1, self.poll(NOW + 240, *feed(("c.shtml", "某地发生地震 已致31人死亡"))).inserted_observations)
        self.assertEqual("https://www.chinanews.com.cn/c.shtml", self.rows("external_id")[-1][0])
        self.assertEqual(2, len({item.external_id for item in feed(("live", "第一条"), ("live", "第二条"))}))

    def test_known_items_are_not_assessed_again(self) -> None:
        from unittest.mock import patch
        items = [self.item(str(index), f"Minister opens bridge number {index}") for index in range(50)]
        self.poll(NOW, *items)
        with patch("argus.sqlite_ingest.analyze_observation") as assess:
            self.poll(NOW + 60, *items)
        assess.assert_not_called()


class RetentionTests(IngestCase):
    def test_a_list_that_keeps_old_items_never_makes_them_new_again(self) -> None:
        dated, undated = self.item("dated", "Regulation on audits published"), self.item("undated", "Chip maker wins order", undated=True)
        self.poll(NOW, dated, undated)
        for day in range(1, 95):
            now = NOW + day * DAY
            self.assertEqual(0, self.poll(now, dated, replace(undated, published_at=datetime.fromtimestamp(now, UTC))).inserted_observations, day)
            self.database.cleanup(now - 90 * DAY)
        self.assertEqual([], self.rows())
        # Gone from the list for two months and back: a date tells, and without
        # one the memory does.
        later = NOW + 160 * DAY
        self.database.review_silent_sources(later, "eos")
        report = self.poll(later, dated, replace(undated, published_at=datetime.fromtimestamp(later, UTC)))
        self.assertEqual(0, report.inserted_observations)

    def test_old_pages_are_archive_only_on_the_first_poll(self) -> None:
        old = self.item("old", "Regulation of 2022", NOW - 1500 * DAY)
        self.assertEqual(1, self.poll(NOW, old).inserted_observations)
        self.assertEqual(0, self.poll(NOW + 60, self.item("older", "Regulation of 2021", NOW - 1800 * DAY)).inserted_observations)

    def test_memory_is_written_once_a_day_and_forgotten_after_a_month(self) -> None:
        self.poll(NOW, self.item("a", "Bridge opens"))
        self.poll(NOW + HOUR, self.item("a", "Bridge opens"))
        self.assertEqual(NOW, self.database.connection.execute("SELECT last_listed_at FROM seen_items").fetchone()[0])
        self.poll(NOW + 2 * DAY, self.item("a", "Bridge opens"))
        self.assertEqual(NOW + 2 * DAY, self.database.connection.execute("SELECT last_listed_at FROM seen_items").fetchone()[0])
        self.database.review_silent_sources(NOW + 40 * DAY, "eos")
        self.assertEqual(0, self.database.connection.execute("SELECT COUNT(*) FROM seen_items").fetchone()[0])


class RevisionTests(IngestCase):
    def test_polish_is_not_news_but_another_fact_is(self) -> None:
        for before, after, expected in (
            ("Bus crash in Lagos leaves at least 5 dead", "Bus crash in Lagos leaves at least 120 dead", True),
            ("M 6.4 - 75 km ENE of Shikotan, Russia", "M 7.7 - 75 km ENE of Shikotan, Russia", True),
            ("M 7.6 - Panama", "M 7.7 - Panama", True),
            ("Company X agrees to buy Company Y", "Regulators block takeover as talks collapse in Brussels", True),
            ("某地发生火灾 已致3人死亡", "某地发生火灾 已致31人死亡", True),
            ("Fed holds rates steady", "Fed Holds Rates Steady!", False),
            ("Fed holds rates steady", "LIVE UPDATES: Fed holds rates steady", False),
            ("Futures rise 0.41% before Fed decision", "Futures rise 0.43% before Fed decision", False),
            ("Trump says tariffs on steel will rise", "Trump says that tariffs on steel will rise soon", False),
        ):
            with self.subTest(after=after):
                self.assertEqual(expected, says_something_else(before, after))

    def test_an_escalation_is_stored_beside_the_first_version_and_joins_its_event(self) -> None:
        self.poll(NOW - HOUR)
        self.poll(NOW, self.item("s1", "Bus crash in Lagos leaves at least 5 dead", NOW - 600))
        projector = EventPoolProjector(self.database)
        projector.project_pending(now=NOW)
        report = self.poll(NOW + 9 * HOUR, self.item("s1", "Bus crash in Lagos leaves at least 120 dead", NOW - 600))
        self.assertEqual(1, report.inserted_observations)
        first, second = self.rows("external_id,title,published_at,attributes_json")
        self.assertEqual("s1", second[0])
        self.assertNotEqual("s1", first[0])
        # New is what the page says since this poll, not when it was opened.
        self.assertEqual(NOW + 9 * HOUR, second[2])
        self.assertEqual((1, "Bus crash in Lagos leaves at least 5 dead", NOW - 600),
                         tuple(json.loads(second[3])[name] for name in ("revises", "earlier_title", "first_published_at")))
        projector.project_pending(now=NOW + 9 * HOUR)
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])

    def test_an_official_earthquake_keeps_its_event(self) -> None:
        self.source, self.scope, self.tier = "usgs_earthquakes_significant_month", "usgs_earthquakes", "primary"
        identity = "urn:earthquake-usgs-gov:us:7000abcd"
        self.poll(NOW - HOUR)
        projector = EventPoolProjector(self.database)
        for minute, magnitude in ((0, "6.4"), (5, "7.7")):
            self.poll(NOW + minute * 60, self.item(identity, f"M {magnitude} - 34 km SE of Example, Panama", NOW))
            projector.project_pending(now=NOW + minute * 60)
        self.assertEqual(["M 6.4 - 34 km SE of Example, Panama", "M 7.7 - 34 km SE of Example, Panama"], [row[0] for row in self.rows()])
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])

    def test_two_versions_served_in_turn_are_stored_once_each(self) -> None:
        self.poll(NOW)
        five, many = "Bus crash in Lagos leaves at least 5 dead", "Bus crash in Lagos leaves at least 120 dead"
        for index in range(12):
            self.poll(NOW + index * 120, self.item("s1", many if index % 2 else five))
        self.assertEqual([five, many], [row[0] for row in self.rows()])
        self.assertEqual(1, len(self.database.connection.execute("SELECT other_titles FROM seen_items").fetchone()[0].splitlines()))

    def test_the_first_poll_after_the_upgrade_takes_headlines_as_they_are(self) -> None:
        self.poll(NOW, self.item("s1", "Bus crash in Lagos leaves at least 5 dead"))
        self.database.connection.execute("DELETE FROM seen_items")
        self.database.connection.commit()
        changed = self.item("s1", "Bus crash in Lagos leaves at least 120 dead")
        self.assertEqual([0, 0], [self.poll(NOW + index * 600, changed).inserted_observations for index in (1, 2)])
        self.assertEqual(1, self.poll(NOW + 1800, self.item("s1", "Bus crash in Lagos leaves at least 300 dead")).inserted_observations)

    def test_edits_of_old_items_other_sections_and_live_pages_stay_quiet(self) -> None:
        self.poll(NOW, source="markets")
        self.poll(NOW)
        self.poll(NOW + 1, self.item("s1", "Bus crash in Lagos leaves at least 5 dead"))
        self.assertEqual(0, self.poll(NOW + 2, self.item("s1", "Lagos: 120 victims", source="markets"), source="markets").inserted_observations)
        self.assertEqual(0, self.poll(NOW + 5 * DAY, self.item("s1", "Bus crash in Lagos leaves at least 200 dead")).inserted_observations)
        self.poll(NOW + 10, self.item("live", "Shelling kills 3 in Kharkiv"))
        stored = sum(self.poll(NOW + 60 * index, self.item("live", f"Shelling kills {index * 10} in Kharkiv")).inserted_observations for index in range(1, 30))
        self.assertLessEqual(stored, 6)


class OutageTests(IngestCase):
    def fail(self, source: str, now: int, error: object = "feed returned HTTP 503") -> bool:  # type: ignore[override]
        return self.database.record_source_failure(source, error, 3, "eos", now)  # type: ignore[arg-type]

    def register(self, *names: str, kind: str = "rss") -> None:
        self.database.sync_source_runtime([(name, kind, True, 600) for name in names], set(names), config_revision=None, now=NOW)
        for index, name in enumerate(names):
            self.poll(NOW - HOUR, self.item(f"{name}-1", f"Report number {index} of {name}", source=name, publisher=f"报社{name}"), source=name)

    def messages(self) -> list[tuple[str, str, int]]:
        return [tuple(row) for row in self.database.connection.execute("SELECT title,message,priority FROM alerts ORDER BY id")]  # type: ignore[misc]

    def test_a_news_source_is_reported_after_six_hours_in_plain_words(self) -> None:
        self.register("a")
        told = [minute for minute in range(0, 9 * 60, 10) if self.fail("a", NOW + minute * 60, FetchError("server returned HTTP 403", kind="http_403", status=403))]
        self.assertEqual([360], told)
        (title, message, priority), = self.messages()
        self.assertEqual("报社a已 6 小时读不到", title)
        self.assertIn("网站拒绝访问（403）", message)
        self.assertIn("月", message)
        self.assertLessEqual(priority, 3)
        state = self.database.connection.execute("SELECT last_http_status,last_error_kind FROM collector_state WHERE source_id='a'").fetchone()
        self.assertEqual((403, "http_403"), tuple(state))
        self.assertTrue(self.poll(NOW + 10 * HOUR, source="a").recovery_queued)
        self.assertIn("报社a", self.messages()[-1][0])
        # Broken again after the good news: a new outage, reported like the first.
        self.assertEqual([360], [minute for minute in range(0, 9 * 60, 10) if self.fail("a", NOW + 11 * HOUR + minute * 60)])

    def test_several_sources_are_one_message_and_one_recovery(self) -> None:
        self.register("a", "b", "c")
        for minute in range(0, 7 * 60, 10):
            for index, name in enumerate("abc"):
                self.fail(name, NOW + minute * 60 + index)
        self.assertEqual(["3 个来源长时间读不到"], [item[0] for item in self.messages()])
        self.assertFalse(self.poll(NOW + 8 * HOUR, source="a").recovery_queued)
        self.assertFalse(self.poll(NOW + 8 * HOUR, source="b").recovery_queued)
        self.assertTrue(self.poll(NOW + 8 * HOUR, source="c").recovery_queued)
        self.assertEqual("3 个来源已恢复", self.messages()[-1][0])
        self.assertEqual({"recovered"}, {row["status"] for row in self.database.list_incidents()})

    def test_widespread_outage_is_one_message_and_the_leftover_is_reported_later(self) -> None:
        names = [f"s{index}" for index in range(12)]
        self.register(*names)
        for minute in range(0, 20 * 60, 20):
            for name in names:
                self.fail(name, NOW + minute * 60, "feed host resolution failed: gaierror")
        self.assertEqual(["新闻采集大面积中断：12 个来源读不到"], [item[0] for item in self.messages()])
        back = NOW + 20 * HOUR
        for name in names[1:]:
            self.poll(back, source=name)
        title, message, _ = self.messages()[-1]
        self.assertEqual("新闻采集已恢复", title)
        self.assertIn("20 小时", message)
        self.assertEqual(2, len(self.messages()))
        told = [hour for hour in range(1, 48) if self.fail("s0", back + hour * HOUR)]
        self.assertEqual([6], told)
        self.assertIn("报社s0", self.messages()[-1][0])

    def test_long_gone_sources_do_not_disguise_a_new_one(self) -> None:
        names = [f"s{index}" for index in range(5)]
        self.register(*names, "fed")
        for index, name in enumerate(names):
            for hour in range(0, 60, 2):
                self.fail(name, NOW + index * 5 * HOUR + hour * HOUR)
        before = len(self.messages())
        self.assertTrue(any(self.fail("fed", NOW + 90 * HOUR + hour * HOUR) for hour in range(8)))
        self.assertEqual("报社fed已 6 小时读不到", self.messages()[before][0])

    def test_the_server_check_itself_is_urgent(self) -> None:
        self.database.preferences.set_quiet_hours("00:00", "00:00", "test", 0)
        self.register("host", kind="host")
        self.assertEqual([False, False, True], [self.fail("host", NOW + index * 60, "OSError") for index in range(3)])
        self.assertEqual(("服务器自检停了", 4), (self.messages()[0][0], self.messages()[0][2]))

    def test_switched_off_source_closes_its_incident(self) -> None:
        self.register("a")
        for hour in range(8):
            self.fail("a", NOW + hour * HOUR)
        self.assertEqual("open", self.database.list_incidents()[0]["status"])
        self.database.sync_source_runtime([("a", "rss", False, 600)], set(), config_revision=1, now=NOW + 9 * HOUR)
        self.assertEqual("recovered", self.database.list_incidents()[0]["status"])
        self.assertEqual([], self.database.source_problems(NOW + 9 * HOUR))

    def test_reasons_are_words(self) -> None:
        for kind, error, expected in (
            ("dns", "", "查不到网站地址"), ("FeedError", "FeedError: feed returned HTTP 404", "网址已失效（404）"), ("http_503", "", "对方服务器出错（503）"),
            ("stale", "", "网站能打开，但内容早就不更新了"), ("timed_out", "", "网站没有回应"), ("FeedError", "official index contained no links", "网页格式变了，读不出内容"),
        ):
            self.assertEqual(expected, failure_reason(kind, error))


class SilenceTests(IngestCase):
    def test_history_decides_and_the_absence_of_this_server_does_not_count(self) -> None:
        busy = [NOW + index * 2 * HOUR for index in range(24 * 12)]
        self.assertFalse(judge_silence(busy, busy[-1] + 20 * HOUR, []).unusual)  # type: ignore[union-attr]
        self.assertTrue(judge_silence(busy, busy[-1] + 25 * HOUR, []).unusual)  # type: ignore[union-attr]
        weekly = [NOW + index * 7 * DAY for index in range(12)]
        self.assertFalse(judge_silence(weekly, weekly[-1] + 20 * DAY, []).unusual)  # type: ignore[union-attr]
        self.assertTrue(judge_silence(weekly, weekly[-1] + 22 * DAY, []).unusual)  # type: ignore[union-attr]
        self.assertIsNone(judge_silence(weekly[:5], weekly[4] + 90 * DAY, []))
        away = away_periods([busy[-1], busy[-1] + 30 * HOUR])
        self.assertFalse(judge_silence(busy, busy[-1] + 40 * HOUR, away).unusual)  # type: ignore[union-attr]

    def fill(self, days: int, *names: str) -> int:
        with self.database.unit_of_work():
            for index in range(days * 12):
                for name in names:
                    self.database.connection.execute(
                        "INSERT INTO observations(source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json) "
                        "VALUES(?,?,?,?,?,?,'x','','','{}')", (name, f"报社{name}", name, f"{name}{index}", NOW + index * 7200, NOW + index * 7200))
        return NOW + (days * 12 - 1) * 7200

    def test_a_feed_that_stands_still_is_told_once_and_shown_as_a_problem(self) -> None:
        names = ["frozen", "a", "b", "c", "d"]
        self.database.sync_source_runtime([(name, "rss", True, 600) for name in names], set(names), config_revision=None, now=NOW)
        end = self.fill(20, *names)
        for hour in range(0, 72):
            now = end + hour * HOUR
            for name in names:
                items = [] if name == "frozen" else [replace(self.item(f"{name}-{hour}", f"Report {name} {hour}", now, source=name, publisher=f"报社{name}"), dedupe_scope=name)]
                self.poll(now, *items, source=name)
        rows = [tuple(row) for row in self.database.connection.execute("SELECT title,message,priority FROM alerts")]
        self.assertEqual(["报社frozen很久没有新内容"], [row[0] for row in rows])
        self.assertIn("平时最多隔 2 小时", rows[0][1])
        self.assertEqual(2, rows[0][2])
        problem, = self.database.source_problems(now)
        self.assertEqual(("frozen", "quiet"), (problem["source_id"], problem["kind"]))
        self.poll(now + HOUR, replace(self.item("back", "It moves again", now, source="frozen"), dedupe_scope="frozen"), source="frozen")
        self.assertEqual([], self.database.source_problems(now + HOUR))

    def test_a_hot_list_that_stands_still_is_noticed(self) -> None:
        names = ["board", "other"]
        self.database.sync_source_runtime([(name, "hot_board", True, 600) for name in names], set(names), config_revision=None, now=NOW)

        def read(name: str, now: int, *titles: str) -> None:
            self.database.record_source_success(name, FeedFetchResult((), None, None, hot_entries=tuple(
                HotEntry(index + 1, title) for index, title in enumerate(titles))), RuleSet(()), now, "eos")

        for index in range(6 * 30):
            now = NOW + index * 600
            read("board", now, "话题一", f"话题{index if index < 60 else 60}")
            read("other", now, f"事件{index}")
        self.assertEqual(["board"], [item["source_id"] for item in self.database.source_problems(now)])
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
