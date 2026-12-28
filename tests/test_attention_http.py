"""The attention page API: authentication, roles, revisions and feedback."""

from __future__ import annotations

import json
import queue
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import HTTPServer
from pathlib import Path

from argus.admin import ManagedConfigStore, make_handler
from argus.ai_gateway import ListedModel
from argus.attention import AttentionReport, AttentionSettings, decide_attention
from argus.auth import AdminAuth
from argus.database import Database

import test_event_page_consistency as fixtures


class AttentionHttpTests(unittest.TestCase):
    def test_settings_and_feedback_follow_roles_and_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ready: queue.Queue = queue.Queue()
            now = int(time.time())

            def run_server() -> None:
                database = Database(root / "state.db")
                auth = AdminAuth(database)
                for username, role in (("admin", "admin"), ("reader", "viewer")):
                    database.create_admin_user(username, username, auth.hash_password("http-test-password"), role, "bootstrap", 100)
                surface = type("Surface", (), {})()
                surface.database, surface.sequence = database, 0
                saved = fixtures.EventPageConsistencyTests.add_report(surface, "decision", now - 60, title="Fed raises rates")
                headline = AttentionReport(saved.observation_id, "Fed raises rates", "", "", "FT", "ft", "secondary", now - 60, now, 50.0,
                                           "event", True, ("主要央行利率决定",))
                database.attention.record_decision(
                    "decision", decide_attention([headline], now=now, settings=AttentionSettings()), now=now, topic="eos-news")
                database.ai.save_catalogue([ListedModel("gpt-6-luna", "Luna"), ListedModel("gpt-image-2", "Image")], now)
                server = HTTPServer(("127.0.0.1", 0), make_handler(
                    ManagedConfigStore(root / "managed.json", database=database), database, ""))
                ready.put(server)
                try:
                    server.serve_forever()
                finally:
                    server.server_close()
                    database.close()

            thread = threading.Thread(target=run_server, daemon=True)
            thread.start()
            server = ready.get(timeout=30)
            base = f"http://127.0.0.1:{server.server_port}"

            def call(path, data=None, credentials=None, revision=None):  # type: ignore[no-untyped-def]
                headers = {"Content-Type": "application/json", "Origin": base}
                if credentials:
                    headers["Cookie"], headers["X-CSRF-Token"] = credentials
                if revision is not None:
                    headers["If-Match"] = f'"{revision}"'
                request = urllib.request.Request(
                    base + path, data=None if data is None else json.dumps(data).encode(), headers=headers)
                with urllib.request.urlopen(request, timeout=10) as response:
                    return json.loads(response.read())

            def login(username):  # type: ignore[no-untyped-def]
                request = urllib.request.Request(
                    base + "/api/auth/login", data=json.dumps({"username": username, "password": "http-test-password"}).encode(),
                    headers={"Content-Type": "application/json", "Origin": base}, method="POST")
                with urllib.request.urlopen(request, timeout=10) as response:
                    cookie = "; ".join(value.split(";", 1)[0] for value in response.headers.get_all("Set-Cookie"))
                    return cookie, next(value.split("=", 1)[1] for value in cookie.split("; ") if value.startswith("__Host-eos_csrf="))

            def status(*args, **kwargs) -> int:  # type: ignore[no-untyped-def]
                with self.assertRaises(urllib.error.HTTPError) as failure:
                    call(*args, **kwargs)
                return failure.exception.code

            try:
                admin, reader = login("admin"), login("reader")
                self.assertEqual(401, status("/api/attention"))
                snapshot = call("/api/attention", credentials=reader)
                self.assertEqual((0, "hold"), (snapshot["revision"], snapshot["decisions"][0]["outcome"]))
                changed = {**snapshot["settings"], "daily_limit": 5}
                self.assertEqual(403, status("/api/attention", changed, reader, 0))
                self.assertEqual(400, status("/api/attention", changed, admin))
                self.assertEqual(400, status("/api/attention", {**changed, "push_score": 5}, admin, 0))
                self.assertEqual(1, call("/api/attention", changed, admin, 0)["revision"])
                self.assertEqual(409, status("/api/attention", changed, admin, 0))
                self.assertEqual(5, call("/api/attention", credentials=reader)["settings"]["daily_limit"])
                self.assertEqual(403, status("/api/news-events/decision/feedback", {"verdict": "push"}, reader))
                for verdict in ("no_push", None, "push"):
                    self.assertTrue(call("/api/news-events/decision/feedback", {"verdict": verdict}, admin)["saved"])
                    self.assertEqual(verdict, call("/api/news-events/decision", credentials=reader)["verdict"])
                for wrong in ({"verdict": "whatever"}, {}, {"verdict": 1}):
                    self.assertEqual(400, status("/api/news-events/decision/feedback", wrong, admin))
                self.assertEqual(400, status("/api/attention?hours=0", credentials=reader))
                self.assertEqual(401, status("/api/ai"))
                ai = call("/api/ai", credentials=reader)
                self.assertEqual(["gpt-image-2", "gpt-6-luna"], sorted((item["model_id"] for item in ai["models"]), key=len, reverse=True))
                self.assertEqual([("latest:luna", "gpt-6-luna")], [(item["value"], item["current"]) for item in ai["families"]])
                self.assertTrue(ai["tasks"]["review"]["default"])
                chosen = {**ai["settings"], "link_events": True, "models": {"link": ["latest:luna"]}}
                self.assertEqual(403, status("/api/ai", chosen, reader, 0))
                self.assertEqual(400, status("/api/ai", {**chosen, "models": {"link": ["gpt-image-2"]}}, admin, 0))
                self.assertEqual(1, call("/api/ai", chosen, admin, 0)["revision"])
                self.assertEqual(409, status("/api/ai", chosen, admin, 0))
                self.assertEqual(["gpt-6-luna"], call("/api/ai", credentials=reader)["tasks"]["link"]["resolved"])
                self.assertEqual(403, status("/api/ai/trial", {"model": "gpt-6-luna"}, reader))
                self.assertEqual(400, status("/api/ai/trial", {"model": "gpt-image-2"}, admin))
                job = call("/api/ai/trial", {"model": "gpt-6-luna"}, admin)["job"]
                self.assertEqual("queued", call(f"/api/jobs/{job['id']}", credentials=admin)["job"]["status"])
                self.assertEqual("ai_refresh", call("/api/ai/refresh", {"now": True}, admin)["job"]["kind"])
                self.assertTrue(call("/api/ai/resume", {"now": True}, admin)["resumed"])
                event = call("/api/news-events?hours=28", credentials=reader)["events"][0]
                self.assertEqual(("should_push", "hold"), (event["insight"]["feedback"], event["insight"]["outcome"]))
            finally:
                server.shutdown()
                thread.join(timeout=10)


if __name__ == "__main__":
    unittest.main()
