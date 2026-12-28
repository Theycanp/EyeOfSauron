from __future__ import annotations

import importlib.util
import io
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from argon2 import PasswordHasher

from argus.auth import HASH_WAITERS, AdminAuth, AuthError, LoginBlockedError, LoginBusyError, client_network
from argus.database import Database

from helpers import PROJECT_ROOT


class AdminAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temporary.name) / "state.db")
        self.auth = AdminAuth(self.database)
        # The real cost is what production needs, not what forty logins need.
        self.auth.passwords = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
        self.auth._dummy_hash = self.auth.passwords.hash("not-a-real-user-password")
        self.admin = self.database.create_admin_user(
            "owner", "Owner", self.auth.hash_password("correct-horse-battery"),
            "admin", "bootstrap", 100,
        )

    def tearDown(self) -> None:
        self.database.close()
        self.temporary.cleanup()

    def test_cookie_session_and_csrf_are_bound(self) -> None:
        context, session, csrf = self.auth.login(
            "owner", "correct-horse-battery", "203.0.113.7", now=200
        )
        headers = {"Cookie": f"__Host-eos_session={session}; __Host-eos_csrf={csrf}"}
        restored = self.auth.authenticate(headers, now=201)
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(context.user_id, restored.user_id)
        self.assertFalse(self.auth.validate_csrf(restored, headers))
        headers["X-CSRF-Token"] = csrf
        self.assertTrue(self.auth.validate_csrf(restored, headers))

    def test_five_failed_logins_trigger_a_lock(self) -> None:
        for _ in range(5):
            with self.assertRaises(AuthError):
                self.auth.login("owner", "wrong-password-value", "203.0.113.8", now=300)
        with self.assertRaises(LoginBlockedError):
            self.auth.login("owner", "correct-horse-battery", "203.0.113.8", now=301)

    def fail(self, now: int, address: str = "203.0.113.8") -> None:
        with self.assertRaises(AuthError) as failure:
            self.auth.login("owner", "wrong-password-value", address, now=now)
        self.assertNotIsInstance(failure.exception, LoginBlockedError)

    def test_every_further_failure_doubles_the_lock_up_to_an_hour(self) -> None:
        now = 1000
        for _ in range(4):
            self.fail(now)
        for minutes in (5, 10, 20, 40, 60, 60):
            self.fail(now)
            with self.assertRaises(LoginBlockedError) as blocked:
                self.auth.login("owner", "correct-horse-battery", "203.0.113.8", now=now + minutes * 60 - 1)
            self.assertEqual(1, blocked.exception.retry_after)
            now += minutes * 60 + 1000  # waiting out the lock and the old quarter of an hour
        self.auth.login("owner", "correct-horse-battery", "203.0.113.8", now=now)
        self.fail(now + 1)
        self.auth.login("owner", "correct-horse-battery", "203.0.113.8", now=now + 2)

    def test_a_few_typing_errors_are_forgotten_after_a_quarter_of_an_hour(self) -> None:
        for start in (1000, 1901, 2802):
            for _ in range(4):
                self.fail(start)
        self.auth.login("owner", "correct-horse-battery", "203.0.113.8", now=2803)

    def test_one_ipv6_network_counts_as_one_caller(self) -> None:
        self.assertEqual("2001:db8:1:2::/64", client_network("2001:db8:1:2:aaaa::7"))
        self.assertEqual("203.0.113.8", client_network("::ffff:203.0.113.8"))
        self.assertEqual("203.0.113.8", client_network(" 203.0.113.8 "))
        for index in range(5):
            self.fail(1000, f"2001:db8:1:2::{index + 1}")
        with self.assertRaises(LoginBlockedError):
            self.auth.login("owner", "correct-horse-battery", "2001:db8:1:2:ffff::1", now=1001)
        self.auth.login("owner", "correct-horse-battery", "2001:db8:1:3::1", now=1001)

    def test_failures_and_the_place_of_a_login_are_recorded(self) -> None:
        self.fail(1000)
        with self.assertRaises(AuthError):
            self.auth.login("my-secret-password", "x", "203.0.113.8", now=1001)
        self.auth.login("owner", "correct-horse-battery", "203.0.113.9", now=1002, browser="Phone Browser 1.0")
        login, unknown, failed = self.database.list_admin_auth_audit(3)
        self.assertEqual(("login", "owner", {"address": "203.0.113.9", "browser": "Phone Browser 1.0"}),
                         (login["action"], login["username"], login["details"]))
        self.assertEqual(("login_failed", "owner", "203.0.113.8"), (failed["action"], failed["username"], failed["details"]["address"]))
        self.assertEqual(("login_failed", None), (unknown["action"], unknown["username"]))
        self.assertNotIn("my-secret-password", str(unknown))

    def test_a_malformed_cookie_does_not_sign_the_owner_out(self) -> None:
        _, session, _ = self.auth.login("owner", "correct-horse-battery", "203.0.113.7", now=200)
        for noise in ("bad{name}=1; ", "a b=c; ", "=; ;; ", 'x="unclosed; '):
            with self.subTest(noise=noise):
                self.assertIsNotNone(self.auth.authenticate({"Cookie": f"{noise}__Host-eos_session={session}"}, now=201))

    def test_a_busy_database_does_not_stop_reading(self) -> None:
        _, session, _ = self.auth.login("owner", "correct-horse-battery", "203.0.113.7", now=200)
        other = sqlite3.connect(self.database.path)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        context = self.auth.authenticate({"Cookie": f"__Host-eos_session={session}"}, now=900)
        self.assertIsNotNone(context)
        self.assertEqual(5000, self.database.connection.execute("PRAGMA busy_timeout").fetchone()[0])
        other.rollback()
        self.auth.authenticate({"Cookie": f"__Host-eos_session={session}"}, now=901)
        self.assertEqual(901, self.database.connection.execute("SELECT last_seen_at FROM admin_sessions").fetchone()[0])

    def test_only_a_few_callers_may_wait_for_a_password_check(self) -> None:
        self.auth._hashing.acquire()
        outcomes: list[bool] = []
        waiting = [threading.Thread(target=lambda: outcomes.append(self.auth.verify_password(self.auth._dummy_hash, "x")))
                   for _ in range(HASH_WAITERS)]
        try:
            for thread in waiting:
                thread.start()
            while self.auth._waiting._value:  # type: ignore[attr-defined]
                threading.Event().wait(0.01)
            with self.assertRaises(LoginBusyError):
                self.auth.login("owner", "correct-horse-battery", "203.0.113.7", now=200)
        finally:
            self.auth._hashing.release()
            for thread in waiting:
                thread.join(timeout=30)
        self.assertEqual([False] * HASH_WAITERS, outcomes)

    def test_role_change_revokes_existing_session(self) -> None:
        _, session, _ = self.auth.login(
            "owner", "correct-horse-battery", "203.0.113.9", now=400
        )
        second = self.database.create_admin_user(
            "second", "Second", self.auth.hash_password("another-long-password"),
            "admin", "owner", 401,
        )
        self.database.update_admin_user(
            int(self.admin["id"]), "Owner", "viewer", True, "second", 402
        )
        self.assertIsNone(
            self.auth.authenticate({"Cookie": f"__Host-eos_session={session}"}, now=403)
        )
        with self.assertRaises(ValueError):
            self.database.update_admin_user(
                int(second["id"]), "Second", "viewer", True, "second", 404
            )

    def test_password_hash_is_argon2id_and_never_returned(self) -> None:
        row = self.database.get_admin_user_for_auth("owner")
        assert row is not None
        self.assertTrue(str(row["password_hash"]).startswith("$argon2id$"))
        self.assertNotIn("password_hash", self.database.list_admin_users()[0])


