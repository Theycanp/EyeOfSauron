"""The console's server: who may do what, one place for errors, several requests at once."""

from __future__ import annotations

import json
import re
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import argus.admin  # noqa: F401  (fills the route table)
from argus.admin_context import route
from argus.admin_http import (
    CONTENT_TYPES, PUBLIC, WEB_ROOT, ConsoleServer, DatabaseGate, HttpError, RateLimit, Reply, Route, Router, build_handler, file_reply, static_file,
)
from argus.auth import ROLE_PERMISSIONS, AdminAuth

from helpers import PROJECT_ROOT
from admin_helpers import ROLES, ConsoleTestCase


def address(pattern: str) -> str:
    return re.sub(r"\{[a-z_]+\}", "1", pattern)


class RouteTableTests(unittest.TestCase):
    def test_a_route_without_a_known_permission_cannot_exist(self) -> None:
        def handler(console: Any, request: Any) -> Reply:
            return Reply()
        for broken in (Route("GET", "/api/x", "", handler), Route("GET", "/api/x", "write", handler),
                       Route("PUT", "/api/x", "read", handler), Route("POST", "/api/x", "read", handler, keyed=True)):
            with self.subTest(route=broken), self.assertRaises(ValueError):
                Router([broken])
        same = [Route("GET", "/api/x/{a}", "read", handler), Route("GET", "/api/x/{b}", "read", handler)]
        with self.assertRaises(ValueError):
            Router(same)

    def test_only_signing_in_and_the_phone_buttons_are_public(self) -> None:
        self.assertEqual({"/api/auth/login", "/api/reminders/ack/{token}", "/api/reminders/snooze/{token}"},
                         {item.pattern for item in route.routes if item.permission == PUBLIC})
        self.assertEqual({"/api/reminders/ack/{token}", "/api/reminders/snooze/{token}"},
                         {item.pattern for item in route.routes if item.keyed})
        self.assertEqual({"/api/auth/logout"},
                         {item.pattern for item in route.routes if item.method != "GET" and item.permission == "read"})

    def test_a_fixed_segment_beats_a_placeholder(self) -> None:
        router = Router(route.routes)
        for method, path, pattern in (
            ("GET", "/api/weather/providers", "/api/weather/providers"),
            ("POST", "/api/news-events/repair/preview", "/api/news-events/repair/preview"),
            ("POST", "/api/reminders/ack/enable", "/api/reminders/ack/{token}"),
            ("HEAD", "/api/digests/daily%3A2026-09-06", "/api/digests/{digest_key}"),
        ):
            with self.subTest(path=path):
                found = router.find(method, path)
                assert found is not None
                self.assertEqual(pattern, found[0].pattern)
        found = router.find("GET", "/api/digests/daily%3A2026-09-06")
        assert found is not None
        self.assertEqual({"digest_key": "daily:2026-09-06"}, found[1])
        self.assertIsNone(router.find("GET", "/api/digests/a/b"))


