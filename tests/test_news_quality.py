"""Contracts of the text, assessment, grouping, learning and evaluation layers."""

from __future__ import annotations

import json
import math
import unittest
from typing import Mapping, Sequence

from argus.analysis import analyze_observation
from argus.coverage_model import CoverageExample, CoverageModel, bundled_coverage_model, train_coverage_model
from argus.event_similarity import CorpusWeights, EventGrouper, GroupingPolicy, report_issuer, report_similarity, vectorize
from argus.news_assessment import (
    ReportSignal, assess_news, event_salience, extract_casualties, importance_from_salience, largest_amount_usd_billions,
)
from argus.news_evaluation import DayLabels, DayOutput, auc, average, bcubed, evaluate_day
from argus.news_text import extract_features

from helpers import observation


def group_reports(rows: Sequence[Mapping[str, object]], weights: CorpusWeights,
                  policy: GroupingPolicy | None = None) -> dict[int, str]:
    """Group rows in publication order; the way the event pool does without a database."""
    grouper = EventGrouper(weights, policy)
    result: dict[int, str] = {}
    for row in sorted(rows, key=lambda item: (int(item["published_at"]), int(item["id"]))):  # type: ignore[call-overload]
        at, identifier = int(row["published_at"]), int(row["id"])  # type: ignore[call-overload]
        vector = vectorize(str(row["title"]), str(row.get("summary", "")), weights, issuer=report_issuer(row))
        group, _ = grouper.match(vector, at)
        key = group.key if group is not None else f"g{identifier}"
        grouper.insert(key, str(identifier), vector, at, str(row.get("publisher", "")))
        result[identifier] = key
    return result


class TextFeatureTests(unittest.TestCase):
    def test_the_reason_of_a_market_move_is_background(self) -> None:
        """“Oil futures edge up as U.S. strike on Cuba adds some risk” went out at 22:22 as if it were the strike."""
        for title in ("Oil Futures Edge Up As U.S. Strike on Cuba Adds Some Risk", "Financial Markets Mixed After Trump Says U.S. Launches Strike Against Cuba",
                      "Yen Reaches Weakest Level Since July as Fed Hikes Interest Rates"):
            self.assertLess(assess_news(title).salience, 45, title)
        self.assertGreater(assess_news("U.S. launches strike against Cuba").salience, 60)
        # A move that is news itself keeps its weight, and so does the event when it comes first.
        self.assertGreaterEqual(assess_news("Nasdaq plunges 5% in worst day since 2020 as banks fail").salience, 40)
        self.assertGreater(assess_news("Fed raises rates, stocks fall").salience, 60)

    def test_names_match_across_languages(self) -> None:
        self.assertIn("o:boj", extract_features("Bank of Japan raises rates").tokens)
        self.assertIn("o:boj", extract_features("日本銀行が利上げ").tokens)
        self.assertIn("k:ratehike", extract_features("BOE lifts its benchmark interest rate").tokens)
        self.assertEqual(
            extract_features("美国与中国延长贸易休战").names, extract_features("US and China extend trade truce").names)

    def test_pronouns_are_not_names(self) -> None:
        self.assertNotIn("c:us", extract_features("Let us see who wins").tokens)
        self.assertIn("c:us", extract_features("US wins").tokens)

    def test_small_counts_and_years_are_not_figures(self) -> None:
        tokens = extract_features("5 things to know in 2026 about the 14.8% rise").tokens
        self.assertEqual(["n:14.8%"], [token for token in tokens if token.startswith("n:")])


