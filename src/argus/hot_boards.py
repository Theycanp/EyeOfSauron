"""Public hot lists of social platforms and of what readers open most.

A board says what people are talking about now. It is not a news feed: entries
are phrases without a date, they stay for hours, and most are entertainment.
The collector therefore returns ranked entries; `social_topics` decides which
are matters of public concern. Only lists a platform shows to visitors without
signing in are read. Weibo and Reddit refuse automated readers and are left out.
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import quote, urljoin

from .config import SourceConfig
from .models import FeedFetchResult, HotEntry, SourceState
from .rss import FeedError, _NoRedirect, _parse_xml, _validate_fetch_url
from .util import decode_http_content


MAX_ENTRIES = 50


@dataclass(frozen=True, slots=True)
class BoardFormat:
    region: str
    weight: float
    parse: Callable[[str], Iterable[tuple[str, str, str]]]


def _rows(value: Any, *path: str | int) -> list[Mapping[str, Any]]:
    for step in path:
        try:
            value = value[step]
        except (KeyError, IndexError, TypeError) as exc:
            raise FeedError("hot list has an unexpected shape") from exc
    if not isinstance(value, list):
        raise FeedError("hot list has an unexpected shape")
    return [row for row in value if isinstance(row, Mapping)]


def _data(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise FeedError("hot list is not valid JSON") from exc


# Every parser yields (title, detail, link) in board order.
def _baidu(text: str) -> Iterable[tuple[str, str, str]]:
    match = re.search(r"<!--s-data:(.*?)-->", text, re.DOTALL)
    if match is None:
        raise FeedError("hot list page carries no data block")
    for row in _rows(_data(match.group(1)), "data", "cards", 0, "content"):
        if not row.get("isTop"):  # the pinned first line is editorial
            yield str(row.get("word") or ""), str(row.get("desc") or ""), str(row.get("url") or "")


def _toutiao(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "data"):
        yield str(row.get("Title") or ""), "", str(row.get("Url") or "").split("?")[0]


def _zhihu(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "data"):
        target = row.get("target")
        if isinstance(target, Mapping):
            yield (str(target.get("title") or ""), str(target.get("excerpt") or ""),
                   str(target.get("url") or "").replace("https://api.zhihu.com/questions/", "https://www.zhihu.com/question/"))


def _douyin(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "word_list"):
        word = str(row.get("word") or "")
        yield word, "", f"https://www.douyin.com/search/{quote(word)}"


def _tieba(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "data", "bang_topic", "topic_list"):
        yield str(row.get("topic_name") or ""), str(row.get("topic_desc") or ""), html.unescape(str(row.get("topic_url") or ""))


def _thepaper(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "data", "hotNews"):
        yield str(row.get("name") or ""), "", f"https://www.thepaper.cn/newsDetail_forward_{row.get('contId', '')}"


def _tencent(text: str) -> Iterable[tuple[str, str, str]]:
    # The first ten places are chosen by editors; readers decide the rest.
    rows = [row for row in _rows(_data(text), "idlist", 0, "newslist") if type(row.get("readCount")) is int]
    for row in sorted(rows, key=lambda item: -int(item["readCount"])):
        yield str(row.get("title") or ""), str(row.get("abstract") or ""), str(row.get("url") or "")


def _bluesky(text: str) -> Iterable[tuple[str, str, str]]:
    for row in _rows(_data(text), "topics"):
        yield (str(row.get("displayName") or row.get("topic") or ""), str(row.get("description") or ""),
               urljoin("https://bsky.app/", str(row.get("link") or "")))


def _google_trends(text: str) -> Iterable[tuple[str, str, str]]:
    root, _ = _parse_xml(text.encode("utf-8"))
    space = "{https://trends.google.com/trending/rss}"
    for item in root.iter("item"):
        news = item.find(f"{space}news_item")
        headline = (news.findtext(f"{space}news_item_title") or "") if news is not None else ""
        yield (f"{item.findtext('title') or ''}: {headline}".strip(": "), headline,
               (news.findtext(f"{space}news_item_url") or "") if news is not None else "")


def _rss_rank(text: str) -> Iterable[tuple[str, str, str]]:
    root, _ = _parse_xml(text.encode("utf-8"))
    for item in root.iter("item"):
        yield item.findtext("title") or "", item.findtext("description") or "", item.findtext("link") or ""


BOARD_FORMATS: Mapping[str, BoardFormat] = {
    "baidu": BoardFormat("CN", 1.0, _baidu), "toutiao": BoardFormat("CN", 1.0, _toutiao), "zhihu": BoardFormat("CN", 1.1, _zhihu),
    "douyin": BoardFormat("CN", 0.9, _douyin), "tieba": BoardFormat("CN", 0.6, _tieba), "thepaper": BoardFormat("CN", 0.8, _thepaper),
    "tencent": BoardFormat("CN", 0.8, _tencent), "bluesky": BoardFormat("INTL", 1.0, _bluesky),
    "google_trends": BoardFormat("INTL", 0.8, _google_trends), "rss_rank": BoardFormat("INTL", 1.0, _rss_rank),
}

_TAG_RE = re.compile(r"<[^<>]{1,300}>")


def _clean(value: str, limit: int) -> str:
    value = value[:20 * limit]
    return " ".join(_TAG_RE.sub(" ", html.unescape(value)).split())[:limit]


def parse_board(payload: bytes, board_format: str) -> tuple[HotEntry, ...]:
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FeedError("hot list must use UTF-8") from exc
    entries: list[HotEntry] = []
    seen: set[str] = set()
    for title, detail, url in BOARD_FORMATS[board_format].parse(text):
        name = _clean(title, 200)
        if len(name) < 4 or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        entries.append(HotEntry(len(entries) + 1, name, _clean(detail, 400), url if url.startswith("https://") else ""))
        if len(entries) == MAX_ENTRIES:
            break
    if not entries:
        raise FeedError("hot list is empty; check its layout")
    return tuple(entries)


class HotBoardCollector:
    def __init__(self, config: SourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self.format = str(config.settings.get("board_format", ""))
        if self.format not in BOARD_FORMATS:
            raise ValueError("hot list format is unsupported")
        self._opener = opener or urllib.request.build_opener(_NoRedirect())
        self._resolver = resolver

    def fetch(self, state: SourceState) -> FeedFetchResult:
        url = str(self.config.url)
        if self._resolver is None:
            _validate_fetch_url(url, self.config.allowed_hosts)
        else:
            _validate_fetch_url(url, self.config.allowed_hosts, self._resolver)
        request = urllib.request.Request(url, headers={
            "Accept": "application/json, application/rss+xml, text/html;q=0.8, */*;q=0.5", "Accept-Encoding": "gzip",
            "User-Agent": "Mozilla/5.0 (compatible; EyeOfSauron-Argus/1.0; +https://github.com/Theycanp/EyeOfSauron)",
        })
        try:
            with self._opener.open(request, timeout=self.config.request_timeout_seconds) as response:
                payload = response.read(self.config.max_response_bytes + 1)
                encoding = response.headers.get("Content-Encoding", "")
        except urllib.error.HTTPError as exc:
            raise FeedError(f"hot list returned HTTP {exc.code}") from exc
        except (OSError, TimeoutError) as exc:
            raise FeedError(f"hot list request failed: {type(exc).__name__}") from exc
        if len(payload) > self.config.max_response_bytes:
            raise FeedError("hot list exceeds the configured response limit")
        try:
            payload = decode_http_content(payload, encoding, self.config.max_response_bytes)
        except ValueError as exc:
            raise FeedError("hot list encoding is invalid") from exc
        return FeedFetchResult((), None, None, hot_entries=parse_board(payload, self.format))
