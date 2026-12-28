from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from .content import ContentDocumentDraft, ContentFetchRequest


@dataclass(frozen=True, slots=True)
class Observation:
    source_id: str
    publisher: str
    dedupe_scope: str
    external_id: str
    published_at: datetime
    title: str
    summary: str
    url: str
    attributes: dict[str, Any] = field(default_factory=dict)
    importance: int = 3
    urgency: int = 2
    relevance: int = 3
    confidence: float = 0.5
    region: str = "GLOBAL"
    topic: str = "general"
    source_tier: str = "secondary"
    information_type: str = "report"
    handling: str = "digest"
    processing_state: str = "new"
    content_documents: tuple[ContentDocumentDraft, ...] = ()
    content_fetch: ContentFetchRequest | None = None


@dataclass(frozen=True, slots=True)
class AnalysisWorkItem:
    """A persisted observation leased to the analysis application service."""

    observation_id: int
    observation: Observation
    lease_token: str
    fetched_at: int
    attempts: int = 0


@dataclass(frozen=True, slots=True)
class AlertCandidate:
    rule_id: str
    dedupe_key: str
    title: str
    message: str
    priority: int
    tags: tuple[str, ...]
    click_url: str
    topic: str | None = None
    confidence: float = 0.5
    evidence: tuple[str, ...] = ()
    incident_key: str | None = None
    incident_kind: str = "event"
    recovery: bool = False
    category: str = "news"
    topic_override: bool = False
    # The event a news message is about, and buttons shown under the message:
    # {"label", "url"} opens a page, with "method" it is sent in the background.
    event_key: str | None = None
    actions: tuple[Mapping[str, str], ...] = ()
    # Grave enough to ring during the quiet hours.
    wakes: bool = False


@dataclass(frozen=True, slots=True)
class HotEntry:
    """One line of a public hot list, in the order of that list."""

    rank: int
    title: str
    detail: str = ""
    url: str = ""


@dataclass(frozen=True, slots=True)
class Quote:
    """The latest price of one watched instrument, with its move of the day; that
    of a yield is told in basis points."""

    symbol: str
    name: str
    price: float
    change_percent: float
    quoted_at: int
    threshold: float


@dataclass(frozen=True, slots=True)
class AgendaEntry:
    """One line of a calendar. ``subject`` is shared by the lines of one release,
    ``title`` names this one alone. ``session`` is set where only the day, or the
    side of the trading day, is known: before, after, unknown."""

    at: int
    part: str
    title: str
    subject: str
    measure: str = ""
    forecast: str = ""
    previous: str = ""
    weight: int = 3
    place: int = 0
    session: str = ""


@dataclass(frozen=True, slots=True)
class FeedFetchResult:
    observations: tuple[Observation, ...]
    etag: str | None
    last_modified: str | None
    not_modified: bool = False
    cursor: str | None = None
    warnings: tuple[str, ...] = ()
    hot_entries: tuple[HotEntry, ...] = ()
    quotes: tuple[Quote, ...] = ()
    # The calendars that were read, by name; one that is missing did not answer.
    agenda: Mapping[str, tuple[AgendaEntry, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourceState:
    source_id: str
    initialized: bool
    etag: str | None
    last_modified: str | None
    last_attempt_at: int | None
    last_success_at: int | None
    consecutive_failures: int
    outage_alerted: bool
    outage_started_at: int | None
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class IngestReport:
    inserted_observations: int
    queued_alerts: int
    baseline_created: bool
    recovery_queued: bool


@dataclass(frozen=True, slots=True)
class OutboxMessage:
    id: int
    topic: str
    title: str
    message: str
    priority: int
    tags: tuple[str, ...]
    click_url: str
    attempts: int
    observation_id: int | None = None
    incident_id: int | None = None
    created_at: int = 0
    confidence: float = 0.5
    evidence: tuple[str, ...] = ()
    rule_id: str = ""
    category: str = "news"
    routing_revision: int | None = None
    event_key: str | None = None
    actions: tuple[Mapping[str, str], ...] = ()
