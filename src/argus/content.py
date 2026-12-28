"""Policy-aware content documents and bounded public-document extraction."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from enum import StrEnum
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Protocol, Sequence
from urllib.parse import urlsplit

from .http_fetch import FetchError, fetch_url


# No reader takes more than the first few thousand characters of a page.
MAX_DOCUMENT_CHARACTERS = 40_000
_METHOD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_BLOCK_TAGS = frozenset({
    "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption",
    "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
    "main", "p", "pre", "section", "table", "td", "th", "tr",
})
_SKIP_TAGS = frozenset({"aside", "canvas", "form", "nav", "noscript", "script", "style", "svg"})
_UNSUPPORTED_DOCUMENT_SUFFIXES = frozenset({
    ".7z", ".avi", ".bmp", ".csv", ".doc", ".docm", ".docx", ".gif", ".jpeg", ".jpg",
    ".mov", ".mp3", ".mp4", ".ods", ".odt", ".png", ".ppt", ".pptm", ".pptx",
    ".rar", ".tar", ".tif", ".tiff", ".wav", ".webp", ".xls", ".xlsb", ".xlsm",
    ".xlsx", ".xml.gz", ".zip",
})


class ContentLevel(StrEnum):
    METADATA = "metadata"
    EXCERPT = "excerpt"
    FULL_TEXT = "full_text"
    DOCUMENT = "document"
    ANALYSIS = "analysis"


class ContentPolicy(StrEnum):
    FEED_METADATA_ONLY = "feed_metadata_and_original_link_only"
    FEED_FULL_TEXT = "feed_full_text_allowed"
    PUBLIC_DOCUMENT = "public_document_full_text"


class ContentFetchError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool, kind: str) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind


@dataclass(frozen=True, slots=True)
class ContentDocumentDraft:
    level: ContentLevel
    source_method: str
    body: str
    media_type: str = "text/plain"
    canonical_url: str = ""
    rights_policy: str = "source_terms_apply"
    language: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not _METHOD_RE.fullmatch(self.source_method):
            raise ValueError("content source method is invalid")
        if len(self.body) > MAX_DOCUMENT_CHARACTERS:
            raise ValueError("content document exceeds the character limit")
        if not self.media_type or len(self.media_type) > 128:
            raise ValueError("content media type is invalid")
        if self.canonical_url:
            parsed = urlsplit(self.canonical_url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("content canonical URL must be an HTTPS URL without credentials")
        if len(self.rights_policy) > 128 or len(self.language) > 32:
            raise ValueError("content document metadata is invalid")
        try:
            encoded = json.dumps(dict(self.metadata), ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ValueError("content metadata must be JSON serializable") from exc
        if len(encoded) > 16_384:
            raise ValueError("content metadata exceeds the size limit")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ContentFetchRequest:
    url: str
    allowed_hosts: tuple[str, ...]
    max_response_bytes: int = 4 * 1024 * 1024
    timeout_seconds: int = 20

    def __post_init__(self) -> None:
        parsed = urlsplit(self.url)
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username
            or parsed.password
            or host not in self.allowed_hosts
        ):
            raise ValueError("content fetch URL is outside the HTTPS host allowlist")
        if not 1024 <= self.max_response_bytes <= 10 * 1024 * 1024:
            raise ValueError("content response limit is invalid")
        if not 1 <= self.timeout_seconds <= 120:
            raise ValueError("content fetch timeout is invalid")


@dataclass(frozen=True, slots=True)
class ContentFetchWorkItem:
    id: int
    observation_id: int
    request: ContentFetchRequest
    lease_token: str
    attempts: int


class ContentAdministrationRepository(Protocol):
    def list_content_fetch_jobs(self, source_id: str, *, limit: int = 100) -> list[dict[str, Any]]: ...
    def retry_content_parser_jobs(self, ids: Sequence[int], *, reason: str, actor: str, now: int) -> int: ...


def content_host_backoff_seconds(failure_kind: str) -> int:
    """Bound a host pause after access/rate/network failures, never parser failures."""
    if failure_kind == "http_403":
        return 3600
    if failure_kind == "http_429":
        return 900
    if failure_kind in {"http_408", "http_425", "dns", "timed_out", "connection", "offline"}:
        return 120
    if re.fullmatch(r"http_5\d\d", failure_kind):
        return 120
    return 0


def content_fetch_host(url: str) -> str:
    """Invalid persisted requests must reach job validation, not stop the worker."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def content_availability(
    documents: list[dict[str, Any]], fetch: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Keep the saved evidence level independent from the enrichment outcome."""
    levels = {str(document["level"]) for document in documents if document.get("body", "").strip()}
    level = next((value for value in ("document", "full_text", "excerpt", "metadata") if value in levels), "metadata")
    outcome = "not_requested"
    if fetch:
        status = fetch["status"]
        kind = str(fetch.get("failure_kind") or "")
        outcome = {
            "completed": "available", "leased": "fetching", "retry": "retrying",
            "pending": "deferred" if kind == "host_backoff" else "queued",
        }.get(str(status), "unavailable")
        if status == "dead":
            if kind in {"http_401", "http_403"}:
                outcome = "blocked"
            elif kind in {"empty_content", "invalid_pdf", "placeholder"}:
                outcome = "parser_failed"
            elif kind in {"unsupported_type", "unsupported_pdf"}:
                outcome = "unsupported"
    return {"level": level, "fetch_outcome": outcome, "has_full_text": bool(levels & {"full_text", "document"})}


def public_document_url(url: str) -> str:
    """Use only the Commission's documented public print route for its SPA pages."""
    parsed = urlsplit(url)
    if parsed.netloc.lower() != "ec.europa.eu" or parsed.query or parsed.fragment:
        return url
    match = re.fullmatch(
        r"/commission/presscorner/detail/([a-z]{2})/([a-z]+_\d{2}_\d+)", parsed.path
    )
    if parsed.scheme != "https" or match is None:
        return url
    language, reference = match.groups()
    return (
        f"https://ec.europa.eu/commission/presscorner/api/files/document/print/"
        f"{language}/{reference}/{reference.upper()}_{language.upper()}.pdf"
    )


