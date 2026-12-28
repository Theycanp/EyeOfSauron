"""Push policy, engine persistence, model review and digest selection."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
import unittest.mock
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from argus.attention import (
    AttentionReport, AttentionSettings, EventJudgement, RecentPush, attention_message, decide_attention,
)
from argus.attention_engine import AttentionEngine, judgement_is_current
from argus.database import SCHEMA_VERSION, Database
from argus.digest import DigestBuilder, DigestCluster, DigestWindow
from argus.digest_selection import select_digest_clusters
from argus.ai_models import AiSettings, AiUnavailable, ModelError
from argus.event_judge import JudgeCandidate, build_judge_payload, parse_judgements
from argus.event_pool import EventPoolProjector
from argus.models import AlertCandidate, FeedFetchResult, Observation
from argus.rules import RuleSet
from argus.sqlite_attention import AttentionConflict, StoredJudgement

from helpers import production_config

NOW = 1_800_000_000


def report(identifier: int = 1, salience: float = 60.0, publisher: str = "Bloomberg", **changes: object) -> AttentionReport:
    values: dict[str, object] = dict(
        observation_id=identifier, title=f"Report {identifier}", summary="Summary", url="https://example.test/1", publisher=publisher,
        source_id=publisher.lower(), source_tier="secondary", published_at=NOW - 600, fetched_at=NOW - 60, salience=salience,
        kind="event", realized=True, reasons=("停火进展",))
    values.update(changes)
    return AttentionReport(**values)  # type: ignore[arg-type]


class AttentionPolicyTests(unittest.TestCase):
    settings = AttentionSettings()

    def decide(self, *reports: AttentionReport, **kwargs: object):  # type: ignore[no-untyped-def]
        return decide_attention(reports, now=NOW, settings=kwargs.pop("settings", self.settings), **kwargs)  # type: ignore[arg-type]

    def test_strong_single_report_pushes_and_weak_one_waits(self) -> None:
        self.assertEqual("push", self.decide(report(salience=72)).outcome)
        self.assertEqual("hold", self.decide(report(salience=50)).outcome)

    def test_independent_confirmation_lets_a_moderate_event_through(self) -> None:
        decision = self.decide(report(1, 50), report(2, 48, "FT"), report(3, 47, "CNA"))
        self.assertEqual(("push", 3), (decision.outcome, decision.publishers))

    def test_nothing_interrupts_without_a_fresh_accomplished_fact(self) -> None:
        for changes in ({"realized": False}, {"kind": "opinion"}, {"kind": "media"}, {"published_at": NOW - 86000}, {"notifiable": False}):
            self.assertEqual("hold", self.decide(report(salience=95, **changes)).outcome, changes)

    def test_without_a_model_the_reader_is_told_once(self) -> None:
        """On 2026-12-28 “markets mixed after the strike” went out as news about the strike."""
        earlier = RecentPush("e", NOW - 7200, 70, 1.0)
        for salience in (75, 96):
            decision = self.decide(report(salience=salience), previous_push=earlier)
            self.assertEqual(("suppress", True), (decision.outcome, decision.judgement_useful), "asked once a model answers")
        repeated = [report(index, 70, publisher) for index, publisher in enumerate(("A", "B", "C", "D", "E"), 1)]
        self.assertEqual("suppress", self.decide(*repeated, previous_push=replace(earlier, salience=70)).outcome)

    def test_a_turn_is_told_and_repetition_is_not(self) -> None:
        told = RecentPush("e", NOW - 1200, 80, 1.0, salience=80)
        for change, importance, outcome in ((3, 5, "push"), (3, 3, "suppress"), (2, 5, "suppress"), (0, 5, "suppress")):
            judgement = EventJudgement(importance, True, "停火协议破裂", "战火重燃", "双方恢复交火", change)
            decision = self.decide(report(salience=70), previous_push=told, judgement=judgement)
            self.assertEqual(outcome, decision.outcome, change)
        turn = EventJudgement(5, True, "停火协议破裂", "战火重燃", "双方恢复交火", 3)
        decision = self.decide(report(salience=70), previous_push=told, judgement=turn)
        title, body = attention_message(decision, [report(salience=70)], turn)
        self.assertEqual("续报：停火协议破裂", title)
        self.assertTrue(body.startswith("新进展：双方恢复交火"), body)
        self.assertEqual("hold", self.decide(report(salience=70), previous_push=replace(told, pushed_at=NOW - 300), judgement=turn).outcome)
        self.assertEqual("suppress", self.decide(report(salience=70), previous_push=told, judgement=replace(turn, interrupt=False)).outcome)
        outcomes = [self.decide(report(salience=70), previous_push=replace(told, times=times), judgement=replace(turn, importance=importance)).outcome
                    for times, importance in ((1, 4), (2, 4), (2, 5), (3, 5))]
        self.assertEqual(["push", "suppress", "push", "suppress"], outcomes, "a second one on a day only for the gravest, a third never")

    def test_what_a_digest_told_is_pushed_only_when_it_turns(self) -> None:
        reports = [report(1, 80.0), report(2, 78.0, "FT"), report(3, 76.0, "CNA")]
        def decide(printed: int | None, **judged: object):  # type: ignore[no-untyped-def]
            judgement = replace(EventJudgement(4, True, "标题", "原因"), **judged) if judged else None  # type: ignore[arg-type]
            return decide_attention(reports, now=NOW, settings=AttentionSettings(), judgement=judgement, printed_at=printed).outcome
        self.assertEqual("push", decide(None, change=0))
        self.assertEqual("suppress", decide(NOW - 36000, change=1))
        self.assertEqual("suppress", decide(NOW - 36000, change=2), "the next digest is soon enough")
        self.assertEqual("push", decide(NOW - 36000, change=3))
        # Without a model, only reports from after the digest are news.
        self.assertEqual("suppress", decide(NOW))
        self.assertEqual("push", decide(NOW - 36000))

    def test_a_toll_many_times_higher_is_told_again(self) -> None:
        """Replayed on 2026-12-28: 20 to 200 and 30 to 1,200 dead used to stay silent."""
        told = RecentPush("e", NOW - 7200, 80, 1.0, salience=76)
        first = report(1, 76, casualties=20, published_at=NOW - 7300)
        self.assertEqual("suppress", self.decide(first, report(2, 78, "FT", casualties=33), report(3, 78, "CNA", casualties=33), previous_push=told).outcome)
        self.assertEqual("push", self.decide(first, report(2, 80, "FT", casualties=200), report(3, 80, "CNA", casualties=180), previous_push=told).outcome)
        self.assertEqual("suppress", self.decide(first, report(2, 80, "FT", casualties=200), previous_push=told).outcome, "one voice may be mistaken")
        self.assertEqual("push", self.decide(first, report(2, 80, "政府", casualties=120, source_tier="primary"), previous_push=told).outcome)
        denied = EventJudgement(4, False, "伤亡数字存疑", "", "", 0)
        self.assertEqual("suppress", self.decide(
            first, report(2, 80, "FT", casualties=200), report(3, 80, "CNA", casualties=180), previous_push=told, judgement=denied).outcome)

    def test_an_unproven_claim_is_marked(self) -> None:
        claim = EventJudgement(5, True, "伊朗称击落战机", "局势可能升级", certainty="claimed")
        self.assertIn("只有一方说法", attention_message(self.decide(report(salience=80), judgement=claim), [report(salience=80)], claim)[1])

    def test_same_story_stays_quiet_during_the_cooldown(self) -> None:
        related = RecentPush("other", NOW - 3600, 72, 0.5)
        self.assertEqual("suppress", self.decide(report(salience=72), recent_pushes=[related]).outcome)
        self.assertEqual("push", self.decide(report(salience=72), recent_pushes=[replace(related, similarity=0.05)]).outcome)
        self.assertEqual("push", self.decide(report(salience=72), recent_pushes=[replace(related, pushed_at=NOW - 80000)]).outcome)

    def test_daily_limit_raises_the_bar_then_closes(self) -> None:
        day = [RecentPush(str(index), NOW - 4000 - index, 70, 0.0) for index in range(8)]
        self.assertEqual("push", self.decide(report(salience=70), recent_pushes=day[:4]).outcome)
        self.assertEqual("hold", self.decide(report(salience=70), recent_pushes=day[:7]).outcome)
        self.assertEqual("hold", self.decide(report(salience=80), recent_pushes=day).outcome)
        self.assertEqual("push", self.decide(report(salience=97), recent_pushes=day).outcome)

    def test_model_opinion_moves_the_decision_both_ways_but_not_alone(self) -> None:
        yes = EventJudgement(5, True, "标题", "理由")
        self.assertEqual("push", self.decide(report(salience=50), judgement=yes).outcome)
        self.assertEqual("hold", self.decide(report(salience=72), judgement=EventJudgement(3, False, "", "")).outcome)
        self.assertEqual("push", self.decide(report(salience=38), judgement=yes).outcome)
        # What no rule knows may still be the event of the day, but not on one unproven voice.
        self.assertEqual("push", self.decide(report(salience=20), judgement=yes).outcome)
        self.assertEqual("hold", self.decide(report(salience=20), judgement=replace(yes, certainty="claimed")).outcome)
        self.assertEqual("push", self.decide(report(1, 20), report(2, 20, "FT"), judgement=replace(yes, certainty="claimed")).outcome)
        self.assertEqual("hold", self.decide(report(salience=60, realized=False), judgement=yes).outcome)

    def test_important_but_can_wait_raises_the_bar_without_closing_it(self) -> None:
        waits = EventJudgement(4, False, "", "")
        self.assertEqual("hold", self.decide(report(salience=72), judgement=waits).outcome)
        self.assertEqual("push", self.decide(report(1, 76), report(2, 60, "FT"), report(3, 60, "CNA"), judgement=waits).outcome)

    def test_priority_five_is_reserved(self) -> None:
        self.assertEqual(4, self.decide(report(salience=72)).priority)
        self.assertEqual(5, self.decide(report(salience=90)).priority)

    def test_disabled_policy_never_pushes(self) -> None:
        self.assertEqual("hold", self.decide(report(salience=99), settings=replace(self.settings, enabled=False)).outcome)

    def test_message_leads_with_reviewed_chinese(self) -> None:
        judgement = EventJudgement(5, True, "中美延长休战", "影响关税谈判")
        decision = self.decide(report(salience=80), report(2, 40, "FT"), judgement=judgement)
        title, body = attention_message(decision, [report(salience=80), report(2, 40, "FT")], judgement)
        self.assertEqual("中美延长休战", title)
        self.assertEqual("影响关税谈判\n来源：Bloomberg、FT", body)

    def test_settings_reject_unknown_inconsistent_and_out_of_range_values(self) -> None:
        for payload in ({"nope": 1}, {"push_score": 20}, {"push_score": True}, {"corroborated_score": 90}, {"daily_limit": 2.5},
                        {"enabled": 1}, {"gated_rules": "x"}, {"push_score": float("nan")}):
            with self.assertRaises(ValueError, msg=str(payload)):
                AttentionSettings.from_payload(payload)
        self.assertEqual(self.settings, AttentionSettings.from_payload(self.settings.to_payload()))


class JudgeParsingTests(unittest.TestCase):
    candidates = [JudgeCandidate("a", (("12-28 09:00", "FT", "Title A"),), "", ("FT",), 1),
                  JudgeCandidate("b", (("12-28 09:00", "FT", "Title B"),), "", ("FT",), 1, known=("旧标题", "12-27 20:00"))]

    def test_keeps_valid_rows_and_drops_malformed_ones(self) -> None:
        content = "```json\n" + json.dumps({"events": [
            {"id": 1, "importance": 5, "interrupt": True, "headline_zh": "标题", "reason_zh": "理由"},
            {"id": 2, "importance": 9, "interrupt": True, "headline_zh": "x", "reason_zh": "y"},
            {"id": 7, "importance": 3, "interrupt": False, "headline_zh": "x", "reason_zh": "y"}]}) + "\n```"
        self.assertEqual({"a": EventJudgement(5, True, "标题", "理由")}, parse_judgements(content, self.candidates))

    def test_interruption_requires_importance(self) -> None:
        row = {"id": 1, "importance": 3, "interrupt": True, "headline_zh": "标题", "reason_zh": ""}
        self.assertFalse(parse_judgements(json.dumps({"events": [row]}), self.candidates)["a"].interrupt)

    def test_unusable_answers_are_errors(self) -> None:
        for content in ("not json", "[]", '{"events":[]}', '{"events":[{"id":"1"}]}'):
            with self.assertRaises(ModelError):
                parse_judgements(content, self.candidates)

    def test_payload_uses_local_numbers_only(self) -> None:
        payload = json.loads(build_judge_payload(self.candidates))
        self.assertEqual([1, 2], [item["id"] for item in payload["events"]])
        self.assertNotIn("event_key", json.dumps(payload))
        self.assertEqual([None, "12-27 20:00 旧标题"], [item.get("known") for item in payload["events"]])

    def test_news_counts_only_against_what_the_reader_knew(self) -> None:
        row = {"importance": 4, "interrupt": False, "headline_zh": "标题", "reason_zh": "理由", "news_zh": "死亡人数升至42", "change": 3, "certainty": "claimed"}
        result = parse_judgements(json.dumps({"events": [{"id": 1, **row}, {"id": 2, **row}]}), self.candidates)
        self.assertEqual([("", 0, "claimed"), ("死亡人数升至42", 3, "claimed")],
                         [(result[key].news_zh, result[key].change, result[key].certainty) for key in ("a", "b")])

    def test_opinion_is_refreshed_only_when_evidence_grows(self) -> None:
        stored = StoredJudgement(EventJudgement(4, False, "", ""), 2, 1, NOW - 3600, 50.0)
        old = [report(1, 50, "A", fetched_at=NOW - 7200), report(2, 50, "A", fetched_at=NOW - 7200)]
        self.assertTrue(judgement_is_current(stored, old))
        self.assertTrue(judgement_is_current(stored, [*old, report(3, 55, "B")]))
        self.assertFalse(judgement_is_current(stored, [*old, report(3, 55, "B"), report(4, 50, "C")]))
        self.assertFalse(judgement_is_current(stored, [*old, *(report(index, 50, "A") for index in range(3, 7))]))
        self.assertFalse(judgement_is_current(stored, [*old, report(3, 63, "A")]))
        self.assertFalse(judgement_is_current(None, old))

    def test_an_opinion_from_before_this_digest_does_not_describe_new_reports(self) -> None:
        stored = StoredJudgement(EventJudgement(4, False, "", ""), 2, 1, NOW - 80000, 50.0)
        old = report(1, 50, "A", fetched_at=NOW - 90000)
        self.assertTrue(judgement_is_current(stored, [old], since=NOW - 70000))
        self.assertFalse(judgement_is_current(stored, [old, report(2, 50, "A")], since=NOW - 70000))
        self.assertFalse(judgement_is_current(stored, [replace(old, casualties=18, published_at=NOW - 90000),
                                                       report(2, 50, "B", casualties=42), report(3, 50, "A", casualties=42)]))


class _Judge:
    def __init__(self, answer: EventJudgement | None, *, resting: bool = False) -> None:
        self.answer, self.resting, self.calls = answer, resting, 0
        self.told: list[str] = []

    def ready(self) -> bool:
        return not self.resting

    async def judge(self, candidates, *, purpose, told=()):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.told = [item.headline for item in told]
        if self.answer is None:
            raise AiUnavailable("quota", "no quota left")
        return {item.event_key: self.answer for item in candidates}, "test-model"


class EngineFixture(unittest.TestCase):
    """A database, a projector and an engine; holds no tests of its own."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.config = production_config(Path(self.temp.name))
        self.database = Database(self.config.service.database_path)
        self.rules = RuleSet.from_config(self.config.rules, "eos-news")
        self.projector = EventPoolProjector(self.database)
        self.engine = AttentionEngine(self.database.attention, self.projector, topic="eos-news")
        self.database.attention.set_state("report_watermark", "0", NOW)
        self.count = 0

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def arrive(self, title: str, publisher: str = "Bloomberg", *, source_id: str = "", at: int = NOW, summary: str = "") -> None:
        self.count += 1
        source = source_id or publisher.lower().replace(" ", "_")
        item = Observation(
            source_id=source, publisher=publisher, dedupe_scope=source, external_id=str(self.count),
            published_at=datetime.fromtimestamp(at - 120, UTC), title=title, summary=summary, url=f"https://example.test/{self.count}",
            attributes={"source_kind": "rss", "source_tier": "secondary", "importance": 3})
        if not self.database.get_source_state(source).initialized:
            self.database.record_source_success(source, FeedFetchResult((), None, None), self.rules, at - 1, "eos-news")
        self.database.record_source_success(source, FeedFetchResult((item,), None, None), self.rules, at, "eos-news")

    def run_once(self, at: int = NOW) -> int:
        self.projector.project_pending(now=at)
        return asyncio.run(self.engine.process_once(at))

    def alerts(self) -> list[sqlite3.Row]:
        return self.database.connection.execute("SELECT * FROM alerts WHERE rule_id='attention.event' ORDER BY id").fetchall()

    def enable_review(self) -> None:
        self.database.ai.save_settings(AiSettings(review_pushes=True, review_digest=True), expected_revision=0, actor="test", now=NOW)


