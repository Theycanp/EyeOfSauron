"""The one way to the outside ends in time and goes only where it may."""

from __future__ import annotations

import gzip
import io
import threading
import time
import unittest
import urllib.error
from email.message import Message
from typing import Any
from unittest.mock import Mock, patch

from argus import http_fetch
from argus.http_fetch import FetchError, fetch_url

HOSTS = ("official.example", "www.official.example")
PUBLIC = [(2, 1, 6, "", ("93.184.216.34", 443))]


class Answer(io.BytesIO):
    def __init__(self, body: bytes = b"hello", content_type: str = "text/html", url: str = "https://official.example/a", **headers: str) -> None:
        super().__init__(body)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        for name, value in headers.items():
            self.headers[name.replace("_", "-")] = value
        self.url = url

    def geturl(self) -> str:
        return self.url


def redirect(code: int, location: str) -> urllib.error.HTTPError:
    headers = Message()
    headers["Location"] = location
    return urllib.error.HTTPError("https://official.example/a", code, "", headers, None)


def get(opener: Any, url: str = "https://official.example/a", limit: int = 1000, **options: Any):  # type: ignore[no-untyped-def]
    return fetch_url(url, HOSTS, limit=limit, timeout=5, opener=opener, resolver=lambda *args, **kwargs: PUBLIC, **options)


class FetchTests(unittest.TestCase):
    def test_reads_compressed_pages_under_one_honest_name(self) -> None:
        opener = Mock()
        opener.open.return_value = Answer(gzip.compress(b"x" * 500), Content_Encoding="gzip")
        answer = get(opener)
        self.assertEqual((200, b"x" * 500, "text/html"), (answer.status, answer.body, answer.content_type))
        self.assertLess(answer.downloaded, 100)
        request = opener.open.call_args.args[0]
        self.assertIn("EyeOfSauron", request.get_header("User-agent"))
        self.assertEqual("gzip", request.get_header("Accept-encoding"))

    def test_limits_apply_to_both_sizes_types_and_statuses(self) -> None:
        for response, kind in (
            (Answer(b"x" * 1001), "size_limit"), (Answer(gzip.compress(b"x" * 5000), Content_Encoding="gzip"), "content_encoding"),
            (Answer(content_type="application/zip"), "unsupported_type"), (Answer(url="https://elsewhere.example/"), "url_policy"),
        ):
            opener = Mock()
            opener.open.return_value = response
            with self.subTest(kind=kind), self.assertRaises(FetchError) as raised:
                get(opener, content_types=frozenset({"text/html"}))
            self.assertEqual(kind, raised.exception.kind)
        for code, retryable in ((403, False), (404, False), (429, True), (503, True)):
            opener = Mock()
            opener.open.side_effect = redirect(code, "")
            with self.subTest(code=code), self.assertRaises(FetchError) as raised:
                get(opener)
            self.assertEqual((f"http_{code}", code, retryable), (raised.exception.kind, raised.exception.status, raised.exception.retryable))

    def test_redirects_stay_inside_the_allowed_hosts(self) -> None:
        opener = Mock()
        opener.open.side_effect = [redirect(301, "https://www.official.example/b"), Answer(url="https://www.official.example/b")]
        self.assertEqual("https://www.official.example/b", get(opener).url)
        for target in ("https://elsewhere.example/", "http://official.example/a", "https://user:secret@official.example/", "https://official.example:bad/"):
            opener = Mock()
            opener.open.side_effect = redirect(302, target)
            with self.subTest(target=target), self.assertRaises(FetchError) as raised:
                get(opener)
            self.assertEqual("url_policy", raised.exception.kind)
            self.assertEqual(1, opener.open.call_count)
        opener = Mock()
        opener.open.side_effect = redirect(302, "https://official.example/a")
        with self.assertRaisesRegex(FetchError, "too many redirects"):
            get(opener)

    def test_private_addresses_are_refused_before_connecting(self) -> None:
        opener = Mock()
        for address in ("127.0.0.1", "10.0.0.8", "169.254.1.1", "::1"):
            with self.subTest(address=address), self.assertRaisesRegex(FetchError, "non-public"):
                fetch_url("https://official.example/", HOSTS, limit=10, timeout=5, opener=opener,
                          resolver=lambda *args, address=address, **kwargs: [(2, 1, 6, "", (address, 443))])
        opener.open.assert_not_called()

    def test_a_dripping_server_is_cut_off(self) -> None:
        clock = [0.0]

        class Drip(Answer):
            def read1(self, size: int = -1) -> bytes:
                clock[0] += 3
                return b"x"

        opener = Mock()
        opener.open.return_value = Drip()
        with patch("argus.http_fetch.time.monotonic", side_effect=lambda: clock[0]), self.assertRaises(FetchError) as raised:
            get(opener)
        self.assertEqual("timed_out", raised.exception.kind)
        self.assertLessEqual(clock[0], 13)

    def test_a_truncated_answer_is_an_error(self) -> None:
        class Short(Answer):
            length = 5

        opener = Mock()
        opener.open.return_value = Short()
        with self.assertRaises(FetchError) as raised:
            get(opener)
        self.assertEqual("connection", raised.exception.kind)


class OwnLineTests(unittest.TestCase):
    """The real connection path, with only the system calls replaced."""

    def setUp(self) -> None:
        for name, value in (("_LINE", http_fetch._Line()), ("_NAMES", http_fetch._Names())):
            replacement = patch.object(http_fetch, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def attempt(self, host: str = "official.example", timeout: float = 0.3) -> FetchError:
        with self.assertRaises(FetchError) as raised:
            fetch_url(f"https://{host}/", (host,), limit=10, timeout=timeout)
        return raised.exception

    def test_a_name_lookup_that_hangs_costs_one_deadline_and_no_retry(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        with patch("argus.http_fetch.socket.getaddrinfo", side_effect=lambda *args, **kwargs: release.wait(20)) as lookup:
            started = time.monotonic()
            kinds = [self.attempt().kind for _ in range(3)]
            self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(["dns"] * 3, kinds)
        self.assertEqual(1, lookup.call_count)

    def test_connects_to_the_checked_address_not_to_the_name(self) -> None:
        with patch("argus.http_fetch.socket.getaddrinfo", return_value=PUBLIC), \
                patch("argus.http_fetch.socket.create_connection", side_effect=ConnectionRefusedError) as connect:
            self.assertEqual("connection", self.attempt().kind)
            # A refusal may be momentary, so the next attempt really asks again.
            self.attempt()
        self.assertEqual([("93.184.216.34", 443)] * 2, [call.args[0] for call in connect.call_args_list])

    def test_a_dead_line_is_probed_and_not_hammered(self) -> None:
        clock = [1000.0]
        line = http_fetch._Line(lambda: clock[0])
        error = FetchError("x", kind="dns")
        for index in range(10):
            line.failed(f"h{index}", error, 1)
        line.admit("other")  # an answer came only just before
        clock[0] += 200
        line.admit("probe")
        with self.assertRaises(FetchError) as raised:
            line.admit("next")
        self.assertEqual("offline", raised.exception.kind)
        clock[0] += 11
        line.admit("probe")
        line.answered()
        line.admit("next")


if __name__ == "__main__":
    unittest.main()
