"""Digests: what they contain, how they are stored, how they read on the phone, when they are written."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from argus.ai_models import AiUnavailable, ModelError
from argus.attention import EventJudgement
from argus.config import DigestConfig
from argus.database import SCHEMA_VERSION, Database
from argus.digest import DigestBuilder, DigestCluster, DigestDocument, DigestNote, DigestWindow, SourceCoverage
from argus.digest_overview import overview_payload, parse_overview
from argus.digest_schedule import DigestScheduler, with_overview
from argus.digest_text import MESSAGE_BYTES, phone_message, phone_title
from argus.models import FeedFetchResult, Observation
from argus.rules import RuleSet
from argus.social_topics import DigestTopic
import test_event_page_consistency as event_fixtures


START = 1_788_307_200
END = START + 86_400


class DigestDatabaseTests(unittest.TestCase):
    add_report = event_fixtures.EventPageConsistencyTests.add_report

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.db"
        self.database = Database(self.path)
        self.sequence = 0

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def _digest(self, *, created_at: int = END, summary: str = "算法摘要") -> DigestDocument:
        return DigestDocument(
            digest_key="daily:2026-09-06",
            version=0,
            period_start=START,
            period_end=END,
            timezone="Asia/Shanghai",
            title="每日情报摘要",
            summary=summary,
            generation_kind="algorithm",
            items=(
                DigestCluster(
                    cluster_key="cluster-1",
                    title="重要政策公告",
                    summary="公告摘要",
                    score=4.75,
                    importance=5,
                    urgency=3,
                    relevance=5,
                    confidence=0.9,
                    published_at=START + 100,
                    regions=("CN",),
                    topics=("policy",),
                    source_ids=("mof_cn",),
                    observation_ids=(42,),
                    links=("https://example.test/42",),
                ),
            ),
            coverage=(
                SourceCoverage("mof_cn", "covered", 1, END - 10, END - 10, 0),
            ),
            created_at=created_at,
        )

    def test_versions_and_publication_are_atomic_and_reversible(self) -> None:
        first = self.database.save_digest(self._digest())
        second = self.database.save_digest(self._digest(created_at=END + 1, summary="修订摘要"))
        self.assertEqual((1, 2), (first.version, second.version))
        published_first = self.database.publish_digest(first.digest_key, first.version, END + 2)
        self.assertEqual("published", published_first.status)
        self.database.publish_digest(second.digest_key, second.version, END + 3)
        previous = self.database.get_digest(first.digest_key, 1)
        self.assertIsNotNone(previous)
        assert previous is not None
        self.assertEqual("superseded", previous.status)
        current = self.database.get_digest(first.digest_key, published_only=True)
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(2, current.version)
        self.assertEqual("修订摘要", current.summary)
        self.assertEqual((42,), current.items[0].observation_ids)
        self.assertEqual("covered", current.coverage[0].status)

    def test_what_the_review_said_is_kept_with_the_entry(self) -> None:
        note = DigestNote("Original title", "理由", "死亡人数升至42", "旧标题", "claimed", "technology")
        draft = self._digest()
        saved = self.database.save_digest(replace(draft, items=(replace(draft.items[0], note=note),)))
        self.assertEqual(note, saved.items[0].note)

    def test_published_event_reports_survive_updates_and_retention(self) -> None:
        report = self.add_report("event-frozen", START + 100, title="Original report")
        draft = DigestBuilder(self.database).build(
            digest_key="daily:frozen-evidence", window=DigestWindow(START, END), timezone="UTC", created_at=END, title="日报",
        )
        saved = self.database.save_digest(draft)
        published = self.database.publish_digest(saved.digest_key, saved.version, END)
        self.assertEqual((report,), published.items[0].reports)
        snapshot = self.database.connection.execute(
            "SELECT event_reports_json FROM digest_items WHERE digest_id = "
            "(SELECT id FROM digests WHERE digest_key = ? AND version = ?)",
            (published.digest_key, published.version),
        ).fetchone()[0]
        self.assertIsNotNone(snapshot)

        self.database.save_event_report(replace(report, title="Revised report", summary="Revised summary"))
        self.assertEqual(published.items[0].reports, self.database.get_digest(
            published.digest_key, published.version,
        ).items[0].reports)
        ai = self.database.save_digest(with_overview(published, "AI summary", created_at=END + 1))
        ai = self.database.publish_digest(ai.digest_key, ai.version, END + 1)
        self.assertEqual(published.items[0].reports, ai.items[0].reports)

        deleted_alerts, deleted_observations = self.database.cleanup(END + 1)
        self.assertEqual((0, 1), (deleted_alerts, deleted_observations))
        self.assertEqual([], self.database.list_event_reports("event-frozen"))
        self.assertEqual(published.items[0].reports, self.database.get_digest(
            published.digest_key, published.version,
        ).items[0].reports)
        self.assertEqual(published.items[0].reports, self.database.get_digest(
            ai.digest_key, ai.version,
        ).items[0].reports)

    def test_source_coverage_distinguishes_quiet_degraded_and_unknown(self) -> None:
        self.database.sync_source_runtime(
            [("quiet", "rss", True, 300), ("failed", "rss", True, 300)],
            {"quiet", "failed"},
            config_revision=1,
            now=START,
        )
        with self.database.connection:
            self.database.connection.execute(
                "UPDATE collector_state SET last_success_at = ? WHERE source_id = 'quiet'",
                (START + 100,),
            )
            self.database.connection.execute(
                "UPDATE collector_state SET consecutive_failures = 2 WHERE source_id = 'failed'"
            )
        coverage = {
            item["source_id"]: item["status"]
            for item in self.database.list_source_coverage(
                START, END, source_ids=("quiet", "failed", "missing")
            )
        }
        self.assertEqual(
            {"quiet": "quiet", "failed": "degraded", "missing": "unknown"}, coverage
        )

    def test_schema_nine_migrates_to_digest_schema(self) -> None:
        self.database.close()
        connection = sqlite3.connect(self.path)
        connection.executescript(
            "DROP TABLE digest_source_coverage; DROP TABLE digest_items; DROP TABLE digests; "
            "PRAGMA user_version=9;"
        )
        connection.close()
        self.database = Database(self.path)
        version = int(self.database.connection.execute("PRAGMA user_version").fetchone()[0])
        tables = {
            str(row[0])
            for row in self.database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertEqual(SCHEMA_VERSION, version)
        self.assertTrue({"digests", "digest_items", "digest_source_coverage"} <= tables)

    def test_digest_retry_state_and_three_day_failure_threshold_are_idempotent(self) -> None:
        first = self.database.start_digest_retry("daily:2026-09-01", 1, 100, 100 + 18000)
        self.assertEqual(1, first.attempts)
        self.assertEqual("pending", first.status)
        updated = self.database.record_digest_retry(
            first.digest_key, attempts=2, status="pending",
            next_attempt_at=4600, last_error="temporary", now=200,
        )
        self.assertEqual(2, updated.attempts)
        self.assertEqual(4600, updated.next_attempt_at)
        self.database.record_digest_retry(
            first.digest_key, attempts=5, status="failed",
            next_attempt_at=None, last_error="permanent", now=300,
        )
        self.assertEqual("failed", self.database.get_digest_retry(first.digest_key).status)
        self.assertEqual((1, False), self.database.record_digest_failure("daily:2026-09-01", now=301))
        self.assertEqual((2, False), self.database.record_digest_failure("daily:2026-09-02", now=302))
        self.assertEqual((3, True), self.database.record_digest_failure("daily:2026-09-03", now=303))
        self.assertEqual((3, False), self.database.record_digest_failure("daily:2026-09-03", now=304))
        self.assertEqual(3, self.database.status()["digest_ai"]["consecutive_failure_days"])
        self.assertIn("argus_digest_ai_failure_streak 3", self.database.metrics_prometheus())
        alerted = self.database.enqueue_digest_failure_notification(
            digest_key="daily:2026-09-03", streak=3, error="provider unavailable",
            topic="eos", click_url="https://eos.example.test/digests/daily%3A2026-09-03",
            now=304,
        )
        again = self.database.enqueue_digest_failure_notification(
            digest_key="daily:2026-09-03", streak=3, error="provider unavailable",
            topic="eos", click_url="https://eos.example.test/digests/daily%3A2026-09-03",
            now=305,
        )
        self.assertTrue(alerted)
        self.assertFalse(again)
        self.database.record_digest_success(now=305)
        self.assertEqual((1, False), self.database.record_digest_failure("daily:2026-09-05", now=306))

    def test_schema_fourteen_migrates_to_durable_digest_retry_tables(self) -> None:
        self.database.connection.executescript(
            "DROP TABLE digest_retry_state; DROP TABLE digest_failure_state; "
            "DROP TABLE digest_api_usage; PRAGMA user_version=14;"
        )
        self.database.close()
        self.database = Database(self.path)
        self.assertEqual(SCHEMA_VERSION, self.database.status()["database_schema"])
        tables = {
            str(row[0]) for row in self.database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertTrue(
            {"digest_retry_state", "digest_failure_state", "digest_api_usage"} <= tables
        )

    def test_expired_digest_retry_can_be_discovered_after_downtime(self) -> None:
        retry = self.database.start_digest_retry("daily:2026-09-06", 1, 100, 18100)
        self.assertEqual([], self.database.list_expired_digest_retries(18100))
        self.database.close()
        self.database = Database(self.path)
        self.assertEqual([retry], self.database.list_expired_digest_retries(18101))


ZONE = ZoneInfo("Asia/Shanghai")


def moment(day: int, hour: float) -> int:
    return int(datetime(2026, 12, day, tzinfo=ZONE).timestamp() + hour * 3600)


def entry(number: int, *, section: str = "news", title: str = "", reason: str = "影响能源市场", news: str = "") -> DigestCluster:
    return DigestCluster(
        cluster_key=f"c{number}", title=title or f"第{number}件大事", summary="", score=4.0, importance=4, urgency=3, relevance=3, confidence=0.8,
        published_at=100, regions=("US",), topics=("world",), source_ids=("bbc",), observation_ids=(number,), links=(),
        note=DigestNote(reason=reason, news=news, section=section))


def document(items: tuple[DigestCluster, ...], **changes: object) -> DigestDocument:
    values: dict[str, object] = dict(
        digest_key="daily:2026-12-28", version=1, period_start=moment(27, 20), period_end=moment(28, 20), timezone="Asia/Shanghai",
        title="日报 2026-12-28", summary="今天收录 3 条新闻。", generation_kind="algorithm", items=items, coverage=(), created_at=moment(28, 20))
    return DigestDocument(**{**values, **changes})  # type: ignore[arg-type]


class PhoneTextTests(unittest.TestCase):
    """46 of 99 digests were cut in the middle on the phone, and the title said only "digest"."""

    def test_the_title_is_the_news(self) -> None:
        self.assertEqual("12月28日日报：第1件大事", phone_title(document((entry(1),))))
        self.assertEqual("12月28日日报（综述）：第1件大事", phone_title(document((entry(1),)), complete=True))
        self.assertEqual("12月28日日报：今天没有重要新闻", phone_title(document(())))

    def test_without_a_model_the_leading_entries_are_the_message(self) -> None:
        items = (*(entry(number) for number in range(1, 11)), *(entry(number, section="technology", title=f"科技{number}") for number in range(11, 14)))
        text = phone_message(document(items))
        self.assertTrue(text.startswith("· 第1件大事——影响能源市场\n"))
        self.assertIn("科技\n· 科技11", text)
        self.assertTrue(text.endswith("还有 2 条，点开看全文"), text[-60:])

    def test_the_markets_get_their_own_lines_with_prices_and_what_comes_next(self) -> None:
        items = (*(entry(number) for number in range(1, 5)), entry(5, section="markets", title="美债收益率急升"), entry(6, section="technology", title="科技6"))
        text = phone_message(document(items), market="恒指 22,462（-1.0%）", ahead=("21:30 美国 CPI：预期 3.4%",))
        self.assertIn("\n\n财经\n恒指 22,462（-1.0%）\n· 美债收益率急升\n\n科技\n· 科技6\n\n接下来\n· 21:30 美国 CPI：预期 3.4%", text)
        self.assertIn("\n\n财经\n恒指 22,462", phone_message(document(items[:2]), market="恒指 22,462"), "prices are told on a day without market news")
        self.assertNotIn("财经", phone_message(document(items[:2])))

    def test_sections_shrink_before_a_point_is_lost_and_what_is_lost_is_counted(self) -> None:
        items = (*(entry(number) for number in range(1, 8)), *(entry(number, section="technology", title=f"科技{number}" + "长" * 60) for number in range(8, 14)))
        def overview(length: int) -> str:
            return "\n".join(["概括", *(f"【标题{number}】{'内' * length} [{number}]" for number in range(1, 8))])
        ahead = tuple(f"21:3{number} 美国某项数据" for number in range(6))
        text = phone_message(document(items, summary=overview(120), generation_kind="api"), ahead=ahead)
        self.assertLessEqual(len(text.encode()), MESSAGE_BYTES)
        self.assertIn("【标题7】", text)
        self.assertIn("还有 4 条", text)
        text = phone_message(document(items, summary=overview(190), generation_kind="api"), ahead=ahead)
        shown = sum(f"【标题{number}】" in text for number in range(1, 8))
        self.assertLess(shown, 7)
        self.assertIn(f"还有 {13 - shown - 1} 条", text)

    def test_new_developments_lead(self) -> None:
        self.assertIn("· 第1件大事——死亡人数升至42", phone_message(document((entry(1, news="死亡人数升至42"),))))

    def test_the_overview_is_shown_without_reference_numbers(self) -> None:
        topic = DigestTopic(1, "超市用猪肉冒充牛腱子", "", "食品药品", 4, "CN", 50.0, (), "", 1)
        summary = "今天的主线是央行。\n【日本央行加息】升至31年来最高，日元走强。 [1][2]"
        text = phone_message(document(tuple(entry(number) for number in range(1, 5)), summary=summary, generation_kind="api", social=(topic,)))
        self.assertEqual("今天的主线是央行。\n【日本央行加息】升至31年来最高，日元走强。\n\n社会热点\n· 超市用猪肉冒充牛腱子\n\n还有 2 条，点开看全文", text)

    def test_lines_that_do_not_fit_are_left_out_whole(self) -> None:
        summary = "\n".join(["概括", *(f"【标题{number}】{'内容' * 150} [{number}]" for number in range(1, 9))])
        text = phone_message(document(tuple(entry(number) for number in range(1, 9)), summary=summary, generation_kind="api"))
        self.assertLessEqual(len(text.encode()), MESSAGE_BYTES)
        self.assertTrue(all(line.endswith("内容") for line in text.split("\n") if line.startswith("【")))


class OverviewTests(unittest.TestCase):
    def test_points_become_lines_with_checked_references(self) -> None:
        answer = '{"lead":"央行主导的一天","points":[{"title":"日本央行加息","text":"升至31年来最高。","refs":[2,1]},{"title":"停火","text":"双方同意停火。","refs":[3]}]}'
        self.assertEqual("央行主导的一天\n【日本央行加息】升至31年来最高。 [2][1]\n【停火】双方同意停火。 [3]", parse_overview(answer, 3))
        for broken in ('{"lead":"x","points":[]}', '{"points":[]}', answer.replace("[3]", "[9]"), "no json"):
            with self.assertRaises(ModelError):
                parse_overview(broken, 3)

    def test_the_model_is_told_what_matters_and_what_is_known(self) -> None:
        item = replace(entry(1), note=DigestNote("Original", "理由", "升至42", "旧标题", "claimed"), importance=5)
        payload = overview_payload(document((item,)))
        for part in ('"importance":5', '"told":"旧标题"', '"news":"升至42"', '"doubt":"claimed"'):
            self.assertIn(part, payload)


class _Writer:
    def __init__(self, failures: dict[int, str] | None = None) -> None:
        self.failures, self.asked = failures or {}, 0

    async def write(self, digest: DigestDocument) -> tuple[str, str]:
        self.asked += 1
        if self.asked in self.failures or 0 in self.failures:
            raise AiUnavailable(self.failures.get(self.asked, self.failures.get(0, "")), "no answer")
        return "概括\n【标题】内容 [1]", "model-a"


class ScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(Path(directory.name) / "state.db")
        self.addCleanup(self.database.close)
        self.count = 0

    def arrive(self, title: str, published: int, fetched: int, publisher: str = "FT") -> None:
        self.count += 1
        source = publisher.lower()
        rules = RuleSet(())
        if not self.database.get_source_state(source).initialized:
            self.database.record_source_success(source, FeedFetchResult((), None, None), rules, moment(1, 0), "eos")
        item = Observation(
            source_id=source, publisher=publisher, dedupe_scope=source, external_id=str(self.count), published_at=datetime.fromtimestamp(published, UTC),
            title=title, summary="", url=f"https://x.test/{self.count}", attributes={"source_kind": "rss", "source_tier": "secondary"})
        self.database.record_source_success(source, FeedFetchResult((item,), None, None), rules, fetched, "eos")

    def scheduler(self, writer: _Writer | None = None) -> DigestScheduler:
        return DigestScheduler(DigestConfig(enabled=True, daily_time="20:00", timezone="Asia/Shanghai"), self.database, topic="eos", writer=writer)

    def run_at(self, scheduler: DigestScheduler, now: int) -> DigestDocument | None:
        return asyncio.run(scheduler.process_once_async(now))

    def titles(self, day: int) -> list[str]:
        digest = self.database.get_digest(f"daily:2026-12-{day:02d}", published_only=True)
        return [item.title for item in digest.items] if digest is not None else []

    def test_one_digest_and_one_message_a_day(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high", moment(28, 11), moment(28, 11.1))
        scheduler = self.scheduler()
        self.assertEqual("daily:2026-12-27", self.run_at(scheduler, moment(28, 19)).digest_key)  # type: ignore[union-attr]
        first = self.run_at(scheduler, moment(28, 20))
        self.assertEqual(first, self.run_at(scheduler, moment(28, 20.1)))
        alerts = self.database.list_alerts()
        self.assertEqual(2, len(alerts))
        self.assertIn("daily%3A2026-12-28", alerts[0]["click_url"])
        self.assertIn("Bank of Japan", alerts[0]["title"])

    def test_news_that_arrives_just_after_the_digest_is_in_the_next(self) -> None:
        """1,254 events in twelve weeks were in no digest at all."""
        scheduler = self.scheduler()
        self.arrive("Fed raises rates by 25 basis points", moment(27, 12), moment(27, 12.1))
        self.run_at(scheduler, moment(27, 20))
        self.arrive("China investigates Politburo member Chen Jining", moment(27, 19.9), moment(27, 20.2))
        self.run_at(scheduler, moment(28, 20))
        self.assertEqual(["Fed raises rates by 25 basis points"], self.titles(27))
        self.assertEqual(["China investigates Politburo member Chen Jining"], self.titles(28))

    def test_days_without_service_are_not_lost(self) -> None:
        self.run_at(self.scheduler(), moment(24, 20))
        self.arrive("Bank of Japan raises rates to 31-year high", moment(25, 15), moment(25, 15.1))
        self.run_at(self.scheduler(), moment(27, 21))
        self.assertEqual([], self.titles(26))
        self.assertEqual(["Bank of Japan raises rates to 31-year high"], self.titles(27))

    def test_after_a_start_the_sources_go_first(self) -> None:
        scheduler = self.scheduler()
        scheduler.collected = lambda: False
        self.assertIsNone(self.run_at(scheduler, moment(28, 21)))
        self.assertIsNotNone(self.run_at(scheduler, moment(28, 21) + 600), "but not for ever")

    def test_yesterdays_entry_needs_something_new(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high", moment(27, 11), moment(27, 11.1))
        self.run_at(self.scheduler(), moment(27, 20))
        key = self.database.get_digest("daily:2026-12-27", published_only=True).items[0].cluster_key  # type: ignore[union-attr]
        self.arrive("Bank of Japan raises rates to 31-year high, yen gains", moment(28, 9), moment(28, 9.1), "CNA")
        window = DigestWindow(moment(27, 20), moment(28, 20))
        builder = self.scheduler().builder
        builder.projector.project_pending(now=moment(28, 9.2))

        def judged(change: int, news: str) -> list[str]:
            self.database.attention.save_judgements(
                {key: EventJudgement(4, False, "日本央行加息后日元走强", "影响全球资金", news, change)}, counts={}, model="m", prompt_version=2, now=moment(28, 10))
            return [item.title for item in builder.select("daily:2026-12-28", window)]

        self.assertEqual([], judged(0, ""))
        self.assertEqual(["日本央行加息后日元走强"], judged(2, "日元升至一年最高"))
        chosen = builder.select("daily:2026-12-28", window)[0]
        assert chosen.note is not None
        self.assertEqual(("日元升至一年最高", "Bank of Japan raises rates to 31-year high"), (chosen.note.news, chosen.note.told))

    def test_a_headline_from_an_earlier_day_is_not_printed_over_new_reports(self) -> None:
        """Three digests in a row said 18 dead while the reports said 18, 33 and 42."""
        self.arrive("Death toll in India coal mine blast rises to 18", moment(27, 11), moment(27, 11.1))
        builder = self.scheduler().builder
        builder.projector.project_pending(now=moment(27, 12))
        key = self.database.list_event_page(since=moment(27, 0), until=moment(28, 0)).items[0].event.event_key
        self.database.attention.save_judgements(
            {key: EventJudgement(5, True, "印度煤矿爆炸18死", "重大伤亡")}, counts={}, model="m", prompt_version=2, now=moment(27, 12))
        self.arrive("Death toll in India coal mine blast rises to 42", moment(28, 11), moment(28, 11.1), "CNA")
        builder.projector.project_pending(now=moment(28, 12))
        self.assertEqual(["Death toll in India coal mine blast rises to 42"],
                         [item.title for item in builder.select("daily:2026-12-28", DigestWindow(moment(27, 20), moment(28, 20)))])

    def test_the_overview_follows_when_the_gateway_answers_again(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high", moment(28, 11), moment(28, 11.1))
        writer = _Writer({1: "quota", 2: "network"})
        scheduler = self.scheduler(writer)
        for minute in range(0, 40):
            self.run_at(scheduler, moment(28, 20) + minute * 60)
        self.assertEqual(3, writer.asked, "twenty minutes, not two hours")
        titles = [str(row["title"]) for row in self.database.list_alerts()][::-1]
        self.assertEqual(["12月28日日报：Bank of Japan raises rates to 31-year high"[:60], "12月28日日报（综述）：Bank of Japan raises rates to 31-year high"[:60]], titles)
        self.assertEqual("succeeded", self.database.get_digest_retry("daily:2026-12-28").status)  # type: ignore[union-attr]

    def test_unusable_answers_cost_attempts_and_end(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high", moment(28, 11), moment(28, 11.1))
        writer = _Writer({0: "output"})
        scheduler = self.scheduler(writer)
        for minute in range(0, 330, 5):
            self.run_at(scheduler, moment(28, 20) + minute * 60)
        self.assertEqual(4, writer.asked)
        self.assertEqual("failed", self.database.get_digest_retry("daily:2026-12-28").status)  # type: ignore[union-attr]

    def test_a_broken_review_does_not_stop_the_digest(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high", moment(28, 11), moment(28, 11.1))
        scheduler = self.scheduler()

        async def broken(*_: object) -> None:
            raise TypeError("defect")

        scheduler.event_reviewer = broken
        self.assertIsNotNone(self.run_at(scheduler, moment(28, 20)))

    def test_a_digest_that_cannot_be_written_is_reported_once(self) -> None:
        scheduler = self.scheduler()
        scheduler.builder.build = lambda **_: (_ for _ in ()).throw(RuntimeError("password=SECRET"))  # type: ignore[method-assign]
        for minute in range(0, 60, 10):
            with self.assertRaises(RuntimeError):
                self.run_at(scheduler, moment(28, 20) + minute * 60)
        self.assertEqual(["今天的日报还没有写出来"], [str(row["title"]) for row in self.database.list_alerts()])
        run = self.database.get_digest_run("daily:2026-12-28", now=moment(28, 21))
        assert run is not None
        self.assertEqual("preparation_failed", run["state"])
        self.assertNotIn("SECRET", str(run))
        self.run_at(self.scheduler(), moment(28, 21))
        self.assertIsNone(self.database.get_digest_run("daily:2026-12-28", now=moment(28, 21))["preparation"])  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
