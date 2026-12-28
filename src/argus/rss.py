from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from dataclasses import replace
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from .config import RssSourceConfig
from .content import (
    MAX_DOCUMENT_CHARACTERS,
    ContentDocumentDraft,
    ContentFetchRequest,
    ContentLevel,
    ContentPolicy,
    parse_content_policy,
    plain_text,
    supports_public_document_fetch,
)
from .http_fetch import Fetched, FetchError, fetch_url
from .models import FeedFetchResult, Observation, SourceState
from .source_watch import address_and_title
from .util import truncate


class FeedError(FetchError):
    """A source could not be read; the text is for the log, ``kind`` for the reader's message."""


_XML_ENCODING_RE = re.compile(
    br"^\s*<\?xml[^>]*\bencoding\s*=\s*['\"](?P<encoding>[^'\"]+)['\"]",
    re.IGNORECASE,
)


def _parse_xml(payload: bytes) -> tuple[ET.Element, bool]:
    """Recover only malformed UTF-8 bytes; structural XML errors stay fatal."""
    parser = lambda: ET.XMLParser(target=_NoDoctypeTreeBuilder())
    try:
        return ET.fromstring(payload, parser=parser()), False
    except (ET.ParseError, LookupError, ValueError) as original:
        declaration = _XML_ENCODING_RE.match(payload[:256])
        encoding = declaration.group("encoding").decode("ascii", "ignore").lower() if declaration else "utf-8"
        if encoding.replace("_", "-") not in {"utf-8", "utf8"}:
            # The XML library knows no GB2312, Shift_JIS or EUC-JP; Python does.
            try:
                return ET.fromstring(payload.decode("gb18030" if encoding in {"gb2312", "gbk"} else encoding), parser=parser()), False
            except (ET.ParseError, LookupError, ValueError):
                raise FeedError(f"invalid XML: {original}") from original
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            repaired = payload.decode("utf-8", errors="replace")
            try:
                return ET.fromstring(repaired, parser=parser()), True
            except ET.ParseError:
                pass
        raise FeedError(f"invalid XML: {original}") from original


# RSS 2.0 names pubDate; several official feeds use a namespaced date instead.
_RSS_DATE_TAGS = ("pubDate", "{http://purl.org/dc/elements/1.1/}date", "{http://www.w3.org/2005/Atom}published",
                  "{http://www.w3.org/2005/Atom}updated")


class _NoDoctypeTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise FeedError("feed document types and entity declarations are not allowed")


def _plain_text(value: str | None, limit: int) -> str:
    """One line of readable text: no markup, no script code, no glued words."""
    if not value:
        return ""
    return truncate(plain_text(html.unescape(value)), limit)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip()
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _safe_link(value: str | None, allowed_hosts: tuple[str, ...]) -> str:
    if not value:
        return ""
    try:
        parsed = urlsplit(value.strip())
        parsed.port
    except ValueError:
        return ""
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
            or any(ord(char) < 32 for char in value)):
        return ""
    hostname = parsed.hostname.lower()
    if hostname not in allowed_hosts:
        return ""
    if parsed.scheme == "http":
        return parsed._replace(scheme="https").geturl()
    return value.strip()


def _external_id(guid: str, link: str, title: str) -> str:
    """The publisher's identifier, else the address: a headline may be rewritten."""
    return truncate(guid.strip(), 512) or truncate(link, 512) or address_and_title(link, title)


def _tell_apart(observations: list[Observation]) -> list[Observation]:
    """Entries that all lead to one page need their headline as identity too."""
    shared = {identity for identity, count in Counter(item.external_id for item in observations).items() if count > 1}
    return [replace(item, external_id=address_and_title(item.url, item.title)) if item.external_id in shared and item.external_id == item.url
            else item for item in observations]