class RoleTests(ConsoleTestCase):
    """Walks the real table with handlers that only say they were reached."""

    def build_handler(self) -> Any:
        gate = DatabaseGate(self.database)
        auth = AdminAuth(self.database, "emergency", without_database=gate.released)
        console = Mock(auth=auth, gate=gate)
        return build_handler(console, Router(
            replace(item, handler=lambda console, request: Reply({"reached": True})) for item in route.routes))

    def test_every_route_answers_every_role_as_its_permission_says(self) -> None:
        for item in route.routes:
            data = None if item.method == "GET" else {}
            for role in (None, *ROLES):
                with self.subTest(route=f"{item.method} {item.pattern}", role=role):
                    status, payload, _ = self.call(address(item.pattern), data, role=role, method=item.method)
                    expected = (200 if item.permission == PUBLIC else 401 if role is None
                                else 200 if item.permission in ROLE_PERMISSIONS[role] else 403)
                    self.assertEqual(expected, status, payload)

    def test_every_change_needs_the_page_it_comes_from(self) -> None:
        for item in route.routes:
            if item.method == "GET" or item.keyed:
                continue
            path = address(item.pattern)
            with self.subTest(route=f"{item.method} {item.pattern}"):
                for origin in ("", "https://evil.example", self.base + ".evil.example", "null"):
                    status, payload, _ = self.call(path, {}, method=item.method, headers={"Origin": origin})
                    self.assertEqual((403, "origin_failed"), (status, payload["code"]))
                if item.permission != PUBLIC:
                    for token in ("", "csrf-viewer", "ungültig"):
                        status, payload, _ = self.call(path, {}, method=item.method, headers={"X-CSRF-Token": token})
                        self.assertEqual((403, "csrf_failed"), (status, payload["code"]))

    def test_addresses_without_a_route_have_no_access(self) -> None:
        for method, path in (
            ("GET", "/api/unknown"), ("POST", "/api/news-events/x/new-command"), ("POST", "/api/status"), ("DELETE", "/api/sources/x"),
            ("GET", "/api/event-facts/diagnostics"), ("POST", "/api/event-facts/retry"), ("POST", "/api/news-events/x/quality-label"),
            ("GET", "/api/news-events/x/quality"), ("POST", "/api/news-events/x/preference"), ("POST", "/api/news-events/x/digest-choice"),
            ("POST", "/api/source-quality/x/feedback"), ("POST", "/api/source-quality/x/override"), ("GET", "/api/source-quality/x/audit"),
            ("POST", "/api/prompts"), ("GET", "/api/providers"), ("GET", "/api/readiness"), ("GET", "/api/revisions/1"),
            ("POST", "/api/revisions/1/activate"), ("GET", "/api/reminders/1"), ("GET", "/api/weather/place-timezone"),
            ("POST", "/api/validate"), ("GET", "/api/content-jobs"), ("POST", "/api/content-jobs/retry"),
        ):
            with self.subTest(path=path):
                data = None if method == "GET" else {}
                self.assertEqual(401, self.call(path, data, role=None, method=method)[0])
                self.assertEqual(404, self.call(path, data, method=method)[0])

    def test_the_emergency_key_works_only_without_the_proxy(self) -> None:
        key = {"Authorization": "Bearer emergency", "Origin": "", "Cookie": "", "X-CSRF-Token": ""}
        self.assertEqual(200, self.call("/api/users", {}, headers=key)[0])
        self.assertEqual(401, self.call("/api/users", {}, headers={**key, "X-Real-IP": "203.0.113.5"})[0])
        self.assertEqual(401, self.call("/api/users", {}, headers={**key, "Authorization": "Bearer schlüssel"})[0])


