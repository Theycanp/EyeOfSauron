"""The subscription to Codex reset announcements, as it is configured; never touches the live feed."""
from __future__ import annotations

import json
import unittest
from dataclasses import replace

from argus.config import load_config, parse_source_config
from argus.rss import parse_feed
from argus.rules import RuleSet

from helpers import PROJECT_ROOT


class TiboResetTests(unittest.TestCase):
    def setUp(self) -> None:
        fixtures = PROJECT_ROOT / "tests/fixtures"
        profile = json.loads((fixtures / "tibo-reset-profile.json").read_text(encoding="utf-8"))
        self.rule_id = profile["rule"]["id"]
        config = load_config(PROJECT_ROOT / "config/argus.production.toml",
                             managed_override={"sources": [profile["source"]], "rules": [profile["rule"]]})
        self.rules = RuleSet.from_config(tuple(rule for rule in config.rules if rule.id == self.rule_id), "eos-news")
        self.items = parse_feed((fixtures / "tibo-reset-announcements.atom").read_bytes(), parse_source_config(profile["source"]))

    def test_snapshot_keeps_ids_credit_and_announcement_semantics(self) -> None:
        self.assertEqual(2, len(self.items))
        self.assertEqual("https://x.com/i/status/2115273064481218829", self.items[-1].external_id)
        for item in self.items:
            matches = self.rules.evaluate(item, int(item.published_at.timestamp()) + 1)
            self.assertEqual([self.rule_id], [match.rule_id for match in matches])
            self.assertEqual(4, matches[0].priority)
            self.assertIn("以原帖为准", matches[0].title)
            self.assertIn("Data: tokenusage.dev", matches[0].message)
            self.assertIn("not proof", matches[0].message)

    def test_unrelated_stale_and_future_messages_do_not_notify(self) -> None:
        item = self.items[-1]
        now = int(item.published_at.timestamp())
        for changed, timestamp in (
            (replace(item, source_id="other_source"), now),
            (replace(item, title="Ordinary product update"), now),
            (item, now + 172801), (item, now - 3601),
        ):
            with self.subTest(timestamp=timestamp, title=changed.title):
                self.assertFalse(self.rules.evaluate(changed, timestamp))


if __name__ == "__main__":
    unittest.main()