def mark_untimed(observations: list[Observation]) -> list[Observation]:
    """Some feeds state a day but stamp every item with one fixed clock time.

    Reading that time literally makes today's announcement look many hours old,
    so it could never interrupt anybody. The collector only marks such items;
    the service knows when each one was first seen.
    """
    timed = [item for item in observations if not item.attributes.get("published_at_inferred")]
    if len(timed) < 5 or len({item.published_at.date() for item in timed}) < 2:
        return observations
    clocks = Counter(item.published_at.time() for item in timed)
    usual, _ = clocks.most_common(1)[0]
    # Summer time moves a fixed local clock by an hour, and one entry in five may
    # carry a real time.
    fixed = sum(count for clock, count in clocks.items() if (clock.minute, clock.second) == (usual.minute, usual.second)
                and abs(clock.hour - usual.hour) in {0, 1, 23})
    if fixed < 0.8 * len(timed) or (len(clocks) > 2 and fixed != len(timed) and len(clocks) > 1 + len(timed) // 5):
        return observations
    return [replace(item, attributes={**item.attributes, "published_date_only": True}) for item in observations]


def _apply_entry_policy(
    observations: list[Observation], source: RssSourceConfig
) -> list[Observation]:
    profile = source.settings.get("entry_filter_profile", "")
    if str(profile).startswith("jma_"):
        # The nationwide weather stream is retired: great earthquakes and tsunami
        # never were in it. Until a configuration drops it, it stays silent.
        return []
    if profile == "gdacs_orange_red":
        # A raised level is new information under the same identifier.
        observations = [replace(item, external_id=f"{item.external_id}:{item.title.split()[0].casefold()}")
                        for item in observations if re.match(r"(?:Orange|Red)\b", item.title)]
    if source.settings.get("notification_eligible", True) is False:
        observations = [
            replace(item, attributes={**item.attributes, "notification_eligible": False})
            for item in observations
        ]
    return observations


def parse_feed(
    payload: bytes,
    source: RssSourceConfig,
    *,
    apply_entry_policy: bool = True,
) -> tuple[Observation, ...]:
    if len(payload) > source.max_response_bytes:
        raise FeedError("feed exceeds the configured response limit")
    root, recovered_invalid_utf8 = _parse_xml(payload)

    observations: list[Observation] = []
    policy = parse_content_policy(source.settings.get("content_policy"))
    content_character_limit = min(MAX_DOCUMENT_CHARACTERS, int(source.settings.get("content_max_characters", MAX_DOCUMENT_CHARACTERS)))
    content_response_limit = int(source.settings.get("content_max_response_bytes", 4 * 1024 * 1024))
    content_timeout = int(source.settings.get("content_timeout_seconds", source.request_timeout_seconds))

    def page_text(full_raw: str | None, link: str, method: str) -> tuple[tuple[ContentDocumentDraft, ...], ContentFetchRequest | None]:
        """The full text a feed brings along, or a request to read the page."""
        if policy is not ContentPolicy.FEED_METADATA_ONLY and full_raw:
            full_text = plain_text(full_raw, limit=content_character_limit)
            if full_text:
                return (ContentDocumentDraft(
                    ContentLevel.FULL_TEXT, method, full_text, canonical_url=link,
                    rights_policy="public_official_document" if policy is ContentPolicy.PUBLIC_DOCUMENT else "source_authorized_feed",
                ),), None
        if policy is ContentPolicy.PUBLIC_DOCUMENT and link and supports_public_document_fetch(link):
            return (), ContentFetchRequest(link, source.allowed_hosts, max_response_bytes=content_response_limit,
                                           timeout_seconds=content_timeout)
        return (), None

    # RSS 1.0 (RDF), used by Japanese ministries, has namespaced sibling items.
    if root.tag == "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}RDF":
        normalized = ET.Element("rss")
        rdf_channel = ET.SubElement(normalized, "channel")
        for entry in root.findall("{http://purl.org/rss/1.0/}item"):
            item = ET.SubElement(rdf_channel, "item")
            for child in entry:
                tag = child.tag.removeprefix("{http://purl.org/rss/1.0/}")
                if tag == "{http://purl.org/dc/elements/1.1/}date":
                    tag = "pubDate"
                ET.SubElement(item, tag).text = child.text
            ET.SubElement(item, "guid").text = entry.get(
                "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about", ""
            )
        root = normalized
    channel = root.find("channel")
    if channel is not None:
        for item in channel.findall("item"):
            title = _plain_text(item.findtext("title"), 1000)
            if not title:
                continue
            summary_raw = item.findtext("description")
            full_raw = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            summary = _plain_text(summary_raw or full_raw, 4000)
            link = _safe_link(item.findtext("link"), source.allowed_hosts)
            documents, content_fetch = page_text(full_raw, link, "rss_content")
            parsed_date = next((parsed for name in _RSS_DATE_TAGS if (parsed := _parse_datetime(item.findtext(name))) is not None), None)
            published_at = parsed_date or datetime.now(UTC)
            guid = item.findtext("guid") or ""
            creator = item.findtext("{http://purl.org/dc/elements/1.1/}creator") or ""
            observations.append(Observation(
                source_id=source.id,
                publisher=source.publisher,
                dedupe_scope=source.dedupe_scope,
                external_id=_external_id(guid, link, title),
                published_at=published_at,
                title=title,
                summary=summary,
                url=link,
                attributes={"section": source.section, "creator": truncate(creator, 500),
                            "published_at_inferred": parsed_date is None},
                importance=source.default_importance,
                region=source.region,
                source_tier=source.source_tier,
                content_documents=documents,
                content_fetch=content_fetch,
            ))
    else:
        namespace = "{http://www.w3.org/2005/Atom}"
        entries = root.findall(f"{namespace}entry")
        for entry in entries:
            title = _plain_text(entry.findtext(f"{namespace}title"), 1000)
            if not title:
                continue
            summary_raw = entry.findtext(f"{namespace}summary")
            full_raw = entry.findtext(f"{namespace}content")
            summary = _plain_text(summary_raw or full_raw, 4000)
            link_value = ""
            for link_node in entry.findall(f"{namespace}link"):
                if link_node.attrib.get("rel", "alternate") == "alternate":
                    link_value = link_node.attrib.get("href", "")
                    break
            link = _safe_link(link_value, source.allowed_hosts)
            documents, content_fetch = page_text(full_raw, link, "atom_content")
            parsed_date = _parse_datetime(
                entry.findtext(f"{namespace}published") or entry.findtext(f"{namespace}updated")
            )
            published_at = parsed_date or datetime.now(UTC)
            guid = entry.findtext(f"{namespace}id") or ""
            observations.append(Observation(
                source_id=source.id,
                publisher=source.publisher,
                dedupe_scope=source.dedupe_scope,
                external_id=_external_id(guid, link, title),
                published_at=published_at,
                title=title,
                summary=summary,
                url=link,
                attributes={"section": source.section, "published_at_inferred": parsed_date is None},
                importance=source.default_importance,
                region=source.region,
                source_tier=source.source_tier,
                content_documents=documents,
                content_fetch=content_fetch,
            ))

    if not observations:
        raise FeedError("feed contained no usable entries")
    if source.settings.get("headline_from_summary") is True:
        if any(not item.summary.strip() for item in observations):
            raise FeedError("headline-from-summary feed has an entry without a summary")
        observations = [replace(item, title=item.summary[:1000], attributes={
            **item.attributes, "feed_title": item.title,
        }) for item in observations]
    if recovered_invalid_utf8:
        observations = [
            replace(
                item,
                attributes={**item.attributes, "feed_recovered_invalid_utf8": True},
            )
            for item in observations
        ]
    observations = mark_untimed(_tell_apart(observations))
    if apply_entry_policy:
        observations = _apply_entry_policy(observations, source)
    observations.sort(key=lambda item: (item.published_at, item.external_id))
    return tuple(observations)


def _newest(observations: tuple[Observation, ...]) -> datetime:
    """Latest stated publication. A page dated next month proves nothing today."""
    now = datetime.now(UTC)
    dates = [item.published_at for item in observations if not item.attributes.get("published_at_inferred")]
    if not dates:
        raise FeedError("feed freshness cannot be verified without publication timestamps")
    return max((date for date in dates if date <= now), default=min(dates))


def _require_fresh(newest: int, limit: int) -> None:
    age = int(datetime.now(UTC).timestamp()) - newest
    if age > limit:
        raise FeedError(f"feed content is stale: newest entry is {age} seconds old (limit {limit} seconds)", kind="stale")


class RssCollector:
    content_types = frozenset({
        "application/rss+xml", "application/atom+xml", "application/xml", "text/xml",
        "application/rdf+xml", "application/xhtml+xml",
    })

    def parse_payload(self, payload: bytes) -> tuple[Observation, ...]:
        return parse_feed(payload, self.config)

    def __init__(self, config: RssSourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self._opener = opener
        self._resolver = resolver

    def _get(self, headers: dict[str, str]) -> Fetched:
        try:
            return fetch_url(
                str(self.config.url), self.config.allowed_hosts, limit=self.config.max_response_bytes,
                timeout=self.config.request_timeout_seconds, headers=headers, content_types=self.content_types,
                opener=self._opener, resolver=self._resolver)
        except FetchError as exc:
            raise FeedError(str(exc), kind=exc.kind, status=exc.status, retryable=exc.retryable) from exc

    def fetch(self, state: SourceState) -> FeedFetchResult:
        max_content_age = int(self.config.settings.get("max_content_age_seconds", 0))
        headers = {"Accept": ", ".join(sorted(self.content_types))}
        # The newest publication time seen so far lets an unchanged answer be
        # trusted without downloading the same document every few minutes.
        newest_seen = int(state.cursor) if state.cursor and state.cursor.isdigit() else None
        conditional = not max_content_age or newest_seen is not None
        if state.etag and conditional:
            headers["If-None-Match"] = state.etag
        if state.last_modified and conditional:
            headers["If-Modified-Since"] = state.last_modified
        answer = self._get(headers)
        if answer.status == 304:
            if max_content_age:
                if newest_seen is None:
                    raise FeedError("feed freshness cannot be verified from HTTP 304")
                _require_fresh(newest_seen, max_content_age)
            return FeedFetchResult(
                observations=(),
                etag=answer.headers.get("ETag") or state.etag,
                last_modified=answer.headers.get("Last-Modified") or state.last_modified,
                not_modified=True,
                cursor=state.cursor,
            )
        filtered = bool(self.config.settings.get("entry_filter_profile", ""))
        observations = (parse_feed(answer.body, self.config, apply_entry_policy=False) if filtered
                        else self.parse_payload(answer.body))
        if max_content_age:
            newest_seen = int(_newest(observations).timestamp())
            _require_fresh(newest_seen, max_content_age)
        if filtered:
            observations = tuple(_apply_entry_policy(list(observations), self.config))
        return FeedFetchResult(
            observations=observations,
            etag=answer.headers.get("ETag"),
            last_modified=answer.headers.get("Last-Modified"),
            cursor=str(newest_seen) if max_content_age and newest_seen is not None else state.cursor,
        )