class ManageAdminUserTests(unittest.TestCase):
    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "manage_admin_user", PROJECT_ROOT / "scripts" / "operations" / "manage_admin_user.py")
        assert spec is not None and spec.loader is not None
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "password").write_text("a-long-new-password\n")

    def run_script(self, database: Path, *options: str) -> None:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.script.main(["owner", "--database", str(database), "--password-file", str(self.root / "password"), *options])

    def test_a_mistyped_path_creates_nothing(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_script(self.root / "stat.db")
        self.assertEqual(["password"], [item.name for item in self.root.iterdir()])

    def test_a_reset_gives_a_disabled_account_its_access_back(self) -> None:
        path = self.root / "state.db"
        self.run_script(path, "--create-database")
        database = Database(path)
        self.addCleanup(database.close)
        auth = AdminAuth(database)
        database.create_admin_user("second", "Second", auth.hash_password("another-long-password"), "admin", "test", 100)
        owner = database.get_admin_user_for_auth("owner")
        assert owner is not None
        database.update_admin_user(int(owner["id"]), "Owner", "viewer", False, "second", 101)
        self.run_script(path)
        context, _, _ = auth.login("owner", "a-long-new-password", "203.0.113.7", now=200)
        self.assertEqual("admin", context.role)


if __name__ == "__main__":
    unittest.main()
