"""What the console's pages receive, and what they may change."""

from __future__ import annotations

import json
import unittest
from datetime import datetime
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

from argus.ai_gateway import GATEWAY_SCOPE
from argus.attention import AttentionReport, AttentionSettings, EventJudgement, decide_attention
from argus.digest import DigestCluster, DigestDocument
from argus.models import AlertCandidate, HotEntry, Quote
from argus.reminders import parse_reminder
from argus.social_topics import SocialVerdict

from admin_helpers import ConsoleTestCase
import test_event_page_consistency as fixtures

HOUR, DAY = 3600, 86400
FEED = {
    "kind": "rss", "publisher": "Example", "section": "News", "url": "https://example.com/feed.xml", "allowed_hosts": ["example.com"],
    "enabled": True, "poll_interval_seconds": 300, "request_timeout_seconds": 20, "request_attempts": 3, "retry_base_seconds": 2,
    "max_response_bytes": 2097152,
}


def source(identifier: str, **changes: Any) -> dict[str, Any]:
    return {**FEED, "id": identifier, "dedupe_scope": identifier, **changes}


def rule(identifier: str, *source_ids: str) -> dict[str, Any]:
    return {"id": identifier, "kind": "weighted_text", "source_ids": list(source_ids), "threshold": 1, "max_item_age_seconds": 86400,
            "notification_title": identifier, "priority": 3, "tags": ["bell"],
            "patterns": [{"label": "all", "regex": ".", "title_weight": 2, "summary_weight": 1}]}


class ConfigurationTests(ConsoleTestCase):
    def prepare(self) -> None:
        self.store.write({
            "sources": [source("one"), source("two"), source("three")],
            "rules": [rule("shared", "one", "two", "three"), rule("own", "one"), rule("other", "two")],
            "analysis": {"enabled": True, "api_enabled": False, "timeout_seconds": 45, "region_weights": {"EUROPE": 4}},
            "digest": {"enabled": True, "daily_time": "20:00", "notify": False, "item_limit": 12},
        })

    def test_deleting_a_source_keeps_the_rules_other_sources_use(self) -> None:
        status, payload, _ = self.call("/api/source-bundles/one", method="DELETE", revision=1)
        self.assertEqual((200, True, ["own"], ["shared"], 2),
                         (status, payload["removed"], payload["removed_rules"], payload["changed_rules"], payload["revision"]))
        saved = self.store.read()
        self.assertEqual({"shared": ["two", "three"], "other": ["two"]}, {item["id"]: item["source_ids"] for item in saved["rules"]})
        self.assertEqual(["two", "three"], [item["id"] for item in saved["sources"]])
        status, payload, _ = self.call("/api/source-bundles/one", method="DELETE", revision=2)
        self.assertEqual((200, False, 2), (status, payload["removed"], payload["revision"]))

    def test_every_change_of_the_configuration_names_its_revision(self) -> None:
        for path, data, method in (
            ("/api/analysis", {"enabled": True}, "POST"), ("/api/digest-config", {"enabled": True}, "POST"), ("/api/sources", source("four"), "POST"),
            ("/api/rules", rule("new", "two"), "POST"), ("/api/source-bundles", {"source": source("four")}, "POST"),
            ("/api/source-bundles/one", None, "DELETE"), ("/api/rules/own", None, "DELETE"), ("/api/sources/one/disable", {}, "POST"),
            ("/api/revisions/1/rollback", {}, "POST"), ("/api/attention", {}, "POST"), ("/api/ai", {}, "POST"),
        ):
            with self.subTest(path=path):
                self.assertEqual(400, self.call(path, data, method=method)[0])
        self.assertEqual(1, self.store.revision)
        for path, data, method in (("/api/sources/one/disable", {}, "POST"), ("/api/rules/own", None, "DELETE"), ("/api/analysis", {"enabled": True}, "POST")):
            with self.subTest(path=path):
                status, payload, _ = self.call(path, data, method=method, revision=7)
                self.assertEqual((409, "revision_conflict"), (status, payload["code"]))
        self.assertTrue(self.call("/api/rules/own", method="DELETE", revision=1)[1]["removed"])
        self.assertEqual(["shared", "other"], [item["id"] for item in self.store.read()["rules"]])

    def test_a_policy_is_changed_field_by_field_and_never_emptied(self) -> None:
        for path in ("/api/analysis", "/api/digest-config"):
            for data in ({"timezone": "UTC"}, {"enabled": "yes"}):
                self.assertEqual(400, self.call(path, data, revision=1)[0])
        self.assertEqual(200, self.call("/api/analysis", {"enabled": True, "timeout_seconds": 46}, revision=1)[0])
        self.assertEqual({"enabled": True, "api_enabled": False, "timeout_seconds": 46, "region_weights": {"EUROPE": 4}}, self.store.read()["analysis"])
        self.assertEqual(200, self.call("/api/digest-config", {"enabled": False}, revision=2)[0])
        self.assertEqual({"enabled": False, "daily_time": "20:00", "notify": False, "item_limit": 12}, self.store.read()["digest"])


