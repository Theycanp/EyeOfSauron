"""What a daily digest is and how one is put together from the day's events.

No storage and no transport: the repository hands in events and takes back
these immutable documents. When a digest is written is decided in
``digest_schedule``, how it reads on the phone in ``digest_text``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .digest_selection import repetition_penalty, section_of, select_digest_clusters
from .news_assessment import news_section
from .event_pool import EventPoolProjector
from .events import PersistedEventReport
from .regions import effective_region_weights
from .social_topics import DigestTopic, one_per_event, present_topic, select_for_digest


_COVERAGE_STATUSES = frozenset({"covered", "quiet", "degraded", "stale", "disabled", "unknown"})
DIGEST_RETRY_INTERVAL_SECONDS = 3600
DIGEST_RETRY_WINDOW_SECONDS = 5 * 3600
# An entry of the last days needs something new to be printed again.
REPEAT_SECONDS = 3 * 86400


@dataclass(frozen=True, slots=True)
class DigestWindow:
    """The day a digest covers. Reports published before ``start`` belong to it
    only if they reached EOS after the previous digest was written."""

    start: int
    end: int
    collected_since: int | None = None


@dataclass(frozen=True, slots=True)
class DigestNote:
    """What the review said about an entry, kept with it for the reader."""

    original: str = ""
    reason: str = ""
    news: str = ""  # what has happened since the reader last read about it
    told: str = ""  # the headline the reader saw then
    certainty: str = "confirmed"
    section: str = "news"  # news | markets | technology


@dataclass(frozen=True, slots=True)
class DigestCluster:
    cluster_key: str
    title: str
    summary: str
    score: float
    importance: int
    urgency: int
    relevance: int
    confidence: float
    published_at: int
    regions: tuple[str, ...]
    topics: tuple[str, ...]
    source_ids: tuple[str, ...]
    observation_ids: tuple[int, ...]
    links: tuple[str, ...]
    # Aligned with source_ids; keeps primary/secondary/social reports visible
    # as parallel evidence under one event cluster.
    source_tiers: tuple[str, ...] = ()
    handling: str = "digest"
    event_id: str | None = None
    reports: tuple[PersistedEventReport, ...] = ()
    note: DigestNote | None = None
    # news | markets | technology; empty until the builder has asked.
    section: str = ""

    def __post_init__(self) -> None:
        if not self.cluster_key or len(self.cluster_key) > 128:
            raise ValueError("digest cluster key is invalid")
        if not self.title.strip() or len(self.title) > 500:
            raise ValueError("digest cluster title is invalid")
        if len(self.summary) > 4000 or not math.isfinite(self.score):
            raise ValueError("digest cluster summary or score is invalid")
        if any(value < 1 or value > 5 for value in (self.importance, self.urgency, self.relevance)):
            raise ValueError("digest cluster score dimension is out of range")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("digest cluster confidence is out of range")
        if self.published_at < 0 or any(identifier < 1 for identifier in self.observation_ids):
            raise ValueError("digest cluster observation identity is invalid")
        if self.source_tiers and len(self.source_tiers) != len(self.source_ids):
            raise ValueError("digest cluster source tier mapping is invalid")
        if any(tier not in {"primary", "secondary", "social"} for tier in self.source_tiers):
            raise ValueError("digest cluster source tier is invalid")
        if self.handling not in {"digest", "immediate"}:
            raise ValueError("digest cluster handling is invalid")


@dataclass(frozen=True, slots=True)
class SourceCoverage:
    source_id: str
    status: str
    observation_count: int
    last_attempt_at: int | None = None
    last_success_at: int | None = None
    consecutive_failures: int = 0

    def __post_init__(self) -> None:
        if self.status not in _COVERAGE_STATUSES:
            raise ValueError(f"unsupported source coverage status: {self.status}")
        if not self.source_id or len(self.source_id) > 128:
            raise ValueError("source coverage ID is invalid")
        if self.observation_count < 0 or self.consecutive_failures < 0:
            raise ValueError("source coverage counters cannot be negative")


@dataclass(frozen=True, slots=True)
class DigestDocument:
    digest_key: str
    version: int
    period_start: int
    period_end: int
    timezone: str
    title: str
    summary: str
    generation_kind: str
    items: tuple[DigestCluster, ...]
    coverage: tuple[SourceCoverage, ...]
    created_at: int
    status: str = "draft"
    published_at: int | None = None
    # What moved the public that day, kept apart from the news by weight.
    social: tuple[DigestTopic, ...] = ()

    def __post_init__(self) -> None:
        if not self.digest_key or len(self.digest_key) > 128:
            raise ValueError("digest key is invalid")
        if self.version < 0:
            raise ValueError("digest version cannot be negative")
        if self.period_start < 0 or self.period_end <= self.period_start:
            raise ValueError("digest period is invalid")
        if not self.timezone or len(self.timezone) > 64:
            raise ValueError("digest timezone is invalid")
        if not self.title.strip() or len(self.title) > 300 or len(self.summary) > 20000:
            raise ValueError("digest title or summary is invalid")
        if len(self.items) > 500 or len(self.coverage) > 1000:
            raise ValueError("digest content limit is exceeded")
        if self.created_at < 0 or (self.published_at is not None and self.published_at < 0):
            raise ValueError("digest timestamp is invalid")
        if self.status not in {"draft", "published", "superseded"}:
            raise ValueError("digest status is invalid")
        if self.generation_kind not in {"algorithm", "api"}:
            raise ValueError("digest generation kind is invalid")
        if self.status == "published" and self.published_at is None:
            raise ValueError("published digest requires a publication timestamp")


@runtime_checkable
class DigestReaderRepository(Protocol):
    """Read-only persistence port used by digest readers and HTTP views."""

    def get_digest(
        self,
        digest_key: str,
        version: int | None = None,
        *,
        published_only: bool = False,
    ) -> DigestDocument | None: ...

    def list_digests(
        self, *, status: str | None = None, limit: int = 30
    ) -> list[DigestDocument]: ...


@runtime_checkable
class DigestRepository(DigestReaderRepository, Protocol):
    """Runtime persistence port for immutable, versioned digest documents."""

    def save_digest(self, digest: DigestDocument) -> DigestDocument: ...

    def publish_digest(self, digest_key: str, version: int, now: int) -> DigestDocument: ...


@runtime_checkable
class DigestNotificationRepository(Protocol):
    def enqueue_digest_notification(
        self,
        digest: DigestDocument,
        *,
        topic: str,
        click_url: str,
        now: int,
    ) -> bool: ...

    def enqueue_digest_failure_notification(
        self, *, digest_key: str, streak: int, error: str, topic: str, click_url: str, now: int
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class DigestRetryState:
    digest_key: str
    fallback_version: int
    attempts: int
    next_attempt_at: int | None
    retry_deadline_at: int
    status: str
    last_error: str | None = None


class DigestRetryRepository(Protocol):
    def start_digest_retry(
        self, digest_key: str, fallback_version: int, now: int, retry_deadline_at: int,
        *, last_error: str | None = None,
    ) -> DigestRetryState: ...

    def get_digest_retry(self, digest_key: str) -> DigestRetryState | None: ...

    def list_expired_digest_retries(self, now: int) -> list[DigestRetryState]: ...

    def record_digest_retry(
        self,
        digest_key: str,
        *,
        attempts: int,
        status: str,
        next_attempt_at: int | None,
        last_error: str | None,
        now: int,
    ) -> DigestRetryState: ...

    def record_digest_failure(self, digest_key: str, *, now: int) -> tuple[int, bool]: ...

    def record_digest_success(self, *, now: int) -> None: ...


def source_coverage_from_rows(rows: Sequence[Mapping[str, Any]]) -> tuple[SourceCoverage, ...]:
    """Validate repository coverage rows and convert them to domain values."""
    coverage = []
    for row in rows:
        coverage.append(
            SourceCoverage(
                source_id=str(row.get("source_id", "")),
                status=str(row.get("status", "unknown")),
                observation_count=max(0, int(row.get("observation_count", 0))),
                last_attempt_at=(
                    int(row["last_attempt_at"])
                    if row.get("last_attempt_at") is not None
                    else None
                ),
                last_success_at=(
                    int(row["last_success_at"])
                    if row.get("last_success_at") is not None
                    else None
                ),
                consecutive_failures=max(0, int(row.get("consecutive_failures", 0))),
            )
        )
    return tuple(sorted(coverage, key=lambda item: item.source_id))


class DigestBuilder:
    """Reads the day's events and chooses what a reader should know of them."""

    def __init__(self, repository: Any, *, region_weights: Mapping[str, int] | None = None, observation_limit: int = 5000,
                 item_limit: int = 50, projector: EventPoolProjector | None = None) -> None:
        if not 1 <= observation_limit <= 5000:
            raise ValueError("digest observation limit is out of range")
        self.repository = repository
        self.projector = projector or EventPoolProjector(repository)
        self.region_weights = dict(region_weights or {})
        self.observation_limit = observation_limit
        self.item_limit = item_limit

    def build(self, *, digest_key: str, window: DigestWindow, timezone: str, created_at: int, title: str,
              source_ids: Sequence[str] | None = None) -> DigestDocument:
        items = self.select(digest_key, window, source_ids)
        social = self._social_topics(window, items)
        coverage = source_coverage_from_rows(
            self.repository.list_source_coverage(window.start, window.end, source_ids=source_ids))
        summary = f"今天收录 {len(items)} 条新闻" + (f"、{len(social)} 个社会热点" if social else "") + "。"
        return DigestDocument(
            digest_key=digest_key, version=0, period_start=window.start, period_end=window.end, timezone=timezone,
            title=title[:300], summary=summary, generation_kind="algorithm", items=items, coverage=coverage,
            created_at=created_at, social=social)

    def select(self, digest_key: str, window: DigestWindow, source_ids: Sequence[str] | None = None) -> tuple[DigestCluster, ...]:
        """The events a digest written now would print, most valuable first."""
        clusters = self._clusters(window, source_ids)
        subjects = self.repository.attention.subjects([number for item in clusters for number in item.observation_ids])
        clusters = [replace(item, section=news_section([item.title, *(report.title for report in item.reports[:12])],
                                                       [subjects.get(number, "") for number in item.observation_ids])) for item in clusters]
        keys = [item.cluster_key for item in clusters]
        judged = self.repository.attention.get_judgements(keys)
        printed = self.repository.briefs.printed(keys, since=window.start - REPEAT_SECONDS, except_digest=digest_key)
        penalties: dict[str, float] = {}
        candidates = []
        for item in clusters:
            penalty = repetition_penalty(printed.get(item.cluster_key), judged.get(item.cluster_key))
            if penalty is not None:
                candidates.append(item)
                penalties[item.cluster_key] = penalty
        chosen = select_digest_clusters(
            candidates, region_weights=effective_region_weights(self.region_weights), max_items=self.item_limit,
            judgements={key: item.judgement for key, item in judged.items()}, penalties=penalties)
        told = self.repository.briefs.told([item.cluster_key for item in chosen], before=window.end)
        return tuple(self._present(item, judged.get(item.cluster_key), told.get(item.cluster_key), window) for item in chosen)

    @staticmethod
    def _present(cluster: DigestCluster, stored: Any, told: tuple[str, int] | None, window: DigestWindow) -> DigestCluster:
        """Lead with the reviewed Chinese headline, unless it describes an earlier day."""
        note = DigestNote(section=section_of(cluster), told=told[0] if told else "")
        outdated = stored is not None and stored.judged_at < window.start and any(
            report.created_at > stored.judged_at for report in cluster.reports)
        if stored is None or outdated or not stored.judgement.headline_zh:
            return replace(cluster, note=note)
        judgement = stored.judgement
        return replace(
            cluster, title=judgement.headline_zh[:500], importance=judgement.importance,
            note=replace(note, original=cluster.title, reason=judgement.reason_zh, certainty=judgement.certainty,
                         news=judgement.news_zh if told and stored.judged_at > told[1] - 60 else ""))

    def _social_topics(self, window: DigestWindow, items: Sequence[DigestCluster]) -> tuple[DigestTopic, ...]:
        store = self.repository.social
        told = store.published_topic_ids(since=window.start - REPEAT_SECONDS)
        topics = [item for item in store.list_topics(since=window.start, until=window.end) if item.topic_id not in told]
        # A matter that is in the news of this digest needs no second place among the talk.
        topics = one_per_event(topics, store.linked_events([item.topic_id for item in topics]), told={item.cluster_key for item in items})
        return tuple(present_topic(item) for item in select_for_digest(topics))

    def _clusters(self, window: DigestWindow, source_ids: Sequence[str] | None) -> list[DigestCluster]:
        allowed = set(source_ids) if source_ids is not None else None
        result: dict[str, DigestCluster] = {}
        cursor: str | None = None
        remaining = self.observation_limit
        while remaining > 0:
            page = self.repository.list_event_page(
                since=window.start, until=window.end, sort="importance", limit=min(1000, remaining), cursor=cursor,
                reports_per_event=100, collected_since=window.collected_since)
            for item in page.items:
                cluster = self._cluster(item, allowed)
                if cluster is not None:
                    result.setdefault(cluster.cluster_key, cluster)
            remaining -= len(page.items)
            if not page.items or page.next_cursor is None:
                break
            if page.next_cursor == cursor:
                raise ValueError("event page cursor did not advance")
            cursor = page.next_cursor
        return list(result.values())

    @staticmethod
    def _cluster(item: Any, allowed: set[str] | None) -> DigestCluster | None:
        reports = tuple(report for report in item.reports if allowed is None or report.source_id in allowed)
        by_source: dict[str, PersistedEventReport] = {}
        for report in sorted(reports, key=lambda one: (one.is_representative, one.published_at, one.report_id or 0)):
            by_source[report.source_id] = report
        if not by_source:
            return None
        event, sources = item.event, tuple(sorted(by_source))
        summary = event.summary
        if not summary.strip() or summary == event.title:
            # The report that names the event may be a bare headline while another one says more.
            summary = next((report.summary for report in sorted(reports, key=lambda one: -one.published_at)
                            if report.summary.strip() and report.summary != report.title), summary)
        return DigestCluster(
            cluster_key=event.event_key, title=event.title, summary=summary[:4000], score=event.score, importance=event.importance,
            urgency=event.urgency, relevance=event.relevance, confidence=event.confidence, published_at=event.last_seen_at,
            regions=event.regions, topics=event.topics, source_ids=sources,
            observation_ids=tuple(sorted(report.observation_id for report in reports)),
            links=tuple(by_source[source].url for source in sources if by_source[source].url),
            source_tiers=tuple(by_source[source].source_tier for source in sources),
            handling=item.handling, event_id=event.event_key, reports=reports)
