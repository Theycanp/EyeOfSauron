"""A console server on a free port, with one signed-in session per role."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from argus.admin import ManagedConfigStore, make_handler
from argus.admin_http import ConsoleServer
from argus.auth import AdminAuth
from argus.database import Database

ROLES = ("viewer", "operator", "admin")


class ConsoleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = int(time.time())
        self.database = Database(self.root / "state.db")
        self.addCleanup(self.database.close)
        self.store = ManagedConfigStore(self.root / "managed.json", database=self.database)
        for index, role in enumerate(ROLES, 1):
            self.database.create_admin_user(role, role, "$argon2id$unused", role, "test", self.now)
            self.sign_in(role, index, self.now)
        self.prepare()
        self.database.share_between_threads()
        with patch("argus.auth.PasswordHasher.hash", return_value="$argon2id$unused"):
            handler = self.build_handler()
        self.server = ConsoleServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def prepare(self) -> None:
        """Fill the database before the server starts."""

    def build_handler(self) -> Any:
        return make_handler(self.store, self.database, None)

    def sign_in(self, role: str, user_id: int, now: int) -> None:
        self.database.create_admin_session(
            AdminAuth._digest(f"session-{role}"), AdminAuth._digest(f"csrf-{role}"), user_id, now, self.now + 86400)

    def headers(self, role: str | None) -> dict[str, str]:
        if role is None:
            return {"Origin": self.base}
        return {"Origin": self.base, "X-CSRF-Token": f"csrf-{role}",
                "Cookie": f"__Host-eos_session=session-{role}; __Host-eos_csrf=csrf-{role}"}

    def call(self, path: str, data: Any = None, *, role: str | None = "admin", method: str | None = None,
             revision: int | None = None, headers: dict[str, str] | None = None) -> tuple[int, Any, Any]:
        """Status, decoded answer and headers. A header set to '' is left out."""
        sent = {**self.headers(role), **({"If-Match": f'"{revision}"'} if revision is not None else {}), **(headers or {})}
        request = urllib.request.Request(
            self.base + path, data=None if data is None else json.dumps(data).encode(),
            headers={name: value for name, value in sent.items() if value}, method=method)
        try:
            response = urllib.request.urlopen(request, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            is_json = response.headers["Content-Type"].startswith("application/json")
            return response.status, json.loads(body) if is_json else body, response.headers

    def get(self, path: str, **options: Any) -> Any:
        status, payload, _ = self.call(path, **options)
        self.assertEqual(200, status, payload)
        return payload