class ErrorTests(ConsoleTestCase):
    def test_a_locked_database_is_said_so_and_reading_goes_on(self) -> None:
        self.database.connection.execute("UPDATE admin_sessions SET last_seen_at=0")
        self.database.connection.commit()
        other = sqlite3.connect(self.database.path)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        self.assertEqual(200, self.call("/api/status")[0])
        self.database.connection.execute("PRAGMA busy_timeout=20")
        reminder = {"title": "a", "message": "b", "schedule_kind": "after", "delay_seconds": 600, "timezone": "UTC"}
        for path, data, method in (("/api/reminders", reminder, "POST"), ("/api/reminders/rem_0000000000000000", None, "DELETE"),
                                   ("/api/auth/logout", {}, "POST")):
            with self.subTest(path=path):
                status, payload, headers = self.call(path, data, method=method)
                self.assertEqual((503, "busy", "5"), (status, payload["code"], headers["Retry-After"]))
                self.assertIn("请过几秒再试", payload["error"])
        other.rollback()
        self.assertEqual(200, self.call("/api/reminders", reminder)[0])

    def test_an_unexpected_failure_names_its_request_for_every_method(self) -> None:
        failure = RuntimeError("token=abcdef broke")
        with patch.object(self.database, "list_incidents", side_effect=failure), \
                patch.object(self.database, "delete_reminder", side_effect=failure), \
                patch.object(self.database, "cancel_admin_job", side_effect=failure), \
                self.assertLogs("argus.admin", "ERROR") as logged:
            for path, data, method in (("/api/incidents", None, "GET"), ("/api/reminders/a", None, "DELETE"), ("/api/jobs/a/cancel", {}, "POST")):
                with self.subTest(method=method):
                    status, payload, headers = self.call(path, data, method=method)
                    self.assertEqual((500, headers["X-Request-ID"]), (status, payload["request_id"]))
                    self.assertIn(payload["request_id"], payload["error"])
                    self.assertNotIn("broke", json.dumps(payload))
                    self.assertTrue(any(payload["request_id"] in line for line in logged.output))
        self.assertNotIn("abcdef", "".join(logged.output))

    def test_a_fault_while_reading_is_not_blamed_on_the_reader(self) -> None:
        with patch.object(self.database, "list_incidents", side_effect=ValueError("corrupt row")), self.assertLogs("argus.admin", "ERROR"):
            self.assertEqual(500, self.call("/api/incidents")[0])

    def test_a_transaction_left_open_does_not_reach_the_next_request(self) -> None:
        def half_done(*_: Any) -> None:
            self.database.connection.execute("BEGIN IMMEDIATE")
            self.database.connection.execute("DELETE FROM reminders")
            raise RuntimeError("commit failed")
        reminder = {"title": "a", "message": "b", "schedule_kind": "after", "delay_seconds": 600, "timezone": "UTC"}
        self.assertEqual(200, self.call("/api/reminders", reminder)[0])
        with patch.object(self.database, "delete_reminder", side_effect=half_done), self.assertLogs("argus.admin", "ERROR"):
            self.assertEqual(500, self.call("/api/reminders/a", method="DELETE")[0])
        self.assertFalse(self.database.connection.in_transaction)
        self.assertEqual(1, len(self.get("/api/reminders")["reminders"]))

    def test_numbers_beyond_sqlite_and_very_long_addresses_get_an_answer(self) -> None:
        huge = "9" * 40
        for path in (f"/api/alerts/{huge}", f"/api/reminders/occurrences/{huge}", f"/api/digests/a?version={huge}",
                     f"/api/outbox?before_id={huge}", f"/api/messages?before_id={huge}", "/api/alerts/0", "/api/alerts/-1", "/api/alerts/٣"):
            with self.subTest(path=path[:40]):
                self.assertEqual(400, self.call(urllib.request.quote(path, safe="/?=&%"))[0])
        self.assertEqual(400, self.call(f"/api/outbox/{huge}/retry", {})[0])
        for path in ("/" + "a" * 300 + ".js", "/%00.js", "/../../etc/passwd.txt", "/.hidden"):
            with self.subTest(path=path[:20]):
                self.assertEqual(401, self.call(path, role=None)[0])

    def test_what_was_submitted_wrongly_is_explained_in_chinese(self) -> None:
        for data in ([], "text", 5):
            status, payload, _ = self.call("/api/reminders", data)
            self.assertEqual((400, "invalid_request"), (status, payload["code"]))
        status, payload, _ = self.call("/api/reminders", {"title": 5})
        self.assertRegex(payload["error"], "[\u4e00-\u9fff]")
        self.assertIn("title", payload["detail"])
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5) as raw:
            raw.sendall(b"POST /api/reminders HTTP/1.0\r\nContent-Length: 999999999\r\n\r\n")
            self.assertIn(b" 400 ", raw.recv(200))

    def test_answers_are_compact(self) -> None:
        with urllib.request.urlopen(urllib.request.Request(self.base + "/api/reminders", headers=self.headers("admin"))) as response:
            self.assertNotIn(b"\n", response.read())


