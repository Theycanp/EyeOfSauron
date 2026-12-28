from __future__ import annotations

import fcntl
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from argus.backup import create_backup
from argus.database import SCHEMA_VERSION
from argus import __version__


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_status", ROOT / "scripts/operations/check_status.py"
)
assert SPEC and SPEC.loader
check_status = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check_status)
UNPACK_SPEC = importlib.util.spec_from_file_location(
    "unpack_release", ROOT / "scripts/release/unpack-release.py"
)
assert UNPACK_SPEC and UNPACK_SPEC.loader
unpack_release = importlib.util.module_from_spec(UNPACK_SPEC)
UNPACK_SPEC.loader.exec_module(unpack_release)
DAILY_SPEC = importlib.util.spec_from_file_location(
    "daily_backup", ROOT / "scripts/operations/daily_backup.py"
)
assert DAILY_SPEC and DAILY_SPEC.loader
daily_backup = importlib.util.module_from_spec(DAILY_SPEC)
DAILY_SPEC.loader.exec_module(daily_backup)


class CiGateTests(unittest.TestCase):
    def test_frontend_gate_stops_after_the_first_failed_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts/ci").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts/ci/check.sh", root / "scripts/ci/check.sh")
            assets = root / "src/argus/admin_web/assets"
            assets.mkdir(parents=True)
            (root / "src/argus/admin_web/index.html").write_text("index")
            (assets / "app.js").write_text("javascript")
            (assets / "app.css").write_text("css")
            (root / "frontend").mkdir()
            binaries = root / "bin"
            binaries.mkdir()
            node = binaries / "node"
            node.write_text("#!/bin/sh\nexit 0\n")
            node.chmod(0o755)
            npm = binaries / "npm"
            npm.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = --version ]; then exit 0; fi\n"
                "if [ \"$1\" = run ] && [ \"$2\" = lint ]; then exit 9; fi\n"
                "touch \"$CI_LATER_COMMAND_MARKER\"\n"
            )
            npm.chmod(0o755)
            marker = root / "later-command-ran"
            environment = dict(os.environ)
            environment["PATH"] = f"{binaries}:{environment['PATH']}"
            environment["CI_LATER_COMMAND_MARKER"] = str(marker)

            result = subprocess.run(
                ["bash", str(root / "scripts/ci/check.sh"), "frontend"],
                text=True,
                capture_output=True,
                env=environment,
                timeout=10,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertFalse(marker.exists())


class ReleasePackagingTests(unittest.TestCase):
    def test_release_drill_health_uses_selected_runtime(self) -> None:
        script = (ROOT / "scripts/ci/release-drill-health.sh").read_text()
        self.assertIn('"${ARGUS_PYTHON:-/usr/bin/python3}"', script)
        self.assertNotIn('PYTHONPATH="$EOS_INSTALL_ROOT/current/src" /usr/bin/python3', script)

    def test_package_metadata_uses_selected_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / "scripts/release").mkdir(parents=True)
            (repo / "src/argus").mkdir(parents=True)
            shutil.copy2(ROOT / "scripts/release/package-release.sh", repo / "scripts/release")
            (repo / "src/argus/__init__.py").write_text('__version__ = "1.2.3"\n')
            (repo / "src/argus/database.py").write_text("SCHEMA_VERSION = 24\n")
            (repo / "pyproject.toml").write_text('[project]\nlicense = "Apache-2.0"\n')
            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"],
                           check=True, capture_output=True)
            marker = root / "selected-python-used"
            runtime = root / "runtime-python"
            runtime.write_text(f'#!/bin/sh\ntouch "{marker}"\nexec "{sys.executable}" "$@"\n')
            runtime.chmod(0o755)
            archive = root / "release.tar.gz"
            result = subprocess.run(
                ["bash", str(repo / "scripts/release/package-release.sh"), str(archive), "v1.2.3-test"],
                text=True, capture_output=True, env={**os.environ, "ARGUS_PYTHON": str(runtime)}, timeout=20,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertTrue(marker.exists())
            with tarfile.open(archive, "r:gz") as package:
                manifest = json.load(package.extractfile("eyeofsauron/RELEASE.json"))
            self.assertEqual(24, manifest["database_schema"])
            self.assertEqual("1.2.3", manifest["version"])


class ReleaseDrillSafetyTests(unittest.TestCase):
    def test_drill_rejects_paths_outside_its_marked_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".eos-release-drill").touch()
            for name in ("systemctl", "health-gate.sh"):
                command = root / name
                command.write_text("#!/bin/sh\nexit 0\n")
                command.chmod(0o755)
            environment = {
                **os.environ,
                "EOS_RELEASE_DRILL_ROOT": str(root),
                "EOS_INSTALL_ROOT": "/opt/eyeofsauron",
                "EOS_BACKUP_ROOT": str(root / "backups"),
                "ARGUS_CONFIG": str(root / "config.toml"),
                "ARGUS_DATABASE": str(root / "state.db"),
                "ARGUS_MANAGED_CONFIG": str(root / "managed.json"),
            }
            result = subprocess.run(
                ["bash", "-c", 'source "$1"; install_root=$EOS_INSTALL_ROOT; '
                 'backup_root=$EOS_BACKUP_ROOT; config_path=$ARGUS_CONFIG; '
                 'state_database=$ARGUS_DATABASE; managed_config=$ARGUS_MANAGED_CONFIG; '
                 'configure_release_environment', "bash", str(ROOT / "scripts/release/common.sh")],
                capture_output=True, text=True, env=environment, timeout=10,
            )
            self.assertEqual(2, result.returncode)
            self.assertIn("escapes its temporary root", result.stderr)
            self.assertFalse((root / "systemd").exists())