class AttentionEngineTests(EngineFixture):
    def test_news_about_a_fall_already_told_by_the_prices_is_no_second_push(self) -> None:
        """The subscription to market moves tells it first; every newsroom follows."""
        self.arrive("纳斯达克跌 4.2%，英伟达跌 9.1%", "市场行情", source_id="market_quotes")
        self.projector.project_pending(now=NOW)
        observation, key = self.database.connection.execute(
            "SELECT o.id,e.event_key FROM observations o JOIN event_reports r ON r.observation_id=o.id JOIN events e ON e.id=r.event_id").fetchone()
        with self.database.unit_of_work():
            self.database._insert_alert(AlertCandidate(
                rule_id="market_moves", dedupe_key="fall", title="纳斯达克跌 4.2%，英伟达跌 9.1%", message="", priority=4, tags=(), click_url="",
                topic="eos-news", category="news"), int(observation), NOW)
        self.assertEqual([(str(key), "纳斯达克跌 4.2%，英伟达跌 9.1%")], [(told, title) for told, _, title in self.database.attention.told_recently(NOW - 3600)])
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(5, True, "美股重挫", "科技股领跌", "抛售扩大", 1, same_as=str(key)))
        self.arrive("US stocks tumble as chip shares sink in worst day since 2025", "FT", at=NOW + 600)
        self.assertEqual(0, self.run_once(NOW + 660))
        # The price report is itself the strongest of the event; its own weight is no new development.
        self.database.connection.execute("UPDATE observations SET salience=90 WHERE id=?", (int(observation),))
        self.database.connection.commit()
        told = self.database.attention.direct_alert(str(key), NOW - 3600)
        assert told is not None
        self.assertEqual(90, told.salience)
        reports = self.database.attention.list_attention_reports(str(key), since=NOW - 86400)
        later = decide_attention(reports, now=NOW + 5000, settings=AttentionSettings(), previous_push=told,
                                 judgement=EventJudgement(5, True, "美股重挫", "科技股领跌", "", 0))
        self.assertEqual("suppress", later.outcome)
        self.engine.judge = _Judge(EventJudgement(5, True, "日本央行意外加息", "日元急升"))
        self.arrive("Bank of Japan unexpectedly raises interest rates to 31-year high", "CNA", at=NOW + 1200)
        self.assertEqual(1, self.run_once(NOW + 1260))

    def test_important_event_is_pushed_once_and_reaches_the_outbox(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.assertEqual(1, self.run_once())
        self.arrive("BOJ raises interest rates to 31-year high", "CNA", at=NOW + 300)
        self.assertEqual(0, self.run_once(NOW + 300))
        alerts = self.alerts()
        self.assertEqual(1, len(alerts))
        self.assertEqual(("pending", "eos-news", "news"), (alerts[0]["status"], alerts[0]["topic"], alerts[0]["notification_category"]))
        self.assertIn("来源：Bloomberg", alerts[0]["message"])
        self.assertTrue(alerts[0]["event_key"])
        page = self.database.list_event_page(since=NOW - 86400, until=NOW + 600)
        self.assertEqual("immediate", page.items[0].handling)
        self.assertEqual(2, page.items[0].event.independent_source_count)

    def test_first_start_does_not_flood_with_known_events(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.projector.project_pending(now=NOW)
        self.database.connection.execute("DELETE FROM attention_state")
        self.database.connection.commit()
        self.assertEqual(0, asyncio.run(self.engine.process_once(NOW)))
        self.assertEqual(0, self.run_once(NOW + 60))
        self.assertEqual([], self.alerts())

    def test_minor_news_is_recorded_with_a_reason_but_not_pushed(self) -> None:
        self.arrive("UK retail sales rise 0.4% in November")
        self.assertEqual(0, self.run_once())
        decisions = self.database.attention.list_decisions(since=0)
        self.assertEqual("hold", decisions[0]["outcome"])
        self.assertTrue(decisions[0]["reasons"])

    def test_gated_rule_only_leaves_a_hint(self) -> None:
        self.database.gated_rules = frozenset({"bloomberg_breaking"})
        self.arrive("ETFs Just Had Their Biggest Year Ever", source_id="bloomberg_markets", summary="From record-breaking launches to Corgis.")
        self.assertEqual(0, self.database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])
        self.assertEqual(0, self.run_once())
        stored = json.loads(self.database.connection.execute("SELECT assessment_json FROM observations").fetchone()[0])
        self.assertEqual("bloomberg_breaking", stored["rule_hint"])

    def test_fed_release_and_coverage_give_one_informative_push(self) -> None:
        self.database.gated_rules = frozenset(AttentionSettings().gated_rules)
        self.arrive("Federal Reserve issues FOMC statement", "Federal Reserve Board", source_id="fed_monetary")
        self.arrive("Fed Raises Rates, Projects Two Additional Hikes in 2027", source_id="bloomberg_markets", at=NOW + 1)
        self.assertEqual(1, self.run_once(NOW + 2))
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])
        self.assertIn("Raises Rates", self.alerts()[0]["title"])

    def test_subscription_alert_counts_as_already_told(self) -> None:
        self.arrive("Breaking: Prime Minister Resigns", source_id="bloomberg_markets")
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0])
        self.assertEqual(0, self.run_once())
        self.assertEqual("suppress", self.database.attention.list_decisions(since=0)[0]["outcome"])

    def test_model_review_supplies_headline_and_is_not_repeated(self) -> None:
        self.enable_review()
        judge = _Judge(EventJudgement(5, True, "日本央行加息", "利率升至31年高位"))
        self.engine.judge = judge
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.assertEqual(1, self.run_once())
        self.assertEqual("日本央行加息", self.alerts()[0]["title"])
        self.assertEqual("test-model", self.database.connection.execute("SELECT model FROM event_judgements").fetchone()[0])
        self.arrive("BOJ raises interest rates to 31-year high", "CNA", at=NOW + 60)
        self.run_once(NOW + 60)
        self.assertEqual(1, judge.calls)

    def test_a_growing_disaster_is_followed(self) -> None:
        """The mine blast of December 2026: 18, 33, then 42 dead, printed as 18 three days in a row."""
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(5, True, "印度煤矿爆炸18死", "重大伤亡"))
        self.arrive("Death toll in India coal mine blast rises to 18")
        self.assertEqual(1, self.run_once())
        self.arrive("Death toll in India coal mine blast rises to 33", "CNA", at=NOW + 1800)
        quiet = _Judge(EventJudgement(5, True, "印度煤矿爆炸33死", "重大伤亡", "死亡人数升至33", 2))
        self.engine.judge = quiet
        self.run_once(NOW + 1800)
        self.arrive("India coal mine blast: death toll rises to 120", "BBC", at=NOW + 4000)
        self.arrive("India coal mine blast toll jumps to 120 dead", "Bloomberg", at=NOW + 4060)
        turn = _Judge(EventJudgement(5, True, "印度煤矿爆炸120死", "伤亡成倍增加", "死亡人数升至120", 3))
        self.engine.judge = turn
        self.assertEqual(1, self.run_once(NOW + 4100))
        self.assertEqual(["印度煤矿爆炸18死", "续报：印度煤矿爆炸120死"], [row["title"] for row in self.alerts()])
        brief = self.database.briefs.get(self.alerts()[0]["event_key"])
        assert brief is not None
        self.assertEqual("印度煤矿爆炸120死", brief["headline"])
        self.assertEqual("死亡人数升至120", brief["developments"][0]["text"])
        self.assertEqual("印度煤矿爆炸18死", brief["developments"][-1]["headline"])

    def test_a_story_split_into_several_events_is_told_as_one(self) -> None:
        """The strike on Cuba of 2026-12-28 came in as three events and was told five times."""
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(5, True, "美国袭击古巴", "美古直接交火"))
        self.arrive("Trump says U.S. launched precision strike against Cuba")
        self.assertEqual(1, self.run_once())
        first = self.alerts()[0]["event_key"]
        for step, (title, change, pushed) in enumerate((
                ("Havana port area hit, Cuban state media confirms attack by U.S. forces", 2, 0),
                ("Castro government orders full mobilisation after bombing of naval shipyard", 3, 1),
                ("Missile attack on Guantanamo naval base kills 30 sailors", 3, 1),
                ("Government in Havana declares war as troops cross demarcation line", 3, 0)), 1):
            at = NOW + step * 3600
            self.arrive(title, f"Media {step}", at=at)
            self.engine.judge = _Judge(EventJudgement(5, True, f"第 {step} 条", "原因", "新进展", change, same_as=first))
            self.assertEqual(pushed, self.run_once(at + 60), title)
        self.assertEqual(1, self.engine.judge.calls, "the last was held back by the count, not by its words")
        self.assertEqual(["美国袭击古巴", "续报：第 2 条", "续报：第 3 条"], [row["title"] for row in self.alerts()])

    def test_two_events_of_one_matter_in_one_round_are_told_once(self) -> None:
        """The rise of the ECB went out twice in one minute of a replayed day."""
        self.enable_review()

        class Reader(_Judge):
            async def judge(self, candidates, *, purpose, told=()):  # type: ignore[no-untyped-def]
                self.calls += 1
                return {item.event_key: EventJudgement(
                    5, True, "土耳其向希腊开战", "北约内部开战", same_as=told[0].event_key if told else None) for item in candidates}, "test-model"

        self.engine.judge = Reader(None)
        self.arrive("Turkey declares war on Greece", "FT")
        self.arrive("Missile attack on Athens kills 400 as offensive begins", "CNA", at=NOW + 1)
        self.projector.project_pending(now=NOW + 1)
        self.assertEqual(2, self.database.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        with unittest.mock.patch("argus.attention_engine.with_similarity", side_effect=lambda pushes, _: tuple(replace(push, similarity=0.3) for push in pushes)):
            self.assertEqual(1, asyncio.run(self.engine.process_once(NOW + 1)))
        self.assertEqual(2, self.engine.judge.calls, "the second is asked about once more, knowing the first")

    def test_while_no_model_answers_a_close_second_waits_for_one(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(None, resting=True)
        self.arrive("Turkey declares war on Greece", "FT")
        for publisher in ("Bloomberg", "CNA", "BBC"):
            self.arrive("Turkey declares war on Greece, troops cross border", publisher, at=NOW + 1)
        self.assertEqual(1, self.run_once(NOW + 1))
        close = replace(self.database.attention.list_recent_pushes(0)[0], similarity=0.18)
        for step, publisher in enumerate(("NYT", "WSJ", "AFP", "DW")):
            self.arrive("Missile attack on Athens kills 400 as Turkish offensive begins", publisher, at=NOW + 598 + step)
        with unittest.mock.patch("argus.attention_engine.with_similarity", return_value=(close,)):
            self.assertEqual(0, self.run_once(NOW + 601))
        held = self.database.connection.execute("SELECT outcome,needs_review,reasons_json FROM event_attention WHERE outcome='hold'").fetchone()
        self.assertEqual(("hold", 1), (held[0], held[1]))
        self.assertIn("可能和已推送的是同一件事", held[2])

    def test_a_headline_close_to_a_pushed_event_waits_even_inside_another_event(self) -> None:
        """The oil headline came as part of an event about talks with Iran, which was not like the strike at all."""
        self.enable_review()
        self.engine.judge = _Judge(None, resting=True)
        for step, publisher in enumerate(("FT", "Bloomberg", "CNA", "BBC")):
            self.arrive("Turkey declares war on Greece, troops cross border", publisher, at=NOW + step)
        self.assertEqual(1, self.run_once(NOW + 4))
        pending = self.engine._pending(self.alerts()[0]["event_key"], NOW + 600, AttentionSettings())
        assert pending is not None
        twin = replace(pending, event_key="another", previous=None, recent=(), printed_at=None)
        self.assertEqual("hold", self.engine._decide(twin, NOW + 600, AttentionSettings(), None, unreviewed=True).outcome)
        far = replace(twin, reports=tuple(replace(item, title="Earthquake of magnitude 8.4 kills 900 in Chile", summary="", casualties=900) for item in twin.reports))
        self.assertEqual("push", self.engine._decide(far, NOW + 600, AttentionSettings(), None, unreviewed=True).outcome)

    def test_a_review_for_the_digest_knows_what_was_pushed(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(5, True, "美国袭击古巴", "美古直接交火"))
        self.arrive("Trump says U.S. launched precision strike against Cuba")
        self.run_once()
        self.arrive("Turkey declares war on Greece", "FT", at=NOW + 600)
        self.projector.project_pending(now=NOW + 600)
        judge = self.engine.judge = _Judge(EventJudgement(5, True, "土耳其向希腊宣战", "北约内部开战"))
        asyncio.run(self.engine.review_digest_window(NOW - 86400, NOW + 601, NOW + 601))
        self.assertEqual(["美国袭击古巴"], judge.told)

    def test_an_old_toll_repeated_a_day_later_is_no_turn(self) -> None:
        for publisher in ("FT", "Bloomberg", "NYT"):
            self.arrive("Missile strike on Kyiv kills 40 civilians", publisher)
        self.assertEqual(1, self.run_once())
        for minute, publisher in enumerate(("CNA", "BBC")):
            self.arrive("Missile strike on Kyiv kills 40 civilians, rescue ends", publisher, at=NOW + 30 * 3600 + minute * 60)
        self.assertEqual(0, self.run_once(NOW + 30 * 3600 + 300))
        previous = self.database.attention.last_push(self.alerts()[0]["event_key"])
        assert previous is not None
        self.assertEqual(40, previous.toll)

    def test_one_unreadable_event_does_not_silence_the_others(self) -> None:
        self.arrive("Turkey declares war on Greece", "FT")
        self.arrive("Bank of Japan raises rates to 31-year high", "CNA")
        self.projector.project_pending(now=NOW)
        real, broken = self.engine._pending, self.database.list_events()[0].event_key

        def pending(key, now, settings):  # type: ignore[no-untyped-def]
            if key == broken:
                raise ValueError("bad row")
            return real(key, now, settings)

        self.engine._pending = pending  # type: ignore[method-assign]
        with self.assertLogs("argus.attention", "ERROR"):
            self.assertEqual(1, asyncio.run(self.engine.process_once(NOW)))

    def test_muted_news_leaves_its_reason(self) -> None:
        self.arrive("Turkey declares war on Greece", "FT")
        self.projector.project_pending(now=NOW)
        self.database._insert_alert = lambda *args, **kwargs: False  # type: ignore[method-assign]
        self.assertEqual(0, asyncio.run(self.engine.process_once(NOW)))
        [decision] = self.database.attention.list_decisions(since=0)
        self.assertEqual("hold", decision["outcome"])
        self.assertIn("新闻通知已关闭，没有发送", decision["reasons"])

    def test_a_merge_keeps_what_the_reader_said_and_what_a_digest_printed(self) -> None:
        self.arrive("Turkey declares war on Greece", "FT")
        self.arrive("Bank of Japan raises rates to 31-year high", "CNA", at=NOW + 5)
        self.projector.project_pending(now=NOW + 10)
        store = self.database.attention
        rows = self.database.connection.execute(
            "SELECT e.id,e.event_key,r.published_at FROM events e JOIN event_reports r ON r.event_id=e.id ORDER BY r.published_at").fetchall()
        kept, joined = str(rows[0]["event_key"]), str(rows[1]["event_key"])
        store.save_feedback(joined, "owner", "should_push", NOW + 20)
        store.save_judgements({joined: EventJudgement(4, True, "日本央行加息", "")}, counts={}, model="m", prompt_version=2, now=NOW + 20)
        builder = DigestBuilder(self.database)
        draft = builder.build(digest_key="daily:1", window=DigestWindow(NOW - 3600, NOW + 60), title="日报", timezone="UTC", created_at=NOW + 60)
        self.database.publish_digest("daily:1", self.database.save_digest(draft).version, NOW + 60)
        self.database.connection.execute("DELETE FROM digest_items WHERE event_id=?", (rows[0]["id"],))
        self.database.connection.commit()
        self.assertEqual(kept, self.database.merge_same_events([kept, joined], actor="ai", reason="same", now=NOW + 100))
        self.assertEqual({kept: NOW + 60}, self.database.briefs.printed([kept], since=0))
        self.assertIn(kept, self.database.briefs.told([kept]))
        self.assertEqual("日本央行加息", store.get_judgements([kept])[kept].judgement.headline_zh)
        self.assertEqual("should_push", store.event_insights([kept])[kept]["feedback"])

    def test_a_pushed_event_is_read_again_without_waiting_for_another_report(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(5, True, "土耳其宣战", "战争爆发"))
        self.arrive("Turkey declares war on Greece", "FT")
        self.assertEqual(1, self.run_once())
        self.arrive("Turkey and Greece agree to ceasefire after declaring war", "CNA", at=NOW + 900)
        later = _Judge(EventJudgement(5, True, "土耳其与希腊停火", "战争停止", "双方同意停火", 3))
        self.engine.judge = later
        self.assertEqual(0, self.run_once(NOW + 900))
        self.assertEqual(0, later.calls)
        self.assertEqual(1, asyncio.run(self.engine.process_once(NOW + 3000)))
        self.assertEqual("续报：土耳其与希腊停火", self.alerts()[-1]["title"])
        self.assertEqual(0, asyncio.run(self.engine.process_once(NOW + 9000)))

    def test_model_can_veto_and_its_failure_falls_back_to_rules(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(EventJudgement(2, False, "次要", "影响有限"))
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.assertEqual(0, self.run_once())
        self.engine.judge = _Judge(None)
        self.arrive("Turkey declares war on Greece", "FT", at=NOW + 60)
        self.assertEqual(1, self.run_once(NOW + 60))
        self.assertIn("AI 暂时不可用", self.alerts()[0]["message"])

    def test_events_held_during_an_outage_are_reviewed_once_it_ends(self) -> None:
        self.enable_review()
        title = "At Least 21 Killed in Stadium Crush in Cameroon"
        for number, judge in enumerate((_Judge(None), _Judge(None, resting=True))):
            self.engine.judge = judge
            self.arrive(title, f"P{number}", at=NOW + number)
            self.assertEqual(0, self.run_once(NOW + number))
        store = self.database.attention
        waiting = store.list_events_needing_review(since=0)
        self.assertEqual(1, len(waiting))
        recovered = _Judge(EventJudgement(5, True, "喀麦隆踩踏21死", "重大伤亡"))
        self.engine.judge = recovered
        self.assertEqual(0, self.run_once(NOW + 60))
        self.assertEqual(0, recovered.calls)
        self.assertEqual(1, self.run_once(NOW + 600))
        self.assertEqual("喀麦隆踩踏21死", self.alerts()[0]["title"])
        self.assertEqual([], store.list_events_needing_review(since=0))

    def test_a_failed_review_still_knows_what_was_just_pushed(self) -> None:
        self.enable_review()
        self.database.attention.save_settings(replace(AttentionSettings(), daily_limit=1), expected_revision=0, actor="t", now=NOW)
        self.engine.judge = _Judge(None)
        for index, title in enumerate(("Turkey declares war on Greece", "Fed cuts rates by 75 basis points at emergency meeting", "China invades Taiwan")):
            self.arrive(title, f"P{index}", at=NOW + index)
        self.run_once(NOW + 5)
        self.assertEqual(["China invades Taiwan"], [row["title"] for row in self.alerts()])

    def test_switching_review_off_releases_what_waited_for_it(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(None, resting=True)
        self.arrive("Swiss National Bank raises key rate to 1.5%, first increase since 2023")
        self.assertEqual(0, self.run_once())
        held = self.database.attention.list_events_needing_review(since=0)
        self.assertEqual(1, len(held))
        self.database.ai.save_settings(AiSettings(), expected_revision=1, actor="t", now=NOW)
        self.run_once(NOW + 60)
        self.assertEqual([], self.database.attention.list_events_needing_review(since=0))

    def test_an_outage_is_not_caught_up_after_the_news_is_old(self) -> None:
        self.enable_review()
        self.engine.judge = _Judge(None)
        self.arrive("At Least 21 Killed in Stadium Crush in Cameroon")
        self.run_once()
        late = _Judge(EventJudgement(5, True, "旧闻", ""))
        self.engine.judge = late
        self.assertEqual(0, self.run_once(NOW + 9 * 3600))
        self.assertEqual((0, []), (late.calls, self.alerts()))

    def test_settings_use_optimistic_revisions_and_are_audited(self) -> None:
        store = self.database.attention
        self.assertEqual(1, store.save_settings(replace(AttentionSettings(), daily_limit=3), expected_revision=0, actor="a", now=NOW))
        with self.assertRaises(AttentionConflict):
            store.save_settings(AttentionSettings(), expected_revision=0, actor="b", now=NOW)
        self.assertEqual((3, 1), (store.load_settings()[0].daily_limit, store.load_settings()[1]))
        self.assertEqual(1, self.database.connection.execute(
            "SELECT COUNT(*) FROM config_audit WHERE action='attention.settings'").fetchone()[0])

    def test_feedback_replaces_and_requires_an_event(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.run_once()
        key = self.database.attention.list_decisions(since=0)[0]["event_key"]
        self.database.attention.save_feedback(key, "joker", "should_push", NOW)
        self.database.attention.save_feedback(key, "joker", "should_not_push", NOW + 1)
        self.assertEqual({"should_not_push": 1}, self.database.attention.feedback_summary(since=0))
        for arguments in (("missing", "joker", "should_push"), (key, "joker", "meh")):
            with self.assertRaises(ValueError):
                self.database.attention.save_feedback(*arguments, NOW)

    def test_unrelated_official_notices_never_share_an_event(self) -> None:
        for index, title in enumerate((
                "US Supreme Court throws out ruling against Alabama Republicans in voting map fight",
                "MPs slam UK regulator over botched car finance compensation scheme",
                "Japan’s 20-Year Bond Sale Demand Weaker Than 12-Month Average",
                "What to Expect From Today's Knife-Edge BOE Decision")):
            self.arrive(title, f"P{index}", at=NOW + index)
        self.run_once(NOW + 10)
        counts = [row[0] for row in self.database.connection.execute("SELECT COUNT(*) FROM event_reports GROUP BY event_id")]
        self.assertTrue(counts)
        self.assertEqual({1}, set(counts))

    def test_official_release_and_its_coverage_are_one_push(self) -> None:
        self.arrive("ECB raises interest rates a quarter point to 2.75%", "Financial Times")
        self.count += 1
        release = Observation(source_id="ecb", publisher="European Central Bank", dedupe_scope="ecb", external_id="release",
                              published_at=datetime.fromtimestamp(NOW - 60, UTC), title="Monetary policy decisions", summary="",
                              url="https://example.test/ecb", attributes={"source_kind": "rss", "source_tier": "primary", "importance": 4})
        self.database.record_source_success("ecb", FeedFetchResult((), None, None), self.rules, NOW - 1, "eos-news")
        self.database.record_source_success("ecb", FeedFetchResult((release,), None, None), self.rules, NOW, "eos-news")
        self.assertEqual(1, self.run_once())
        self.assertEqual(1, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])

    def test_same_institution_doing_the_same_thing_is_one_story(self) -> None:
        self.arrive("Samsung sues rival foundry over patents in Texas", "FT")
        self.arrive("Houthis attack Kingdom Tower in Riyadh", "FT", at=NOW + 1)
        self.arrive("Houthis launch retaliatory strikes at distant refineries and desalination plants", "CNA", at=NOW + 2)
        self.projector.project_pending(now=NOW + 2)
        keys = {row["title"].split()[0] + row["title"].split()[1]: row["event_key"] for row in self.database.connection.execute(
            "SELECT r.title,e.event_key FROM event_reports r JOIN events e ON e.id=r.event_id")}
        related = self.projector.event_similarity(keys["Houthislaunch"], [keys["Houthisattack"], keys["Samsungsues"]])
        self.assertGreaterEqual(related[keys["Houthisattack"]], 0.24)
        self.assertLess(related[keys["Samsungsues"]], 0.24)

    def test_months_old_backfill_does_not_join_live_events(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.run_once()
        self.count += 1
        old = Observation(source_id="cna", publisher="CNA", dedupe_scope="cna", external_id="old",
                          published_at=datetime.fromtimestamp(NOW - 80 * 86400, UTC), title="Bank of Japan raises rates to 31-year high",
                          summary="", url="https://example.test/old", attributes={"source_kind": "rss"})
        self.database.record_source_success("cna", FeedFetchResult((old,), None, None), self.rules, NOW + 1, "eos-news")
        self.assertEqual(0, self.run_once(NOW + 2))
        self.assertEqual(2, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])

    def test_a_page_dated_next_month_does_not_stop_grouping(self) -> None:
        self.arrive("Commemorative Ceremony of the Anniversary", "Cabinet", at=NOW)
        self.database.connection.execute("UPDATE observations SET published_at=?,handling='digest'", (NOW + 26 * 86400,))
        self.database.connection.commit()
        self.projector.project_pending(now=NOW)
        self.arrive("Belgian Prime Minister Resigns as Budget Woes Topple Government", "FT", at=NOW + 5)
        self.arrive("Belgium's prime minister resigns after budget failure topples government", "CNA", at=NOW + 10)
        self.projector.project_pending(now=NOW + 10)
        self.assertEqual(2, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])

    def test_second_writer_is_noticed_by_the_live_projector(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.projector.project_pending(now=NOW)
        self.arrive("Belgian Prime Minister Resigns as Budget Woes Topple Government", "FT", at=NOW + 5)
        EventPoolProjector(self.database).project_pending(now=NOW + 5)
        self.arrive("Belgium's prime minister resigns after budget failure topples government", "CNA", at=NOW + 10)
        self.projector.project_pending(now=NOW + 10)
        self.assertEqual(2, self.database.connection.execute("SELECT COUNT(DISTINCT event_id) FROM event_reports").fetchone()[0])


class SchemaTests(unittest.TestCase):
    def test_upgrade_from_29_is_additive_and_backlog_can_be_assessed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            database = Database(path)
            database.connection.execute(
                "INSERT INTO observations(source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json) "
                "VALUES('ft','FT','ft','1',100,100,'Fed raises rates','','','{}')")
            for table in ("event_attention", "event_judgements", "event_feedback", "news_models",
                          "attention_settings", "attention_state", "ai_settings", "ai_models", "ai_health", "ai_calls",
                          "event_link_checks", "digest_social", "hot_topic_boards", "hot_topics"):
                database.connection.execute(f"DROP TABLE {table}")
            database.connection.execute("DROP INDEX observations_unassessed_idx")
            database.connection.execute("ALTER TABLE observations DROP COLUMN salience")
            database.connection.execute("ALTER TABLE observations DROP COLUMN assessment_json")
            database.connection.execute("PRAGMA user_version=29")
            database.connection.commit()
            database.close()
            upgraded = Database(path)
            self.assertEqual(SCHEMA_VERSION, upgraded.connection.execute("PRAGMA user_version").fetchone()[0])
            row = upgraded.connection.execute("SELECT title,salience FROM observations").fetchone()
            self.assertEqual(("Fed raises rates", None), tuple(row))
            self.assertEqual(1, upgraded.attention.unassessed_count())
            upgraded.sync_source_runtime([("ft", "host", True, 60)], {"ft"}, config_revision=None, now=200)
            self.assertEqual(0, upgraded.attention.unassessed_count())
            self.assertEqual("ok", upgraded.connection.execute("PRAGMA integrity_check").fetchone()[0])
            upgraded.close()

    def test_retention_removes_empty_events_but_keeps_referenced_ones(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.db")
            for key in ("orphan", "followed"):
                database.connection.execute(
                    "INSERT INTO events(event_key,fingerprint,title,score,importance,urgency,relevance,confidence,first_seen_at,last_seen_at,"
                    "status,created_at,updated_at) VALUES(?,?,'t',1,1,1,1,0.5,1,1,'closed',1,1)", (key, key))
            database.connection.execute(
                "INSERT INTO event_preferences SELECT id,'joker',1,1,0,1 FROM events WHERE event_key='followed'")
            database.connection.commit()
            database.cleanup(1000)
            self.assertEqual(["followed"], [row[0] for row in database.connection.execute("SELECT event_key FROM events")])
            database.close()


def cluster(key: str, title: str, score: float, *, publisher: str = "ft", handling: str = "digest", regions: tuple[str, ...] = ("GLOBAL",)) -> DigestCluster:
    return DigestCluster(
        cluster_key=key, title=title, summary="", score=score, importance=3, urgency=2, relevance=3, confidence=0.5, published_at=NOW,
        regions=regions, topics=("general",), source_ids=(publisher,), observation_ids=(1,), links=(), handling=handling)


class DigestSelectionTests(unittest.TestCase):
    def select(self, *clusters: DigestCluster, **kwargs: object) -> list[str]:
        options: dict[str, object] = dict(region_weights={}, judgements={}, max_items=50)
        options.update(kwargs)
        return [item.cluster_key for item in select_digest_clusters(clusters, **options)]  # type: ignore[arg-type]

    def test_one_entry_per_storyline(self) -> None:
        chosen = self.select(
            cluster("a", "Fed raises rates by a quarter point", 4.2), cluster("b", "Fed raises rates and signals more", 4.1),
            cluster("c", "Fed raises rates by a quarter point in unanimous vote", 4.0), cluster("d", "Serbian factory blast kills eleven", 2.6))
        self.assertEqual("a", chosen[0])
        self.assertIn("d", chosen)
        self.assertLess(chosen.index("d"), len(chosen))
        self.assertNotIn("c", chosen)

    def test_quiet_day_is_short_and_noise_never_fills_it(self) -> None:
        titles = ("Harbour reopens", "Museum extends hours", "Orchard harvest begins", "Library digitises maps", "Tram line repaired")
        self.assertEqual(["a"], self.select(cluster("a", "Parliament ousts minister", 3.0), *(
            cluster(str(index), title, 0.8) for index, title in enumerate(titles))))

    def test_notified_events_keep_their_place(self) -> None:
        chosen = self.select(cluster("minor", "Orchard harvest begins", 0.5), cluster("told", "Codex automatic reset", 0.6, handling="immediate"),
                             cluster("big", "Parliament ousts minister", 4.0))
        self.assertEqual(["big", "told"], chosen)

    def test_an_entry_of_yesterday_gives_way(self) -> None:
        clusters = [cluster("known", "Parliament ousts minister", 4.0, handling="immediate"), cluster("new", "Volcano erupts near harbour", 3.5)]
        self.assertEqual(["new", "known"], self.select(*clusters, penalties={"known": 15.0}))

    def test_limit_judgement_and_region_interest(self) -> None:
        self.assertEqual(1, len(self.select(cluster("a", "Alpha event", 4.0), cluster("b", "Beta happening", 4.0), max_items=1)))
        promoted = self.select(cluster("a", "Parliament ousts minister", 3.0), cluster("b", "Volcano erupts near harbour", 2.9),
                               judgements={"b": EventJudgement(5, True, "", "")})
        self.assertEqual("b", promoted[0])
        self.assertEqual("b", self.select(cluster("a", "Parliament ousts minister", 3.0), cluster(
            "b", "Volcano erupts near harbour", 3.0, regions=("EAST_ASIA",)), region_weights={"EAST_ASIA": 5})[0])


if __name__ == "__main__":
    unittest.main()
