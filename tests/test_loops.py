"""One failing part must not take the others down, and must not stay unseen."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from argus.database import Database
from argus.loops import HOPELESS_SECONDS, LoopRunner
from argus.rules import RuleSet
from argus.service import ArgusService

from helpers import production_config
from virtual_time import run_virtual


class LoopRunnerTests(unittest.TestCase):
    def test_failures_are_counted_and_the_pause_grows(self) -> None:
        async def scenario() -> None:
            loop = asyncio.get_running_loop()
            stop = asyncio.Event()
            runner = LoopRunner(stop, lambda: int(loop.time()))
            calls: list[float] = []

            async def step() -> None:
                calls.append(loop.time())
                if len(calls) <= 6:
                    raise RuntimeError("no luck")

            task = asyncio.create_task(runner.run("part", step, pause=1.0))
            await asyncio.sleep(100)
            state = runner.states["part"]
            self.assertEqual((5, 0, None), (state.failures, state.failing_since, state.last_success_at))
            self.assertIn("no luck", state.last_error or "")
            await asyncio.sleep(100)
            self.assertEqual([5, 10, 20, 40, 60, 60, 1], [round(b - a) for a, b in zip(calls, calls[1:8])])
            self.assertEqual((0, None, None), (state.failures, state.failing_since, state.last_error))
            stop.set()
            await asyncio.wait_for(task, 1)

        run_virtual(scenario())

    def test_waiting_is_pointless_only_when_nothing_works(self) -> None:
        now = 1000
        runner = LoopRunner(asyncio.Event(), lambda: now)
        runner.succeeded("cleaning")
        runner.failed("delivery", RuntimeError("locked"))
        now += HOPELESS_SECONDS
        self.assertTrue(runner.hopeless())
        runner.succeeded("reminders")
        self.assertFalse(runner.hopeless())


class ServiceLoopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        config = production_config(self.root)
        self.config = replace(config, sources=(), rules=(), service=replace(config.service, source_start_jitter_seconds=0))
        self.database = Database(self.config.service.database_path)
        self.addCleanup(self.database.close)
        self.service = ArgusService(self.config, self.database, {}, RuleSet(()), None)

    async def test_database_errors_do_not_stop_the_engine(self) -> None:
        broken = ("claim_due_alert", "enqueue_due_reminders", "cleanup", "heartbeat_engine", "get_active_config_revision",
                  "claim_admin_job")
        self.service.notifier = object()  # type: ignore[assignment]
        with patch("argus.loops.FIRST_RETRY_SECONDS", 0.01):
            patches = [patch.object(self.database, name, side_effect=sqlite3.OperationalError("database is locked")) for name in broken]
            for item in patches:
                item.start()
            task = asyncio.create_task(self.service.run_forever())
            await asyncio.sleep(0.2)
            self.assertFalse(task.done())
            failing = {state.name for state in self.service.loops.states.values() if state.failures}
            self.assertEqual({"delivery", "reminders", "maintenance", "config-revision", "admin-jobs"}, failing)
            for item in patches:
                item.stop()
            self.service.request_stop()
            self.assertFalse(await asyncio.wait_for(task, 2))

    async def test_health_of_the_loops_is_visible_to_other_processes(self) -> None:
        self.database.register_engine(self.service.instance_id, started_at=1, applied_revision=None, code_version="test",
                                      configured_sources=0, active_sources=0)
        self.service.loops.succeeded("weather")
        self.service.loops.failed("delivery", sqlite3.OperationalError("database is locked"))
        self.service._polls_started["feed"] = 77
        task = asyncio.create_task(self.service._heartbeat_loop())
        await asyncio.sleep(0.05)
        self.service.request_stop()
        await asyncio.wait_for(task, 2)
        other = Database(self.database.path, read_only=True)
        self.addCleanup(other.close)
        loops = {loop["name"]: loop for loop in other.status()["loops"]}
        self.assertEqual((0, "天气"), (loops["weather"]["failures"], loops["weather"]["label"]))
        self.assertEqual((1, "发送通知"), (loops["delivery"]["failures"], loops["delivery"]["label"]))
        self.assertIn("locked", loops["delivery"]["last_error"])
        self.assertEqual(77, other.connection.execute("SELECT started_at FROM source_polls WHERE source_id='feed'").fetchone()[0])
        with self.assertRaises(sqlite3.OperationalError):
            other.connection.execute("DELETE FROM loop_health")
        # A new engine starts with a clean slate.
        self.database.register_engine("next", started_at=2, applied_revision=None, code_version="test", configured_sources=0, active_sources=0)
        self.assertEqual([], self.database.loop_health())

    async def test_engine_gives_up_when_nothing_works_at_all(self) -> None:
        with patch.object(self.service.loops, "hopeless", return_value=True):
            with self.assertRaises(ExceptionGroup):
                await asyncio.wait_for(self.service.run_forever(), 2)

    async def test_weather_steps_are_watched_although_the_engine_hides_their_errors(self) -> None:
        async def step() -> int:
            raise RuntimeError("unexpected")

        class Weather:
            def __init__(self) -> None:
                self.step = step

            async def run(inner) -> None:  # noqa: N805
                try:
                    await inner.step()
                except RuntimeError:
                    self.service.request_stop()

        self.service.weather = Weather()  # type: ignore[assignment]
        with patch.object(self.service.loops, "succeeded"):
            await asyncio.wait_for(self.service._weather_loop(), 2)
        self.assertEqual(1, self.service.loops.states["weather"].failures)

    async def _started_after(self, gap: int) -> list[tuple[tuple[int, ...], dict[str, str]]]:
        now = int(time.time())
        self.database.connection.execute("UPDATE engine_runtime SET instance_id='before',heartbeat_at=? WHERE id=1", (now - gap,))
        self.database.connection.commit()
        told: list[tuple[tuple[int, ...], dict[str, str]]] = []
        self.database.report_absence = lambda *args, **kwargs: told.append((args, kwargs))  # type: ignore[attr-defined]
        task = asyncio.create_task(self.service.run_forever())
        await asyncio.sleep(0.05)
        self.service.request_stop()
        await asyncio.wait_for(task, 2)
        return told

    async def test_owner_hears_about_a_gap_with_the_restarts_in_it(self) -> None:
        now = int(time.time())
        (self.root / "watchdog-restarts.jsonl").write_text(
            f'{json.dumps({"at": now - 90000, "reason": "stuck"})}\nnot json\n{json.dumps({"at": now - 600, "reason": "stopped"})}\n')
        told = await self._started_after(19 * 3600)
        self.assertEqual(1, len(told))
        (start, end, at), details = told[0]
        self.assertAlmostEqual(now - 19 * 3600, start, delta=2)
        self.assertAlmostEqual(now, end, delta=2)
        self.assertEqual(end, at)
        self.assertEqual({"topic": "eos-news", "detail": "这期间自动重启了 1 次。"}, details)

    async def test_an_ordinary_restart_is_not_worth_a_message(self) -> None:
        self.assertEqual([], await self._started_after(600))

    async def test_a_report_that_fails_does_not_prevent_the_start(self) -> None:
        self.database.connection.execute("UPDATE engine_runtime SET instance_id='before',heartbeat_at=1 WHERE id=1")
        self.database.connection.commit()
        with patch.object(self.database, "report_absence", create=True, side_effect=sqlite3.OperationalError("locked")):
            task = asyncio.create_task(self.service.run_forever())
            await asyncio.sleep(0.05)
            self.assertFalse(task.done())
            self.service.request_stop()
            await asyncio.wait_for(task, 2)


class SettingsRestartTests(unittest.TestCase):
    def restarts(self, saved_at: list[int]) -> float:
        """When the engine restarts for revisions saved at these seconds."""
        async def scenario() -> float:
            loop = asyncio.get_running_loop()
            with tempfile.TemporaryDirectory() as directory:
                config = production_config(Path(directory))
                database = Database(config.service.database_path)
                service = ArgusService(replace(config, sources=(), rules=()), database, {}, RuleSet(()), None)

                def active() -> dict[str, int] | None:
                    done = [second for second in saved_at if second <= loop.time()]
                    return {"revision": len(done), "created_at": done[-1]} if done else None

                with patch("argus.service.now_epoch", lambda: int(loop.time())), \
                        patch.object(database, "get_active_config_revision", active):
                    await asyncio.wait_for(service._config_revision_loop(), 1000)
                database.close()
                self.assertTrue(service.reload_requested)
            return loop.time()

        return float(run_virtual(scenario()))

    def test_six_switches_in_a_row_restart_the_engine_once(self) -> None:
        self.assertGreaterEqual(self.restarts([5, 15, 25, 35, 45, 55]), 75)

    def test_endless_saving_does_not_put_the_settings_off_forever(self) -> None:
        self.assertLess(self.restarts(list(range(5, 1000, 10))), 200)


if __name__ == "__main__":
    unittest.main()