class AssessmentTests(unittest.TestCase):
    def assertRanked(self, higher: str, lower: str, **kwargs: object) -> None:
        self.assertGreater(assess_news(higher).salience, assess_news(lower, **kwargs).salience + 10, (higher, lower))  # type: ignore[arg-type]

    def test_what_happened_outranks_who_published_it(self) -> None:
        official = assess_news("River Thames: current river conditions", source_id="uk_government_government",
                               publisher="UK Government", source_tier="primary", prior=5)
        decision = assess_news("Bank of Japan raises rates to 31-year high")
        self.assertEqual("routine", official.kind)
        self.assertEqual(1, official.importance)
        self.assertGreaterEqual(decision.importance, 4)

    def test_expectation_opinion_and_programmes_do_not_interrupt(self) -> None:
        for title in ("Bostic Says Fed Could Hike Rates 2-3 More Times", "Fed expected to raise interest rates",
                      "Can Trump Influence the Federal Reserve and Interest Rates?", "Commentary: Why the ceasefire matters",
                      "ECB Raises Interest Rates for Third Time This Year (Video)", "What to Know About the Ceasefire"):
            self.assertFalse(assess_news(title).interruptible, title)
        self.assertTrue(assess_news("Fed raises rates by a quarter point").interruptible)

    def test_record_breaking_is_not_breaking_news(self) -> None:
        result = assess_news("ETFs Just Had Their Biggest Year Ever",
                             "In this episode, Trillions revisits the major stories of 2026 from record-breaking launches to Corgis.")
        self.assertFalse(result.interruptible)
        self.assertLess(result.importance, 3)

    def test_scale_of_harm_and_money_matter(self) -> None:
        self.assertRanked("India coal mine blast kills 42", "India coal mine blast kills 1")
        self.assertEqual(4568, extract_casualties("Nepal flood death toll reaches 4,568 as hundreds missing"))
        self.assertEqual(4, extract_casualties("造成四名尼泊尔维和人员遇难"))
        self.assertEqual(0, extract_casualties("Oracle cut 500 jobs in 2026"))
        self.assertAlmostEqual(38.0, largest_amount_usd_billions("Altria lifts bid to $38 billion"))
        self.assertLess(largest_amount_usd_billions("a $500 watch"), 0.001)

    def test_attacks_on_ships_and_aircraft(self) -> None:
        for title in ("Tanker struck by unknown projectile off Oman's Khasab, UKMTO says", "Iran reports three incidents of oil tankers hit by mines in Hormuz",
                      "Vessel hit by projectile near Hodeidah, UKMTO says", "Passenger jet struck by missile near border", "一艘油轮在霍尔木兹海峡遭不明物体击中", "油轮触雷起火"):
            found = assess_news(title)
            self.assertTrue(found.interruptible and found.salience >= 45, title)
        for title in ("Navy seizes ship carrying cocaine", "Ship seized with drugs worth millions", "Passenger jet struck by lightning"):
            self.assertLess(assess_news(title).salience, 40, title)
        # Nearness is an expectation before a deal and a place before a border.
        for title in ("Trump Says US Close to Mexico Trade Deal", "EU near deal on migration", "Israel close to ceasefire with Hezbollah"):
            self.assertFalse(assess_news(title).interruptible, title)

    def test_chinese_columns_and_commentary_are_not_events(self) -> None:
        for title in ("习言道｜习近平：“病树”该拔就拔、该伐就伐", "习近平主席促进中外人民友好事业谱新篇", "习近平总书记关切事｜让未来产业拔节生长",
                      "澳大利亚学者：美众议院禁止进口中国汽车戳破了“自由贸易”谎言", "日本防卫预算连续第15年创新高 暴露“再军事化”野心"):
            self.assertLess(assess_news(title).salience, 25, title)
        for title in ("习近平同普京通电话", "中方对美国芯片实施出口管制"):
            self.assertGreater(assess_news(title).salience, 40, title)

    def test_sourced_report_is_an_event_not_an_opinion(self) -> None:
        self.assertEqual("event", assess_news("Nvidia halts China shipments of several AI chips, sources say").kind)

    def test_counted_deaths_are_facts_in_any_section(self) -> None:
        for title in ("At Least 21 Killed in Crush Before French Rapper’s Concert in Cameroon",
                      "Death toll from Serbian blasts rises to 13, government seeks cause",
                      "Afghanistan Says Pakistan Airstrike Kills 12 as Tensions Climb"):
            result = assess_news(title)
            self.assertTrue(result.interruptible, title)
            # Enough to be reviewed on its own, before anybody corroborates it.
            self.assertGreaterEqual(result.salience, 35, title)

    def test_ordinary_uses_of_sports_and_arts_words(self) -> None:
        self.assertNotEqual("lifestyle", assess_news("US Supreme Court allows firing squad execution of former soldier").kind)
        self.assertNotEqual("lifestyle", assess_news("Companies find novel ways to use bankruptcy protection").kind)
        self.assertEqual("lifestyle", assess_news("England name squad for World Cup").kind)

    def test_sports_and_columns_stay_low(self) -> None:
        for title in ("Brighton go second with thrashing of Fulham", "CNA Now: Japan's Nikkei climbs and other news as it happens"):
            self.assertLess(assess_news(title).importance, 3, title)

    def test_reasons_are_always_available_for_ranked_news(self) -> None:
        self.assertTrue(assess_news("US and China agree 6-month extension to trade truce").reasons)

    def test_independent_publishers_raise_an_event_more_than_repeats(self) -> None:
        one = ReportSignal(50, "Bloomberg", 100)
        repeats = event_salience([one] * 3)[0]
        confirmed = event_salience([one, ReportSignal(50, "FT", 100), ReportSignal(50, "CNA", 100)])[0]
        self.assertGreater(confirmed, repeats + 10)
        self.assertGreaterEqual(repeats, event_salience([one])[0])

    def test_routine_pages_do_not_corroborate(self) -> None:
        alone = event_salience([ReportSignal(50, "FT", 100)])[0]
        padded = event_salience([ReportSignal(50, "FT", 100), ReportSignal(9, "UK Government", 100, "routine", "primary")])[0]
        self.assertEqual(alone, padded)

    def test_importance_levels_are_monotonic(self) -> None:
        levels = [importance_from_salience(value) for value in range(0, 101)]
        self.assertEqual(sorted(levels), levels)
        self.assertEqual({1, 2, 3, 4, 5}, set(levels))

    def test_only_news_sources_use_text_assessment(self) -> None:
        item = observation("x", "Fed raises rates")
        self.assertIsNone(analyze_observation(item).salience)
        item.attributes["source_kind"] = "rss"
        analysis = analyze_observation(item)
        self.assertIsNotNone(analysis.salience)
        self.assertEqual("digest", analysis.handling)

    def test_routine_item_is_archived_even_with_a_high_source_default(self) -> None:
        item = observation("y", "Decision: Company Names Tribunal decision: Example Ltd", source_id="uk_government_government")
        item.attributes.update({"source_kind": "rss", "source_tier": "primary", "importance": 5, "relevance": 5})
        self.assertEqual("archive", analyze_observation(item).handling)


