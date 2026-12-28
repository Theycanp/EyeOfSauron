"""Reviewed changes of the production sources: repeatable, and polite to the owner's choices."""

from __future__ import annotations

import unittest
from copy import deepcopy

from argus.config import _parse_rule, parse_source_config
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.news_rollout import AUDIT_ADDITIONS, COVERAGE_SELECTION, plan_audit, plan_coverage


class AuditPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.current = {
            "sources": [
                {"id": "japan_meteorological_agency_high_frequency", "kind": "rss", "enabled": True, "settings": {"entry_filter_profile": "jma_global_significance"}},
                {**NEWS_SOURCE_CATALOG.source_template("channel_news_asia", "news", "channel_news_asia_news", enabled=True, user_confirmed=True)},
                {**NEWS_SOURCE_CATALOG.source_template("new_york_times", "world", "new_york_times_world", enabled=True, user_confirmed=True)},
                {"id": "host_health", "kind": "host", "enabled": True, "settings": {"load1": 6.0, "units": ["nginx.service"]}},
            ],
            "rules": [{"id": "host_health_notify", "source_ids": ["host_health"]}],
        }
        self.current["sources"][1]["settings"]["max_content_age_seconds"] = 0
        self.current["sources"][2]["settings"]["max_content_age_seconds"] = 86400

    def test_plan_is_complete_repeatable_and_leaves_choices_alone(self) -> None:
        original = deepcopy(self.current)
        planned, changes = plan_audit(self.current, state_directory="/var/lib/example", console_host="console.example:8443")
        self.assertEqual(original, self.current)
        self.assertEqual((["japan_meteorological_agency_high_frequency"], ["channel_news_asia_news"], ["host_health"],
                          [*(f"{entry}_{feed}" for entry, feed, _ in AUDIT_ADDITIONS), "market_quotes"]),
                         (changes["retired"], changes["limits"], changes["host"], [item["id"] for item in changes["added"]]))
        by_id = {item["id"]: item for item in planned["sources"]}
        self.assertEqual(86400, by_id["new_york_times_world"]["settings"]["max_content_age_seconds"])
        host = by_id["host_health"]["settings"]
        self.assertEqual((6.0, 1800, True, "/var/lib/example/backup-status.json", "console.example:8443"), tuple(host[name] for name in (
            "load1", "load_sustain_seconds", "watch_failed_units", "backup_status_file", "certificate_host")))
        self.assertTrue(parse_source_config(by_id["market_quotes"]).enabled)
        _parse_rule(planned["rules"][-1], 1)
        again, changes = plan_audit(planned, state_directory="/var/lib/example", console_host="console.example:8443")
        self.assertEqual(planned, again)
        self.assertFalse(any(changes.values()))
        by_id["host_health"]["settings"]["load_sustain_seconds"] = 60
        by_id["market_quotes"]["enabled"] = False
        self.assertEqual(planned, plan_audit(planned, state_directory="/elsewhere", console_host="other.example")[0])

    def test_every_catalogue_source_passes_the_strict_settings_check(self) -> None:
        planned, _ = plan_coverage({})
        self.assertEqual(len(COVERAGE_SELECTION), len(planned["sources"]))
        for source in plan_audit({})[0]["sources"]:
            parse_source_config(source)
        for entry in NEWS_SOURCE_CATALOG.describe():
            for feed in entry["feeds"]:
                raw = NEWS_SOURCE_CATALOG.source_template(entry["id"], feed["id"], "probe_source", enabled=True, user_confirmed=True)
                self.assertTrue(parse_source_config(raw).enabled, entry["id"])


if __name__ == "__main__":
    unittest.main()
