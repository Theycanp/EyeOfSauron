from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from argus.config import ConfigError, load_config

from helpers import PROJECT_ROOT


class ConfigTests(unittest.TestCase):
    def test_production_configuration_is_valid(self) -> None:
        config = load_config(PROJECT_ROOT / "config" / "argus.production.toml")
        self.assertEqual(4, len(config.sources))
        self.assertEqual("bloomberg_breaking", config.rules[0].id)
        self.assertEqual(3, config.sources[0].request_attempts)
        self.assertTrue(config.ntfy.enabled)
        self.assertFalse(config.digest.enabled)

    def test_unknown_key_is_rejected(self) -> None:
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        mutated = source.replace('log_level = "INFO"', 'log_level = "INFO"\nmagic = true')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.toml"
            path.write_text(mutated)
            with self.assertRaisesRegex(ConfigError, "unknown service keys"):
                load_config(path)

    def test_feed_host_must_be_allowlisted(self) -> None:
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        mutated = source.replace(
            'url = "https://feeds.bloomberg.com/markets/news.rss"',
            'url = "https://example.net/feed.xml"',
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.toml"
            path.write_text(mutated)
            with self.assertRaisesRegex(ConfigError, "host must be present"):
                load_config(path)

    def test_source_provenance_defaults_and_validation(self) -> None:
        config = load_config(PROJECT_ROOT / "config" / "argus.example.toml")
        source = config.sources[0]
        self.assertEqual("US", source.region)
        self.assertEqual("secondary", source.source_tier)
        self.assertEqual(3, source.default_importance)
        source_text = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        mutated = source_text.replace('region = "US"', 'region = "JP"').replace(
            'source_tier = "secondary"', 'source_tier = "unknown"'
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.toml"
            path.write_text(mutated)
            with self.assertRaisesRegex(ConfigError, "source_tier is invalid"):
                load_config(path)

    def test_digest_policy_is_disabled_by_default_and_validates_public_url(self) -> None:
        config = load_config(PROJECT_ROOT / "config" / "argus.example.toml")
        self.assertFalse(config.digest.enabled)
        self.assertEqual("Asia/Shanghai", config.digest.timezone)
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        mutated = source.replace('[digest]\nenabled = false',
                                 '[digest]\nenabled = true').replace(
            'public_base_url = "https://eos.example.com"',
            'public_base_url = "http://eos.example.com"',
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.toml"
            path.write_text(mutated)
            with self.assertRaisesRegex(ConfigError, "HTTPS"):
                load_config(path)

    def test_analysis_model_fallbacks_are_deduplicated_and_bounded(self) -> None:
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        mutated = source.replace('enabled = false', 'enabled = true', 1).replace(
            'api_enabled = false', 'api_enabled = true', 1
        ).replace('api_base_url = ""', 'api_base_url = "https://api.example.test/v1"', 1).replace(
            'api_model = ""', 'api_model = "primary"', 1
        ).replace('api_model_fallbacks = []', 'api_model_fallbacks = ["backup", "primary", "backup"]', 1).replace(
            'api_key_env = "ARGUS_AI_API_KEY"', 'api_key_env = "TEST_API_KEY"', 1
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fallbacks.toml"
            path.write_text(mutated)
            config = load_config(path)
        self.assertEqual(("backup", "primary"), config.analysis.api_model_fallbacks)

    def test_settings_of_parts_that_are_gone_are_ignored_and_others_refused(self) -> None:
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        old = source.replace("[analysis]\n", '[analysis]\nshadow_mode = true\nlocal_model = ""\ndaily_api_budget = 2\nprompt_id = "triage"\n', 1).replace(
            "[digest]\n", '[digest]\nprompt_id = "digest"\nprompt_version = 4\n', 1).replace(
            "[service]\n", "[service]\nmax_delivery_attempts = 12\nmax_delivery_age_seconds = 604800\n", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.toml"
            path.write_text(source)
            now = load_config(path)
            path.write_text(old)
            self.assertEqual(now, load_config(path))
            path.write_text(source.replace("[analysis]\n", "[analysis]\nshadowmode = true\n", 1))
            with self.assertRaises(ConfigError):
                load_config(path)

    def test_analysis_model_fallbacks_reject_more_than_eight(self) -> None:
        source = (PROJECT_ROOT / "config" / "argus.example.toml").read_text()
        models = ", ".join(f'"m{i}"' for i in range(9))
        mutated = source.replace('enabled = false', 'enabled = true', 1).replace(
            'api_enabled = false', 'api_enabled = true', 1
        ).replace('api_base_url = ""', 'api_base_url = "https://api.example.test/v1"', 1).replace(
            'api_model = ""', 'api_model = "primary"', 1
        ).replace('api_model_fallbacks = []', f'api_model_fallbacks = [{models}]', 1).replace(
            'api_key_env = "ARGUS_AI_API_KEY"', 'api_key_env = "TEST_API_KEY"', 1
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "too-many-fallbacks.toml"
            path.write_text(mutated)
            with self.assertRaisesRegex(ConfigError, "at most 8"):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
