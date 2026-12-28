"""One bounded way to read a public HTTPS address.

Feeds, official lists, hot lists, quotes and article pages all pass through
``fetch_url``. It ends in time whatever the other side does: name lookups run
beside the caller, because the system resolver knows no deadline and once held
every source for eight minutes. It connects only to the addresses it checked,
follows redirects inside the allowed hosts, and says who is asking.
"""

from __future__ import annotations

import contextlib
import functools
import http.client
import ipaddress
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import Message
from typing import Any
from urllib.parse import urljoin, urlsplit

from .util import decode_http_content


# Some publishers refuse bare library names although their feed is public. The
# usual shape with an honest name and address is accepted by most of them.
IDENTITY = "Mozilla/5.0 (compatible; EyeOfSauron-Argus/1.0; +https://github.com/Theycanp/EyeOfSauron)"

LOOKUP_SECONDS = 8.0
MAX_REDIRECTS = 5
# A host that just failed slowly is not asked again by the retries that follow.
REST_SECONDS = 30.0
# So many different hosts out of reach, and none in reach for two minutes: the
# line is down. One probe at a time is enough to notice when it is back.
LINE_DOWN_HOSTS = 8
LINE_DOWN_AFTER = 120.0
PROBE_SECONDS = 10.0

Resolver = Callable[..., Any]


