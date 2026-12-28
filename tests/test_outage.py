"""A lost network must not make the watchdog restart a healthy engine (audit D2)."""
from __future__ import annotations

import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from argus.config import load_config
from argus.database import Database
from argus.models import FeedFetchResult
from argus.rules import RuleSet
from argus.service import ArgusService

from virtual_time import run_virtual

ROOT = Path(__file__).resolve().parents[1]
START = 1_798_300_800


def load_check_status():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("check_status", ROOT / "scripts/operations/check_status.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def feeds() -> list[dict[str, object]]:
    """As many sources as production has, eight of them asked every minute or two."""
    return [{
        "id": f"feed_{number}", "kind": "rss", "publisher": f"Publisher {number}", "section": "News", "dedupe_scope": f"feed_{number}",
        "url": f"https://feed{number}.example.com/rss", "allowed_hosts": [f"feed{number}.example.com"],
        "poll_interval_seconds": 60 if number < 3 else 120 if number < 8 else 300 if number < 60 else 900,
        "request_timeout_seconds": 20, "request_attempts": 3, "retry_base_seconds": 2, "max_response_bytes": 65536,
    } for number in range(108)] + [{
        "id": "local_host", "kind": "host", "publisher": "Host", "section": "Host", "dedupe_scope": "local_host",
        "poll_interval_seconds": 60, "request_timeout_seconds": 10, "request_attempts": 1, "retry_base_seconds": 1,
        "max_response_bytes": 4096, "settings": {"paths": ["/"]},
    }]


class NetworkOutageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.config_path = root / "config.toml"
        self.config_path.write_text(
            (ROOT / "config/argus.example.toml").read_text().replace("/tmp/argus-development.db", str(root / "state.db"))
            .replace("/tmp/argus-managed-sources.json", str(root / "managed.json")))
        payload = {"sources": feeds(), "rules": []}
        self.config = load_config(self.config_path, managed_override=payload)
        self.database = Database(root / "state.db")
        self.addCleanup(self.database.close)
        self.database.connection.execute("PRAGMA synchronous=OFF")
        self.revision = self.database.save_managed_config(payload, "test", "outage", expected_revision=0)
        self.check_status = load_check_status()

    def watch(self, minutes: int, seconds_per_request: float) -> list[dict[str, object]]:
        """What the watchdog sees every two minutes while every request takes that long and fails."""
        reports = []

        async def scenario() -> None:
            loop = asyncio.get_running_loop()
            clock = lambda: START + int(loop.time())  # noqa: E731

            async def no_answer(_function, _state):  # type: ignore[no-untyped-def]
                await asyncio.sleep(seconds_per_request)
                raise TimeoutError("timed out")

            async def local(_function, _state):  # type: ignore[no-untyped-def]
                return FeedFetchResult((), None, None)

            sources = [source for source in self.config.sources if source.enabled]
            service = ArgusService(self.config, self.database, {source.id: type("Feed", (), {"fetch": None})() for source in sources},
                                   RuleSet(()), None, config_revision=self.revision)
            service.loops.clock = clock
            with patch("argus.service.now_epoch", clock), patch("argus.service.run_network_call", no_answer), \
                    patch("argus.service.run_local_call", local), patch("time.time", clock):
                self.database.sync_source_runtime(
                    [(source.id, source.kind, source.enabled, source.poll_interval_seconds) for source in sources],
                    set(service.collectors), config_revision=self.revision, now=clock())
                self.database.register_engine(service.instance_id, started_at=clock(), applied_revision=self.revision, code_version="test",
                                              configured_sources=len(sources), active_sources=len(sources))
                tasks = [asyncio.create_task(service._heartbeat_loop())]
                tasks += [asyncio.create_task(service._source_loop(source.id, source.poll_interval_seconds, number % 15))
                          for number, source in enumerate(sources)]
                for _ in range(minutes // 2):
                    await asyncio.sleep(120)
                    reports.append(self.check_status.evaluate_status(
                        self.database.status(), self.config_path, now=clock(), source_age_multiplier=5, minimum_source_age=300,
                        max_pending=1000))
                service.request_stop()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        run_virtual(scenario())
        return reports

    def test_engine_is_left_alone_while_every_request_times_out(self) -> None:
        reports = self.watch(120, 20)
        self.assertEqual([], [reason for report in reports for reason in report["restart"]])
        self.assertEqual([], [error for report in reports for error in report["errors"] if "poll" in error])
        # Left alone, the engine lives long enough to report the outage itself.
        titles = [alert["title"] for alert in self.database.list_alerts()]
        self.assertEqual(1, sum("大面积中断" in title for title in titles), titles)

    def test_engine_that_asks_nobody_is_restarted(self) -> None:
        # Every connection hangs for good; only the check of this machine goes on.
        reports = self.watch(60, 1e9)
        self.assertEqual([], reports[0]["restart"])
        self.assertIn("no source has been asked", " ".join(reports[-1]["restart"]))


if __name__ == "__main__":
    unittest.main()