def parse_content_policy(value: object) -> ContentPolicy:
    try:
        return ContentPolicy(str(value or ContentPolicy.FEED_METADATA_ONLY))
    except ValueError as exc:
        raise ValueError("content policy is invalid") from exc


def supports_public_document_fetch(url: str) -> bool:
    """Reject links that the bounded text/PDF extractor cannot consume."""
    parsed = urlsplit(url)
    path = parsed.path.casefold().rstrip("/")
    # Earthquake pages are empty shells around a script (61 of 61 stored the same
    # notice), and the Commission prints no fact sheets (41 of 41 were missing).
    if parsed.hostname == "earthquake.usgs.gov" or (
            parsed.hostname == "ec.europa.eu" and re.search(r"/presscorner/detail/[a-z]{2}/fs_", path)):
        return False
    return not any(path.endswith(suffix) for suffix in _UNSUPPORTED_DOCUMENT_SUFFIXES)


def plain_text(value: str, *, limit: int = MAX_DOCUMENT_CHARACTERS) -> str:
    """Convert bounded HTML-ish input to readable, paragraph-preserving text."""
    parser = _ReadableHtmlParser()
    try:
        parser.feed(value)
        parser.close()
        result = parser.text()
    except Exception:
        result = _normalize_lines(value)
    return result[:limit].rstrip()


class _ReadableHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._article_depth = 0
        self._main_depth = 0
        self._body_depth = 0
        self._all: list[str] = []
        self._main: list[str] = []
        self._article: list[str] = []

    def _append(self, value: str) -> None:
        self._all.append(value)
        if self._main_depth:
            self._main.append(value)
        if self._article_depth:
            self._article.append(value)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "body":
            self._body_depth += 1
        if tag == "main":
            self._main_depth += 1
        if tag == "article":
            self._article_depth += 1
        if tag in _BLOCK_TAGS:
            self._append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self._skip_depth and tag.lower() in _BLOCK_TAGS:
            self._append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_depth:
            if tag in _SKIP_TAGS:
                self._skip_depth -= 1
            return
        if tag in _BLOCK_TAGS:
            self._append("\n")
        if tag == "article" and self._article_depth:
            self._article_depth -= 1
        if tag == "main" and self._main_depth:
            self._main_depth -= 1
        if tag == "body" and self._body_depth:
            self._body_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._append(data)

    def text(self) -> str:
        article = _normalize_lines("".join(self._article))
        main = _normalize_lines("".join(self._main))
        body = _normalize_lines("".join(self._all))
        if len(article) >= 160:
            return article
        if len(main) >= 160:
            return main
        return body


