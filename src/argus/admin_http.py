"""HTTP side of the console: routes, requests, replies, errors, files and threads.

Nothing in here knows what EOS is about. A route states its permission next to
its handler; a path without a route has no handler and therefore no access.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback
import urllib.parse
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable, Iterator, Mapping, Protocol

from . import __version__
from .auth import ROLE_PERMISSIONS, AdminAuth, AuthContext, AuthError, LoginBlockedError, LoginBusyError, client_network
from .events import EventWorkspaceConflict
from .managed_config import AdminError
from .persistence import RevisionConflictError
from .sqlite_ai import AiSettingsConflict
from .sqlite_attention import AttentionConflict
from .util import sanitize_error


LOGGER = logging.getLogger("argus.admin")
MAX_BODY = 256 * 1024
MAX_ID = 2**63 - 1
PUBLIC = "public"
PERMISSIONS = ROLE_PERMISSIONS["admin"] | {PUBLIC}
SAFE_METHODS = frozenset({"GET", "HEAD"})
WEB_ROOT = Path(__file__).with_name("admin_web")
CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
    "img-src 'self' data: https://tile.openstreetmap.org; "
    "font-src 'self'; form-action 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; manifest-src 'self'"
)
_CHINESE = re.compile(r"[\u4e00-\u9fff]")
# The log is no place for a one-time reminder key or for coordinates.
_PRIVATE_URL = re.compile(r"(/api/reminders/(?:ack|snooze)/)[^\s?]+|\?\S*")


class HttpError(Exception):
    """An answer other than success, raised from any depth of a handler."""

    def __init__(self, status: int, message: str, code: str, *, headers: tuple[tuple[str, str], ...] = (),
                 **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, "code": code, **extra}
        self.headers = headers


def not_found(message: str = "没有找到。") -> HttpError:
    return HttpError(404, message, "not_found")


def bad_query(message: str = "查询条件不正确。") -> HttpError:
    return HttpError(400, message, "invalid_query")


@dataclass(frozen=True, slots=True)
class Reply:
    payload: Any = None
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()
    content: bytes | None = None
    content_type: str = "application/json; charset=utf-8"

    def body(self) -> bytes:
        if self.content is not None:
            return self.content
        return json.dumps(self.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(slots=True)
class Request:
    method: str
    path: str
    query: Mapping[str, list[str]]
    headers: Any
    raw: bytes
    address: str
    now: int
    params: Mapping[str, str] = field(default_factory=dict)
    auth: AuthContext | None = None

    @property
    def network(self) -> str:
        return client_network(self.address)

    @property
    def actor(self) -> str:
        return self.auth.username if self.auth is not None else "anonymous"

    def body(self) -> Mapping[str, Any]:
        if not 0 < len(self.raw) <= MAX_BODY:
            raise AdminError("提交的内容是空的或者太大。")
        try:
            data = json.loads(self.raw)
        except ValueError as exc:
            raise AdminError("提交的内容不是有效的 JSON。") from exc
        if not isinstance(data, Mapping):
            raise AdminError("提交的内容必须是一个对象。")
        return data

    def revision(self) -> int:
        """The revision the change was made on; without it a stale form would overwrite a newer one."""
        value = self.headers.get("If-Match", "").strip().strip('"')
        if not re.fullmatch(r"[0-9]{1,18}", value):
            raise AdminError("缺少当前设置的版本号（If-Match），请刷新后再试。")
        return int(value)

    def text(self, name: str, default: str = "") -> str:
        return self.query.get(name, [default])[0]

    def number(self, name: str, default: int, low: int, high: int) -> int:
        value = self.text(name, str(default))
        if not re.fullmatch(r"[0-9]{1,19}", value) or not low <= int(value) <= high:
            raise bad_query(f"{name} 必须是 {low} 到 {high} 之间的整数。")
        return int(value)

    def identifier(self, name: str) -> int:
        """A row number out of the path."""
        value = self.params[name]
        if not re.fullmatch(r"[0-9]{1,19}", value) or not 1 <= int(value) <= MAX_ID:
            raise bad_query("编号不正确。")
        return int(value)


Handler = Callable[[Any, Request], Reply]


@dataclass(frozen=True, slots=True)
class Route:
    method: str
    pattern: str
    permission: str
    handler: Handler
    # Only for requests that carry their own one-time key and come from
    # outside a browser. Everything else that writes must prove its origin.
    keyed: bool = False

    @property
    def expression(self) -> re.Pattern[str]:
        parts = re.split(r"\{([a-z_]+)\}", self.pattern)
        return re.compile("".join(
            f"(?P<{part}>[^/]+)" if index % 2 else re.escape(part) for index, part in enumerate(parts)))


class RouteTable:
    """Collects routes through a decorator and finds the one for a request."""

    def __init__(self) -> None:
        self.routes: list[Route] = []

    def __call__(self, method: str, pattern: str, permission: str, *, keyed: bool = False) -> Callable[[Handler], Handler]:
        def register(handler: Handler) -> Handler:
            self.routes.append(Route(method, pattern, permission, handler, keyed))
            return handler
        return register


class Router:
    def __init__(self, routes: Iterable[Route]) -> None:
        self.routes = tuple(routes)
        self._fixed: dict[tuple[str, str], Route] = {}
        self._patterns: list[tuple[Route, re.Pattern[str]]] = []
        seen: set[tuple[str, str]] = set()
        for route in self.routes:
            shape = (route.method, re.sub(r"\{[a-z_]+\}", "{}", route.pattern))
            if route.permission not in PERMISSIONS or route.method not in {"GET", "POST", "DELETE"} or shape in seen:
                raise ValueError(f"route is invalid or defined twice: {route.method} {route.pattern}")
            if route.keyed and route.permission != PUBLIC:
                raise ValueError("a route with its own key has no signed-in user")
            seen.add(shape)
            if "{" in route.pattern:
                self._patterns.append((route, route.expression))
            else:
                self._fixed[route.method, route.pattern] = route
        # A fixed segment beats a placeholder at the same place.
        self._patterns.sort(key=lambda item: [part.startswith("{") for part in item[0].pattern.split("/")])

    def find(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None:
        method = "GET" if method == "HEAD" else method
        fixed = self._fixed.get((method, path))
        if fixed is not None:
            return fixed, {}
        for route, expression in self._patterns:
            if route.method == method and (match := expression.fullmatch(path)) is not None:
                return route, {name: urllib.parse.unquote(value) for name, value in match.groupdict().items()}
        return None


class DatabaseGate:
    """One caller at a time on the console's single SQLite connection.

    ``released`` hands the turn to others while a handler waits for the
    network or for a password hash.
    """

    WAIT_SECONDS = 15.0

    def __init__(self, database: Any) -> None:
        self._database = database
        self._lock = threading.Lock()

    def __enter__(self) -> None:
        if not self._lock.acquire(timeout=self.WAIT_SECONDS):
            raise sqlite3.OperationalError("database is locked by another console request")

    def __exit__(self, *_: object) -> None:
        try:
            # A failed commit leaves its transaction open; the next request
            # must not continue inside it.
            if self._database.connection.in_transaction:
                self._database.connection.rollback()
        finally:
            self._lock.release()

    @contextmanager
    def released(self) -> Iterator[None]:
        self.__exit__()
        try:
            yield
        finally:
            self._lock.acquire()  # without a limit: the caller releases it in any case


class RateLimit:
    """A bounded in-memory window per caller."""

    def __init__(self, limit: int, seconds: int, *, callers: int = 1024) -> None:
        self.limit = limit
        self.seconds = seconds
        self.callers = callers
        self._times: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, caller: str) -> None:
        now = time.monotonic()
        with self._lock:
            times = self._times.setdefault(caller, deque())
            self._times.move_to_end(caller)
            while times and times[0] <= now - self.seconds:
                times.popleft()
            if len(times) >= self.limit:
                raise HttpError(429, "请求太频繁，请稍后再试。", "rate_limited", headers=(("Retry-After", str(self.seconds)),))
            times.append(now)
            while len(self._times) > self.callers:
                self._times.popitem(last=False)


def static_file(path: str) -> Path | None:
    """The built file for an address, or the page itself for an address inside the page."""
    if path.startswith("/api/") or path in {"/api", "/metrics"}:
        return None
    relative = urllib.parse.unquote(path).lstrip("/")
    if relative == "favicon.ico":
        relative = "favicon.svg"
    if "." not in relative.rsplit("/", 1)[-1]:
        relative = "index.html"
    if relative.startswith("."):
        return None
    try:
        candidate = (WEB_ROOT / relative).resolve()
        return candidate if candidate.is_relative_to(WEB_ROOT.resolve()) and candidate.is_file() else None
    except (OSError, ValueError):  # a name too long for the file system, or a zero byte
        return None


def file_reply(path: Path) -> Reply:
    hashed = path.parent.name == "assets"
    return Reply(
        content=path.read_bytes(),
        content_type=CONTENT_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        headers=(
            ("Cache-Control", "no-store" if path.name == "index.html"
             else "public, max-age=31536000, immutable" if hashed else "public, max-age=3600"),
            ("Referrer-Policy", "strict-origin-when-cross-origin"),
            ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
        ),
    )


def _spoken(exc: Exception, fallback: str) -> dict[str, str]:
    """Chinese for the reader; the technical wording goes beside it."""
    text = str(exc.args[0]) if isinstance(exc, KeyError) and exc.args else str(exc)
    return {"error": text} if _CHINESE.search(text) else {"error": fallback, "detail": sanitize_error(text)}


def _is_busy(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    return code & 0xFF in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} if isinstance(code, int) else "locked" in str(exc)


def failure_reply(exc: Exception, *, writing: bool, request_id: str) -> Reply:
    """The one place that turns an exception into an answer, for every method."""
    if isinstance(exc, HttpError):
        return Reply(exc.payload, exc.status, exc.headers)
    if _is_busy(exc):
        return Reply({"error": "数据库正忙，请过几秒再试。", "code": "busy"}, 503, (("Retry-After", "5"),))
    if isinstance(exc, LoginBusyError):
        return Reply({"error": str(exc), "code": "busy"}, 503, (("Retry-After", "5"),))
    if isinstance(exc, LoginBlockedError):
        return Reply({"error": str(exc), "code": "login_blocked"}, 429, (("Retry-After", str(exc.retry_after)),))
    if isinstance(exc, EventWorkspaceConflict):
        return Reply({**_spoken(exc, "这个事件刚刚有变化，请刷新后再试。"), "code": "event_revision_conflict"}, 409)
    if isinstance(exc, (RevisionConflictError, AttentionConflict, AiSettingsConflict)):
        return Reply({**_spoken(exc, "设置已经在别处改过，请刷新后再试。"), "code": "revision_conflict"}, 409)
    if isinstance(exc, TimeoutError):
        return Reply({"error": "请求没有传完就超时了。", "code": "request_timeout"}, 408)
    # Validation speaks through these types. When nothing was submitted there
    # is nothing to validate, and they mean a fault on this side.
    if isinstance(exc, (AdminError, AuthError)) or writing and isinstance(exc, (KeyError, ValueError, TypeError, OverflowError)):
        return Reply({**_spoken(exc, "内容没有通过检查，没有保存。"), "code": "invalid_request"}, 400)
    place = next((f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(traceback.extract_tb(exc.__traceback__))
                  if "argus" in frame.filename), "?")
    LOGGER.error("admin_request_failed request_id=%s error_type=%s at=%s error=%s",
                 request_id, type(exc).__name__, place, sanitize_error(exc))
    return Reply({"error": f"服务器出错了，请稍后再试。（编号 {request_id}）", "code": "internal_error", "request_id": request_id}, 500)


class ConsoleServer(ThreadingMixIn, HTTPServer):
    """A few threads: enough that one slow lookup or login does not hold up the page.

    When all are taken new connections wait in the listen queue, which is long
    enough that the proxy does not give up on them.
    """

    request_queue_size = 64
    workers = 8

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._free = threading.BoundedSemaphore(self.workers)
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        self._free.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._free.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        kind, error, _ = sys.exc_info()
        lost = kind is not None and issubclass(kind, (ConnectionError, TimeoutError))
        LOGGER.log(logging.INFO if lost else logging.ERROR, "admin_connection_failed remote=%s error_type=%s error=%s",
                   client_address[0], getattr(kind, "__name__", "?"), sanitize_error(str(error)))


class Console(Protocol):
    """What the HTTP side needs from the application; handlers get the same object."""

    auth: AdminAuth
    gate: DatabaseGate


def build_handler(console: Console, router: Router) -> type[BaseHTTPRequestHandler]:
    class ConsoleHandler(BaseHTTPRequestHandler):
        server_version = f"ArgusAdmin/{__version__}"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15.0)
            self.request_id = secrets.token_hex(8)

        def log_message(self, format: str, *args: object) -> None:
            LOGGER.info("admin_http request_id=%s remote=%s message=%s", self.request_id, self.client_address[0],
                        sanitize_error(_PRIVATE_URL.sub(lambda match: f"{match[1] or ''}…", format % args)))

        def do_GET(self) -> None:  # noqa: N802
            self._serve()

        do_HEAD = do_POST = do_DELETE = do_GET  # noqa: N815

        def _serve(self) -> None:
            writing = self.command not in SAFE_METHODS
            try:
                reply = self._answer()
                body = reply.body()
            except Exception as exc:
                reply = failure_reply(exc, writing=writing, request_id=self.request_id)
                body = reply.body()
            headers = {"Content-Type": reply.content_type, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                       "X-Content-Type-Options": "nosniff", "X-Request-ID": self.request_id}
            try:
                self.send_response(reply.status)
                for name, value in reply.headers:
                    if name in headers:
                        headers[name] = value
                    else:
                        self.send_header(name, value)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                self.close_connection = True  # the reader went away

        def _answer(self) -> Reply:
            parsed = urllib.parse.urlsplit(self.path)
            if self.command in SAFE_METHODS and (page := static_file(parsed.path)) is not None:
                return file_reply(page)
            direct = self.client_address[0] in {"127.0.0.1", "::1"}
            proxied = self.headers.get("X-Real-IP", "").strip()
            request = Request(
                self.command, parsed.path, urllib.parse.parse_qs(parsed.query), self.headers, self._read_body(),
                proxied if direct and proxied else self.client_address[0], int(time.time()))
            route, request.params = router.find(self.command, parsed.path) or (None, {})
            with console.gate:
                if route is None or route.permission != PUBLIC:
                    request.auth = console.auth.authenticate(
                        request.headers, now=request.now, allow_emergency=direct and not proxied)
                    if request.auth is None:
                        raise HttpError(401, "请先登录。", "forbidden")
                    if route is None:
                        raise not_found()
                    if not request.auth.allows(route.permission):
                        raise HttpError(403, "当前账户没有这个权限。", "forbidden")
                if self.command not in SAFE_METHODS and not route.keyed:
                    if request.auth is None or not request.auth.emergency:
                        self._require_same_origin()
                    if request.auth is not None and not console.auth.validate_csrf(request.auth, request.headers):
                        raise HttpError(403, "页面已过期，请刷新后再试。", "csrf_failed")
                return route.handler(console, request)

        def _read_body(self) -> bytes:
            if self.command in SAFE_METHODS:
                return b""
            length = self.headers.get("Content-Length", "0").strip()
            if not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > MAX_BODY:
                self.close_connection = True
                raise AdminError("提交的内容是空的或者太大。")
            return self.rfile.read(int(length))

        def _require_same_origin(self) -> None:
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "").strip().lower()
            forwarded = self.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip()
            scheme = forwarded if forwarded in {"http", "https"} else "http"
            if not host or origin.lower().rstrip("/") != f"{scheme}://{host}":
                raise HttpError(403, "请求不是从这个页面发出的。", "origin_failed")

    return ConsoleHandler
