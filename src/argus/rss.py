from __future__ import annotations

import hashlib
import html
import ipaddress
import re
import socket
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import UTC, datetime
from dataclasses import replace
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from .config import RssSourceConfig
from .content import (
    ContentDocumentDraft,
    ContentFetchRequest,
    ContentLevel,
    ContentPolicy,
    parse_content_policy,
    plain_text,
    supports_public_document_fetch,
)
from .models import FeedFetchResult, Observation, SourceState
from .util import decode_http_content, truncate


class FeedError(RuntimeError):
    pass


_XML_ENCODING_RE = re.compile(
    br"^\s*<\?xml[^>]*\bencoding\s*=\s*['\"](?P<encoding>[^'\"]+)['\"]",
    re.IGNORECASE,
)

# JMA's extra feed emits a nationwide stream of local advisories. Keep only
# signals that can plausibly matter beyond Japan; global notification decisions
# still come from USGS and reviewed international news sources.
_JMA_GLOBAL_SIGNIFICANCE = re.compile(
    r"(?:大津波警報|最大震度\s*[７7]|最大震度\s*[６6]強|"
    r"(?:マグニチュード(?:は)?|(?:地震の)?規模(?:は)?[ＭM]?|[ＭM])\s*"
    r"[８９89](?:[\.．][０-９0-9]+)?|"
    r"南海トラフ地震臨時情報[^\n]{0,40}巨大地震警戒)"
)


def _parse_xml(payload: bytes) -> tuple[ET.Element, bool]:
    """Recover only malformed UTF-8 bytes; structural XML errors stay fatal."""
    parser = lambda: ET.XMLParser(target=_NoDoctypeTreeBuilder())
    try:
        return ET.fromstring(payload, parser=parser()), False
    except ET.ParseError as original:
        declaration = _XML_ENCODING_RE.match(payload[:256])
        encoding = declaration.group("encoding").decode("ascii", "ignore").lower() if declaration else "utf-8"
        if encoding.replace("_", "-") not in {"utf-8", "utf8"}:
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


def _decode_transport(payload: bytes, encoding: str, limit: int) -> bytes:
    """Decode a supported HTTP content encoding with a strict output bound."""
    try:
        return decode_http_content(payload, encoding, limit)
    except ValueError as exc:
        raise FeedError(str(exc).replace("content", "feed response")) from exc


# RSS 2.0 names pubDate; several official feeds use a namespaced date instead.
_RSS_DATE_TAGS = ("pubDate", "{http://purl.org/dc/elements/1.1/}date", "{http://www.w3.org/2005/Atom}published",
                  "{http://www.w3.org/2005/Atom}updated")


class _NoDoctypeTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise FeedError("feed document types and entity declarations are not allowed")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return " ".join("".join(self.parts).split())


def _plain_text(value: str | None, limit: int) -> str:
    if not value:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(html.unescape(value))
        parser.close()
        result = parser.text()
    except Exception:
        result = " ".join(value.split())
    return truncate(result, limit)


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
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