class FigureTests(unittest.TestCase):
    def test_a_war_on_seaweed_is_no_war(self) -> None:
        self.assertLess(assess_news("Mexico Declares War on Seaweed").salience, 30)
        self.assertGreater(assess_news("Russia declares war on Ukraine").salience, 70)

    def test_a_stronger_earthquake_weighs_more(self) -> None:
        self.assertGreater(assess_news("M 8.0 - off the coast of Chile").salience, assess_news("M 7.0 - off the coast of Chile").salience + 5)

    def test_a_stated_number_beats_a_vague_one(self) -> None:
        self.assertEqual(24, extract_casualties("24 killed as ferry sinks, dozens of passengers missing"))
        self.assertGreater(extract_casualties("Dozens killed as ferry sinks"), 10)


class GroupingTests(unittest.TestCase):
    def rows(self, *titles: str, step: int = 600) -> list[dict[str, object]]:
        return [{"id": index, "title": title, "summary": "", "publisher": f"p{index}", "published_at": 1_800_000_000 + index * step}
                for index, title in enumerate(titles, 1)]

    def test_same_event_in_different_words_and_languages(self) -> None:
        groups = group_reports(self.rows(
            "US, China to Extend Trade Truce by Six Months, Bessent Says", "US and China agree on 6-month extension of Busan trade pact",
            "US says China trade truce extended until Jul 10", "Altria, Japan Tobacco lift Imperial Brands bid to $40 billion"), CorpusWeights())
        self.assertEqual(groups[1], groups[2])
        self.assertEqual(groups[1], groups[3])
        self.assertNotEqual(groups[1], groups[4])

    def test_a_shared_institution_or_the_word_decision_is_not_an_event(self) -> None:
        groups = group_reports(self.rows(
            "Decision: Medical devices given exceptional use authorisations", "Philip R. Lane: The December 2026 monetary policy decision",
            "London judge pledges quick decision on Radiant World freezing order", "Manchester City appeal hearing ends, decision due next month"),
            CorpusWeights())
        self.assertEqual(4, len(set(groups.values())))

    def test_running_story_starts_a_new_event_after_the_span(self) -> None:
        policy = GroupingPolicy(window_seconds=48 * 3600, span_seconds=72 * 3600)
        titles = ["Jensen Huang testifies to Congress over Nvidia chip exports"] * 8
        groups = group_reports(self.rows(*titles, step=20 * 3600), CorpusWeights(), policy)
        self.assertGreater(len(set(groups.values())), 1)

    def test_frequent_words_lose_weight(self) -> None:
        weights = CorpusWeights.from_titles(["Nvidia shares fall"] * 400)
        self.assertLess(weights.weight("b:nvidia"), CorpusWeights().weight("b:nvidia"))

    def test_expiry_removes_groups_and_their_index(self) -> None:
        grouper = EventGrouper(CorpusWeights())
        vector = vectorize("Volcano erupts near Naples", "", grouper.weights)
        grouper.insert("old", "1", vector, 100, "a")
        self.assertEqual(1, grouper.expire(1000))
        self.assertEqual([], grouper.candidates(vector, 200))
        self.assertEqual({}, grouper._index)

    def test_issuer_supplies_the_missing_subject(self) -> None:
        weights = CorpusWeights()
        news = vectorize("ECB raises interest rates a quarter point", "", weights)
        bare = vectorize("Monetary policy decisions", "", weights)
        issued = vectorize("Monetary policy decisions", "", weights, issuer="European Central Bank")
        self.assertGreater(report_similarity(news, issued), report_similarity(news, bare))


