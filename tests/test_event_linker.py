"""Joining events a model calls the same, and the guards around it."""

from __future__ import annotations

import asyncio
import json
import unittest

from argus.ai_models import AiSettings, AiUnavailable, ModelError
from argus.attention import EventJudgement
from argus.event_linker import MAX_REPORTS, EventLinker, LinkAnswer, LinkCandidate, LinkQuestion, build_link_payload, parse_links
from argus.event_pool import EventPoolProjector
from argus.models import AlertCandidate

import test_attention as fixtures
from test_attention import NOW


class _LinkJudge:
    """Says two events are the same when both mention one of the given words."""

    groups = None
    table: list[str] | None = None

    def __init__(self, *words: str, resting: bool = False, failing: bool = False) -> None:
        self.words, self.resting, self.failing, self.pairs = words, resting, failing, 0

    def ready(self) -> bool:
        return not self.resting

    async def suspects(self, titles):  # type: ignore[no-untyped-def]
        self.table = list(titles)
        return self.groups(titles) if self.groups else []

    async def same_events(self, questions):  # type: ignore[no-untyped-def]
        if self.failing:
            raise AiUnavailable("quota", "empty")
        self.pairs += sum(len(question.candidates) for question in questions)
        has = lambda titles, word: any(word in title for title in titles)  # noqa: E731
        return {question.event_key: LinkAnswer(frozenset(item.event_key for item in question.candidates if any(
            has(question.titles, word) and has(item.titles, word) for word in self.words))) for question in questions}, "test-model"


class LinkParsingTests(unittest.TestCase):
    questions = [LinkQuestion("a", ("A",), 1, (LinkCandidate("b", ("B",), 1, 0.2), LinkCandidate("c", ("C",), 1, 0.2))),
                 LinkQuestion("d", ("D",), 1, (LinkCandidate("e", ("E",), 1, 0.2),))]

    def test_rows_with_impossible_numbers_are_dropped_whole(self) -> None:
        content = json.dumps({"items": [{"id": 1, "same": [2], "earlier": 1}, {"id": 2, "same": [1, 9]}, {"id": 7, "same": []}]})
        self.assertEqual({"a": LinkAnswer(frozenset({"c"}), "b")}, parse_links(content, self.questions))
        for bad in ('{"items":[]}', '{"items":3}', "none"):
            with self.assertRaises(ModelError):
                parse_links(bad, self.questions)

    def test_payload_carries_headlines_but_no_internal_keys(self) -> None:
        payload = json.loads(build_link_payload(self.questions))
        self.assertEqual([["B"], ["C"]], [item["t"] for item in payload["items"][0]["candidates"]])
        self.assertNotIn("event_key", json.dumps(payload))


