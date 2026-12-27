"""Continuous, bounded projection from observations into stable events."""

from __future__ import annotations

import hashlib
import logging
import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

from .event_clustering import (
    cluster_events, event_report_is_context, generic_event_title, reports_conflict,
)
from .event_identity import (
    EventOccurrenceIdentity, identify_event_occurrence, identify_report_event, identify_semantic_event,
)
from .event_similarity import (
    CorpusWeights, EventGroup, EventGrouper, GroupingPolicy, ReportVector, cosine, report_issuer, report_similarity, vectorize,
)
from .events import (
    EventSimilarityRepository,
    EventPoolRepository,
    EventRepository,
    PersistedEvent,
    PersistedEventReport,
    EventWorkspaceRepository,
    event_lifecycle,
)


from .news_assessment import ReportSignal, event_salience, importance_from_salience
from .news_text import extract_features


if TYPE_CHECKING:
    from .event_linker import LinkCandidate

LOGGER = logging.getLogger("argus.event_pool")
COMPLETE_SCAN_SECONDS = 1800
RECENT_SCAN_SECONDS = 2 * 86400
SAME_SUBJECT_SIMILARITY = 0.35
# Below this, two events share nothing a reader would call a connection. For an
# important event a missed duplicate costs more than a few extra questions.
LINK_FLOOR = 0.12
LINK_FLOOR_IMPORTANT = 0.07
LINK_IMPORTANT = 40.0
# On the labelled days, joins by wording below this score were right three to six
# times in ten, those above it eight to nine. While a model can be asked, the
# weaker ones wait for it; without one the lower threshold still applies.
ASSISTED_JOIN = 0.35
# How long a report that failed to be placed is left aside.
REFUSED_SECONDS = 1800


