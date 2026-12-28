"""The shell side of self-healing, with harmless stand-ins for systemctl and the services."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def script(path: Path, body: str) -> Path:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)
    return path


class WatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / ".release.lock").touch()
        self.state = self.root / "state"
        self.state.mkdir()
        # Codes the gate answers with, one per call; the last one stays.
        self.answers = self.root / "answers"
        gate = script(self.root / "gate", f'''read -r code rest <"{self.answers}"
[[ -z "$rest" ]] || printf '%s\\n' "$rest" >"{self.answers}"
echo "$*" >>"{self.root}/gate.log"
[[ "$code" == 0 && ! -e "{self.root}/chatty" ]] || echo "report $(cat "{self.root}/text" 2>/dev/null)"
exit "$code"''')
        systemctl = script(self.root / "systemctl", f'''echo "$*" >>"{self.root}/systemctl.log"
[[ "$1" != is-active || ! -e "{self.root}/stopped" ]]''')
        self.environment = {
            **os.environ, "EOS_INSTALL_ROOT": str(self.root), "ARGUS_WATCHDOG_RUNTIME_DIR": str(self.root / "run"),
            "ARGUS_HEALTH_GATE": str(gate), "ARGUS_WATCHDOG_SYSTEMCTL": str(systemctl), "ARGUS_STATE_DIRECTORY": str(self.state),
            "ARGUS_CONSOLE_URL": ""}

    def run_watchdog(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(ROOT / "scripts/operations/watchdog.sh")], capture_output=True, text=True,
                              timeout=20, env=self.environment)

    def commands(self) -> list[str]:
        log = self.root / "systemctl.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_third_failure_restarts_with_a_cleared_start_limit_and_leaves_a_record(self) -> None:
        self.answers.write_text("1 1 1 0\n")
        self.assertEqual([1, 1], [self.run_watchdog().returncode for _ in range(2)])
        self.assertEqual([], self.commands())
        self.assertEqual(0, self.run_watchdog().returncode)
        self.assertEqual(["is-active --quiet argus", "reset-failed argus", "restart argus"], self.commands())
        record = json.loads((self.state / "watchdog-restarts.jsonl").read_text())
        self.assertEqual("stuck", record["reason"])
        self.assertAlmostEqual(time.time(), record["at"], delta=20)
        self.assertEqual("0", (self.root / "run/failures").read_text().strip())
        self.assertTrue(all("--watchdog" in line for line in (self.root / "gate.log").read_text().splitlines()))

    def test_record_keeps_the_last_fifty_and_says_when_the_service_was_down(self) -> None:
        (self.root / "stopped").touch()
        (self.state / "watchdog-restarts.jsonl").write_text('{"at": 1, "reason": "stuck"}\n' * 80)
        self.answers.write_text("1 1 1 1\n")
        self.assertEqual([1, 1, 1], [self.run_watchdog().returncode for _ in range(3)])
        lines = (self.state / "watchdog-restarts.jsonl").read_text().splitlines()
        self.assertEqual((50, "stopped"), (len(lines), json.loads(lines[-1])["reason"]))

    def test_a_console_that_does_not_answer_is_restarted_alone(self) -> None:
        self.answers.write_text("0\n")
        page = self.root / "page"
        self.environment["ARGUS_CONSOLE_URL"] = page.as_uri()
        for _ in range(3):
            self.assertEqual(0, self.run_watchdog().returncode)
        self.assertEqual("restart argus-admin", self.commands()[-1])
        page.write_text("ok")
        for _ in range(4):
            self.assertEqual("", self.run_watchdog().stderr)
        self.assertEqual(1, self.commands().count("restart argus-admin"))

    def test_unknown_state_is_no_reason_to_restart(self) -> None:
        self.answers.write_text("3\n")
        self.assertEqual([1] * 5, [self.run_watchdog().returncode for _ in range(5)])
        self.assertEqual([], self.commands())

    def test_quiet_on_success_and_an_unchanged_warning_is_written_once(self) -> None:
        self.answers.write_text("0\n")
        self.assertEqual("", self.run_watchdog().stderr)
        (self.root / "chatty").touch()
        (self.root / "text").write_text("two sources are away")
        self.assertIn("two sources", self.run_watchdog().stderr)
        self.assertEqual("", self.run_watchdog().stderr)
        (self.root / "text").write_text("three sources are away")
        self.assertIn("three sources", self.run_watchdog().stderr)

    def test_steps_aside_during_a_release_and_forgets_failures_after_success(self) -> None:
        self.answers.write_text("1 0\n")
        with (self.root / ".release.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(0, self.run_watchdog().returncode)
            self.assertFalse((self.root / "gate.log").exists())
        self.assertEqual(1, self.run_watchdog().returncode)
        self.assertEqual("1", (self.root / "run/failures").read_text().strip())
        self.assertEqual(0, self.run_watchdog().returncode)
        self.assertEqual("0", (self.root / "run/failures").read_text().strip())


class HealthGateScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "current/src/argus").mkdir(parents=True)
        commands = self.root / "bin"
        commands.mkdir()
        script(commands / "systemctl", "exit 0")
        script(commands / "setpriv", 'while [[ "$1" != env ]]; do shift; done; exec "$@"')
        # Answers like `argus status` and check_status.py: one line "INSTANCE CODE" per probe.
        self.answers = self.root / "answers"
        python = script(commands / "python", f'''if [[ "$*" == *" status --json" ]]; then
  read -r instance code <"{self.answers}"
  [[ "$code" != unreadable ]] || exit 2
  printf '{{\\n  "engine": {{\\n    "instance_id": "%s"\\n  }}\\n}}\\n' "$instance"
else
  read -r instance code <"{self.answers}"
  (($(wc -l <"{self.answers}") == 1)) || sed -i 1d "{self.answers}"
  echo x >>"{self.root}/probes"
  echo "report $instance"
  exit "$code"
fi''')
        self.environment = {**os.environ, "PATH": f"{commands}:{os.environ['PATH']}", "EOS_INSTALL_ROOT": str(self.root),
                            "ARGUS_PYTHON": str(python), "ARGUS_HEALTH_PAUSE_SECONDS": "1"}

    def run_gate(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(ROOT / "scripts/operations/health-gate.sh"), "--skip-admin", *arguments],
                              capture_output=True, text=True, timeout=40, env=self.environment)

    def test_first_good_answer_is_not_enough_for_a_release(self) -> None:
        # It answers well twice, crashes, comes back as another process and then stays.
        self.answers.write_text("a 0\na 0\nb 1\nc 0\n")
        result = self.run_gate("--wait-seconds", "20", "--stable-seconds", "3")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertGreaterEqual(len((self.root / "probes").read_text().splitlines()), 6)
        self.assertEqual("report c\n", result.stdout)

    def test_release_that_keeps_restarting_never_passes(self) -> None:
        self.answers.write_text("".join(f"instance{number} 0\n" for number in range(40)))
        result = self.run_gate("--wait-seconds", "5", "--stable-seconds", "3")
        self.assertEqual(1, result.returncode)
        self.assertIn("healthy for only 0 of 3 seconds", result.stderr)

    def test_unreadable_state_has_its_own_exit_status(self) -> None:
        self.answers.write_text("a unreadable\n")
        self.assertEqual(3, self.run_gate().returncode)
        self.answers.write_text("a 1\n")
        self.assertEqual(1, self.run_gate().returncode)
        self.answers.write_text("a 0\n")
        self.assertEqual(0, self.run_gate().returncode)


class ReleaseHelperTests(unittest.TestCase):
    def call(self, body: str, **environment: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", "-c", f'set -euo pipefail; source "{ROOT}/scripts/release/common.sh"; {body}'],
                              capture_output=True, text=True, timeout=20, env={**os.environ, **environment})

    def test_gate_of_an_older_release_is_not_asked_for_stability(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, knows in (("old", ""), ("new", "# --stable-seconds")):
                (root / name / "scripts/operations").mkdir(parents=True)
                script(root / name / "scripts/operations/health-gate.sh", f'{knows}\necho "$*"')
            self.assertEqual("--wait-seconds 300\n", self.call(f"release_health_gate {root}/old").stdout)
            self.assertEqual("--wait-seconds 300 --stable-seconds 60\n", self.call(f"release_health_gate {root}/new").stdout)

    def test_installer_waits_for_a_running_health_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            body = f'install() {{ :; }}; install_root="{directory}"; lock_releases; echo locked'
            with (Path(directory) / ".release.lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH)
                refused = self.call(body, EOS_LOCK_WAIT_SECONDS="1")
                self.assertEqual(1, refused.returncode)
                self.assertIn("another release operation is running", refused.stderr)
                holder = subprocess.Popen(["flock", "-s", str(Path(directory) / ".release.lock"), "sleep", "2"])
            waited = self.call(body, EOS_LOCK_WAIT_SECONDS="10")
            holder.wait(10)
            self.assertEqual((0, "locked\n"), (waited.returncode, waited.stdout))

    def test_every_start_clears_the_start_limit_first(self) -> None:
        result = self.call('release_systemctl() { echo "$*"; [[ "$1" != reset-failed ]]; }; start_services')
        self.assertEqual("reset-failed argus argus-admin\nstart argus argus-admin\n", result.stdout)
        for name in ("install-release.sh", "rollback-release.sh"):
            self.assertNotIn("release_systemctl start", (ROOT / "scripts/release" / name).read_text())


if __name__ == "__main__":
    unittest.main()