class EventLinkerTests(fixtures.EngineFixture):
    """Runs the attention suite's fixtures with linking in front."""

    def setUp(self) -> None:
        super().setUp()
        self.linker = EventLinker(self.database.attention, self.projector)
        self.database.attention.set_state("link_watermark", "0", NOW)

    def enable(self, judge: _LinkJudge) -> None:
        _, revision = self.database.ai.load_settings()
        self.database.ai.save_settings(AiSettings(link_events=True), expected_revision=revision, actor="test", now=NOW)
        self.linker.judge = judge

    def link(self, at: int = NOW) -> int:
        self.projector.project_pending(now=at)
        return asyncio.run(self.linker.process_once(at))

    def groups(self) -> list[int]:
        return sorted(row[0] for row in self.database.connection.execute("SELECT COUNT(*) FROM event_reports GROUP BY event_id"))

    def two_accounts_of_one_event(self) -> None:
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD", "FT")
        self.arrive("AMD shareholders cheer after Nvidia pounces with record bid", "CNA", at=NOW + 5)

    def test_the_next_chapter_of_a_story_knows_what_was_told_before(self) -> None:
        """The mine blast of December 2026 became six events that knew nothing of each other."""
        self.arrive("Blast at India coal mine kills 18", "BBC")
        self.projector.project_pending(now=NOW)
        first = self.database.list_event_page(since=0, until=NOW + 9).items[0].event.event_key
        later = NOW + 4 * 86400
        self.arrive("Owner of Indian coal mine arrested over blast", "FT", at=later)
        self.projector.project_pending(now=later)
        second = next(item.event.event_key for item in self.database.list_event_page(since=0, until=later + 9).items if item.event.event_key != first)

        class Chapters(_LinkJudge):
            async def same_events(self, questions):  # type: ignore[no-untyped-def]
                return {question.event_key: LinkAnswer(earlier=question.candidates[0].event_key) for question in questions}, "m"

        self.enable(Chapters())
        with self.database.unit_of_work():
            self.database._insert_alert(AlertCandidate("attention.event", "a", "印度煤矿爆炸18死", "", 4, (), "", "eos", event_key=first), None, NOW)
        self.assertEqual(0, self.link(later))
        self.assertEqual(("印度煤矿爆炸18死", NOW), self.database.briefs.told([second])[second])
        self.assertIn(second, self.linker.grown())
        self.database.attention.save_judgements({key: EventJudgement(5, True, headline, "") for key, headline in (
            (first, "印度煤矿爆炸18死"), (second, "印度煤矿矿主被捕"))}, counts={}, model="m", prompt_version=2, now=later)
        brief = self.database.briefs.get(second)
        assert brief is not None
        self.assertEqual("印度煤矿爆炸18死", brief["earlier"]["headline"])
        self.assertFalse(self.database.briefs.continue_story(first, second, later), "no circles")

    def test_confirmed_pair_becomes_one_event_with_two_publishers(self) -> None:
        self.two_accounts_of_one_event()
        self.projector.project_pending(now=NOW + 5)
        self.assertEqual([1, 1], self.groups())
        judge = _LinkJudge("AMD")
        self.enable(judge)
        self.assertEqual(1, self.link(NOW + 5))
        self.assertEqual([2], self.groups())
        event = self.database.list_event_page(since=NOW - 86400, until=NOW + 600).items[0].event
        self.assertEqual(2, event.independent_source_count)
        audit = self.database.connection.execute("SELECT * FROM event_review_audit").fetchone()
        self.assertEqual(("merge", "ai", 2), (audit["action"], audit["actor"], len(json.loads(audit["details_json"])["reports"])))
        # Unchanged pairs are not asked about again, and the live working set
        # keeps grouping without being rebuilt.
        asked = judge.pairs
        self.assertEqual(0, self.link(NOW + 20))
        self.assertEqual(asked, judge.pairs)
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD, shares halted", "NYT", at=NOW + 30)
        self.projector.project_pending(now=NOW + 30)
        self.assertEqual([3], self.groups())
        self.assertEqual([3], sorted(row[0] for row in self._rebuilt_groups()))

    def _rebuilt_groups(self) -> list[tuple[int]]:
        fresh = EventPoolProjector(self.database)
        fresh._load(NOW + 40)
        assert fresh._grouper is not None and self.projector._grouper is not None
        self.assertEqual({key: len(group.members) for key, group in fresh._grouper.groups.items() if group.members},
                         {key: len(group.members) for key, group in self.projector._grouper.groups.items()})
        return [(len(group.members),) for group in fresh._grouper.groups.values()]

    def test_a_later_account_of_a_pushed_event_is_not_pushed_again(self) -> None:
        self.arrive("Bank of Japan raises rates to 31-year high")
        self.assertEqual(1, self.run_once())
        self.arrive("Yen jumps after surprise move by Bank of Japan governor", "FT", at=NOW + 60)
        self.enable(_LinkJudge("Bank of Japan"))
        self.assertEqual(1, self.link(NOW + 60))
        self.assertEqual(0, asyncio.run(self.engine.process_once(NOW + 60)))
        self.assertEqual(1, len(self.alerts()))
        self.assertEqual("suppress", self.database.attention.list_decisions(since=0)[0]["outcome"])

    def test_the_list_of_the_day_nominates_what_words_do_not(self) -> None:
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD", "FT")
        self.arrive("英伟达宣布收购美国超威半导体", "新华社", at=NOW + 5)
        self.arrive("Earthquake of magnitude 7 kills 120 people in central Chile", "NYT", at=NOW + 10)
        judge = _LinkJudge()
        self.enable(judge)
        self.assertEqual(0, self.link(NOW + 20))
        self.assertEqual(3, len(judge.table or []))
        judge.table, judge.groups = None, lambda titles: [list(range(1, len(titles) + 1))]
        self.link(NOW + 60)
        self.assertIsNone(judge.table, "read twice an hour")
        judge.words = ("AMD", "英伟达")
        self.link(NOW + 2000)
        self.assertEqual([1, 1, 1], self.groups(), "a nomination alone joins nothing")
        asked = judge.pairs
        self.link(NOW + 4000)
        self.assertEqual(asked + 1, judge.pairs, "only the pair that was never put is new")
        self.link(NOW + 6000)
        self.assertEqual(asked + 1, judge.pairs)

    def test_a_confirmed_nomination_joins_events_without_a_common_word(self) -> None:
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD", "FT")
        self.arrive("英伟达宣布收购美国超威半导体", "新华社", at=NOW + 5)
        judge = _LinkJudge("")
        judge.groups = lambda titles: [[1, 2]]
        self.enable(judge)
        self.assertEqual(1, self.link(NOW + 20))
        self.assertEqual([2], self.groups())

    def test_nothing_is_lost_while_the_model_is_unavailable(self) -> None:
        self.two_accounts_of_one_event()
        for judge in (_LinkJudge("AMD", resting=True), _LinkJudge("AMD", failing=True)):
            self.enable(judge)
            self.assertEqual(0, self.link(NOW + 5))
        self.enable(_LinkJudge("AMD"))
        self.assertEqual(1, self.link(NOW + 900))

    def test_doubtful_wording_waits_for_a_model_that_can_be_asked(self) -> None:
        # One summit, two stories: enough for the rule, not for a reader.
        for judge, expected in ((_LinkJudge("x", resting=True), [2]), (_LinkJudge("x"), [1, 1, 2])):
            self.enable(judge)
            day = NOW if expected == [2] else NOW + 9 * 86400
            self.arrive("Turkey spotlights Gaza ecocide at UN climate talks", "Bloomberg", at=day)
            self.arrive("UN chief urges world leaders to tackle fossil fuels at climate summit", "FT", at=day + 5)
            self.link(day + 6)
            self.assertEqual(expected, self.groups())

    def test_contradicting_verdicts_do_not_chain(self) -> None:
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD", "FT")
        self.arrive("AMD shareholders cheer after Nvidia pounces with record bid", "CNA", at=NOW + 5)
        self.arrive("Belgian Prime Minister Resigns as Budget Woes Topple Government", "NYT", at=NOW + 10)
        self.projector.project_pending(now=NOW + 10)
        keys = dict(self.database.connection.execute("SELECT o.publisher,e.event_key FROM event_reports r JOIN events e ON e.id=r.event_id JOIN observations o ON o.id=r.observation_id").fetchall())
        self.database.ai.save_link_verdicts([(keys["FT"], keys["NYT"], False, 2)], model="m", now=NOW)
        self.assertTrue(self.linker._join(keys["FT"], keys["CNA"], NOW + 20))
        self.database.ai.save_link_verdicts([(keys["CNA"], keys["NYT"], True, 2)], model="m", now=NOW)
        self.assertFalse(self.linker._join(keys["CNA"], keys["NYT"], NOW + 20))
        self.assertEqual([1, 2], self.groups())
        # A second answer in favour outweighs the one against.
        self.arrive("Jensen Huang seals his largest purchase yet", "WSJ", at=NOW + 15)
        self.projector.project_pending(now=NOW + 15)
        third = self.database.connection.execute("SELECT e.event_key FROM event_reports r JOIN events e ON e.id=r.event_id JOIN observations o "
                                                 "ON o.id=r.observation_id WHERE o.publisher='WSJ'").fetchone()[0]
        self.assertTrue(self.linker._join(keys["FT"], third, NOW + 21))
        self.database.ai.save_link_verdicts([(third, keys["NYT"], True, 2)], model="m", now=NOW)
        self.assertTrue(self.linker._join(keys["FT"], keys["NYT"], NOW + 22))
        self.assertEqual([4], self.groups())

    def test_the_greatest_story_of_a_day_is_not_too_big_to_be_one(self) -> None:
        """142 and 67 reports of the strike on Cuba stayed apart, although the model had called them one event."""
        self.two_accounts_of_one_event()
        self.projector.project_pending(now=NOW + 5)
        keys = [str(row[0]) for row in self.database.connection.execute("SELECT event_key FROM events ORDER BY id")]
        assert self.projector._grouper is not None
        for key, count in zip(keys, (142, 67), strict=True):
            group = self.projector._grouper.groups[key]
            group.rows.extend(group.rows[:1] * (count - 1))
        self.assertTrue(self.projector.can_merge(keys[0], keys[1], MAX_REPORTS))
        self.assertFalse(self.projector.can_merge(keys[0], keys[1], 120))

    def test_a_report_with_the_headline_of_a_merged_event_does_not_block_the_queue(self) -> None:
        self.two_accounts_of_one_event()
        self.enable(_LinkJudge("AMD"))
        self.link(NOW + 5)
        # The same headline again, but too far from its old event to join it.
        self.projector.can_merge = lambda *args: False  # type: ignore[method-assign]
        self.projector._match = lambda observation, occurrence: (None, 0.0)  # type: ignore[method-assign,assignment]
        self.arrive("AMD shareholders cheer after Nvidia pounces with record bid", "Handelsblatt", at=NOW + 60)
        self.arrive("Belgian Prime Minister Resigns as Budget Woes Topple Government", "NYT", at=NOW + 50)
        for _ in range(4):
            self.projector.project_pending(now=NOW + 70, limit=1)
        self.assertEqual([1, 1, 2], self.groups())

    def test_one_unplaceable_report_is_left_aside(self) -> None:
        self.arrive("Belgian Prime Minister Resigns as Budget Woes Topple Government", "NYT")
        self.arrive("Nvidia agrees $19bn takeover of chip rival AMD", "FT", at=NOW + 5)
        real, bad = self.projector._match, {"title": "Nvidia agrees $19bn takeover of chip rival AMD"}

        def match(observation, occurrence):  # type: ignore[no-untyped-def]
            if observation["title"] == bad["title"]:
                raise ValueError("broken row")
            return real(observation, occurrence)

        self.projector._match = match  # type: ignore[method-assign]
        for _ in range(3):
            self.projector.project_pending(now=NOW + 10, limit=1)
        self.assertEqual([1], self.groups())
        bad["title"] = ""
        self.projector.project_pending(now=NOW + 3600, limit=1)
        self.assertEqual([1, 1], self.groups())

    def test_a_refused_batch_loses_only_its_culprit(self) -> None:
        self.two_accounts_of_one_event()
        self.arrive("Turkey declares war on Greece", "BBC", at=NOW + 8)
        self.arrive("Greece says Turkey attacked Aegean islands overnight", "NYT", at=NOW + 9)

        class Picky(_LinkJudge):
            async def same_events(self, questions):  # type: ignore[no-untyped-def]
                if any("Greece" in title for question in questions for title in question.titles):
                    self.refusals = getattr(self, "refusals", 0) + 1
                    raise AiUnavailable("refused", "content policy")
                return await super().same_events(questions)

        judge = Picky("AMD")
        self.enable(judge)
        self.assertEqual(1, self.link(NOW + 10))
        first = judge.refusals
        for step in range(5):
            self.link(NOW + 20 + step)
        self.assertLessEqual(judge.refusals - first, 4)
        self.assertEqual("0", str(int(self.database.attention.list_changed_events(watermark="link_watermark")[0] != [])))

    def test_a_confirmed_pair_is_merged_even_if_the_first_try_failed(self) -> None:
        self.two_accounts_of_one_event()
        judge = _LinkJudge("AMD")
        self.enable(judge)
        real, self.database.merge_same_events = self.database.merge_same_events, lambda *a, **k: (_ for _ in ()).throw(ValueError("busy"))  # type: ignore[method-assign]
        self.assertEqual(0, self.link(NOW + 5))
        self.database.merge_same_events = real  # type: ignore[method-assign]
        asked = judge.pairs
        self.database.attention.set_state("link_watermark", "0", NOW)
        self.assertEqual(1, self.link(NOW + 9))
        self.assertEqual(asked, judge.pairs)

    def test_merged_events_wait_for_their_decision_across_a_restart(self) -> None:
        self.two_accounts_of_one_event()
        self.enable(_LinkJudge("AMD"))
        self.link(NOW + 5)
        after_restart = EventLinker(self.database.attention, self.projector)
        grown = after_restart.grown()
        self.assertEqual(1, len(grown))
        after_restart.settle_grown(grown, NOW + 6)
        self.assertEqual([], self.linker.grown())

    def test_a_restart_keeps_the_waiting_links(self) -> None:
        self.two_accounts_of_one_event()
        self.enable(_LinkJudge("AMD", resting=True))
        self.link(NOW + 5)
        projector = EventPoolProjector(self.database)
        linker = EventLinker(self.database.attention, projector, _LinkJudge("AMD"))
        self.assertEqual(0, asyncio.run(linker.process_once(NOW + 60)))
        projector.project_pending(now=NOW + 61)
        self.assertEqual(1, asyncio.run(linker.process_once(NOW + 62)))


if __name__ == "__main__":
    unittest.main()
