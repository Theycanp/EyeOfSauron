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
from .regions import region_weight

if TYPE_CHECKING:
    from .digest import DigestCluster


# Everything above this value is worth a reader's evening; below it an entry is
# only used to keep a very quiet day from being empty.
WORTHY_VALUE = 40.0
QUIET_VALUE = 26.0
QUIET_DAY_ITEMS = 6
STORY_PENALTY = 80.0
STORY_FLOOR = 0.08
# Two events this close would read as the same entry twice.
STORY_DUPLICATE = 0.45
CANDIDATE_POOL = 200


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


def cluster_value(cluster: DigestCluster, region_weights: Mapping[str, int], quality: float,
                  judgement: EventJudgement | None) -> float:
    """Reader value on the 0-100 salience scale."""
    interest = max((region_weight(region_weights, region) for region in cluster.regions), default=3)
    return blended_score(cluster.score * 20.0, judgement) + 1.5 * (interest - 3) + 20.0 * (quality - 1.0)


def select_digest_clusters(
    clusters: Sequence[DigestCluster], *, region_weights: Mapping[str, int], quality_weights: Mapping[str, float],
    judgements: Mapping[str, EventJudgement], included: frozenset[str] | set[str], max_items: int,
) -> tuple[DigestCluster, ...]:
    """Greedy, deterministic selection with one entry per storyline."""
    if not 1 <= max_items <= 500:
        raise ValueError("digest item limit is out of range")

    def quality(cluster: DigestCluster) -> float:
        return max((max(0.70, min(1.15, float(quality_weights.get(source, 1.0)))) for source in cluster.source_ids), default=1.0)

    values = {
        cluster.cluster_key: cluster_value(cluster, region_weights, quality(cluster), judgements.get(cluster.cluster_key))
        for cluster in clusters
    }

    def forced(cluster: DigestCluster) -> bool:
        return cluster.cluster_key in included or cluster.handling == "immediate"

    ranked = sorted(clusters, key=lambda item: (
        not forced(item), -values[item.cluster_key], -item.published_at, item.cluster_key))
    pool = ranked[:max(CANDIDATE_POOL, max_items)]
    weights = CorpusWeights()
    shapes = {cluster.cluster_key: _shape(cluster, weights) for cluster in pool}
    penalty = dict.fromkeys(shapes, 0.0)
    selected: list[DigestCluster] = []
    while pool and len(selected) < max_items:
        chosen = min(pool, key=lambda item: (
            item.cluster_key not in included, item.handling != "immediate",
            -(values[item.cluster_key] - penalty[item.cluster_key]), -item.published_at, item.cluster_key))
        value = values[chosen.cluster_key] - penalty[chosen.cluster_key]
        if not forced(chosen) and value < (QUIET_VALUE if len(selected) < QUIET_DAY_ITEMS else WORTHY_VALUE):
            break
        pool.remove(chosen)
        selected.append(chosen)
        for other in pool:
            overlap = _similarity(shapes[chosen.cluster_key], shapes[other.cluster_key])
            cost = 100.0 if overlap >= STORY_DUPLICATE else STORY_PENALTY * max(0.0, overlap - STORY_FLOOR)
            penalty[other.cluster_key] = max(penalty[other.cluster_key], cost)
    if not selected and ranked:
        selected.append(ranked[0])
    # Forced entries are guaranteed a place, not the top of the page.
    selected.sort(key=lambda item: (item.cluster_key not in included, -values[item.cluster_key], -item.published_at, item.cluster_key))
    return tuple(replace(item, score=round(max(0.0, values[item.cluster_key]) / 20.0, 4)) for item in selected)


def present_judged_cluster(cluster: DigestCluster, judgement: EventJudgement | None) -> DigestCluster:
    """Lead with the reviewed Chinese headline and keep the original wording."""
    if judgement is None or not judgement.headline_zh or judgement.headline_zh == cluster.title:
        return cluster
    summary = "\n".join(part for part in (judgement.reason_zh, f"原题：{cluster.title}", cluster.summary) if part)
    return replace(cluster, title=judgement.headline_zh[:500], summary=summary[:4000])