class DailyBackupTests(unittest.TestCase):
    def test_public_weather_can_request_same_origin_location_permission(self):
        template = (ROOT / "deploy/nginx/eos.juggler.cc.conf").read_text()
        self.assertIn('Permissions-Policy "camera=(), microphone=(), geolocation=(self)" always;', template)
        self.assertNotIn("geolocation=*", template)

    def test_quiet_health_check_preserves_warning_and_failure_evidence(self):
        for result, expected_output in (
            ({"ok": True, "errors": [], "warnings": []}, False),
            ({"ok": True, "errors": [], "warnings": ["source delayed"]}, True),
            ({"ok": False, "errors": ["heartbeat stale"], "warnings": []}, True),
        ):
            with self.subTest(result=result), patch("sys.stdin", io.StringIO('{}')), \
                    patch("sys.stdout", new_callable=io.StringIO) as output, \
                    patch.object(check_status, "evaluate_status", return_value=result):
                code = check_status.main(["--status-file", "-", "--config", "unused.toml", "--quiet-success"])
                self.assertEqual(0 if result["ok"] else 1, code)
                self.assertEqual(expected_output, bool(output.getvalue()))

    def test_quiet_warning_keeps_evidence_without_dumping_all_sources(self):
        result = {"ok": True, "errors": [], "warnings": ["source delayed"],
                  "sources": [{"source_id": "healthy"}] * 45}
        with patch("sys.stdin", io.StringIO('{}')), \
                patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch.object(check_status, "evaluate_status", return_value=result):
            self.assertEqual(0, check_status.main([
                "--status-file", "-", "--config", "unused.toml", "--quiet-success",
            ]))
        payload = json.loads(output.getvalue())
        self.assertEqual(["source delayed"], payload["warnings"])
        self.assertNotIn("sources", payload)

    def test_watchdog_start_limit_allows_its_normal_timer_cadence(self):
        import configparser
        unit = configparser.ConfigParser(interpolation=None)
        timer = configparser.ConfigParser(interpolation=None)
        unit.read(ROOT / 'deploy/argus-watchdog.service')
        timer.read(ROOT / 'deploy/argus-watchdog.timer')
        self.assertEqual("yes", unit["Service"]["RuntimeDirectoryPreserve"])
        interval = int(unit['Unit']['StartLimitIntervalSec'].removesuffix('min'))
        cadence = int(timer['Timer']['OnUnitActiveSec'].removesuffix('min'))
        self.assertLessEqual(interval, cadence)

    def test_health_status_can_arrive_on_inherited_stdin(self):
        with patch("sys.stdin", io.StringIO('{"engine": {}}')), patch("sys.stdout", io.StringIO()), \
             patch.object(check_status, "evaluate_status", return_value={"ok": True}) as evaluate:
            result = check_status.main(["--status-file", "-", "--config", "unused.toml"])
        self.assertEqual(0, result)
        self.assertEqual({"engine": {}}, evaluate.call_args.args[0])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "state.db"
        with sqlite3.connect(self.database) as connection:
            connection.execute("CREATE TABLE observations (value TEXT)")
            connection.execute("INSERT INTO observations VALUES ('preserved')")
        self.daily = self.root / "eyeofsauron/daily"

    def test_keeps_fourteen_verified_daily_bundles_only(self):
        self.daily.mkdir(parents=True)
        manual = self.daily / "manual-backup"
        manual.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        linked = self.daily / "daily-20200101T000000Z-00000000"
        linked.symlink_to(outside, target_is_directory=True)
        for _ in range(16):
            latest = daily_backup.daily_backup(self.database, self.daily, None)
        bundles = [path for path in self.daily.iterdir() if path.is_dir() and not path.is_symlink() and daily_backup.BUNDLE_NAME.fullmatch(path.name)]
        self.assertEqual(14, len(bundles))
        self.assertIn(latest, bundles)
        self.assertTrue(manual.exists())
        self.assertTrue(linked.is_symlink())
        self.assertTrue(outside.exists())
        self.assertEqual(0o700, self.daily.stat().st_mode & 0o777)

    def test_failed_new_backup_preserves_existing_snapshot(self):
        previous = daily_backup.daily_backup(self.database, self.daily, None)
        with patch.object(daily_backup, "create_backup", side_effect=daily_backup.BackupError("failure")):
            with self.assertRaises(daily_backup.BackupError):
                daily_backup.daily_backup(self.database, self.daily, None, keep=1)
        self.assertTrue(previous.exists())

    def test_backup_finishes_while_the_engine_keeps_writing(self):
        # Without one read transaction every write sends the copy back to its first page.
        writer = sqlite3.connect(self.database)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.executemany("INSERT INTO observations VALUES (?)", [("x" * 4000,)] * 20000)
        writer.commit()
        steps = 0

        def write_during_backup(started):
            nonlocal steps
            steps += 1
            with writer:
                writer.execute("INSERT INTO observations VALUES ('written meanwhile')")
            return started if steps < 200 else started + 10**6

        started = time.monotonic()
        with patch("argus.backup.time.monotonic", side_effect=lambda: write_during_backup(started)):
            manifest = create_backup(self.database, self.root / "bundle")
        self.assertLess(steps, 100)
        # The row of the preserved start, the bulk, and the one written before the copy began.
        self.assertEqual(20002, manifest["database"]["table_counts"]["observations"])

    def test_engine_can_read_when_the_last_good_backup_was_made(self):
        config = self.root / "config.toml"
        config.write_text('token_env = "NTFY_TOKEN"\n')
        bundle = daily_backup.daily_backup(self.database, self.daily, None, configuration=config)
        path = self.root / "backup-status.json"
        status = json.loads(path.read_text())
        self.assertAlmostEqual(time.time(), status["verified_at"], delta=30)
        self.assertEqual(str(bundle), status["path"])
        self.assertGreater(status["bytes"], (bundle / "state.db").stat().st_size)
        self.assertIsNone(status["damaged"])
        self.assertEqual(0o644, path.stat().st_mode & 0o777)
        self.assertEqual(["backup-status.json", "config.toml", "eyeofsauron", "state.db"], sorted(item.name for item in self.root.iterdir()))
        # The base configuration names secrets without containing any; the rest is listed.
        self.assertEqual(config.read_text(), (bundle / "config.toml").read_text())
        missing = (bundle / "NOT-INCLUDED.txt").read_text()
        for word in ("凭据", "nginx", "ntfy", "/etc/argus/*.env"):
            self.assertIn(word, missing)
        self.assertNotIn("/etc/argus/config.toml", missing)

    def test_failed_backup_does_not_refresh_the_status(self):
        daily_backup.daily_backup(self.database, self.daily, None)
        before = (self.root / "backup-status.json").read_text()
        with patch("argus.backup.shutil.disk_usage", return_value=Mock(free=1024)):
            with self.assertRaisesRegex(daily_backup.BackupError, "not enough free space"):
                daily_backup.daily_backup(self.database, self.daily, None)
        self.assertEqual(before, (self.root / "backup-status.json").read_text())
        self.assertEqual(1, len([path for path in self.daily.iterdir() if path.is_dir()]))

    def test_interrupted_copies_are_removed_and_nothing_else(self):
        self.daily.mkdir(parents=True)
        (self.daily / ".daily-20261201T031500Z-0a1b2c3d.tmp-x7_yz").mkdir()
        (self.daily / ".something-else.tmp-x").mkdir()
        daily_backup.daily_backup(self.database, self.daily, None)
        self.assertEqual([".backup.lock", ".something-else.tmp-x"], sorted(path.name for path in self.daily.iterdir() if path.name[0] == "."))

    def test_one_older_bundle_is_read_again_each_day(self):
        for _ in range(4):
            daily_backup.daily_backup(self.database, self.daily, None)
        older = sorted((path for path in self.daily.iterdir() if path.is_dir()), reverse=True)
        verified = []

        def verify(bundle):
            verified.append(bundle)
            if len(verified) > 1:
                raise daily_backup.BackupError("checksum differs")

        with patch.object(daily_backup, "verify_backup", side_effect=verify), patch("sys.stderr", new_callable=io.StringIO) as said:
            newest = daily_backup.daily_backup(self.database, self.daily, None)
        self.assertEqual([newest, older[2]], verified)
        self.assertIn(older[2].name, said.getvalue())
        self.assertEqual(older[2].name, json.loads((self.root / "backup-status.json").read_text())["damaged"])
        self.assertTrue(older[2].exists())

    def test_rejects_broad_or_symlink_roots(self):
        with self.assertRaises(ValueError):
            daily_backup.daily_backup(self.database, self.root, None)
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "eyeofsauron").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic links"):
            daily_backup.daily_backup(self.database, self.daily, None)
        self.assertFalse((outside / "daily").exists())


class PruneTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("prune_backups", ROOT / "scripts/operations/prune_backups.py")
        self.prune = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.prune)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve() / "eyeofsauron"
        self.lock = self.root.parent / ".release.lock"
        self.lock.touch()

    def make(self, kind, days):
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - days * 86400))
        path = self.root / f"{kind}-v0.{days}-{stamp}"
        path.mkdir(parents=True)
        (path / "state.db").write_bytes(b"x" * 1000)
        return path

    def run_main(self, *arguments):
        with patch("sys.stdout", new_callable=io.StringIO) as output, patch("sys.stderr", new_callable=io.StringIO):
            code = self.prune.main(["--root", str(self.root), "--release-lock", str(self.lock), *arguments])
        return code, output.getvalue()

    def test_newest_five_and_two_weeks_stay(self):
        releases = [self.make("pre-release", days) for days in (1, 2, 3, 4, 5, 6, 13, 15, 40)]
        failed = [self.make("failed-release", days) for days in (20, 30)]
        untouched = [self.root / name for name in ("daily", "manual-20200101T000000Z", "pre-release-notes")]
        for path in untouched:
            path.mkdir()
        code, output = self.run_main()
        self.assertEqual((0, True), (code, all(path.exists() for path in releases)))
        self.assertEqual(2, output.count("would remove"))
        code, output = self.run_main("--apply")
        self.assertEqual([True] * 7 + [False] * 2, [path.exists() for path in releases])
        self.assertTrue(all(path.exists() for path in (*failed, *untouched)))

    def test_old_copies_stay_while_there_are_only_five(self):
        kept = [self.make("pre-release", days) for days in (20, 30, 40, 50, 60)]
        self.run_main("--apply")
        self.assertTrue(all(path.exists() for path in kept))

    def test_nothing_is_removed_during_an_installation(self):
        paths = [self.make("pre-release", days) for days in range(20, 30)]
        with self.lock.open() as descriptor:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(1, self.run_main("--apply")[0])
        self.assertTrue(all(path.exists() for path in paths))