class FetchError(RuntimeError):
    """``kind`` names the cause for programs, ``status`` the HTTP answer if any."""

    def __init__(self, message: str, *, kind: str = "format", status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class Fetched:
    url: str
    status: int
    headers: Message
    body: bytes
    downloaded: int = 0

    @property
    def content_type(self) -> str:
        return self.headers.get_content_type().lower()


class _Line:
    """What the last attempts said about each host and about our own connection."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._resting: dict[str, tuple[float, FetchError]] = {}
        self._unreachable: set[str] = set()
        self._last_answer = clock()
        self._last_probe = 0.0

    def admit(self, host: str) -> None:
        with self._lock:
            now = self._clock()
            until, error = self._resting.get(host, (0.0, None))
            if error is not None and until > now:
                raise FetchError(str(error), kind=error.kind, retryable=True)
            self._resting.pop(host, None)
            if len(self._unreachable) >= LINE_DOWN_HOSTS and now - self._last_answer > LINE_DOWN_AFTER:
                if now - self._last_probe < PROBE_SECONDS:
                    raise FetchError("no host has been reachable for a while", kind="offline", retryable=True)
                self._last_probe = now

    def answered(self) -> None:
        with self._lock:
            self._last_answer = self._clock()
            self._unreachable.clear()

    def failed(self, host: str, error: FetchError, seconds: float) -> None:
        """A refused or reset connection may be retried at once, a silent one not."""
        with self._lock:
            self._unreachable.add(host)
            if error.kind == "dns" or seconds >= LOOKUP_SECONDS:
                self._resting[host] = (self._clock() + REST_SECONDS, error)


class _Names:
    """System name lookups with a deadline; callers for one host share a lookup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[tuple[str, int], tuple[threading.Event, list[Any]]] = {}

    def __call__(self, host: str, port: int, timeout: float) -> list[Any]:
        key = (host, port)
        with self._lock:
            job = self._running.get(key)
            if job is None:
                job = (threading.Event(), [])
                self._running[key] = job
                threading.Thread(target=self._look_up, args=(key, job), name="argus-dns", daemon=True).start()
        done, outcome = job
        if not done.wait(timeout):
            raise TimeoutError("name lookup took too long")
        if isinstance(outcome[0], BaseException):
            raise OSError(str(outcome[0])) from outcome[0]
        return list(outcome[0])

    def _look_up(self, key: tuple[str, int], job: tuple[threading.Event, list[Any]]) -> None:
        try:
            job[1].append(socket.getaddrinfo(key[0], key[1], type=socket.SOCK_STREAM))
        except Exception as exc:
            job[1].append(exc)
        finally:
            with self._lock:
                self._running.pop(key, None)
            job[0].set()


_LINE = _Line()
_NAMES = _Names()


@functools.cache
def _tls() -> ssl.SSLContext:
    return ssl.create_default_context()


class _CheckedConnection(http.client.HTTPSConnection):
    """Connects to the checked addresses instead of asking for the name again."""

    def __init__(self, *args: Any, addresses: tuple[str, ...], opened: Callable[[Any], None], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._addresses = addresses
        self._opened = opened

    def connect(self) -> None:
        failure: OSError | None = None
        for address in self._addresses:
            try:
                plain = socket.create_connection((address, self.port), self.timeout)
            except OSError as exc:
                failure = exc
                continue
            try:
                self.sock = _tls().wrap_socket(plain, server_hostname=self.host)
            except Exception:
                plain.close()
                raise
            self._opened(self.sock)
            return
        raise failure or OSError("no address to connect to")


class _CheckedHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: Any) -> Any:
        # Behind a configured proxy the proxy resolves and connects.
        addresses = getattr(req, "argus_addresses", ())
        if not addresses or getattr(req, "_tunnel_host", None):
            return super().https_open(req)
        return self.do_open(functools.partial(
            _CheckedConnection, addresses=addresses, opened=lambda sock: setattr(req, "argus_socket", sock)), req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


@functools.cache
def _default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect(), _CheckedHandler(context=_tls()))


def _check_url(url: str, allowed_hosts: tuple[str, ...]) -> tuple[str, int]:
    try:
        parsed = urlsplit(url)
        host, port = (parsed.hostname or "").lower(), parsed.port or 443
    except ValueError as exc:
        raise FetchError("address is malformed", kind="url_policy") from exc
    if parsed.scheme != "https" or not host or host not in allowed_hosts or parsed.username or parsed.password:
        raise FetchError("address is outside the configured HTTPS host allowlist", kind="url_policy")
    return host, port


def _check_addresses(rows: Any) -> tuple[str, ...]:
    addresses = tuple(dict.fromkeys(str(row[4][0]) for row in rows))
    if not addresses:
        raise FetchError("host resolution returned no addresses", kind="dns", retryable=True)
    if any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise FetchError("host resolved to a non-public address", kind="url_policy")
    return addresses[:4]


def _read(response: Any, limit: int, deadline: float, connection: Callable[[], Any], timeout: float) -> bytes:
    """At most ``limit`` bytes and never past the deadline, however slowly they drip."""
    read = getattr(response, "read1", response.read)
    parts: list[bytes] = []
    size = 0
    while size <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("response took too long")
        sock = connection()
        if sock is not None:
            with contextlib.suppress(OSError):  # already closed after the last byte
                sock.settimeout(min(timeout, remaining))
        chunk = read(min(65536, limit + 1 - size))
        if not chunk:
            if getattr(response, "length", None):
                raise ConnectionError("response ended early")
            return b"".join(parts)
        parts.append(chunk)
        size += len(chunk)
    raise FetchError("response exceeded the configured size limit", kind="size_limit")


def fetch_url(
    url: str,
    allowed_hosts: tuple[str, ...],
    *,
    limit: int,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    content_types: frozenset[str] | None = None,
    opener: Any = None,
    resolver: Resolver | None = None,
) -> Fetched:
    """Read one address. ``timeout`` bounds each silence; the whole call takes at
    most twice that. A 304 answer comes back with an empty body."""
    hosts = tuple(host.lower() for host in allowed_hosts)
    deadline = time.monotonic() + 2 * timeout
    # Tests supply their own connection; without a resolver it checks its own addresses.
    own_line = opener is None
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        host, port = _check_url(current, hosts)
        request = urllib.request.Request(current, method="GET", headers={
            "User-Agent": IDENTITY, "Accept-Encoding": "gzip", **(headers or {})})
        started = time.monotonic()
        try:
            if own_line:
                _LINE.admit(host)
            if resolver is not None:
                request.argus_addresses = _check_addresses(resolver(host, port, type=socket.SOCK_STREAM))  # type: ignore[attr-defined]
            elif own_line:
                request.argus_addresses = _check_addresses(_NAMES(host, port, min(LOOKUP_SECONDS, timeout)))  # type: ignore[attr-defined]
        except OSError as exc:
            error = FetchError(f"host resolution failed: {type(exc).__name__}", kind="dns", retryable=True)
            if own_line:
                _LINE.failed(host, error, time.monotonic() - started)
            raise error from exc
        remaining = deadline - time.monotonic()
        try:
            if remaining <= 0:
                raise TimeoutError("no time left for the request")
            response = (opener or _default_opener()).open(request, timeout=min(timeout, remaining))
            with response:
                if own_line:
                    _LINE.answered()
                head = getattr(response, "headers", None) or Message()
                final = response.geturl() if hasattr(response, "geturl") else current
                _check_url(final, hosts)
                if content_types is not None and head.get_content_type().lower() not in content_types:
                    raise FetchError(f"unexpected content type: {head.get_content_type().lower()}", kind="unsupported_type")
                raw = _read(response, limit, deadline, lambda: getattr(request, "argus_socket", None), timeout)
        except urllib.error.HTTPError as exc:
            if own_line:
                _LINE.answered()
            exc.close()
            if exc.code == 304:
                return Fetched(current, 304, exc.headers, b"")
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise FetchError("redirect omitted Location", kind="redirect", status=exc.code) from exc
                current = urljoin(current, location)
                continue
            raise FetchError(f"server returned HTTP {exc.code}", kind=f"http_{exc.code}", status=exc.code,
                             retryable=exc.code in {408, 425, 429} or exc.code >= 500) from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            cause = exc.reason if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException) else exc
            timed_out = isinstance(cause, TimeoutError)
            error = FetchError("request timed out" if timed_out else f"request failed: {type(cause).__name__}",
                               kind="timed_out" if timed_out else "connection", retryable=True)
            if own_line:
                _LINE.failed(host, error, time.monotonic() - started)
            raise error from exc
        try:
            body = decode_http_content(raw, head.get("Content-Encoding", ""), limit)
        except ValueError as exc:
            raise FetchError(str(exc), kind="content_encoding") from exc
        return Fetched(final, 200, head, body, len(raw))
    raise FetchError("too many redirects", kind="redirect")
