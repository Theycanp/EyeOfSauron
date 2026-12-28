from __future__ import annotations

import unittest
from typing import Any

from argus.event_clustering import reports_conflict
from argus.event_identity import (
    event_occurrences_compatible, identify_event_occurrence, identify_semantic_event,
)


class EventIdentityTests(unittest.TestCase):
    def test_usgs_official_id_survives_publication_and_title_changes(self) -> None:
        first = {
            "source_id": "usgs_earthquakes_significant_month",
            "external_id": "urn:earthquake-usgs-gov:us:6000txpi",
            "published_at": 1_800_000_000, "title": "M 6.2 - First report",
        }
        updated = {**first, "published_at": 1_800_500_000, "title": "M 6.3 - Revised report"}
        first_identity = identify_event_occurrence(first)
        updated_identity = identify_event_occurrence(updated)
        assert first_identity is not None and updated_identity is not None
        self.assertEqual("official_id", first_identity.basis)
        self.assertEqual(first_identity.key, updated_identity.key)
        self.assertTrue(event_occurrences_compatible(first_identity, updated_identity))
        self.assertFalse(event_occurrences_compatible(first_identity, identify_event_occurrence({
            **updated, "external_id": "urn:earthquake-usgs-gov:us:6000txpj",
        })))
        self.assertIsNone(event_occurrences_compatible(first_identity, None))

    def test_a_corrected_earthquake_is_still_the_same_second(self) -> None:
        def quake(network: str, at: int, **attributes: object) -> dict[str, object]:
            return {"source_id": "usgs_earthquakes_significant_month", "external_id": f"urn:earthquake-usgs-gov:{network}:6000txpi",
                    "published_at": at, "title": "M 7.5 - off the coast of Chile", "attributes": attributes}
        corrected = quake("us", 1_800_000_300, first_published_at=1_800_000_000)
        self.assertFalse(reports_conflict(corrected, quake("pt", 1_800_000_010)))
        self.assertTrue(reports_conflict(quake("us", 1_800_000_300), quake("pt", 1_800_000_010)))

    def test_another_bank_or_an_opinion_is_not_the_banks_decision(self) -> None:
        for title in ("Hong Kong Raises Rates After Fed Hike", "Dalio Says Fed Cut Rates Too Late"):
            self.assertIsNone(identify_semantic_event(title), title)
        for title in ("Stocks rise after Fed raises interest rates", "ECB cuts rates, Lagarde says fight is won"):
            self.assertIsNotNone(identify_semantic_event(title), title)

    def test_feed_guid_is_not_an_occurrence_id(self) -> None:
        self.assertIsNone(identify_event_occurrence({
            "source_id": "generic_rss", "source_tier": "secondary",
            "external_id": "urn:earthquake-usgs-gov:us:6000txpi",
            "published_at": 1_800_000_000,
        }))

    def test_usgs_network_is_part_of_official_occurrence_id(self) -> None:
        report = {
            "source_id": "usgs_earthquakes_significant_month",
            "external_id": "urn:earthquake-usgs-gov:ci:6000txpi",
        }
        identity = identify_event_occurrence(report)
        other_network = identify_event_occurrence({
            **report, "external_id": "urn:earthquake-usgs-gov:us:6000txpi",
        })
        assert identity is not None and other_network is not None
        self.assertNotEqual(identity.key, other_network.key)
        self.assertFalse(event_occurrences_compatible(identity, other_network))

    def test_structured_occurrence_requires_explicit_primary_evidence(self) -> None:
        report: dict[str, Any] = {
            "source_id": "official-one", "source_tier": "primary", "published_at": 1_800_500_000,
            "attributes": {"event_identity": {
                "kind": "earthquake", "entity_ids": ["fault:one"], "location_id": "jp:tohoku",
                "occurred_at": 1_800_000_000, "time_precision": "second",
            }},
        }
        identity = identify_event_occurrence(report)
        assert identity is not None
        self.assertEqual(1_800_000_000, identity.occurred_at)
        self.assertEqual("structured", identity.basis)
        later_identity = identify_event_occurrence({
            **report, "published_at": 1_801_000_000, "source_id": "official-two",
        })
        assert later_identity is not None
        self.assertEqual(identity.key, later_identity.key)
        self.assertIsNone(identify_event_occurrence({**report, "source_tier": "secondary"}))
        self.assertIsNone(identify_event_occurrence({
            **report, "attributes": {"event_identity": {
                **report["attributes"]["event_identity"], "occurred_at": None,
            }},
        }))
        self.assertIsNone(identify_event_occurrence({
            **report, "attributes": {"event_identity": {
                **report["attributes"]["event_identity"], "time_precision": [],
            }},
        }))

    def test_explicit_official_id_requires_matching_primary_namespace(self) -> None:
        report = {
            "source_id": "official-one", "source_tier": "primary",
            "attributes": {"event_identity": {
                "kind": "policy-decision", "namespace": "official-one", "external_id": "meeting-7",
            }},
        }
        self.assertIsNotNone(identify_event_occurrence(report))
        self.assertIsNone(identify_event_occurrence({**report, "source_id": "generic-rss"}))
        self.assertIsNone(identify_event_occurrence({**report, "source_tier": "secondary"}))

    def test_predictions_comparisons_and_generic_policy_are_not_decisions(self) -> None:
        for title in (
            "Fed could cut rates later this year", "Fed expected to raise rates at FOMC meeting",
            "Fed will raise rates tomorrow", "Fed monetary policy faces scrutiny",
            "ECB raises rates while Fed cuts rates", "央行宣布加息", "Fed cut rates last year",
            "Preview: Fed issues FOMC statement tomorrow",
            "Fed raises concerns as unemployment rates spike",
        ):
            with self.subTest(title=title):
                self.assertIsNone(identify_semantic_event(title))

    def test_background_does_not_manufacture_a_decision_identity(self) -> None:
        self.assertIsNone(identify_semantic_event("Oil prices fall", "The Federal Reserve raised rates."))

    def test_market_reaction_uses_actual_rate_direction_not_market_verb(self) -> None:
        identity = identify_semantic_event("Treasuries Hold Gains as Fed Hikes Rates, Signaling More Ahead")
        assert identity is not None
        self.assertEqual("raise", identity.action)
        self.assertEqual("context", identity.relation_hint)

    def test_date_window_and_opposite_directions_are_hard_boundaries(self) -> None:
        raised = identify_semantic_event("Fed raises interest rates")
        cut = identify_semantic_event("Fed cuts interest rates")
        official = identify_semantic_event("Federal Reserve issues FOMC statement")
        assert raised is not None and cut is not None and official is not None
        instant = 1_789_581_600
        self.assertTrue(raised.compatible(official, instant, instant + 60))
        self.assertFalse(raised.compatible(cut, instant, instant + 60))
        # The preview of the morning, the decision and the next day's reports are one event.
        self.assertTrue(raised.compatible(raised, instant, instant + 86400))
        self.assertFalse(raised.compatible(raised, instant, instant + 40 * 3600))
        self.assertNotEqual(raised.notification_key(instant), official.notification_key(instant))
        self.assertNotEqual(raised.notification_key(instant), cut.notification_key(instant))

    def test_talk_about_a_decision_is_not_the_decision(self) -> None:
        """41 of 110 headlines recognised in 90 days were demands, polls or opinions."""
        for title in ("Trump Demands Fed Governors Cut Rates", "BOJ to raise rates to 1.50% in December: Reuters poll", "Bank of Japan to raise rates to 31-year high",
                      "Fed poised to cut interest rates", "Fed should cut rates, says Bessent"):
            self.assertIsNone(identify_semantic_event(title), title)
        self.assertIsNotNone(identify_semantic_event("BOJ Raises Rates, Capping 2026 With Most Hikes Since 1989"))

    def test_two_networks_number_one_earthquake_each_for_itself(self) -> None:
        """Ten of 51 earthquakes, the largest among them, were stored as two events."""
        def quake(identifier: str, at: int) -> dict[str, object]:
            return {"source_id": "usgs_earthquakes_significant_month", "external_id": f"urn:earthquake-usgs-gov:{identifier}", "title": "M 8.0 - Panama", "published_at": at}
        self.assertFalse(reports_conflict(quake("us:7000abcd", 1000), quake("pt:26282001", 1030)))
        self.assertTrue(reports_conflict(quake("us:7000abcd", 1000), quake("us:7000abce", 5000)))

    def test_ministries_conflict_only_between_named_countries(self) -> None:
        def item(title: str, region: str) -> dict[str, object]:
            return {"title": title, "region": region, "published_at": 100}
        same = item("Treasury Department sanctions Russian oil firms", "GLOBAL")
        self.assertFalse(reports_conflict(same, same))
        self.assertTrue(reports_conflict(item("Japan's Ministry of Finance intervenes", "JP"), item("China's Ministry of Finance issues bonds", "CN")))


if __name__ == "__main__":
    unittest.main()