class OfficialNoticeTests(unittest.TestCase):
    def test_the_wording_of_notices_says_nothing_about_their_subject(self) -> None:
        def alike(one: str, other: str) -> float:
            weights = CorpusWeights()
            return report_similarity(vectorize(one, "", weights), vectorize(other, "", weights))
        question = "商务部新闻发言人就对美两起贸易壁垒调查有关情况答记者问"
        self.assertLess(alike("商务部新闻发言人就美拟签署《2026年出口管制现代化法案》答记者问", question), 0.1)
        self.assertLess(alike("国务院办公厅关于印发体育强国建设纲要的通知", "国务院办公厅关于印发国家残疾预防行动计划的通知"), 0.1)
        self.assertGreater(alike(question, "中国商务部：将适时公布对美两起贸易壁垒调查结论"), 0.5)


class CoverageModelTests(unittest.TestCase):
    def examples(self) -> list[CoverageExample]:
        shared = [CoverageExample(f"Parliament ousts minister number{index}", 3) for index in range(1100)]
        single = [CoverageExample(f"Gallery opens exhibition number{index}", 1) for index in range(1100)]
        return shared + single

    def test_learns_words_that_several_publishers_cover(self) -> None:
        model = train_coverage_model(self.examples())
        assert model is not None
        self.assertGreater(model.score("Parliament ousts leader"), model.score("Gallery opens show"))
        self.assertEqual(model, train_coverage_model(self.examples()))

    def test_refuses_thin_evidence_and_round_trips(self) -> None:
        self.assertIsNone(train_coverage_model(self.examples()[:50]))
        model = train_coverage_model(self.examples())
        assert model is not None
        restored = CoverageModel.from_json(model.to_json())
        self.assertAlmostEqual(model.score("Parliament ousts leader"), restored.score("Parliament ousts leader"), places=2)

    def test_rejects_corrupt_payloads(self) -> None:
        for payload in ("[]", '{"kind":"other"}', json.dumps({"kind": "coverage-lr-1", "bias": 0, "mean": 0, "spread": 0, "weights": {}}),
                        json.dumps({"kind": "coverage-lr-1", "bias": 0, "mean": 0, "spread": 1, "weights": {"a": "b"}})):
            with self.assertRaises(ValueError):
                CoverageModel.from_json(payload)

    def test_bundled_prior_is_loadable_and_holds_no_text(self) -> None:
        model = bundled_coverage_model()
        self.assertGreater(model.examples, 8000)
        self.assertTrue(all(" " not in token and len(token) <= 40 for token in model.weights))

    def test_influence_is_bounded(self) -> None:
        model = CoverageModel(0.0, {"boom": 1000.0}, 0.0, 1.0)
        plain = assess_news("Storm hits coast boom", coverage=None).salience
        self.assertLessEqual(assess_news("Storm hits coast boom", coverage=model).salience, plain + 15.0)


class EvaluationMetricTests(unittest.TestCase):
    def test_auc_counts_ties_as_half(self) -> None:
        self.assertEqual(0.5, auc({1: 1.0, 2: 1.0}, {1}, [1, 2]))
        self.assertEqual(1.0, auc({1: 2.0, 2: 1.0}, {1}, [1, 2]))
        self.assertTrue(math.isnan(auc({1: 1.0}, {1}, [1])))

    def test_bcubed_ignores_agreed_singletons(self) -> None:
        self.assertEqual((1.0, 1.0, 1.0), bcubed({1: "a", 2: "a", 3: "c"}, {1: "x", 2: "x", 3: "y"}))
        precision, recall, _ = bcubed({1: "a", 2: "b"}, {1: "x", 2: "x"})
        self.assertEqual((1.0, 0.5), (precision, recall))

    def test_repeated_event_earns_nothing_twice(self) -> None:
        label = DayLabels({1: 5.0, 2: 5.0, 3: 4.0}, {1: "E", 2: "E"})
        repeated = DayOutput({1: 3, 2: 2, 3: 1}, {1: "a", 2: "b", 3: "c"}, digest=[[1], [2]], pushes=[1, 2])
        varied = DayOutput({1: 3, 2: 2, 3: 1}, {1: "a", 2: "b", 3: "c"}, digest=[[1], [3]], pushes=[1])
        first, second = (evaluate_day("d", [1, 2, 3, 4], [label], output).values for output in (repeated, varied))
        self.assertEqual(0.5, first["digest_major"])
        self.assertEqual(1.0, second["digest_major"])
        self.assertEqual(0.5, first["push_precision"])
        self.assertEqual(1.0, second["digest_major_recall"])
        self.assertAlmostEqual(0.75, average([
            evaluate_day("a", [1, 2, 3, 4], [label], repeated), evaluate_day("b", [1, 2, 3, 4], [label], varied)])["digest_major"])


if __name__ == "__main__":
    unittest.main()
