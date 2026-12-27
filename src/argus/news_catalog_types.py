"""Value types shared by the parts of the reviewed source catalogue."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from .content import ContentPolicy
from .regions import normalize_region


_CATALOG_ID = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_VERIFIED_ON = "2026-09-05"


class NewsCatalogError(ValueError):
    pass


class IntegrationMode(StrEnum):
    VERIFIED_RSS = "verified_rss"
    VERIFIED_OFFICIAL_LIST = "verified_official_list"
    VERIFIED_HOT_BOARD = "verified_hot_board"
    USER_CONFIRMED_OFFICIAL_URL = "user_confirmed_official_url"
    LICENSED_PROVIDER = "licensed_provider"


class AccessModel(StrEnum):
    PUBLIC = "public"
    MIXED = "mixed"
    SUBSCRIPTION = "subscription"
    LICENSED = "licensed"


@dataclass(frozen=True, slots=True)
class NewsFeedTemplate:
    id: str
    label: str
    section: str
    url: str
    allowed_hosts: tuple[str, ...]
    max_content_age_seconds: int = 0
    article_url_prefixes: tuple[str, ...] = ()
    index_format: str = "html"

    def __post_init__(self) -> None:
        if not _CATALOG_ID.fullmatch(self.id):
            raise NewsCatalogError(f"invalid feed template id: {self.id}")
        _validate_official_url(self.url, self.allowed_hosts)

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "section": self.section,
            "url": self.url,
            "allowed_hosts": list(self.allowed_hosts),
            "max_content_age_seconds": self.max_content_age_seconds,
            "article_url_prefixes": list(self.article_url_prefixes),
            "index_format": self.index_format,
        }


@dataclass(frozen=True, slots=True)
class NewsSourceEntry:
    id: str
    publisher: str
    homepage_url: str
    access_model: AccessModel
    integration_mode: IntegrationMode
    feeds: tuple[NewsFeedTemplate, ...]
    evidence_url: str
    notes: str
    verified_on: str = _VERIFIED_ON
    default_enabled: bool = False
    requires_user_confirmation: bool = True
    content_policy: str = "feed_metadata_and_original_link_only"
    region: str = "GLOBAL"
    source_tier: str = "secondary"
    default_importance: int = 3
    topic: str = "general"

    @property
    def source_kind(self) -> str:
        return {IntegrationMode.VERIFIED_OFFICIAL_LIST: "official_list", IntegrationMode.VERIFIED_HOT_BOARD: "hot_board"}.get(
            self.integration_mode, "rss")

    def __post_init__(self) -> None:
        if not _CATALOG_ID.fullmatch(self.id):
            raise NewsCatalogError(f"invalid catalog entry id: {self.id}")
        _validate_https_url(self.homepage_url)
        _validate_https_url(self.evidence_url)
        if self.default_enabled:
            raise NewsCatalogError("catalog entries must remain disabled by default")
        if not self.requires_user_confirmation:
            raise NewsCatalogError("catalog entries must require explicit user confirmation")
        if self.integration_mode in {IntegrationMode.VERIFIED_RSS, IntegrationMode.VERIFIED_OFFICIAL_LIST} and not self.feeds:
            raise NewsCatalogError(f"verified RSS entry {self.id} has no feed templates")
        try:
            normalize_region(self.region)
        except ValueError as exc:
            raise NewsCatalogError(f"invalid catalog region: {self.region}") from exc
        if self.source_tier not in {"primary", "secondary", "social"}:
            raise NewsCatalogError(f"invalid catalog source tier: {self.source_tier}")
        if not 1 <= self.default_importance <= 5:
            raise NewsCatalogError("catalog default importance must be between 1 and 5")
        try:
            ContentPolicy(self.content_policy)
        except ValueError as exc:
            raise NewsCatalogError("catalog content policy is invalid") from exc

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "publisher": self.publisher,
            "homepage_url": self.homepage_url,
            "access_model": self.access_model.value,
            "integration_mode": self.integration_mode.value,
            "feeds": [feed.describe() for feed in self.feeds],
            "evidence_url": self.evidence_url,
            "notes": self.notes,
            "verified_on": self.verified_on,
            "default_enabled": self.default_enabled,
            "requires_user_confirmation": self.requires_user_confirmation,
            "content_policy": self.content_policy,
            "region": self.region,
            "source_tier": self.source_tier,
            "default_importance": self.default_importance,
            "topic": self.topic,
            "source_kind": self.source_kind,
        }


def _validate_https_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise NewsCatalogError("catalog URLs must be credential-free HTTPS URLs")


def _validate_official_url(value: str, allowed_hosts: tuple[str, ...]) -> None:
    _validate_https_url(value)
    if not allowed_hosts or any(not host or host != host.lower() for host in allowed_hosts):
        raise NewsCatalogError("catalog allowlists must contain lowercase exact hosts")
    host = (urlsplit(value).hostname or "").lower()
    if host not in allowed_hosts:
        raise NewsCatalogError("catalog URL host must be present in its exact host allowlist")