class PageTests(ConsoleTestCase):
    def prepare(self) -> None:
        self.sequence = 0
        self.zone = ZoneInfo("Asia/Shanghai")
        # The digest of the day before yesterday's evening must not depend on the hour this test runs at.
        self.store.write({"sources": [source("ft"), source("silent", publisher="Quiet"), source("board", kind="hot_board", publisher="微博", settings={"board_format": "baidu"})],
                          "rules": [], "digest": {"enabled": True, "notify": False}})
        self.database.sync_source_runtime(
            [("ft", "rss", True, 300), ("silent", "rss", True, 300), ("board", "hot_board", True, 300), ("host", "host", True, 300)],
            {"ft", "silent", "board", "host"}, config_revision=1, now=self.now)
        self.database.register_engine("test", started_at=self.now, applied_revision=1, code_version="test", configured_sources=3, active_sources=3)
        self.publish_digest((datetime.fromtimestamp(self.now, self.zone)).date().isoformat())
        self.first = self.report("rates", "Fed raises rates by 50 bps", source_id="ft", publisher="FT")
        self.report("rates", "Fed raises rates by 50 bps", source_id="ft2", publisher="FT")
        self.report("rates", "Statement on policy", source_id="fed", publisher="Federal Reserve", source_tier="primary")
        self.report("chips", "Nvidia unveils a new AI chip", source_id="wire", publisher="Wire")
        self.decide("rates", 88.0)
        self.decide("chips", 50.0)
        self.database.attention.save_judgements(
            {"rates": EventJudgement(5, True, "美联储加息 50 个基点", "利率决定影响全球资金")}, counts={}, model="m", prompt_version=1, now=self.now)

    def report(self, key: str, title: str, **options: Any) -> Any:
        return fixtures.EventPageConsistencyTests.add_report(self, key, self.now - HOUR, title=title, **options)  # type: ignore[arg-type]

    def decide(self, key: str, salience: float) -> None:
        reports = self.database.attention.list_attention_reports(key, since=0)
        headline = AttentionReport(reports[0].observation_id, reports[0].title, "", "", "FT", "ft", "secondary", self.now - HOUR, self.now, salience,
                                   "event", True, ("主要央行利率决定",))
        self.database.attention.record_decision(
            key, decide_attention([headline], now=self.now, settings=AttentionSettings()), now=self.now, topic="eos", title=f"推送 {key}", message="正文")

    def publish_digest(self, date: str) -> None:
        clusters = tuple(DigestCluster(
            cluster_key=f"c{index}", title=f"第 {index} 条", summary="", score=4.0, importance=4, urgency=3, relevance=3, confidence=0.9,
            published_at=self.now - HOUR, regions=("CN",), topics=("policy",), source_ids=("ft",), observation_ids=(index,), links=("https://example.test/1",),
        ) for index in range(1, 8))
        saved = self.database.save_digest(DigestDocument(
            digest_key=f"daily:{date}", version=0, period_start=self.now - DAY, period_end=self.now, timezone="Asia/Shanghai", title=f"日报 {date}",
            summary="", generation_kind="algorithm", items=clusters, coverage=(), created_at=self.now))
        self.database.publish_digest(saved.digest_key, saved.version, self.now)

    def alert(self, key: str, **values: Any) -> int:
        with self.database.unit_of_work():
            self.database._insert_alert(AlertCandidate(**{
                "rule_id": "system.test", "dedupe_key": key, "title": key, "message": "text", "priority": 3, "tags": (), "click_url": "", "topic": "eos",
                "category": "system", **values}), None, self.now)
        return int(self.database.connection.execute("SELECT id FROM alerts WHERE dedupe_key=?", (key,)).fetchone()[0])

    def change(self, sql: str, *values: Any) -> None:
        with self.database.connection:
            self.database.connection.execute(sql, values)

    # --- status ---------------------------------------------------------------
    def problems(self) -> dict[str, str]:
        return {item["kind"]: item["text"] for item in self.get("/api/status")["problems"]}

    def test_status_is_small_and_silent_when_all_is_well(self) -> None:
        status, payload, _ = self.call("/api/status")
        self.assertEqual(200, status)
        self.assertEqual({"version", "now", "engine", "revision", "problems", "counts", "quiet_hours"}, set(payload))
        self.assertEqual({"state", "heartbeat_age_seconds"}, set(payload["engine"]))
        self.assertEqual(([], 1, {"sources": 4, "failing": 0, "pending": 1}, None),
                         (payload["problems"], payload["revision"], payload["counts"], payload["quiet_hours"]))
        self.database.preferences.set_quiet_hours("23:00", "07:00", "owner", 1)
        self.assertEqual(["23:00", "07:00"], self.get("/api/status")["quiet_hours"])
        self.assertLess(len(json.dumps(payload)), 5000)

    def test_problems_name_what_the_owner_can_act_on(self) -> None:
        lost, old, stuck = self.alert("lost"), self.alert("old"), self.alert("stuck")
        self.change("UPDATE alerts SET status='dead',dead_at=? WHERE id=?", self.now - DAY, lost)
        self.change("UPDATE alerts SET status='dead',dead_at=? WHERE id=?", self.now - 50 * DAY, old)
        self.change("UPDATE collector_state SET consecutive_failures=9,outage_started_at=? WHERE source_id='silent'", self.now - 2 * DAY)
        self.change("UPDATE collector_state SET consecutive_failures=2,outage_started_at=? WHERE source_id='ft'", self.now - HOUR)
        self.change("INSERT OR REPLACE INTO digest_failure_state(id,consecutive_failures,updated_at) VALUES(1,3,?)", self.now)
        self.database.ai.record_failure(GATEWAY_SCOPE, kind="quota", error="no credit", blocked_until=self.now + 60, now=self.now)
        found = self.problems()
        self.assertEqual({"delivery", "sources", "ai", "digest"}, set(found))
        self.assertIn("连续 3 天没有 AI 总结", found["digest"])
        self.assertIn("1 条消息没能送到手机", found["delivery"])
        self.assertEqual("Quiet已 2 天读不到：网页格式变了，读不出内容。", found["sources"])
        self.assertIn("额度用完", found["ai"])
        self.change("UPDATE alerts SET attempts=3,created_at=? WHERE id=?", self.now - 2 * HOUR, stuck)
        self.assertIn("一直发不出去，最早的一条已经等了 2 小时", self.problems()["delivery"])
        self.assertEqual(2, self.get("/api/status")["counts"]["failing"])
        for text in self.problems().values():
            self.assertNotRegex(text, r"[a-z]+_[a-z]+|死信|队列")

    def test_an_engine_that_stopped_is_the_first_problem(self) -> None:
        self.change("UPDATE engine_runtime SET heartbeat_at=? WHERE id=1", self.now - 2 * HOUR)
        self.assertEqual({"engine": "后台程序已经停了 2 小时，新闻、天气和提醒都收不到。"}, self.problems())

    def test_a_missing_digest_is_noticed_an_hour_after_its_time(self) -> None:
        for clock, expected in (("20:59", False), ("21:01", True)):
            hour, minute = clock.split(":")
            moment = datetime(2026, 12, 28, int(hour), int(minute), tzinfo=self.zone).timestamp()
            self.change("UPDATE digests SET digest_key='daily:2026-12-27'")
            self.change("UPDATE engine_runtime SET heartbeat_at=? WHERE id=1", int(moment))
            with self.subTest(clock=clock), patch("argus.admin_http.time.time", return_value=moment), \
                    patch.object(self.database, "resolve_admin_session", return_value={
                        "user_id": 3, "username": "admin", "display_name": "admin", "role": "admin", "csrf_hash": ""}):
                self.assertEqual(expected, "digest" in self.problems())

    def test_a_saved_setting_without_effect_is_a_problem_only_after_a_while(self) -> None:
        self.change("UPDATE engine_runtime SET applied_revision=0 WHERE id=1")
        self.assertNotIn("settings", self.problems())
        self.change("UPDATE config_revisions SET created_at=?", self.now - HOUR)
        self.assertIn("settings", self.problems())

    # --- today -------------------------------------------------------------------
    def test_today_leads_with_the_reviewed_chinese_and_the_most_important(self) -> None:
        store = self.database.social
        store.record_board("微博", "CN", 1.0, [HotEntry(1, "外卖员猝死引发讨论", "", "https://x.test/")], self.now)
        store.save_verdict(store.list_topics(since=0, state="new")[0].topic_id, SocialVerdict(True, "劳动就业", 4, "外卖员猝死", "反映普遍处境"), model=None, now=self.now)
        for title, delay in (("定时提醒", 600), ("开会", 1200)):
            self.database.upsert_reminder(parse_reminder({
                "title": title, "message": "选课\n第二行", "schedule_kind": "after", "delay_seconds": delay, "timezone": "UTC"}, self.now), "owner", self.now)
        self.change("INSERT OR IGNORE INTO source_runtime(source_id,kind,configured_enabled,runtime_status,expected_interval_seconds,registered_at,updated_at) "
                    "VALUES('quotes','quotes',1,'active',300,0,0)")
        with self.database.unit_of_work():
            self.database.markets.record("quotes", [Quote("sh000001", "上证", 3300.0, -5.7, self.now, 3.5), Quote("US10Y", "10年期美债", 5.02, 2.0, self.now, 16.0)], self.now)
        self.database.preferences.set("agenda", [{"at": self.now + hours * HOUR, "part": "calendar", "title": "x", "subject": f"会议 {hours}"} for hours in range(1, 40, 3)], "engine", self.now)
        payload = self.get("/api/today")
        self.assertEqual({"generated_at", "weather", "pushes", "events", "social", "markets", "agenda", "digest", "review", "reminders", "problems"}, set(payload))
        event, other = payload["events"]
        self.assertEqual({"event_key", "headline", "original", "reason", "importance", "section", "publishers", "last_at", "pushed", "talked"}, set(event))
        self.assertEqual(("rates", "美联储加息 50 个基点", "利率决定影响全球资金", 5, "news", True),
                         tuple(event[name] for name in ("event_key", "headline", "reason", "importance", "section", "pushed")))
        self.assertEqual(("chips", "technology", False, "主要央行利率决定"), tuple(other[name] for name in ("event_key", "section", "pushed", "reason")))
        self.assertEqual([("推送 rates", "rates")], [(item["title"], item["event_key"]) for item in payload["pushes"]])
        self.assertEqual([("外卖员猝死", "反映普遍处境")], [(item["title"], item["reason"]) for item in payload["social"]])
        self.assertEqual((5, "第 1 条"), (len(payload["digest"]["headlines"]), payload["digest"]["headlines"][0]))
        self.assertEqual({"digest_key", "date", "title", "headlines"}, set(payload["digest"]))
        self.assertEqual(["选课", "开会"], [item["title"] for item in payload["reminders"]])
        self.assertEqual([("indices", "股指", 1), ("yields", "国债收益率", 1)], [(group["id"], group["name"], len(group["items"])) for group in payload["markets"]])
        shares, bond = (group["items"][0] for group in payload["markets"])
        self.assertEqual({"code", "name", "title", "price", "at", "live", "unusual", "day", "month", "mood"}, set(shares))
        self.assertEqual(("上证", "上证指数", "3,300", True, None), tuple(shares[name] for name in ("name", "title", "price", "unusual", "month")))
        self.assertEqual({"change": "-5.7%", "direction": -1, "heat": 1.0, "points": [], "base": 0}, shares["day"])
        self.assertEqual(("5.02%", "+2 基点", 1, False, True), (bond["price"], bond["day"]["change"], bond["day"]["direction"], bond["unusual"], bond["live"]))
        self.assertEqual([f"会议 {hours}" for hours in range(1, 24, 3)], [item["text"] for item in payload["agenda"]])  # eight at most
        self.assertRegex(payload["agenda"][0]["when"], r"\d\d:\d\d$")
        self.assertIsNone(payload["weather"])

    def test_today_shows_the_weather_message_only_while_it_is_fresh(self) -> None:
        weather = self.database.weather
        place = weather.subscription()
        name = place.label.split("·")[-1].strip()
        latest = {"preview": {"title": f"今天 -5~3℃ 晴 · {name}", "message": "⚠ 大风\n\n现在 0℃"}}
        self.change("INSERT OR IGNORE INTO weather_state(subscription_id) VALUES(?)", place.id)
        self.change("UPDATE weather_state SET latest_json=?,last_success_at=? WHERE subscription_id=?", json.dumps(latest), self.now - HOUR, place.id)
        self.assertEqual({"place": name, "title": "今天 -5~3℃ 晴", "lines": ["⚠ 大风", "现在 0℃"], "as_of": self.now - HOUR, "warnings": []},
                         self.get("/api/today")["weather"])
        self.change("UPDATE weather_state SET last_success_at=? WHERE subscription_id=?", self.now - DAY, place.id)
        payload = self.get("/api/today")
        self.assertIsNone(payload["weather"])
        self.assertIn("weather", {item["kind"] for item in payload["problems"]})

    # --- messages ------------------------------------------------------------------
    def test_messages_hold_every_kind_and_page_through_all_of_them(self) -> None:
        self.alert("digest", rule_id="digest.daily", category="news", click_url="https://eos.example:10008/digests/daily%3A2026-12-27")
        for index in range(5):
            self.alert(f"100%_{index}", message="同一句")
        page = self.get("/api/messages?limit=4")
        self.assertEqual((7, 4), (page["total"], len(page["items"])))
        self.assertEqual({"id", "title", "message", "category", "priority", "status", "created_at", "delivered_at", "event_key", "href"}, set(page["items"][0]))
        rest = self.get(f"/api/messages?limit=4&before_id={page['next_before']}")
        self.assertEqual((7, None, ["100%_0", "digest", "推送 rates"]), (rest["total"], rest["next_before"], [item["title"] for item in rest["items"]]))
        self.assertEqual(["/digests/daily%3A2026-12-27", f"/events/{rest['items'][2]['id']}"], [item["href"] for item in rest["items"][1:]])
        self.assertEqual("rates", rest["items"][2]["event_key"])
        self.assertEqual(2, self.get("/api/messages?category=news")["total"])
        self.assertEqual((1, 5, 0), tuple(self.get(f"/api/messages?q={text}")["total"] for text in ("100%25_3", "%E5%90%8C%E4%B8%80%E5%8F%A5", "100_%25")))
        for query in ("category=mail", "limit=0", "limit=101", "before_id=x"):
            self.assertEqual(400, self.call(f"/api/messages?{query}")[0])

    def test_a_line_of_chinese_is_shown_as_a_reminder_before_it_is_saved(self) -> None:
        status, payload, _ = self.call("/api/reminders/preview", {"text": "每周一 9 点 交周报"}, role="admin")
        self.assertEqual((200, "交周报"), (status, payload["preview"]["title"]))
        self.assertEqual(3, len(payload["preview"]["next_times"]))
        self.assertEqual(400, self.call("/api/reminders/preview", {"text": "交周报"}, role="admin")[0])
        self.assertEqual([], self.call("/api/reminders", role="viewer")[1]["open"])

    def test_a_reminder_message_leads_to_its_confirmation(self) -> None:
        reminder = parse_reminder({"title": "吃药", "message": "早上", "schedule_kind": "once", "run_at": self.now + 60, "timezone": "UTC",
                                   "ack_enabled": True, "repeat_interval_seconds": 60}, self.now)
        self.database.upsert_reminder(reminder, "owner", self.now)
        self.database.enqueue_due_reminders(self.now + 60, "eos")
        occurrence = self.database.connection.execute("SELECT id FROM reminder_occurrences").fetchone()[0]
        self.assertEqual(f"/#/reminders?occurrence={occurrence}", self.get("/api/messages?category=reminders")["items"][0]["href"])

    # --- one event -------------------------------------------------------------------
    def test_a_message_carries_its_event_with_articles_and_opinion(self) -> None:
        alert_id = self.get("/api/messages")["items"][0]["id"]
        self.assertTrue(self.call("/api/news-events/rates/feedback", {"verdict": "no_push"})[1]["saved"])
        with patch("argus.sqlite_briefs.EventBriefs.get", return_value={"headline": "加息"}) as brief:
            detail = self.get(f"/api/alerts/{alert_id}")
        brief.assert_called_once_with("rates")
        event = detail["event"]
        self.assertEqual({"event_key", "title", "brief", "reports", "pushed", "section", "talk", "verdict"}, set(event))
        self.assertEqual(("rates", "rates", "美联储加息 50 个基点", {"headline": "加息"}, "no_push"),
                         (detail["event_key"], event["event_key"], event["title"], event["brief"], event["verdict"]))
        self.assertEqual([("Federal Reserve", True), ("FT", False)], [(item["publisher"], item["official"]) for item in event["reports"]])
        self.assertEqual([(alert_id, "推送 rates")], [(item["id"], item["title"]) for item in event["pushed"]])
        self.assertIn("alert", detail)
        plain = self.get(f"/api/alerts/{self.alert('plain')}")
        self.assertEqual((None, None), (plain["event_key"], plain["event"]))

    def test_the_key_of_a_merged_event_still_opens_it(self) -> None:
        self.database.merge_same_events(["rates", "chips"], actor="ai", reason="same story", now=self.now)
        for key in ("rates", "chips"):
            detail = self.get(f"/api/news-events/{key}")
            self.assertEqual(self.database.canonical_event_key("rates"), detail["event_key"])
            self.assertEqual(3, len(detail["reports"]))
            self.assertEqual(1, len(detail["pushed"]))
        self.assertEqual(self.database.canonical_event_key("rates"), self.get("/api/messages")["items"][0]["event_key"])
        self.assertEqual(404, self.call("/api/news-events/unknown")[0])

    def test_a_topic_and_its_news_point_at_each_other_and_both_are_shown(self) -> None:
        store = self.database.social
        for title in ("美联储加息引发网友热议", "外卖员猝死引发讨论"):
            store.record_board("微博", "CN", 1.0, [HotEntry(1, title, "", "https://x.test/")], self.now)
        topics = {item.title: item.topic_id for item in store.list_topics(since=0, state="new")}
        for title, topic in topics.items():
            store.save_verdict(topic, SocialVerdict(True, "劳动就业", 4, title, "反映普遍处境"), model="m", now=self.now)
        store.save_links({topics["美联储加息引发网友热议"]: "rates"}, self.now)
        shown = {item["title"]: item for item in self.get("/api/social?hours=24")["topics"]}
        self.assertEqual("rates", shown["美联储加息引发网友热议"]["news"]["event_key"])
        self.assertIsNone(shown["外卖员猝死引发讨论"]["news"])
        self.assertEqual(self.now, shown["外卖员猝死引发讨论"]["listed_at"])
        today = self.get("/api/today")
        self.assertEqual([True], [item["talked"] for item in today["events"] if item["event_key"] == "rates"])
        self.assertEqual(set(topics), {item["title"] for item in today["social"]}, "news and talk are two sides, both stay")
        self.assertEqual("反映普遍处境", self.get("/api/news-events/rates")["talk"]["reason"])
        self.assertEqual({"rates"}, {item["event_key"] for item in self.get("/api/news-events?hours=72")["events"] if item["talked"]})

    # --- digests and sources -----------------------------------------------------------
    def test_digests_page_by_date(self) -> None:
        for day in ("2026-01-01", "2026-01-02", "2026-01-03"):
            self.publish_digest(day)
        page = self.get("/api/digests?limit=2&before=2026-01-31")
        self.assertEqual((4, "2026-01-02", ["2026-01-03", "2026-01-02"]), (page["total"], page["next_before"], [item["date"] for item in page["items"]]))
        self.assertEqual({"digest_key", "date", "title", "headlines", "generated_at"}, set(page["items"][0]))
        rest = self.get("/api/digests?limit=2&before=2026-01-02")
        self.assertEqual((None, ["2026-01-01"]), (rest["next_before"], [item["date"] for item in rest["items"]]))

    def test_every_kind_of_report_has_its_own_dates_and_pages(self) -> None:
        self.publish_digest("2026-01-04")
        self.assertEqual((None, {"daily"}), (self.get("/api/today")["review"], set(self.get("/api/digest-dates")["dates"])))
        with self.database.unit_of_work():
            self.database.reviews.save("weekly:2026-01-04", 1, 2, {"name": "12月29日–1月4日", "lead": "主线", "points": [{"title": "一段"}], "events": []}, written=True, now=self.now)
        dates = self.get("/api/digest-dates")["dates"]
        self.assertEqual((["2026-01-04"], "2026-01-04", 2), (dates["weekly"], dates["daily"][-1], len(dates["daily"])))
        page = self.get("/api/digests?kind=weekly")
        self.assertEqual((1, None, [("weekly:2026-01-04", "2026-01-04", ["一段"])]),
                         (page["total"], page["next_before"], [(item["digest_key"], item["date"], item["headlines"]) for item in page["items"]]))
        self.assertEqual({"daily"}, {item["digest_key"].partition(":")[0] for item in self.get("/api/digests")["items"]})
        self.assertEqual(0, self.get("/api/digests?kind=yearly")["total"])
        self.assertEqual(("weekly", True, "主线"), tuple(self.get("/api/reviews/weekly%3A2026-01-04")["review"][name] for name in ("kind", "written", "lead")))
        self.assertEqual({"digest_key": "weekly:2026-01-04", "kind": "weekly", "name": "12月29日–1月4日", "lead": "主线"}, self.get("/api/today")["review"])

    def test_the_source_report_says_what_each_source_contributed(self) -> None:
        self.change("UPDATE observations SET salience=90,importance=5 WHERE id=?", self.first.observation_id)
        self.change("UPDATE alerts SET status='delivered',observation_id=?", self.first.observation_id)
        self.change("UPDATE collector_state SET consecutive_failures=1,outage_started_at=? WHERE source_id='silent'", self.now - DAY)
        self.database.social.record_board("微博", "CN", 1.0, [HotEntry(1, "话题", "", "https://x.test/")], self.now)
        report = self.get("/api/source-report?days=7")
        self.assertEqual(7, report["days"])
        rows = {item["source_id"]: item for item in report["items"]}
        self.assertEqual({"ft", "silent", "board"}, set(rows))
        self.assertEqual({"source_id": "ft", "name": "Example · News", "kind": "rss", "enabled": True, "collected": 1, "notable": 1, "digest": 7,
                          "pushed": 1, "last_item_at": self.now - HOUR, "failing_since": None}, rows["ft"])
        self.assertEqual((0, None, self.now - DAY), tuple(rows["silent"][name] for name in ("collected", "last_item_at", "failing_since")))
        self.assertEqual((1, self.now), (rows["board"]["collected"], rows["board"]["last_item_at"]))
        self.assertEqual("ft", report["items"][0]["source_id"])
        self.assertEqual(400, self.call("/api/source-report?days=0")[0])


if __name__ == "__main__":
    unittest.main()
