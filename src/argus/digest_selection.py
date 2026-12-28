"""Choose what a daily digest should say about the day.

Selection works on events, not on sources: the most important events first, one
entry per storyline, and only as many entries as the day deserves.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Mapping, Sequence

from .attention import EventJudgement, blended_score
from .event_similarity import CorpusWeights, cosine, vectorize
from .news_assessment import news_section
from .regions import region_weight

if TYPE_CHECKING:
    from .digest import DigestCluster
    from .sqlite_attention import StoredJudgement


# Everything above this value is worth a reader's evening; below it an entry is
# only used to keep a very quiet day from being empty.
WORTHY_VALUE = 46.0
QUIET_VALUE = 26.0
QUIET_DAY_ITEMS = 6
STORY_PENALTY = 80.0
STORY_FLOOR = 0.08
# Two events this close would read as the same entry twice.
STORY_DUPLICATE = 0.45
CANDIDATE_POOL = 200
# The reader follows technology and the markets closely, and general news desks
# underrate the first: a modest preference for it, and places for both that a day
# of wars cannot take.
TECHNOLOGY_BONUS = 7.0
PLACES = {"markets": 7, "technology": 7}
# An entry that takes such a place must still be worth reading.
PLACE_VALUE = {"markets": 42.0, "technology": 34.0}
UNREAD_REPEAT_PENALTY = 25.0


@dataclass(frozen=True, slots=True)
class _Shape:
    centroid: Mapping[str, float]
    norm: float


def _shape(cluster: DigestCluster, weights: CorpusWeights) -> _Shape:
    centroid: dict[str, float] = {}
    titles = list(dict.fromkeys([cluster.title, *(str(report.title) for report in cluster.reports[:12])]))
    for index, title in enumerate(titles):
        vector = vectorize(title, cluster.summary if index == 0 else "", weights)
        for token, value in vector.full.items():
            centroid[token] = centroid.get(token, 0.0) + value
    return _Shape(centroid, math.sqrt(sum(value * value for value in centroid.values())))


def _similarity(left: _Shape, right: _Shape) -> float:
    return cosine(left.centroid, right.centroid, left.norm, right.norm)


def section_of(cluster: DigestCluster) -> str:
    """``markets``, ``technology`` or ``news``: what most of the event's own headlines are about."""
    return cluster.section or news_section([cluster.title, *(str(report.title) for report in cluster.reports[:12])])


def _dismissed(judgement: EventJudgement | None) -> bool:
    return judgement is not None and judgement.importance <= 2


def repetition_penalty(printed_at: int | None, stored: StoredJudgement | None) -> float | None:
    """How much less an event is worth because an earlier digest printed it.

    None leaves it out: the review compared it with what the reader knows and
    found nothing new. Without a review only a clearly bigger day brings it back.
    """
    if printed_at is None:
        return 0.0
    if stored is None or stored.judged_at <= printed_at:
        return UNREAD_REPEAT_PENALTY
    return {0: None, 1: 15.0}.get(stored.judgement.change, 0.0)


def cluster_value(cluster: DigestCluster, region_weights: Mapping[str, int], judgement: EventJudgement | None) -> float:
    """Reader value on the 0-100 salience scale."""
    interest = max((region_weight(region_weights, region) for region in cluster.regions), default=3)
    return (blended_score(cluster.score * 20.0, judgement) + 1.5 * (interest - 3)
            + (TECHNOLOGY_BONUS if section_of(cluster) == "technology" and not _dismissed(judgement) else 0.0))


def select_digest_clusters(
    clusters: Sequence[DigestCluster], *, region_weights: Mapping[str, int], judgements: Mapping[str, EventJudgement],
    max_items: int, penalties: Mapping[str, float] | None = None,
) -> tuple[DigestCluster, ...]:
    """Greedy, deterministic selection with one entry per storyline."""
    if not 1 <= max_items <= 500:
        raise ValueError("digest item limit is out of range")

    repeated = penalties or {}
    values = {
        cluster.cluster_key: cluster_value(cluster, region_weights, judgements.get(cluster.cluster_key)) - repeated.get(cluster.cluster_key, 0.0)
        for cluster in clusters
    }

    def forced(cluster: DigestCluster) -> bool:
        return cluster.handling == "immediate" and not repeated.get(cluster.cluster_key)

    ranked = sorted(clusters, key=lambda item: (
        not forced(item), -values[item.cluster_key], -item.published_at, item.cluster_key))
    pool = ranked[:max(CANDIDATE_POOL, max_items)]
    sections = {item.cluster_key: section_of(item) for item in ranked}
    # The best events of a section with places compete even when the pool is full of others.
    present = {item.cluster_key for item in pool}
    for section, places in PLACES.items():
        pool += [item for item in ranked if item.cluster_key not in present and sections[item.cluster_key] == section][:4 * places]
    weights = CorpusWeights()
    shapes = {cluster.cluster_key: _shape(cluster, weights) for cluster in pool}
    penalty = dict.fromkeys(shapes, 0.0)
    selected: list[DigestCluster] = []
    while pool and len(selected) < max_items:
        chosen = min(pool, key=lambda item: (
            not forced(item), -(values[item.cluster_key] - penalty[item.cluster_key]), -item.published_at, item.cluster_key))
        value = values[chosen.cluster_key] - penalty[chosen.cluster_key]
        if not forced(chosen) and value < (QUIET_VALUE if len(selected) < QUIET_DAY_ITEMS else WORTHY_VALUE):
            break
        pool.remove(chosen)
        selected.append(chosen)
        for other in pool:
            overlap = _similarity(shapes[chosen.cluster_key], shapes[other.cluster_key])
            cost = 100.0 if overlap >= STORY_DUPLICATE else STORY_PENALTY * max(0.0, overlap - STORY_FLOOR)
            penalty[other.cluster_key] = max(penalty[other.cluster_key], cost)
    # Places of a section: here too, one storyline gets one entry.
    for section, places in PLACES.items():
        taken = sum(sections[item.cluster_key] == section for item in selected)
        waiting = [item for item in pool if item not in selected and sections[item.cluster_key] == section
                   and not _dismissed(judgements.get(item.cluster_key))]
        for item in sorted(waiting, key=lambda item: (-(values[item.cluster_key] - penalty[item.cluster_key]), item.cluster_key)):
            if taken >= places:
                break
            if values[item.cluster_key] - penalty[item.cluster_key] < PLACE_VALUE[section]:
                continue  # another part of a story that has its entry; the next one may be about something else
            if any(_similarity(shapes[item.cluster_key], shapes[other.cluster_key]) >= STORY_DUPLICATE for other in selected if other.cluster_key in shapes):
                continue
            if len(selected) >= max_items:
                weakest = min((other for other in selected if not forced(other) and sections[other.cluster_key] not in PLACES),
                              key=lambda other: (values[other.cluster_key], other.cluster_key), default=None)
                if weakest is None:
                    break
                selected.remove(weakest)
            selected.append(item)
            taken += 1
            for other in pool:
                overlap = _similarity(shapes[item.cluster_key], shapes[other.cluster_key])
                penalty[other.cluster_key] = max(penalty[other.cluster_key], STORY_PENALTY * max(0.0, overlap - STORY_FLOOR))
    if not selected and ranked:
        selected.append(ranked[0])
    # Forced entries are guaranteed a place, not the top of the page.
    selected.sort(key=lambda item: (-values[item.cluster_key], -item.published_at, item.cluster_key))
    return tuple(replace(item, score=round(max(0.0, values[item.cluster_key]) / 20.0, 4)) for item in selected)
