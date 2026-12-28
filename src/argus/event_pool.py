"""Continuous, bounded projection from observations into stable events."""

from __future__ import annotations

import hashlib
import logging
import math
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

from .event_clustering import (
    event_aggregate_score, event_evidence_score, event_fingerprint, generic_event_title, report_relation, reports_conflict,
)
from .event_identity import (
    SAME_DECISION_SECONDS, EventOccurrenceIdentity, identify_event_occurrence, identify_report_event, identify_semantic_event,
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
        attributes = observation.get("attributes")
        revises = attributes.get("revises") if isinstance(attributes, Mapping) else None
        if type(revises) is int:
            # The publisher corrected its own report: whatever it says now, it is the same event.
            corrected = self.repository.event_of_observation(revises)
            if corrected is not None:
                return corrected, 1.0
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
            return True

        if semantic is not None:
            # A dated central-bank decision is recognised by identity, because
            # its reports rarely share enough wording.
            for group in sorted(grouper.groups.values(), key=lambda item: (item.first_at, item.key)):
                if abs(group.last_at - published_at) > SAME_DECISION_SECONDS and abs(group.first_at - published_at) > SAME_DECISION_SECONDS:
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
            for other in grouper.candidates(vector, at, limit=60, earlier=True):
                if other.key == event_key or not other.rows:
                    continue
                closeness = max(report_similarity(vector, member) for _, member, _ in other.members[-self.policy.recent_members:])
                if closeness >= floor and closeness > found.get(other.key, (0.0, other))[0]:
                    found[other.key] = (closeness, other)
        ranked = sorted(found.values(), key=lambda item: (-item[0], item[1].key))[:limit]
        return self._headlines(group, 3), len(group.rows), [
            LinkCandidate(other.key, self._headlines(other, 2), len(other.rows), round(closeness, 4)) for closeness, other in ranked]

    def nominate(self, title: str, detail: str, at: int, *, floor: float, limit: int) -> list[LinkCandidate]:
        """Live events that share unusual wording with a text that is no report itself, closest first."""
        from .event_linker import LinkCandidate

        grouper = self._grouper or self._load(at)
        vector = vectorize(title, detail, grouper.weights)
        found = []
        for group in grouper.candidates(vector, at, limit=60, earlier=True):
            closeness = max(report_similarity(vector, member) for _, member, _ in group.members[-self.policy.recent_members:])
            if closeness >= floor:
                found.append(LinkCandidate(group.key, self._headlines(group, 3), len(group.rows), round(closeness, 4)))
        return sorted(found, key=lambda item: (-item.similarity, item.event_key))[:limit]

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
        """Name the event after its clearest report, and of the clear ones the newest."""
        primary = observation.get("source_tier") == "primary"
        group = self._grouper.groups.get(event_key) if self._grouper is not None else None
        if observation.get("salience") is None or group is None or not group.rows:
            return primary and not has_primary

        def rank(row: Mapping[str, Any]) -> float:
            return (float(row.get("salience") or 0.0) + (6.0 if row.get("kind") in {"event", "data_release"} else 0.0)
                    + (3.0 if row.get("source_tier") == "primary" else 0.0))

        best = max(rank(row) for row in group.rows)
        newest = max(int(str(row.get("published_at") or 0)) for row in group.rows)
        return rank(observation) > best + 2.0 or (
            int(observation["published_at"]) >= newest and observation.get("kind") in {"event", "data_release"} and rank(observation) >= best - 10.0)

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
        if now - self._last_maintenance >= 60:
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
                title, summary = str(observation["title"]).strip()[:500], str(observation.get("summary") or "").strip()[:4000]
                source_id, tier = str(observation["source_id"]), str(observation.get("source_tier") or "secondary")
                published_at, fingerprint = int(observation["published_at"]), event_fingerprint(observation)
                occurrence = identify_event_occurrence(observation)
                existing, match_score = self._match(observation, occurrence)
                semantic = identify_semantic_event(title, summary)
                if occurrence is not None:
                    new_identity = hashlib.sha256(occurrence.key.encode("ascii")).hexdigest()[:24]
                else:
                    bucket = published_at if semantic is not None else published_at // 86400
                    identity_seed = f"{fingerprint}:{bucket}"
                    if generic_event_title(title):
                        identity_seed += f":{observation['id']}"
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
                importance, urgency, relevance = (int(observation.get(name) or default) for name, default in (
                    ("importance", 3), ("urgency", 2), ("relevance", 3)))
                confidence = float(observation.get("confidence") or 0.5)
                score = event_aggregate_score(event_evidence_score(importance, urgency, relevance, confidence), 1)
                region, topic = str(observation.get("region") or "GLOBAL").upper(), str(observation.get("topic") or "general").casefold()
                if existing is None:
                    event = PersistedEvent(
                        event_key=event_key, fingerprint=fingerprint, title=title, summary=summary or title, score=score,
                        importance=importance, urgency=urgency, relevance=relevance, confidence=confidence,
                        first_seen_at=published_at, last_seen_at=published_at, regions=(region,), topics=(topic,),
                        status=event_lifecycle(published_at, now), independent_source_count=1, created_at=now, updated_at=now)
                else:
                    has_primary = any(item.source_tier == "primary" for item in prior_reports)
                    prefer_incoming = self._prefer_incoming(event_key, observation, has_primary=has_primary)
                    last_seen_at = max(existing.last_seen_at, published_at)
                    event = replace(
                        existing,
                        title=title if prefer_incoming else existing.title,
                        summary=(summary or title) if prefer_incoming else existing.summary,
                        score=max(existing.score, score), importance=max(existing.importance, importance),
                        urgency=max(existing.urgency, urgency), relevance=max(existing.relevance, relevance),
                        confidence=max(existing.confidence, confidence),
                        first_seen_at=min(existing.first_seen_at, published_at), last_seen_at=last_seen_at,
                        regions=tuple(sorted({*existing.regions, region})), topics=tuple(sorted({*existing.topics, topic})),
                        status=event_lifecycle(last_seen_at, now), independent_source_count=len(prior_sources | {source_id}), updated_at=now)
                assessed = self._event_assessment(event_key, observation)
                if assessed is not None:
                    event = replace(event, score=round(assessed[0] / 20.0, 4), importance=assessed[1])
                saved = self.repository.save_event_projection(
                    event,
                    PersistedEventReport(
                        event_key=event_key, observation_id=int(observation["id"]), source_id=source_id,
                        publisher=str(observation.get("publisher") or source_id), source_tier=tier,
                        relation=report_relation(observation, prior_sources), match_score=match_score if existing is not None else 1.0,
                        is_representative=True, published_at=published_at, title=title, summary=summary,
                        url=str(observation.get("url") or ""), created_at=now,
                    ),
                    occurrence=occurrence,
                )
                if (self._grouper is not None and saved.event_key == event_key
                        and self._clock(published_at) >= self._newest - self.horizon):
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