class EventPoolProjector:
    """Incrementally maintain the event pool outside HTTP read paths.

    Recent reports are held as compact vectors. A new report is compared with
    the events that share its unusual words, found through an inverted index,
    so recall no longer depends on how many unrelated events are recent.
    """

    def __init__(
        self,
        repository: EventPoolRepository | EventRepository,
        *,
        policy: GroupingPolicy | None = None,
    ) -> None:
        if not isinstance(repository, EventPoolRepository) or not isinstance(
            repository, EventRepository
        ) or not isinstance(repository, EventSimilarityRepository):
            raise TypeError("event projector requires event pool persistence ports")
        self.repository = repository
        self.policy = policy or GroupingPolicy()
        self._last_maintenance = -60
        self._grouper: EventGrouper | None = None
        self._loaded_since = 0
        self._newest = 0
        self._marker = -1
        self._weights_at = 0
        self._report_high = 0
        self._last_complete_scan = -COMPLETE_SCAN_SECONDS
        self._now = 0
        self._refused: dict[int, int] = {}
        # Set by the linker: true while doubtful pairs can be put to a model.
        self.assisted: Callable[[], bool] | None = None

    @property
    def horizon(self) -> int:
        return self.policy.window_seconds + self.policy.span_seconds

    def _clock(self, published_at: int) -> int:
        """Publication time as seen from now. A page dated next month must not
        make every report of the coming weeks look like an old backfill."""
        return min(published_at, self._now) if self._now else published_at

    def _load(self, published_at: int) -> EventGrouper:
        """Rebuild the working set after a restart, a manual repair or a far backfill."""
        since = max(0, published_at - self.horizon - 5 * 86400)
        weights = CorpusWeights.from_titles(self.repository.list_recent_titles(max(0, published_at - 7 * 86400)))
        grouper = EventGrouper(weights, self.policy)
        self._newest = published_at
        self._report_high = self.repository.event_report_high_water()
        for row in self.repository.list_recent_event_reports(since):
            self._remember(grouper, str(row["event_key"]), row)
        self._loaded_since, self._weights_at = since, published_at
        self._marker = self.repository.event_adjustment_marker()
        self._grouper = grouper
        return grouper

    def _working_set(self, published_at: int) -> EventGrouper:
        grouper = self._grouper
        if (grouper is None or self._marker != self.repository.event_adjustment_marker()
                or published_at - self._weights_at > 6 * 3600):
            return self._load(published_at)
        # Another writer (digest preparation, the console) may have added reports.
        high = self.repository.event_report_high_water()
        if high < self._report_high:
            return self._load(published_at)
        if high > self._report_high:
            for row in self.repository.list_recent_event_reports(self._loaded_since, after_id=self._report_high):
                self._remember(grouper, str(row["event_key"]), row)
            self._report_high = high
        if published_at > self._newest:
            self._newest = published_at
            grouper.expire(published_at - self.horizon - 5 * 86400)
        return grouper

    def _remember(self, grouper: EventGrouper, event_key: str, row: Mapping[str, Any]) -> None:
        published_at = self._clock(int(row["published_at"]))
        vector = vectorize(str(row["title"]), str(row.get("summary", "")), grouper.weights, issuer=report_issuer(row))
        grouper.insert(event_key, str(row["id"]), vector, published_at, str(row.get("publisher", "")), row)

    def _match(
        self, observation: dict[str, Any], occurrence: EventOccurrenceIdentity | None,
    ) -> tuple[PersistedEvent | None, float]:
        if occurrence is not None:
            bound = self.repository.find_event_by_occurrence(occurrence.key)
            if bound is not None:
                return bound, 1.0
        published_at = self._clock(int(observation.get("published_at", 0)))
        if self._grouper is not None and published_at < self._newest - self.horizon:
            # A first poll or a feed backfill can deliver months of old pages.
            # They keep their own events instead of forcing the live working
            # set back in time for every single one.
            return None, 0.0
        grouper = self._working_set(published_at)
        if generic_event_title(str(observation.get("title", ""))):
            return None, 0.0
        semantic = identify_report_event(observation)

        def accept(group: EventGroup) -> bool:
            rows = group.rows
            # Bounded evidence check: the first reports define the event and
            # the latest ones show where it moved.
            sample = rows if len(rows) <= 24 else [*rows[:8], *rows[-16:]]
            if any(reports_conflict(observation, row) for row in sample):
                return False
            return occurrence is None or all(
                prior.key == occurrence.key for prior in self.repository.list_event_occurrences(group.key))

        if semantic is not None:
            # A dated central-bank decision is recognised by identity, because
            # its reports rarely share enough wording.
            for group in sorted(grouper.groups.values(), key=lambda item: (item.first_at, item.key)):
                if abs(group.last_at - published_at) > 6 * 3600 and abs(group.first_at - published_at) > 6 * 3600:
                    continue
                if any(
                    prior is not None and semantic.compatible(prior, published_at, int(row["published_at"]))  # type: ignore[call-overload]
                    for row in group.rows if (prior := identify_report_event(row)) is not None
                ) and accept(group):
                    event = self.repository.get_event(group.key)
                    if event is not None:
                        return event, 0.96
        vector = vectorize(str(observation["title"]), str(observation.get("summary", "")), grouper.weights,
                           issuer=report_issuer(observation))
        matched, score = grouper.match(vector, published_at, accept)
        if matched is None or (score < ASSISTED_JOIN and self.assisted is not None and self.assisted()):
            return None, 0.0
        event = self.repository.get_event(matched.key)
        return (event, min(1.0, score)) if event is not None else (None, 0.0)

    def event_similarity(self, event_key: str, others: Sequence[str]) -> dict[str, float]:
        """Topic closeness between live events, for story-level quiet periods."""
        grouper = self._grouper
        group = grouper.groups.get(event_key) if grouper is not None else None
        if grouper is None or group is None:
            return {}
        subject = group.subject()
        result = {}
        for key in others:
            other = grouper.groups.get(key)
            if other is None:
                continue
            closeness = cosine(group.centroid, other.centroid, math.sqrt(group.centroid_square), math.sqrt(other.centroid_square))
            # Same institution or person doing the same thing is one story for a
            # reader even when the two headlines share little other wording.
            shared = subject & other.subject()
            if any(token[:2] in {"o:", "p:", "b:"} for token in shared) and any(token[:1] in {"k", "~"} for token in shared):
                closeness = max(closeness, SAME_SUBJECT_SIMILARITY)
            result[key] = closeness
        return result

    def _retired(self, event_key: str) -> bool:
        canonical = getattr(self.repository, "canonical_event_key", None)
        return canonical is not None and canonical(event_key) != event_key

    @property
    def loaded(self) -> bool:
        return self._grouper is not None

    def link_candidates(self, event_key: str, *, limit: int) -> tuple[tuple[str, ...], int, list[LinkCandidate]] | None:
        """Live events that share some unusual wording with this one, closest first."""
        from .event_linker import LinkCandidate

        grouper = self._grouper
        group = grouper.groups.get(event_key) if grouper is not None else None
        if grouper is None or group is None or not group.rows:
            return None
        if all(str(row.get("kind") or "event") in {"lifestyle", "routine"} for row in group.rows):
            return None
        strongest = max(float(str(row.get("salience") or 0.0)) for row in group.rows)
        floor = LINK_FLOOR_IMPORTANT if strongest >= LINK_IMPORTANT else LINK_FLOOR
        found: dict[str, tuple[float, EventGroup]] = {}
        for _, vector, at in self._leading(group, 3):
            for other in grouper.candidates(vector, at, limit=60):
                if other.key == event_key or not other.rows:
                    continue
                closeness = max(report_similarity(vector, member) for _, member, _ in other.members[-self.policy.recent_members:])
                if closeness >= floor and closeness > found.get(other.key, (0.0, other))[0]:
                    found[other.key] = (closeness, other)
        ranked = sorted(found.values(), key=lambda item: (-item[0], item[1].key))[:limit]
        return self._headlines(group, 3), len(group.rows), [
            LinkCandidate(other.key, self._headlines(other, 2), len(other.rows), round(closeness, 4)) for closeness, other in ranked]

    @staticmethod
    def _leading(group: EventGroup, count: int) -> list[tuple[str, ReportVector, int]]:
        salience = {str(row["id"]): float(str(row.get("salience") or 0.0)) for row in group.rows}
        return sorted(group.members, key=lambda item: (-salience.get(item[0], 0.0), -item[2], item[0]))[:count]

    def _headlines(self, group: EventGroup, count: int) -> tuple[str, ...]:
        titles = {str(row["id"]): str(row["title"]) for row in group.rows}
        return tuple(dict.fromkeys(titles[item[0]] for item in self._leading(group, 8) if item[0] in titles))[:count]

    def can_merge(self, left: str, right: str, max_reports: int) -> bool:
        """The same span and size limits as for a single report joining an event."""
        groups = [self._grouper.groups.get(key) if self._grouper is not None else None for key in (left, right)]
        if groups[0] is None or groups[1] is None:
            return False
        return (max(groups[0].last_at, groups[1].last_at) - min(groups[0].first_at, groups[1].first_at) <= self.policy.span_seconds
                and len(groups[0].rows) + len(groups[1].rows) <= max_reports)

    def absorb(self, keys: Sequence[str], target: str, *, marker_before: int) -> None:
        """Mirror a merge in the working set instead of rebuilding all of it."""
        if self._grouper is None or self._marker != marker_before:
            return
        self._grouper.merge([key for key in keys if key != target], target)
        self._marker = self.repository.event_adjustment_marker()

    def _event_assessment(self, event_key: str, observation: Mapping[str, Any]) -> tuple[float, int] | None:
        """Event salience over its current evidence; None for non-news evidence."""
        group = self._grouper.groups.get(event_key) if self._grouper is not None else None
        rows = [*(group.rows if group is not None else ()), observation]
        signals = [
            ReportSignal(float(row["salience"]), str(row.get("publisher", "")), int(row["published_at"]),
                         str(row.get("kind") or "event"), str(row.get("source_tier", "secondary")), str(row.get("title", "")))
            for row in rows if row.get("salience") is not None
        ]
        if not signals:
            return None
        salience, _ = event_salience(signals)
        return salience, importance_from_salience(salience)

    def _prefer_incoming(self, event_key: str, observation: Mapping[str, Any], *, has_primary: bool) -> bool:
        """Name the event after its clearest report, not merely its first one."""
        primary = observation.get("source_tier") == "primary"
        group = self._grouper.groups.get(event_key) if self._grouper is not None else None
        if observation.get("salience") is None or group is None or not group.rows:
            return primary and not has_primary

        def rank(row: Mapping[str, Any]) -> float:
            return (float(row.get("salience") or 0.0) + (6.0 if row.get("kind") in {"event", "data_release"} else 0.0)
                    + (3.0 if row.get("source_tier") == "primary" else 0.0))

        return rank(observation) > max(rank(row) for row in group.rows) + 2.0

    def project_pending(
        self,
        *,
        now: int,
        limit: int = 500,
        since: int | None = None,
        until: int | None = None,
    ) -> int:
        if now < 0 or not 1 <= limit <= 500:
            raise ValueError("event projection request is invalid")
        if since is not None and since < 0 or until is not None and until < 0:
            raise ValueError("event projection time range is invalid")
        if since is not None and until is not None and until <= since:
            raise ValueError("event projection time range is invalid")
        projected = 0
        self._now = now
        if now - self._last_maintenance >= 60 and isinstance(self.repository, EventWorkspaceRepository):
            self.repository.maintain_event_lifecycle(now=now)
            self._last_maintenance = now
        # New work is always recent; the complete archive is only re-checked now
        # and then, so idle polling does not scan every stored observation.
        complete = abs(now - self._last_complete_scan) >= COMPLETE_SCAN_SECONDS
        if self._grouper is None:
            # Decisions and same-event questions need the live events even when
            # nothing new arrives for a while after a start.
            self._load(now)
        self._refused = {key: until_at for key, until_at in self._refused.items() if until_at > now}
        pending = [item for item in self.repository.list_unassigned_event_observations(
            since=since, until=until, limit=min(500, limit + len(self._refused)),
            fetched_since=None if complete else max(0, now - RECENT_SCAN_SECONDS)) if int(item["id"]) not in self._refused][:limit]
        if complete and len(pending) < limit:
            self._last_complete_scan = now
        # Work is claimed newest first so a backlog never delays fresh news, but
        # each batch is grouped in the order it was published.
        for observation in sorted(pending, key=lambda item: (int(item["published_at"]), int(item["id"]))):
            try:
                clustered = cluster_events((observation,))
                if not clustered:
                    continue
                incoming = clustered[0]
                report = incoming.reports[0]
                occurrence = identify_event_occurrence(observation)
                existing, match_score = self._match(observation, occurrence)
                semantic = identify_semantic_event(report.title, report.summary)
                if occurrence is not None:
                    new_identity = hashlib.sha256(occurrence.key.encode("ascii")).hexdigest()[:24]
                else:
                    bucket = incoming.published_at if semantic is not None else incoming.published_at // 86400
                    identity_seed = f"{incoming.event_id}:{bucket}"
                    if generic_event_title(report.title):
                        identity_seed += f":{report.observation_id}"
                    new_identity = hashlib.sha256(identity_seed.encode("ascii")).hexdigest()[:24]
                if existing is None and self._retired(new_identity):
                    # The event this headline once opened was merged into another
                    # one, and the report does not belong there.
                    new_identity = hashlib.sha256(f"{new_identity}:{observation['id']}".encode("ascii")).hexdigest()[:24]
                event_key = existing.event_key if existing is not None else new_identity
                prior_reports = (
                    self.repository.list_event_reports(event_key, limit=2000)
                    if existing is not None
                    else []
                )
                prior_sources = {item.source_id for item in prior_reports}
                has_primary = any(item.source_tier == "primary" for item in prior_reports)
                if ((semantic is not None and semantic.relation_hint == "context")
                        or (report.source_tier == "secondary" and event_report_is_context(observation))):
                    relation = "context"
                elif report.source_tier == "primary":
                    relation = "primary"
                elif report.source_id in prior_sources:
                    relation = "updates"
                elif report.source_tier == "secondary":
                    relation = "corroborates" if has_primary else "context"
                else:
                    relation = "context" if prior_reports else "social"

                if existing is None:
                    event = PersistedEvent(
                        event_key=event_key,
                        fingerprint=incoming.event_id,
                        title=incoming.title,
                        summary=incoming.summary,
                        score=incoming.score,
                        importance=incoming.importance,
                        urgency=incoming.urgency,
                        relevance=incoming.relevance,
                        confidence=incoming.confidence,
                        first_seen_at=incoming.published_at,
                        last_seen_at=incoming.published_at,
                        regions=incoming.regions,
                        topics=incoming.topics,
                        status=event_lifecycle(incoming.published_at, now),
                        independent_source_count=1 if report.source_id else 0,
                        created_at=now,
                        updated_at=now,
                    )
                else:
                    prefer_incoming = self._prefer_incoming(event_key, observation, has_primary=has_primary)
                    event = replace(
                        existing,
                        title=incoming.title if prefer_incoming else existing.title,
                        summary=incoming.summary if prefer_incoming else existing.summary,
                        score=max(existing.score, incoming.score),
                        importance=max(existing.importance, incoming.importance),
                        urgency=max(existing.urgency, incoming.urgency),
                        relevance=max(existing.relevance, incoming.relevance),
                        confidence=max(existing.confidence, incoming.confidence),
                        first_seen_at=min(existing.first_seen_at, incoming.published_at),
                        last_seen_at=max(existing.last_seen_at, incoming.published_at),
                        regions=tuple(sorted(set(existing.regions) | set(incoming.regions))),
                        topics=tuple(sorted(set(existing.topics) | set(incoming.topics))),
                        status=event_lifecycle(max(existing.last_seen_at, incoming.published_at), now),
                        independent_source_count=len(prior_sources | {report.source_id}),
                        updated_at=now,
                    )
                assessed = self._event_assessment(event_key, observation)
                if assessed is not None:
                    event = replace(event, score=round(assessed[0] / 20.0, 4), importance=assessed[1])
                relation_updates = []
                if report.source_tier == "primary" and not has_primary:
                    for prior in prior_reports:
                        if prior.source_tier != "secondary" or prior.relation != "context":
                            continue
                        prior_identity = identify_semantic_event(prior.title, prior.summary)
                        if ((prior_identity is not None and prior_identity.relation_hint == "context")
                                or event_report_is_context({
                                    "title": prior.title,
                                    "summary": prior.summary,
                                    "source_tier": prior.source_tier,
                                })):
                            continue
                        relation_updates.append(replace(prior, relation="corroborates"))
                saved = self.repository.save_event_projection(
                    event,
                    PersistedEventReport(
                        event_key=event_key,
                        observation_id=int(report.observation_id or observation["id"]),
                        source_id=report.source_id,
                        publisher=report.publisher,
                        source_tier=report.source_tier,
                        relation=relation,
                        match_score=match_score if existing is not None else 1.0,
                        is_representative=True,
                        published_at=report.published_at,
                        title=report.title,
                        summary=report.summary,
                        url=report.url,
                        created_at=now,
                    ),
                    relation_updates=relation_updates,
                    occurrence=occurrence,
                )
                if (self._grouper is not None and saved.event_key == event_key
                        and self._clock(report.published_at) >= self._newest - self.horizon):
                    self._remember(self._grouper, event_key, observation)
                    self._grouper.weights.add(extract_features(str(observation["title"])))
                if self._grouper is not None:
                    self._report_high = max(self._report_high, int(saved.report_id or 0))
                projected += 1
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                # Newest work comes first, one at a time: a row that cannot be
                # placed must not hold back everything behind it.
                self._refused[int(observation["id"])] = now + REFUSED_SECONDS
                LOGGER.warning(
                    "event_projection_skipped observation_id=%s error=%s",
                    observation.get("id"), exc,
                )
        return projected