def _external_id(guid: str, link: str, title: str, published_at: datetime) -> str:
    if guid.strip():
        return truncate(guid.strip(), 512)
    material = "\x1f".join((link.strip(), " ".join(title.casefold().split())))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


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
    if profile in {"jma_exceptional_hazards", "jma_global_significance"}:
        observations = [
            item for item in observations
            if _JMA_GLOBAL_SIGNIFICANCE.search(f"{item.title}\n{item.summary}")
        ]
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
    content_character_limit = int(source.settings.get("content_max_characters", 100_000))
    content_response_limit = int(source.settings.get("content_max_response_bytes", 4 * 1024 * 1024))
    content_timeout = int(source.settings.get("content_timeout_seconds", source.request_timeout_seconds))

    def content_payloads(
        summary_raw: str | None,
        full_raw: str | None,
        link: str,
        *,
        summary_method: str,
        full_method: str,
    ) -> tuple[tuple[ContentDocumentDraft, ...], ContentFetchRequest | None]:
        documents: list[ContentDocumentDraft] = []
        excerpt = _plain_text(summary_raw or full_raw, 4000)
        if excerpt:
            documents.append(ContentDocumentDraft(
                ContentLevel.EXCERPT,
                summary_method,
                excerpt,
                canonical_url=link,
                rights_policy="source_terms_apply",
            ))
        has_feed_full_text = False
        if policy in {ContentPolicy.FEED_FULL_TEXT, ContentPolicy.PUBLIC_DOCUMENT} and full_raw:
            full_text = plain_text(full_raw, limit=content_character_limit)
            if full_text:
                documents.append(ContentDocumentDraft(
                    ContentLevel.FULL_TEXT,
                    full_method,
                    full_text,
                    canonical_url=link,
                    rights_policy=(
                        "public_official_document"
                        if policy is ContentPolicy.PUBLIC_DOCUMENT
                        else "source_authorized_feed"
                    ),
                ))
                has_feed_full_text = True
        fetch_request = None
        if (
            policy is ContentPolicy.PUBLIC_DOCUMENT
            and link
            and not has_feed_full_text
            and supports_public_document_fetch(link)
        ):
            fetch_request = ContentFetchRequest(
                link,
                source.allowed_hosts,
                max_response_bytes=content_response_limit,
                timeout_seconds=content_timeout,
            )
        return tuple(documents), fetch_request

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
            documents, content_fetch = content_payloads(
                summary_raw,
                full_raw,
                link,
                summary_method="rss_description",
                full_method="rss_content",
            )
            parsed_date = next((parsed for name in _RSS_DATE_TAGS if (parsed := _parse_datetime(item.findtext(name))) is not None), None)
            published_at = parsed_date or datetime.now(UTC)
            guid = item.findtext("guid") or ""
            creator = item.findtext("{http://purl.org/dc/elements/1.1/}creator") or ""
            observations.append(Observation(
                source_id=source.id,
                publisher=source.publisher,
                dedupe_scope=source.dedupe_scope,
                external_id=_external_id(guid, link, title, published_at),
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
            documents, content_fetch = content_payloads(
                summary_raw,
                full_raw,
                link,
                summary_method="atom_summary",
                full_method="atom_content",
            )
            parsed_date = _parse_datetime(
                entry.findtext(f"{namespace}published") or entry.findtext(f"{namespace}updated")
            )
            published_at = parsed_date or datetime.now(UTC)
            guid = entry.findtext(f"{namespace}id") or ""
            observations.append(Observation(
                source_id=source.id,
                publisher=source.publisher,
                dedupe_scope=source.dedupe_scope,
                external_id=_external_id(guid, link, title, published_at),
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
    observations = mark_untimed(observations)
    if apply_entry_policy:
        observations = _apply_entry_policy(observations, source)
    observations.sort(key=lambda item: (item.published_at, item.external_id))
    return tuple(observations)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _validate_fetch_url(
    value: str,
    allowed_hosts: tuple[str, ...],
    resolver: object = socket.getaddrinfo,
) -> None:
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or host not in allowed_hosts
        or parsed.username
        or parsed.password
    ):
        raise FeedError("feed URL is outside the configured HTTPS host allowlist")
    try:
        addresses = resolver(host, parsed.port or 443, type=socket.SOCK_STREAM)  # type: ignore[operator]
    except OSError as exc:
        raise FeedError(f"feed host resolution failed: {type(exc).__name__}") from exc
    if not addresses:
        raise FeedError("feed host resolution returned no addresses")
    for item in addresses:
        address = ipaddress.ip_address(item[4][0])
        if not address.is_global:
            raise FeedError("feed host resolved to a non-public address")


def _require_fresh(newest: int, limit: int) -> None:
    age = int(datetime.now(UTC).timestamp()) - newest
    if age > limit:
        raise FeedError(f"feed content is stale: newest entry is {age} seconds old (limit {limit} seconds)")


class RssCollector:
    content_types = frozenset({
        "application/rss+xml", "application/atom+xml", "application/xml", "text/xml",
        "application/rdf+xml", "application/xhtml+xml",
    })

    def parse_payload(self, payload: bytes) -> tuple[Observation, ...]:
        return parse_feed(payload, self.config)

    def __init__(
        self,
        config: RssSourceConfig,
        opener: object | None = None,
        resolver: object = socket.getaddrinfo,
    ) -> None:
        self.config = config
        self._opener = opener or urllib.request.build_opener(_NoRedirect())
        self._resolver = resolver

    def fetch(self, state: SourceState) -> FeedFetchResult:
        max_content_age = int(self.config.settings.get("max_content_age_seconds", 0))
        headers = {
            "Accept": ", ".join(sorted(self.content_types)),
            # Some official WordPress/CDN deployments reject bare library-style
            # agents even though their public feed is available to browsers.
            # Keep an honest product identity while using the conventional
            # compatible-agent shape expected by those edges.
            "User-Agent": (
                "Mozilla/5.0 (compatible; EyeOfSauron-Argus/1.0; "
                "+https://github.com/Theycanp/EyeOfSauron)"
            ),
        }
        # The newest publication time seen so far lets an unchanged answer be
        # trusted without downloading the same document every few minutes.
        newest_seen = int(state.cursor) if state.cursor and state.cursor.isdigit() else None
        conditional = not max_content_age or newest_seen is not None
        if state.etag and conditional:
            headers["If-None-Match"] = state.etag
        if state.last_modified and conditional:
            headers["If-Modified-Since"] = state.last_modified
        current_url = str(self.config.url)
        response = None
        for _ in range(6):
            _validate_fetch_url(current_url, self.config.allowed_hosts, self._resolver)
            request = urllib.request.Request(current_url, headers=headers, method="GET")
            try:
                response = self._opener.open(
                    request, timeout=self.config.request_timeout_seconds  # type: ignore[attr-defined]
                )
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 304:
                    if max_content_age and newest_seen is None:
                        raise FeedError("feed freshness cannot be verified from HTTP 304") from exc
                    if max_content_age and newest_seen is not None:
                        _require_fresh(newest_seen, max_content_age)
                    return FeedFetchResult(
                        observations=(),
                        etag=exc.headers.get("ETag") or state.etag,
                        last_modified=exc.headers.get("Last-Modified") or state.last_modified,
                        not_modified=True,
                        cursor=state.cursor,
                    )
                if exc.code in {301, 302, 303, 307, 308}:
                    location = exc.headers.get("Location")
                    if not location:
                        raise FeedError("feed redirect omitted Location") from exc
                    current_url = urljoin(current_url, location)
                    continue
                raise FeedError(f"feed returned HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise FeedError(f"feed request failed: {type(exc).__name__}") from exc
        else:
            raise FeedError("feed exceeded the redirect limit")
        if response is None:
            raise FeedError("feed returned no response")

        with response:
            final_url = response.geturl()
            _validate_fetch_url(final_url, self.config.allowed_hosts, self._resolver)
            content_type = response.headers.get_content_type().lower()
            if content_type not in self.content_types:
                raise FeedError(f"unexpected feed content type: {content_type}")
            payload = response.read(self.config.max_response_bytes + 1)
            if len(payload) > self.config.max_response_bytes:
                raise FeedError("feed response exceeded configured size limit")
            payload = _decode_transport(
                payload, response.headers.get("Content-Encoding", ""),
                self.config.max_response_bytes,
            )
            defer_entry_policy = bool(
                self.config.settings.get("entry_filter_profile", "")
            )
            observations = (
                parse_feed(payload, self.config, apply_entry_policy=False)
                if defer_entry_policy
                else self.parse_payload(payload)
            )
            if max_content_age:
                published_dates = [
                    item.published_at for item in observations
                    if not item.attributes.get("published_at_inferred")
                ]
                if not published_dates:
                    raise FeedError("feed freshness cannot be verified without publication timestamps")
                newest_seen = int(max(published_dates).timestamp())
                _require_fresh(newest_seen, max_content_age)
            if defer_entry_policy:
                observations = tuple(
                    _apply_entry_policy(list(observations), self.config)
                )
            return FeedFetchResult(
                observations=observations,
                etag=response.headers.get("ETag"),
                last_modified=response.headers.get("Last-Modified"),
                cursor=str(newest_seen) if max_content_age and newest_seen is not None else state.cursor,
            )
