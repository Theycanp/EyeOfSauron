"""Dated official announcement indexes using the same bounded transport as RSS."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from .models import Observation
from .rss import FeedError, RssCollector, _safe_link, parse_feed


_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class _AnnouncementLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        # href, title, date inside the link, <time> before it, text after it
        self.links: list[tuple[str, str, str, str, str]] = []
        self.last_time = ""
        self.trailing: list[str] = []
        self.anchor: dict[str, str | None] | None = None
        self.parts: list[str] = []
        self.date = ""
        self.in_time = False
        self.ignored = 0
        self.group_date = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.ignored += 1
        if self.ignored:
            return
        if tag == "a":
            self._close_trailing()
            self.anchor = dict(attrs)
            self.parts = []
            self.date = ""
            marker = re.fullmatch(r"a(20\d{2})(\d{2})(\d{2})", self.anchor.get("name") or "")
            if marker:
                self.group_date = "-".join(marker.groups())
            if "information-item-inner" in (self.anchor.get("class") or "").split():
                self.date = self.group_date
        if tag == "time" and self.anchor is not None:
            self.date = dict(attrs).get("datetime") or ""
            self.in_time = True
        elif tag == "time":
            self.last_time = dict(attrs).get("datetime") or ""

    def handle_data(self, data: str) -> None:
        if self.anchor is not None and not self.in_time and not self.ignored:
            self.parts.append(data)
        elif self.anchor is None and not self.ignored and self.links and sum(map(len, self.trailing)) < 200:
            self.trailing.append(data)

    def _close_trailing(self) -> None:
        if self.links and self.trailing:
            self.links[-1] = (*self.links[-1][:4], " ".join("".join(self.trailing).split())[:200])
        self.trailing = []

    def close(self) -> None:
        super().close()
        self._close_trailing()

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self.ignored = max(0, self.ignored - 1)
        if tag == "time":
            self.in_time = False
        if tag == "a" and self.anchor is not None:
            title = self.anchor.get("title") or " ".join("".join(self.parts).split())
            # The time belongs to the row, which may hold a category link too.
            self.links.append((self.anchor.get("href") or "", _CONTROL_RE.sub(" ", title), self.date, self.last_time, ""))
            self.anchor = None
            self.in_time = False


_TEXT_DATE_RE = re.compile(
    r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})(?:\s*日)?(?:[T\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
_ENGLISH_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(20\d{2})\b")
_MONTHS = {name: index for index, name in enumerate((
    "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"), 1)}
_URL_STAMP_RE = re.compile(r"/(20\d{2})([01]\d)([0-3]\d)([0-2]\d)([0-5]\d)([0-5]\d)\d*(?:[/_.]|$)")


def _publication_date(url: str, explicit: str, timezone: str) -> datetime | None:
    match = re.search(r"(?:/t|/)(20\d{2})(\d{2})(\d{2})[_./]", urlsplit(url).path)
    value = explicit[:10] if explicit else (
        "-".join(match.groups()) if match else ""
    )
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo(timezone))
    except ValueError:
        return None


def _precise_date(url: str, before: str, after: str, timezone: str) -> tuple[datetime, bool] | None:
    """Publication time and whether the page states more than a day.

    Some content systems put the second of publication into the address, some
    print it beside the link; the most exact statement wins.
    """
    zone = ZoneInfo(timezone)
    try:
        stamp = _URL_STAMP_RE.search(urlsplit(url).path)
        if stamp:
            return datetime(*(int(part) for part in stamp.groups()), tzinfo=zone), True  # type: ignore[arg-type,misc]
        if "T" in before:
            exact = datetime.fromisoformat(before.replace("Z", "+00:00"))
            return exact if exact.tzinfo else exact.replace(tzinfo=zone), True
        text = _TEXT_DATE_RE.search(after) or _TEXT_DATE_RE.search(before)
        if text:
            year, month, day, hour, minute, second = text.groups()
            return datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0), tzinfo=zone), hour is not None
        english = _ENGLISH_DATE_RE.search(after)
        if english:
            return datetime(int(english[3]), _MONTHS[english[1]], int(english[2]), tzinfo=zone), False
    except ValueError:
        return None
    return None


class OfficialListCollector(RssCollector):
    """Only retain dated article links in explicitly configured URL prefixes.

    No scripts, pagination or linked pages execute here. Public text enrichment
    remains in the independent content queue; an empty index is an error.
    """
    content_types = frozenset({"text/html", "application/xhtml+xml", "application/json"})

    def parse_payload(self, payload: bytes) -> tuple[Observation, ...]:
        if len(payload) > self.config.max_response_bytes:
            raise FeedError("official index exceeds configured response limit")
        try:
            text = payload.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise FeedError("official index must use UTF-8") from exc
        if self.config.settings.get("index_format") == "govcn_json":
            try:
                rows = json.loads(text)
                if not isinstance(rows, list):
                    raise ValueError("index is not a list")
                links = [(row['URL'], row['TITLE'], row['DOCRELPUBTIME'], "", "") for row in rows]
                if any(not all(isinstance(value, str) for value in row) for row in links):
                    raise ValueError("index fields are not text")
            except (ValueError, KeyError, TypeError) as exc:
                raise FeedError("official JSON index has an invalid shape") from exc
        else:
            parser = _AnnouncementLinks()
            parser.feed(text)
            parser.close()
            links = parser.links
        root = ET.Element("rss")
        channel = ET.SubElement(root, "channel")
        seen: set[str] = set()
        prefixes = self.config.settings.get("article_url_prefixes", [])
        timezone = str(self.config.settings.get("timezone", "UTC"))
        neighbours = self.config.settings.get("index_format") == "html_dated"
        dated: dict[str, bool] = {}
        for href, title, date, before, after in links:
            link = _safe_link(urljoin(str(self.config.url), href), self.config.allowed_hosts)
            if not link or link in seen or len(title.strip()) < 6:
                continue
            prefix = next((prefix for prefix in prefixes if link.startswith(prefix)), None)
            if prefix is None:
                continue
            # Articles carry a number somewhere; sections and categories do not.
            if neighbours and not any(char.isdigit() for char in link[len(prefix):]):
                continue
            exact = _precise_date(link, before, after, timezone) if neighbours else None
            published = exact[0] if exact is not None else _publication_date(link, date, timezone)
            if published is None:
                continue
            seen.add(link)
            dated[link] = exact is None or not exact[1]
            item = ET.SubElement(channel, "item")
            for tag, value in (
                ("title", title[:1000]), ("link", link), ("guid", link),
                ("pubDate", published.isoformat()),
            ):
                ET.SubElement(item, tag).text = value
        if not seen:
            raise FeedError("official index contained no dated article links; check layout and prefixes")
        return tuple(
            replace(item, attributes={**item.attributes, "published_date_only": True}) if dated.get(item.url) else item
            for item in parse_feed(ET.tostring(root, encoding="utf-8"), self.config))
