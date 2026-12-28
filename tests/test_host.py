"""Checks of the machine: what is told, when, and what is not."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from argus.config import ConfigError, SourceConfig, _parse_rule, parse_source_config
from argus.database import Database
from argus.host import Reading, _matches, _show_units, _stalled, advance, unit_readings
from argus.host import HostHealthCollector
from argus.models import SourceState
from argus.rules import RuleSet

START = 1_798_400_000
GB = 10**9


def usage(percent: float, total: int = 500 * GB) -> Mock:
    used = int(total * percent / 100)
    return Mock(total=total, used=used, free=total - used)


class HostCase(unittest.TestCase):
    settings: dict[str, Any] = {"paths": []}

    def setUp(self) -> None:
        self.source = SourceConfig(
            id="host_test", kind="host", publisher="bk", section="Host", dedupe_scope="host",
            poll_interval_seconds=60, request_timeout_seconds=5, request_attempts=1,
            retry_base_seconds=1, max_response_bytes=1024, settings=dict(self.settings))
        self.state = SourceState("host_test", True, None, None, None, None, 0, False, None)

    def poll(self, seconds: int, *, stalled: dict[str, float | None] | None = None, memory: float | None = 10.0, **patches: Any):  # type: ignore[no-untyped-def]
        waits: dict[str, float | None] = {"memory": 0.0, "io": 0.0, "own": 0.0, **(stalled or {})}
        patches.setdefault("_service_seconds", {})
        with patch("argus.host.datetime") as clock, patch("argus.host._mem_percent", return_value=memory), \
                patch("argus.host._stalled", side_effect=lambda resource, kind, group=None: waits["own" if group else resource]):
            clock.now.return_value = datetime.fromtimestamp(START + seconds, UTC)
            active = [patch(f"argus.host.{name}", **({"side_effect": value} if isinstance(value, type) else {"return_value": value}))
                      for name, value in patches.items()]
            for item in active:
                item.start()
            try:
                result = HostHealthCollector(self.source).fetch(self.state)
            finally:
                for item in active:
                    item.stop()
        self.state = replace(self.state, cursor=result.cursor, consecutive_failures=0)
        return result

    def titles(self, *args: Any, **kwargs: Any) -> list[str]:
        return [item.title for item in self.poll(*args, **kwargs).observations]

    def configure(self, **settings: Any) -> None:
        self.source = replace(self.source, settings={**self.source.settings, **settings})


class SlowedTests(HostCase):
    """The machine is there to work: only programs that really wait are told."""

    def test_a_high_load_alone_is_never_told(self) -> None:
        with patch("argus.host.os.getloadavg", return_value=(64.0, 64.0, 64.0)):
            for seconds in range(0, 7200, 60):
                self.assertEqual([], self.titles(seconds, stalled={"io": 40.0, "own": 30.0}))

    def test_a_long_wait_is_told_once_with_its_reason_and_its_end(self) -> None:
        for stalled, words, priority in (({"memory": 15.0}, "等内存", 4), ({"io": 80.0}, "等读写", 3), ({"own": 70.0}, "排不上处理器", 3)):
            with self.subTest(stalled=stalled):
                self.setUp()
                for seconds in range(0, 600, 60):
                    self.assertEqual([], self.titles(seconds, stalled=stalled))
                report, = self.poll(600, stalled=stalled).observations
                self.assertEqual(("服务器卡住了，提醒可能会晚到", priority), (report.title, report.attributes["notification_priority"]))
                self.assertIn(words, report.summary)
                self.assertEqual([], self.titles(660, stalled=stalled))
                for seconds in range(720, 1320, 60):
                    self.assertEqual([], self.titles(seconds))
                recovery, = self.poll(1320).observations
                self.assertTrue(recovery.attributes["recovery"])

    def test_a_short_wait_a_gap_and_an_unknown_answer_say_nothing(self) -> None:
        for seconds in range(0, 540, 60):
            self.poll(seconds, stalled={"io": 90.0})
        self.assertEqual([], self.titles(560))
        self.assertEqual([], self.titles(620, stalled={"io": 90.0}))
        self.assertEqual([], self.titles(5000, stalled={"io": 90.0}), "nobody looked in between")
        self.assertIn("unknown:slowed", self.poll(5060, stalled={"memory": None, "io": None, "own": None}).warnings)

    def test_an_alarm_of_the_old_load_check_is_closed(self) -> None:
        self.state = replace(self.state, cursor=json.dumps({"at": START, "checks": {"load": {"since": START - 9, "told": 1, "count": 2, "title": "服务器一直很忙"}}}))
        told = [item for seconds in range(60, 1500, 60) for item in self.poll(seconds).observations]
        self.assertEqual([("问题已解除：服务器一直很忙", f"host:load:{START - 9}")], [(item.title, item.attributes["incident_key"]) for item in told])

    def test_limits_of_older_configurations_do_not_block_a_save(self) -> None:
        raw = {"id": "server", "kind": "host", "publisher": "x", "section": "x", "dedupe_scope": "server", "enabled": True, "poll_interval_seconds": 60,
               "request_timeout_seconds": 5, "request_attempts": 1, "retry_base_seconds": 1, "max_response_bytes": 65536,
               "settings": {"paths": ["/"], "load1": 6.0, "load_sustain_seconds": 1800}}
        self.assertEqual(["/"], parse_source_config(raw).settings["paths"])
        with self.assertRaises(ConfigError):
            parse_source_config({**raw, "settings": {"load5": 3}})

    def test_the_kernel_figures_are_read(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "io.pressure").write_text("some avg10=1.00 avg60=2.00 avg300=3.50 total=9\nfull avg10=0.00 avg60=0.10 avg300=0.25 total=5\n")
            self.assertEqual((3.5, 0.25, None), (_stalled("io", "some", Path(folder)), _stalled("io", "full", Path(folder)), _stalled("cpu", "some", Path(folder))))

    def test_a_background_service_stuck_at_full_speed_is_told_silently_after_hours(self) -> None:
        def spent(hours: float) -> dict[str, float]:
            return {"stuck.service": hours * 3600, "calm.service": hours * 600}

        told: list[tuple[float, str]] = []
        for quarter in range(0, 40):
            hours = quarter / 4
            for item in self.poll(int(hours * 3600), _service_seconds=spent(hours), _show_units={}).observations:
                told.append((hours, item.title))
                self.assertEqual(2, item.attributes["notification_priority"])
        self.assertEqual([(6.0, "后台程序一直占满处理器：stuck")], told)

    def test_a_service_still_busy_after_a_pause_of_eos_is_not_called_healed(self) -> None:
        def poll(hours: float) -> list[str]:
            return [item.title for item in self.poll(int(hours * 3600), _service_seconds={"stuck.service": hours * 3600}, _show_units={}).observations]
        told = [title for quarter in range(28) for title in poll(quarter / 4)]
        self.assertEqual(1, len(told))
        self.assertEqual([], [title for quarter in range(40, 80) for title in poll(quarter / 4)])

    def test_a_restart_or_an_idle_hour_starts_the_count_again(self) -> None:
        for quarter in range(0, 40):
            hours = quarter / 4
            used = hours if hours < 5 else hours - 5
            self.assertEqual([], self.titles(int(hours * 3600), _service_seconds={"job.service": used * 3600}))


class StateMachineTests(HostCase):
    def test_a_value_dancing_around_its_limit_is_one_message(self) -> None:
        told = []
        for index in range(60):
            told += self.titles(index * 60, memory=90.1 if index % 2 else 89.9)
        self.assertLessEqual(len(told), 1)
        self.assertFalse(any("已解除" in title for title in told))

    def test_disk_hysteresis_and_escalation(self) -> None:
        self.configure(paths=["/"])
        steps = [(91, []), (91, ["系统盘快满了：已用 91%"]), (89, []), (91, []), (96, ["系统盘快满了：已用 96%"]), (94, []), (96, []),
                 (99, ["系统盘快满了：已用 99%"])]
        for index, (percent, expected) in enumerate(steps):
            with patch("argus.host.shutil.disk_usage", return_value=usage(percent)):
                result = self.poll(index * 60)
            self.assertEqual(expected, [item.title for item in result.observations], (index, percent))
        self.assertEqual(5, result.observations[0].attributes["notification_priority"])
        with patch("argus.host.shutil.disk_usage", return_value=usage(50)):
            self.assertEqual([], self.titles(600))
            self.assertEqual([], self.titles(660))
            self.assertEqual(1, len(self.titles(1200)))

    def test_unreadable_disk_is_not_a_recovery(self) -> None:
        self.configure(paths=["/"])
        with patch("argus.host.shutil.disk_usage", return_value=usage(95)):
            self.poll(0)
            self.assertEqual(1, len(self.titles(60)))
        with patch("argus.host.shutil.disk_usage", side_effect=OSError):
            told = [title for index in range(2, 30) for title in self.titles(index * 60)]
        self.assertEqual(["系统盘读不到"], told)

    def test_check_removed_from_the_configuration_ends_silently(self) -> None:
        down = {"demo.service": Reading("bad", "demo 没有在运行", "x", confirm=0)}
        self.configure(units=["demo.service"])
        self.assertEqual(1, len(self.titles(0, unit_readings=down)))
        self.configure(units=[])
        for seconds in (60, 700, 1400):
            self.assertEqual([], self.titles(seconds))
        self.assertNotIn("unit:demo.service", json.loads(self.state.cursor)["checks"])

    def test_memory_of_older_versions_is_carried_over(self) -> None:
        self.state = replace(self.state, cursor=json.dumps({"active": ["unit:demo.service"], "updated_at": START - 60}))
        self.configure(units=["demo.service"])
        self.assertEqual([], self.titles(0, unit_readings={"demo.service": Reading("unknown")}))
        self.poll(60, unit_readings={"demo.service": Reading("ok")})
        recovery, = self.poll(700, unit_readings={"demo.service": Reading("ok")}).observations
        self.assertEqual("host:unit:demo.service", recovery.attributes["incident_key"])

    def test_a_relapse_is_a_new_episode(self) -> None:
        bad, ok = Reading("bad", "x", "y", calm=60), Reading("ok")
        memory, news = None, []
        for index, reading in enumerate([bad, bad, ok, ok, bad, bad]):
            memory, item = advance(memory, reading, START + index * 60)
            news.append(item)
        self.assertEqual([None, "failure", None, "recovery", None, "failure"], news)
        assert memory is not None
        self.assertEqual(START + 240, memory["since"])


class UnitTests(HostCase):
    def show(self, *blocks: str):  # type: ignore[no-untyped-def]
        return patch("argus.host.subprocess.run", side_effect=[subprocess.CompletedProcess([], 0, block) for block in blocks])

    def state_of(self, *blocks: str) -> Reading:
        with self.show(*blocks):
            return unit_readings(["demo.service"])["demo.service"]

    def test_restart_and_finished_jobs_are_not_failures(self) -> None:
        self.assertEqual("ok", self.state_of("LoadState=loaded\nActiveState=active\nSubState=running\nType=simple\n").state)
        self.assertEqual("ok", self.state_of("LoadState=loaded\nActiveState=inactive\nSubState=dead\nType=oneshot\nResult=success\n").state)
        failed = self.state_of("LoadState=loaded\nActiveState=failed\nType=oneshot\nResult=exit-code\nDescription=Demo job\n")
        self.assertEqual(("bad", "Demo job出错停止了"), (failed.state, failed.title))
        self.assertEqual("服务器上找不到 demo", self.state_of("LoadState=not-found\nActiveState=inactive\n").title)
        starting = "LoadState=loaded\nActiveState=activating\nType=simple\nDescription=Demo\n"
        self.configure(units=["demo.service"])
        told = []
        for index in range(12):
            with self.show(starting):
                told.append(self.titles(index * 60))
        self.assertEqual([10], [index for index, titles in enumerate(told) if titles])
        self.assertIn("启动不起来", told[10][0])

    def test_socket_activated_service_waits_for_its_socket(self) -> None:
        idle = "LoadState=loaded\nActiveState=inactive\nType=simple\nTriggeredBy=ssh.socket\n"
        self.assertEqual("ok", self.state_of(idle, "ActiveState=active\nSubState=listening\n").state)
        self.assertEqual("bad", self.state_of(idle, "ActiveState=inactive\nSubState=dead\n").state)

    def test_probe_failure_is_unknown_and_children_get_no_notify_socket(self) -> None:
        with patch("argus.host.subprocess.run", side_effect=subprocess.TimeoutExpired("systemctl", 3)):
            self.assertEqual("unknown", unit_readings(["demo.service"])["demo.service"].state)
        with patch.dict("os.environ", {"NOTIFY_SOCKET": "@argus-test"}), self.show("ActiveState=active\n") as run:
            _show_units(["demo.service"])
        self.assertNotIn("NOTIFY_SOCKET", run.call_args.kwargs["env"])

    def test_any_other_failed_unit_is_one_quiet_message(self) -> None:
        self.configure(watch_failed_units=True)
        shown = {"a.service": {"Description": "Task A"}, "b.timer": {"Description": "Task B"}}
        told = []
        for index in range(40):
            told += self.poll(index * 60, _failed_units=["a.service", "b.timer"], _show_units=shown).observations
        self.assertEqual(["2 个后台任务失败"], [item.title for item in told])
        self.assertIn("Task A", told[0].summary)
        self.assertEqual(3, told[0].attributes["notification_priority"])
        for index in range(40, 80):
            self.assertEqual([], self.titles(index * 60, _failed_units=[]))
        # An unanswered question is no recovery and no new failure.
        self.assertEqual([], self.titles(80 * 60, _failed_units=None))


class PortTests(HostCase):
    def test_unexpected_and_missing_ports(self) -> None:
        self.configure(allowed_listen_ports=[22], required_listen_ports=[22, 443])
        listening = {("tcp", "0.0.0.0", 22), ("tcp", "0.0.0.0", 8080)}
        told = [title for index in range(3) for title in self.titles(index * 60, _listen_ports=listening)]
        self.assertEqual(["有程序新开了端口 8080", "端口 443 没有程序在用"], told)
        self.assertEqual([], self.titles(180, _listen_ports=None))
        self.assertTrue(_matches(("tcp", "ipv4", 22), ("tcp", "0.0.0.0", 22)))
        self.assertTrue(_matches(("tcp", "ipv6", 22), ("tcp", "::", 22)))
        self.assertFalse(_matches(("tcp", "ipv4", 22), ("tcp", "::", 22)))


class LookAheadTests(HostCase):
    def test_disk_that_fills_within_a_week_is_foretold(self) -> None:
        told: list[tuple[int, str]] = []
        self.source = replace(self.source, poll_interval_seconds=3600, settings={**self.source.settings, "paths": ["/"]})
        for hour in range(0, 24 * 9):
            with patch("argus.host.shutil.disk_usage", return_value=usage(50 + hour / 24 * 4)):
                told += [(hour // 24, title) for title in self.titles(hour * 3600)]
        self.assertEqual([(5, "系统盘约 7 天后写满")], told)
        self.state = replace(self.state, cursor=None)
        for hour in range(0, 24 * 30):
            with patch("argus.host.shutil.disk_usage", return_value=usage(50 + hour / 24 * 0.5)):
                self.assertEqual([], self.titles(hour * 3600))

    def test_backup_older_than_a_day_and_a_half(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup-status.json"
            self.configure(backup_status_file=str(path))
            told = [(minute, title) for minute in range(0, 40 * 60, 2) for title in self.titles(minute * 60)]
            self.assertEqual([(36 * 60, "EOS 很久没有成功备份")], told)
            self.setUp()
            self.configure(backup_status_file=str(path))
            path.write_text(json.dumps({"verified_at": START - 30 * 3600, "path": "/x", "bytes": 1}), encoding="utf-8")
            self.assertEqual([], self.titles(0))
            self.assertEqual([], self.titles(6 * 3600))
            self.assertEqual([], self.titles(6 * 3600 + 60))
            self.assertEqual(["EOS 已 36 小时没有成功备份"], self.titles(6 * 3600 + 120))

    def test_certificate_is_asked_for_a_few_times_a_day(self) -> None:
        self.configure(certificate_host="console.example:8443")
        with patch("argus.host._certificate_expiry", return_value=START + 13 * 86400 + 7200) as asked:
            told = [title for minute in range(0, 12 * 60, 2) for title in self.titles(minute * 60)]
        self.assertEqual(["后台网页的证书 13 天后过期"], told)
        self.assertLessEqual(asked.call_count, 3)
        with patch("argus.host._certificate_expiry", return_value=None):
            self.setUp()
            self.configure(certificate_host="console.example")
            self.assertIn("unknown:certificate", self.poll(0).warnings)


class MessageTests(HostCase):
    def test_the_check_writes_the_message_and_the_rule_decides_whether(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        database = Database(Path(temporary.name) / "state.db")
        self.addCleanup(database.close)
        rule = _parse_rule({
            "id": "host_rule", "kind": "weighted_text", "source_ids": ["host_test"], "threshold": 1, "priority": 4,
            "notification_title": "Host", "tags": ["computer"], "max_item_age_seconds": 3600,
            "patterns": [{"label": "all", "regex": ".", "title_weight": 2, "summary_weight": 0}]}, 0)
        self.configure(units=["ntfy.service"])
        down = {"ntfy.service": Reading("bad", "手机推送 ntfy没有在运行", "手机收不到任何提醒。", priority=4, calm=60)}
        up = {"ntfy.service": Reading("ok", calm=60)}
        for begin, rules, expected in ((0, RuleSet(()), 0), (7200, RuleSet.from_config((rule,), "eos"), 4)):
            self.state = replace(self.state, cursor=None)
            # Down, up and down again within minutes: both failures arrive.
            for index, reading in enumerate([down, down, up, up, down, down, up, up]):
                seconds = begin + index * 60
                database.record_source_success("host_test", self.poll(seconds, unit_readings=reading), rules, START + seconds, "eos")
                self.state = replace(database.get_source_state("host_test"), last_success_at=None)
            rows = database.connection.execute("SELECT title,message,priority FROM alerts ORDER BY id").fetchall()
            self.assertEqual(expected, len(rows))
        self.assertEqual(["手机推送 ntfy没有在运行", "问题已解除：手机推送 ntfy没有在运行"] * 2, [row["title"] for row in rows])
        self.assertEqual([4, 2, 4, 2], [row["priority"] for row in rows])
        self.assertNotIn("判断依据", rows[0]["message"])

    def test_mistyped_settings_and_ports_are_refused(self) -> None:
        raw = {"id": "host_test", "kind": "host", "publisher": "bk", "section": "Host", "dedupe_scope": "host", "poll_interval_seconds": 60,
               "request_timeout_seconds": 5, "request_attempts": 1, "retry_base_seconds": 1, "max_response_bytes": 1024}
        with self.assertRaisesRegex(ConfigError, "disk_used_percnt.*disk_used_percent"):
            parse_source_config({**raw, "settings": {"disk_used_percnt": 80}})
        with self.assertRaisesRegex(ConfigError, "tcp/22"):
            parse_source_config({**raw, "settings": {"required_listen_ports": ["tcp/22"]}})
        self.assertTrue(parse_source_config({**raw, "settings": {"required_listen_ports": ["tcp:22"], "watch_failed_units": True}}).enabled)


if __name__ == "__main__":
    unittest.main()
