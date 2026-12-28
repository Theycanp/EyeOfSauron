"""The first look at every headline, and what it changes."""

from __future__ import annotations

import asyncio
import json
import unittest

from argus.ai_gateway import ChatAnswer, ModelRouter
from argus.ai_models import ModelError
from argus.triage import Grade, HeadlineTriage, Headline, parse_grades, triage_payload

import test_attention as fixtures
from test_attention import NOW


class GradeParsingTests(unittest.TestCase):
    items = [Headline(11, "BBC", "A"), Headline(12, "FT", "B")]

    def test_only_complete_rows_count(self) -> None:
        self.assertEqual({11: Grade(5, True)}, parse_grades('{"r":[[1,5,1],[2,9,0],[3,4,1],["2",3,1]]}', self.items))
        self.assertEqual({11: Grade(4, True, "markets"), 12: Grade(2, False)}, parse_grades('{"r":[[1,4,1,1],[2,2,0,7]]}', self.items), "an unknown class is no class")
        for bad in ('{"r":[]}', '{"r":5}', "text"):
            with self.assertRaises(ModelError):
                parse_grades(bad, self.items)

    def test_the_question_holds_no_internal_ids(self) -> None:
        self.assertEqual([[1, "BBC", "A"], [2, "FT", "B"]], json.loads(triage_payload(self.items))["items"])


class _Gateway:
    def __init__(self, grades: dict[str, tuple[int, int]]) -> None:
        self.grades, self.asked, self.failure = grades, 0, None

    def chat(self, model, system, user, *, max_tokens, timeout):  # type: ignore[no-untyped-def]
        self.asked += 1
        if self.failure:
            raise ModelError(self.failure, "no")
        rows = [[number, *self.grades.get(title, (2, 1))] for number, _, title in json.loads(user)["items"]]
        return ChatAnswer(json.dumps({"r": rows}))


class TriageTests(fixtures.EngineFixture):
    """Runs the fixtures of the attention suite with a graded headline in front."""

    def triage(self, grades: dict[str, tuple[int, int]]) -> tuple[HeadlineTriage, _Gateway]:
        gateway = _Gateway(grades)
        return HeadlineTriage(self.database.attention, ModelRouter(gateway, self.database.ai, defaults={"triage": ("m",)}, clock=lambda: NOW)), gateway  # type: ignore[arg-type]

    def stored(self, title: str) -> tuple[float, str, dict[str, object]]:
        row = self.database.connection.execute("SELECT salience,handling,assessment_json FROM observations WHERE title=?", (title,)).fetchone()
        return float(row[0]), str(row[1]), json.loads(row[2])

    def test_unknown_words_no_longer_lose_the_event(self) -> None:
        """A nationwide ground stop was archived at 9.7 points on 2026-11-13."""
        title, other = "FAA Grounds All Flights Nationwide", "Harbour reopens"
        self.arrive(title, "CNA")
        self.arrive(other, "CNA")
        self.assertEqual("archive", self.stored(title)[1])
        triage, gateway = self.triage({title: (5, 1)})
        self.assertEqual((2, []), asyncio.run(triage.process_once(NOW + 30)))
        salience, handling, details = self.stored(title)
        self.assertEqual(("digest", True), (handling, details["realized"]))
        self.assertGreaterEqual(salience, 46)
        self.assertEqual("archive", self.stored(other)[1])
        self.assertEqual((0, []), asyncio.run(triage.process_once(NOW + 60)))
        self.assertEqual(1, gateway.asked, "each headline is graded once")
        self.enable_review()
        self.engine.judge = fixtures._Judge(fixtures.EventJudgement(5, True, "美国全国停飞", "航空全面中断"))
        self.assertEqual(1, self.run_once(NOW + 60))

    def test_the_subject_is_kept_with_the_report(self) -> None:
        self.arrive("Gilts tumble after failed auction", "FT")
        self.arrive("Harbour reopens", "CNA")
        triage, _ = self.triage({"Gilts tumble after failed auction": (4, 1, 1), "Harbour reopens": (3, 1, 0)})  # type: ignore[dict-item]
        asyncio.run(triage.process_once(NOW + 30))
        self.run_once(NOW + 60)
        found = {str(row[0]): str(row[1]) for row in self.database.connection.execute("SELECT title,event_key FROM events")}
        self.assertEqual({found["Gilts tumble after failed auction"]: "markets", found["Harbour reopens"]: "news"},
                         self.database.attention.sections(list(found.values())))
        with self.database.unit_of_work():
            self.database.connection.execute("""UPDATE events SET topics_json='["economy"]'""")
        self.assertEqual({"Gilts tumble after failed auction": True, "Harbour reopens": False},
                         {item.title: item.economic for item in self.database.markets.recent_events(NOW - 86400)}, "the desk's topic does not overrule what was read")

    def test_a_known_event_is_decided_again(self) -> None:
        title = "Two new MERS cases reported in Xinjiang"
        self.arrive(title, "CNA")
        with self.database.unit_of_work():
            self.database.connection.execute("UPDATE observations SET handling='digest'")
        self.projector.project_pending(now=NOW)
        triage, _ = self.triage({title: (4, 1)})
        graded, events = asyncio.run(triage.process_once(NOW + 30))
        self.assertEqual((1, 1), (graded, len(events)))

    def test_without_a_model_the_rules_stand_alone(self) -> None:
        self.arrive("FAA Grounds All Flights Nationwide", "CNA")
        triage, gateway = self.triage({})
        gateway.failure = "quota"  # type: ignore[assignment]
        self.assertEqual((0, []), asyncio.run(triage.process_once(NOW + 30)))
        self.assertEqual("archive", self.stored("FAA Grounds All Flights Nationwide")[1])


if __name__ == "__main__":
    unittest.main()