class ThreadTests(ConsoleTestCase):
    def build_handler(self) -> Any:
        self.asked, self.answer = threading.Event(), threading.Event()

        def slow(_: Any, name: str) -> list[dict[str, Any]]:
            self.asked.set()
            self.answer.wait(20)
            return [{"label": name}]
        with patch("argus.open_meteo.OpenMeteoProvider.search_places", slow):
            handler = super().build_handler()
        self.addCleanup(self.answer.set)
        return handler

    def test_a_slow_place_search_does_not_stop_anything_else(self) -> None:
        found: list[Any] = []
        search = threading.Thread(target=lambda: found.append(self.get("/api/weather/places?q=Kyoto")))
        search.start()
        self.assertTrue(self.asked.wait(5))
        started = time.monotonic()
        statuses: list[int] = []
        others = [threading.Thread(target=lambda: statuses.append(self.call("/api/status")[0])) for _ in range(12)]
        for thread in others:
            thread.start()
        for thread in others:
            thread.join(10)
        self.assertEqual([200] * 12, statuses)
        self.assertEqual(200, self.call("/")[0])
        self.assertLess(time.monotonic() - started, 8)
        self.assertFalse(found)
        self.answer.set()
        search.join(10)
        self.assertEqual("Kyoto", found[0]["places"][0]["label"])

    def test_the_number_of_threads_is_bounded_and_the_queue_is_long(self) -> None:
        self.assertLessEqual(ConsoleServer.workers, 16)
        self.assertGreaterEqual(ConsoleServer.request_queue_size, 64)
        held = [socket.create_connection(("127.0.0.1", self.server.server_port), timeout=5) for _ in range(ConsoleServer.workers + 4)]
        try:
            deadline = time.monotonic() + 5
            while self.server._free._value and time.monotonic() < deadline:  # type: ignore[attr-defined]
                time.sleep(0.01)
            busy = sum(thread.name.endswith("(process_request_thread)") for thread in threading.enumerate())
            self.assertLessEqual(busy, ConsoleServer.workers)
        finally:
            for connection in held:
                connection.close()
        self.assertEqual(200, self.call("/api/status")[0])

    def test_place_lookups_share_one_hourly_limit(self) -> None:
        self.answer.set()
        for index in range(60):
            self.get(f"/api/weather/places?q=place{index}")
        status, payload, _ = self.call("/api/weather/places?q=another")
        self.assertEqual((429, "place_lookup_limited"), (status, payload["code"]))
        self.assertEqual(429, self.call("/api/weather/place-resolution?lat=40&lon=116")[0])
        self.assertEqual("place1", self.get("/api/weather/places?q=place1")["places"][0]["label"])
        self.assertEqual(400, self.call("/api/weather/places?q=a")[0])

    def test_the_gate_is_free_while_a_handler_waits_and_taken_again_after(self) -> None:
        gate = DatabaseGate(self.database)
        with gate:
            self.assertTrue(gate._lock.locked())
            with self.assertRaises(ZeroDivisionError), gate.released():
                self.assertFalse(gate._lock.locked())
                raise ZeroDivisionError
            self.assertTrue(gate._lock.locked())
        self.assertFalse(gate._lock.locked())
        gate.WAIT_SECONDS = 0.01  # type: ignore[misc]
        with gate, self.assertRaisesRegex(sqlite3.OperationalError, "locked"), gate:
            pass