class ArchiveSafetyTests(unittest.TestCase):
    def test_regular_archive_extracts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "release.tar.gz"
            with tarfile.open(archive, "w:gz") as bundle:
                item = tarfile.TarInfo("eyeofsauron/RELEASE.json")
                item.size = 2
                bundle.addfile(item, io.BytesIO(b"{}"))
            unpack_release.unpack_release(archive, root / "output")
            self.assertEqual("{}", (root / "output/eyeofsauron/RELEASE.json").read_text())

    def test_traversal_links_duplicates_and_empty_archive_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for case in ("traversal", "absolute", "symlink", "hardlink", "duplicate", "empty"):
                with self.subTest(case=case):
                    archive = root / f"{case}.tar.gz"
                    with tarfile.open(archive, "w:gz") as bundle:
                        if case != "empty":
                            name = {
                                "traversal": "eyeofsauron/../../escaped",
                                "absolute": "/escaped",
                            }.get(case, "eyeofsauron/file")
                            item = tarfile.TarInfo(name)
                            if case in {"symlink", "hardlink"}:
                                item.type = tarfile.SYMTYPE if case == "symlink" else tarfile.LNKTYPE
                                item.linkname = "../../escaped"
                            bundle.addfile(item)
                            if case == "duplicate":
                                bundle.addfile(item)
                    with self.assertRaises(ValueError):
                        unpack_release.unpack_release(archive, root / case)
            self.assertFalse((root / "escaped").exists())

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd tooling is required")
    def test_preflight_does_not_mutate_prepared_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for directory in ("src/argus", "scripts", "deploy", "requirements"):
                shutil.copytree(
                    ROOT / directory, root / directory,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
            shutil.copyfile(ROOT / "pyproject.toml", root / "pyproject.toml")
            for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"):
                shutil.copyfile(ROOT / name, root / name)
            config = root / "test.toml"
            config.write_text(
                (ROOT / "config/argus.example.toml").read_text()
                .replace("/tmp/argus-managed-sources.json", str(root / "export.json"))
            )
            (root / "RELEASE.json").write_text(json.dumps({
                "format_version": 1, "artifact_kind": "server-release",
                "product": "EyeOfSauron", "component": "Argus", "version": __version__,
                "database_schema": SCHEMA_VERSION, "commit": "a" * 40,
                "license": tomllib.loads((root / "pyproject.toml").read_text())["project"]["license"],
            }))
            before = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            preflight_env = {**os.environ, "ARGUS_PYTHON": sys.executable}
            for _ in range(2):
                result = subprocess.run(
                    ["bash", str(root / "scripts/release/preflight.sh"), str(root), str(config)],
                    text=True, capture_output=True, timeout=30, env=preflight_env,
                )
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            after = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            self.assertEqual(before, after)
            requirements = root / "requirements/runtime.txt"
            original_requirements = requirements.read_text()
            requirements.write_text("cryptography==0.0.0\n")
            result = subprocess.run(
                ["bash", str(root / "scripts/release/preflight.sh"), str(root), str(config)],
                text=True, capture_output=True, timeout=30, env=preflight_env,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn("runtime dependency cryptography", result.stderr)
            requirements.write_text(original_requirements)
            manifest_path = root / "RELEASE.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["license"] = "MIT"
            manifest_path.write_text(json.dumps(manifest))
            result = subprocess.run(
                ["bash", str(root / "scripts/release/preflight.sh"), str(root), str(config)],
                text=True, capture_output=True, timeout=30, env=preflight_env,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn("RELEASE.json license", result.stderr)


class HealthGateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / "config.toml"
        self.database = self.root / "state.db"
        self.config.write_text(
            (ROOT / "config/argus.example.toml").read_text()
            .replace("/tmp/argus-development.db", str(self.database))
            .replace("/tmp/argus-managed-sources.json", str(self.root / "export.json"))
        )
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "CREATE TABLE config_revisions (revision INTEGER, payload_json TEXT, active INTEGER)"
            )
            connection.execute(
                "INSERT INTO config_revisions VALUES (1, ?, 1)",
                (json.dumps({"revision": 1, "sources": [], "rules": []}),),
            )
        self.status = {
            "database_schema": SCHEMA_VERSION,
            "desired_revision": 1,
            "engine": {"state": "running", "heartbeat_age_seconds": 0, "applied_revision": 1},
            "sources": [{
                "source_id": "bloomberg_markets", "runtime_status": "active",
                "last_success_at": 990, "consecutive_failures": 0,
                "last_attempt_at": 990,
            }],
            "outbox": {},
        }

    def evaluate(self):
        return check_status.evaluate_status(
            self.status, self.config, now=1000,
            source_age_multiplier=4, minimum_source_age=300, max_pending=10,
        )

    def test_healthy_engine_ignores_broken_compatibility_export(self):
        (self.root / "export.json").write_text("broken export")
        self.assertTrue(self.evaluate()["ok"])

    def test_stale_heartbeat_or_unapplied_revision_fails(self):
        for key, value in [("heartbeat_age_seconds", 1000), ("applied_revision", 0)]:
            with self.subTest(key=key):
                previous = self.status["engine"][key]
                self.status["engine"][key] = value
                self.assertFalse(self.evaluate()["ok"])
                self.status["engine"][key] = previous

    def test_revision_change_during_probe_requests_retry(self):
        self.status["desired_revision"] = 2
        with self.assertRaisesRegex(ValueError, "changed during"):
            self.evaluate()

    def test_external_outage_warns_but_stopped_worker_fails(self):
        self.status["sources"][0].update(
            last_success_at=1, runtime_status="degraded", outage_alerted=True,
        )
        result = self.evaluate()
        self.assertTrue(result["ok"])
        self.assertTrue(result["warnings"])
        self.status["sources"][0]["runtime_status"] = "stopped"
        self.assertFalse(self.evaluate()["ok"])

    def test_backlog_and_missing_runtime_fail(self):
        self.status["outbox"] = {"pending": 10, "sending": 1}
        self.assertFalse(self.evaluate()["ok"])
        self.status["outbox"] = {}
        self.status["sources"] = []
        self.assertFalse(self.evaluate()["ok"])

    def test_dead_letter_is_visible_without_failing_the_health_gate(self):
        self.status["outbox"] = {"dead": 11}
        self.status["outbox_metrics"] = {"dead_last_day": 1}
        result = self.evaluate()
        self.assertTrue(result["ok"])
        self.assertIn("1 dead-letter message", " ".join(result["warnings"]))

    def test_old_dead_letters_are_no_warning(self):
        # Ten messages of one outage in November made every check a warning until next November.
        self.status["outbox"] = {"dead": 10}
        self.status["outbox_metrics"] = {"dead_last_day": 0}
        self.assertEqual([], self.evaluate()["warnings"])

    def test_worker_stall_fails_even_when_engine_heartbeat_is_fresh(self):
        self.status["sources"][0]["last_attempt_at"] = 1
        self.assertFalse(self.evaluate()["ok"])
        self.status["sources"][0]["registered_at"] = 990
        self.assertTrue(self.evaluate()["ok"])

    def test_failing_part_stops_a_release_but_restarts_nothing(self):
        self.status["loops"] = [{"name": "weather", "failures": 3, "last_error": "database is locked", "last_success_at": 900}]
        result = self.evaluate()
        self.assertFalse(result["ok"])
        self.assertEqual((["weather"], []), (result["failing_parts"], result["restart"]))
        code, printed = self.as_watchdog()
        self.assertEqual(0, code)
        self.assertIn("weather", " ".join(printed["warnings"]))

    def test_watchdog_acts_only_on_what_a_restart_can_repair(self):
        self.status["outbox"] = {"pending": 5000}
        self.status["sources"][0]["runtime_status"] = "invalid"  # a missing credential, for example
        self.assertFalse(self.evaluate()["ok"])
        self.assertEqual(0, self.as_watchdog()[0])
        self.status["engine"]["heartbeat_age_seconds"] = 1000
        self.assertEqual(1, self.as_watchdog()[0])

    def test_source_waiting_behind_timeouts_is_not_stalled(self):
        self.status["sources"][0].update(last_attempt_at=1, last_poll_started_at=950, consecutive_failures=2)
        self.assertTrue(self.evaluate()["ok"])

    def test_same_outage_reads_the_same_two_minutes_later(self):
        self.status["sources"][0].update(outage_alerted=1, last_success_at=100, consecutive_failures=5)
        first = self.evaluate()["warnings"]
        self.status["sources"][0].update(last_success_at=90, consecutive_failures=6)
        self.assertEqual(first, self.evaluate()["warnings"])

    def as_watchdog(self):
        with patch("sys.stdin", io.StringIO(json.dumps(self.status))), patch("sys.stdout", new_callable=io.StringIO) as output:
            code = check_status.main(["--status-file", "-", "--config", str(self.config), "--now", "1000", "--quiet-success", "--watchdog"])
        return code, json.loads(output.getvalue() or "{}")

    def test_unreadable_status_is_unknown_rather_than_broken(self):
        with patch("sys.stdin", io.StringIO("not json")), patch("sys.stdout", io.StringIO()):
            self.assertEqual(3, check_status.main(["--status-file", "-", "--config", "unused.toml"]))

    def test_numeric_shell_options_cannot_evaluate_arithmetic_expressions(self):
        result = subprocess.run(
            ["bash", str(ROOT / "scripts/operations/health-gate.sh"), "--wait-seconds", "1+2"],
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("non-negative integers", result.stderr)


if __name__ == "__main__":
    unittest.main()