def _normalize_lines(value: str) -> str:
    paragraphs: list[str] = []
    for raw in value.replace("\r", "\n").split("\n"):
        line = " ".join(raw.split())
        if line:
            paragraphs.append(line)
    return "\n\n".join(paragraphs)


def _decode_text(payload: bytes, charset: str | None) -> str:
    for encoding in (charset, "utf-8", "utf-8-sig", "gb18030", "latin-1"):
        if not encoding:
            continue
        try:
            return payload.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return payload.decode("utf-8", errors="replace")


def _default_pdf_extractor(payload: bytes, timeout_seconds: int) -> str:
    pdftotext = Path("/usr/bin/pdftotext")
    prlimit = Path("/usr/bin/prlimit")
    if not pdftotext.is_file() or not prlimit.is_file():
        raise ContentFetchError(
            "PDF text extraction is unavailable", retryable=False, kind="unsupported_pdf"
        )
    with tempfile.TemporaryDirectory(prefix="argus-pdf-") as directory:
        source = Path(directory) / "document.pdf"
        output = Path(directory) / "document.txt"
        source.write_bytes(payload)
        try:
            completed = subprocess.run(
                [
                    str(prlimit), "--as=268435456", "--cpu=15", "--fsize=1048576", "--",
                    str(pdftotext), "-q", "-nopgbrk", str(source), str(output),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=min(timeout_seconds, 30),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ContentFetchError(
                "PDF text extraction timed out", retryable=True, kind="pdf_timeout"
            ) from exc
        if completed.returncode != 0 or not output.is_file():
            raise ContentFetchError(
                "PDF text extraction failed", retryable=False, kind="invalid_pdf"
            )
        return plain_text(output.read_text(encoding="utf-8", errors="replace"))


_DOCUMENT_TYPES = frozenset({
    "text/html", "application/xhtml+xml", "text/plain", "application/pdf", "application/xml", "text/xml"})


class PublicDocumentFetcher:
    """Fetch public official documents without becoming a general article scraper."""

    def __init__(
        self,
        opener: Any = None,
        resolver: Any = None,
        pdf_extractor: Callable[[bytes, int], str] = _default_pdf_extractor,
    ) -> None:
        self._opener = opener
        self._resolver = resolver
        self._pdf_extractor = pdf_extractor

    def fetch(self, item: ContentFetchWorkItem) -> ContentDocumentDraft:
        wanted = item.request
        try:
            answer = fetch_url(
                public_document_url(wanted.url), wanted.allowed_hosts, limit=wanted.max_response_bytes,
                timeout=wanted.timeout_seconds, content_types=_DOCUMENT_TYPES, opener=self._opener, resolver=self._resolver,
                headers={"Accept": "text/html, text/plain, application/pdf, application/xml, text/xml;q=0.8"})
        except FetchError as exc:
            raise ContentFetchError(f"document: {exc}", retryable=exc.retryable, kind=exc.kind) from exc
        media_type = answer.content_type
        if media_type == "application/pdf":
            if not answer.body.startswith(b"%PDF-"):
                raise ContentFetchError("document is not a valid PDF", retryable=False, kind="invalid_pdf")
            body = self._pdf_extractor(answer.body, wanted.timeout_seconds)
            level = ContentLevel.DOCUMENT
            source_method = "public_pdf"
        else:
            body = plain_text(_decode_text(answer.body, answer.headers.get_content_charset()))
            level = ContentLevel.FULL_TEXT if media_type in {"text/html", "application/xhtml+xml"} else ContentLevel.DOCUMENT
            source_method = "public_html" if level is ContentLevel.FULL_TEXT else "public_text"
        if len(body.strip()) < 80:
            raise ContentFetchError(
                "document contained too little readable text",
                retryable=False,
                kind="empty_content",
            )
        return ContentDocumentDraft(
            level=level,
            source_method=source_method,
            body=body[:MAX_DOCUMENT_CHARACTERS],
            media_type="text/plain",
            canonical_url=answer.url,
            rights_policy="public_official_document",
            metadata={
                "original_media_type": media_type, "source_bytes": len(answer.body),
                "requested_url": wanted.url,
            },
        )


# --- from a stored page to the words that matter -------------------------------
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
# Sentences that belong to the site, not to the announcement.
_SITE_SENTENCE = re.compile(
    r"cookie|javascript|browser|html5|adobe reader|official website|\.gov website|https://|all rights reserved|copyright|"
    r"skip to|sign up|subscribe|newsletter|share sensitive|not for distribution|appeared first on|provisional translation|"
    r"版权所有|网站标识|ICP备|扫一扫|微信|客户端|浏览器|您现在的位置|当前位置|ブラウザ|ダウンロード", re.IGNORECASE)
_NOTE = re.compile(r"(?:[（(]?注|※|\*|- |notes?:)", re.IGNORECASE)
_SENTENCE_END = (".", "!", "?", "。", "！", "？", "；", "”", "’", '"', ")", "）", ":", "：")


def _squeeze(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _paragraphs(body: str) -> list[str]:
    """Lines of a stored text; those a PDF broke in mid-sentence are joined again."""
    result: list[str] = []
    for line in body.split("\n\n"):
        line = " ".join(line.split())
        if result and line and len(result[-1]) >= 60 and not result[-1].endswith(_SENTENCE_END) and not _CJK.search(result[-1]) \
                and (line[0].islower() or result[-1].endswith((",", "-", " of", " the", " and", " to", " in"))):
            result[-1] = f"{result[-1]} {line}"
        elif line:
            result.append(line)
    return result


def _is_sentence(line: str) -> bool:
    if _SITE_SENTENCE.search(line) or _NOTE.match(line) or line.isupper():
        return False
    if len(_CJK.findall(line)) * 3 >= len(line):
        return len(line) >= 30 and (any(mark in line for mark in "。；？！") or line.endswith("："))
    return len(line) >= 80 and line.count(" ") >= 10 and (line.endswith(_SENTENCE_END) or ". " in line)


def _article(body: str, title: str, repeated: Collection[str] = ()) -> list[str]:
    """The page from its first real paragraph on; empty when there is none.

    Official pages carry up to 750 characters of menu before the first sentence.
    Menu entries are short and end without a full stop, so the first complete
    sentence behind the headline is where the announcement begins, unless other
    pages of the site say the same.
    """
    lines = _paragraphs(body)
    wanted = _squeeze(title)[:60]
    first = next((index for index, line in enumerate(lines) if len(wanted) >= 6 and wanted in _squeeze(line)), -1)
    for index in range(first + 1, len(lines)):
        line = lines[index]
        if _is_sentence(line) and line not in repeated and not (wanted and wanted in _squeeze(line) and len(line) < len(title) + 40):
            return lines[index:]
    return []


def lead_text(body: str, title: str, *, other_pages: Sequence[str] = (), limit: int = 500) -> str:
    """What an announcement says first, as its summary."""
    repeated = {line for page in other_pages for line in _paragraphs(page)}
    lead = ""
    for line in _article(body, title, repeated)[:6]:
        if lead and (len(lead) >= limit // 3 or line in repeated or not _is_sentence(line)):
            break
        lead = f"{lead} {line}".strip()
    return lead if len(lead) <= limit else lead[:limit - 1].rstrip() + "…"


def article_text(body: str, title: str, summary: str = "") -> str:
    """The stored page without the menu in front of it. A summary taken from the
    page marks the beginning; otherwise it is looked for again."""
    lines = _paragraphs(body)
    said = _squeeze(summary)[:40]
    start = next((index for index, line in enumerate(lines) if len(said) >= 20 and said in _squeeze(line)), None)
    return "\n\n".join(lines[start:] if start is not None else _article(body, title)) or body


def summary_says_nothing(title: str, summary: str) -> bool:
    """An empty summary, or one that only repeats the headline."""
    said = _squeeze(re.sub(r"the post .{0,400}appeared first on .*", "", summary, flags=re.IGNORECASE | re.DOTALL))
    headline = _squeeze(title)
    return not said or said in headline or (said.startswith(headline) and len(said) < len(headline) + 12)