class PhoneButtonTests(ConsoleTestCase):
    KEY = "k" * 32

    def prepare(self) -> None:
        # The reminder store owns these two calls.
        self.database.acknowledge_by_token = Mock(side_effect=lambda token, now: token == self.KEY)  # type: ignore[attr-defined]
        self.database.snooze_by_token = Mock(side_effect=lambda token, minutes, now: token == self.KEY)  # type: ignore[attr-defined]

    def press(self, path: str, body: bytes | None = b"", **headers: str) -> tuple[int, dict[str, Any], Any]:
        """As the ntfy app does it: no cookie, no origin, no content."""
        request = urllib.request.Request(self.base + path, data=body, headers=headers, method="POST")
        try:
            response = urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.loads(response.read()), response.headers

    def test_the_key_alone_confirms_or_postpones_one_reminder(self) -> None:
        self.assertEqual((200, {"done": True}), self.press(f"/api/reminders/ack/{self.KEY}")[:2])
        self.assertEqual((200, {"done": True}), self.press(f"/api/reminders/snooze/{self.KEY}?minutes=60", b"ignored")[:2])
        self.assertEqual((self.KEY, 60), self.database.snooze_by_token.call_args.args[:2])  # type: ignore[attr-defined]
        self.press(f"/api/reminders/snooze/{self.KEY}")
        self.assertEqual(10, self.database.snooze_by_token.call_args.args[1])  # type: ignore[attr-defined]
        for minutes in ("0", "1441", "-5", "a"):
            self.assertEqual(400, self.press(f"/api/reminders/snooze/{self.KEY}?minutes={minutes}")[0])

    def test_every_other_key_gets_the_same_answer(self) -> None:
        answers = {json.dumps(self.press(f"/api/reminders/{command}/{key}")[:2]) for command in ("ack", "snooze")
                   for key in ("x" * 32, "short", "%2e%2e", "x" * 129, "%27%3B--" + "x" * 20)}
        self.assertEqual(1, len(answers))
        self.assertIn("404", answers.pop())
        for call in self.database.acknowledge_by_token.call_args_list:  # type: ignore[attr-defined]
            self.assertEqual("x" * 32, call.args[0])

    def test_the_key_opens_nothing_else(self) -> None:
        for path in (f"/api/reminders/{self.KEY}/disable", "/api/reminders/occurrences/1/acknowledge", "/api/reminders"):
            self.assertEqual(401, self.press(path, b"{}")[0])
        self.assertEqual(401, self.call(f"/api/reminders/ack/{self.KEY}", role=None)[0])  # reading an address changes nothing

    def test_presses_are_limited_and_keys_stay_out_of_the_log(self) -> None:
        with self.assertLogs("argus.admin", "INFO") as logged:
            statuses = [self.press(f"/api/reminders/ack/{self.KEY}?minutes=7", **{"X-Real-IP": f"2001:db8::{index + 1}"})[0]
                        for index in range(31)]
        self.assertEqual([200] * 30 + [429], statuses)
        self.assertNotIn(self.KEY, "".join(logged.output))
        self.assertEqual(200, self.press(f"/api/reminders/ack/{self.KEY}", **{"X-Real-IP": "203.0.113.4"})[0])

    def test_the_limit_forgets_old_callers(self) -> None:
        limit = RateLimit(1, 60, callers=3)
        for caller in "abcd":
            limit.check(caller)
        limit.check("a")
        with self.assertRaises(HttpError):
            limit.check("d")


class StaticFileTests(unittest.TestCase):
    def test_only_files_with_a_hash_in_their_name_are_kept_for_a_year(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "assets").mkdir()
            for name in ("index.html", "favicon.svg", "app.webmanifest", "assets/index-a1b2.js"):
                (root / name).write_text("x")
            with patch("argus.admin_http.WEB_ROOT", root):
                answers = {name: dict(file_reply(found).headers)["Cache-Control"] for name in
                           ("/", "/favicon.ico", "/app.webmanifest", "/assets/index-a1b2.js") if (found := static_file(name))}
                manifest = static_file("/app.webmanifest")
                assert manifest is not None
                self.assertEqual("application/manifest+json", file_reply(manifest).content_type)
        self.assertEqual({
            "/": "no-store", "/favicon.ico": "public, max-age=3600", "/app.webmanifest": "public, max-age=3600",
            "/assets/index-a1b2.js": "public, max-age=31536000, immutable"}, answers)

    def test_an_address_inside_the_page_opens_the_page(self) -> None:
        for path in ("/", "/events/7", "/digests/daily%3A2026-09-06", "/news/de3d7439b81f", "/today"):
            self.assertEqual(WEB_ROOT / "index.html", static_file(path))
        for path in ("/api/unknown", "/api", "/metrics", "/missing.js", "/assets/missing.css"):
            self.assertIsNone(static_file(path))

    def test_the_proxy_compresses_what_the_service_sends_and_logs_no_key(self) -> None:
        site = (PROJECT_ROOT / "deploy" / "nginx" / "eos.juggler.cc.conf").read_text()
        compressed = re.search(r"gzip_types ([^;]+);", site)
        assert compressed is not None
        sent = {kind.split(";")[0] for kind in CONTENT_TYPES.values()} - {"text/html"}  # always compressed
        self.assertLessEqual(sent, set(compressed[1].split()))
        phone = re.search(r"location ~ (\S+) \{([^}]*)\}", site)
        assert phone is not None
        self.assertIn("access_log off;", phone[2])
        for item in route.routes:
            self.assertEqual(item.keyed, re.match(phone[1], address(item.pattern)) is not None)


if __name__ == "__main__":
    unittest.main()
