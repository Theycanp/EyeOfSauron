"""Offline quality metrics for ranking, clustering, digest selection and pushes.

The module is pure: callers provide system output and human labels for one
digest day. It never reads a database, so the same numbers can be produced for
recorded production behaviour and for a replay of new code.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations
from typing import Iterable, Mapping, Sequence


UNLABELLED_GRADE = 2.0
MAJOR_GRADE = 3.5
WORTHY_GRADE = 2.75


@dataclass(frozen=True, slots=True)
class DayLabels:
    """One annotator's judgement. Omitted observations are grade two or lower."""

    grades: Mapping[int, float]
    events: Mapping[int, str]


@dataclass(frozen=True, slots=True)
class DayOutput:
    """What a system produced for the observations of one digest day."""

    scores: Mapping[int, float]
    clusters: Mapping[int, str]
    digest: Sequence[Sequence[int]] = ()
    pushes: Sequence[int] = ()
    # Reports whose event the reader had been told about by the end of the day,
    # including a push shortly before the day began.
    told: frozenset[int] = frozenset()
    # Reports whose event could reach a review at all; None where that is unknown.
    seen: frozenset[int] | None = None
    night_pushes: int = 0
    repeats: int = 0


@dataclass(slots=True)
class DayMetrics:
    day: str
    values: dict[str, float] = field(default_factory=dict)


def consensus_grades(labels: Sequence[DayLabels], ids: Iterable[int]) -> dict[int, float]:
    if not labels:
        raise ValueError("at least one annotator is required")
    return {
        identifier: sum(label.grades.get(identifier, UNLABELLED_GRADE) for label in labels) / len(labels)
        for identifier in ids
    }


def auc(scores: Mapping[int, float], positives: set[int], ids: Sequence[int]) -> float:
    """Probability that a positive outranks a negative, counting ties as half."""
    ranked = sorted(ids, key=lambda value: scores.get(value, 0.0))
    positive_count = sum(value in positives for value in ids)
    negative_count = len(ids) - positive_count
    if not positive_count or not negative_count:
        return math.nan
    rank_sum = 0.0
    index = 0
    while index < len(ranked):
        end = index
        value = scores.get(ranked[index], 0.0)
        while end < len(ranked) and scores.get(ranked[end], 0.0) == value:
            end += 1
        average_rank = (index + 1 + end) / 2
        rank_sum += average_rank * sum(item in positives for item in ranked[index:end])
        index = end
    return (rank_sum - positive_count * (positive_count + 1) / 2) / (positive_count * negative_count)


def ndcg(gains: Sequence[float], ideal: Sequence[float], depth: int) -> float:
    def total(values: Sequence[float]) -> float:
        return sum((math.pow(2.0, value) - 1.0) / math.log2(position + 2)
                   for position, value in enumerate(values[:depth]))

    best = total(sorted(ideal, reverse=True))
    return total(gains) / best if best > 0 else math.nan


def _gold_events(label: DayLabels, ids: Sequence[int]) -> dict[int, str]:
    return {identifier: label.events.get(identifier, f"single:{identifier}") for identifier in ids}


def _pairs(assignment: Mapping[int, str]) -> set[tuple[int, int]]:
    groups: dict[str, list[int]] = {}
    for identifier, group in assignment.items():
        groups.setdefault(group, []).append(identifier)
    return {
        pair for members in groups.values() if len(members) > 1
        for pair in combinations(sorted(members), 2)
    }


def bcubed(predicted: Mapping[int, str], gold: Mapping[int, str]) -> tuple[float, float, float]:
    """B-cubed over items that either side placed in a multi-report event."""
    predicted_groups: dict[str, set[int]] = {}
    gold_groups: dict[str, set[int]] = {}
    for identifier in gold:
        predicted_groups.setdefault(predicted.get(identifier, f"single:{identifier}"), set()).add(identifier)
        gold_groups.setdefault(gold[identifier], set()).add(identifier)
    precision = recall = 0.0
    counted = 0
    for identifier in gold:
        left = predicted_groups[predicted.get(identifier, f"single:{identifier}")]
        right = gold_groups[gold[identifier]]
        if len(left) == 1 and len(right) == 1:
            continue
        shared = len(left & right)
        precision += shared / len(left)
        recall += shared / len(right)
        counted += 1
    if not counted:
        return math.nan, math.nan, math.nan
    precision, recall = precision / counted, recall / counted
    return precision, recall, 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def evaluate_day(day: str, ids: Sequence[int], labels: Sequence[DayLabels], output: DayOutput) -> DayMetrics:
    metrics = DayMetrics(day)
    values = metrics.values
    grades = consensus_grades(labels, ids)
    known = set(ids)
    values["auc_major"] = auc(output.scores, {i for i in ids if grades[i] >= MAJOR_GRADE}, ids)
    values["auc_worthy"] = auc(output.scores, {i for i in ids if grades[i] >= WORTHY_GRADE}, ids)

    accumulated: dict[str, list[float]] = {}

    def add(name: str, value: float) -> None:
        if not math.isnan(value):
            accumulated.setdefault(name, []).append(value)

    for label in labels:
        gold = _gold_events(label, ids)
        event_grade: dict[str, float] = {}
        for identifier, event in gold.items():
            event_grade[event] = max(event_grade.get(event, 0.0), grades[identifier])
        precision, recall, score = bcubed(output.clusters, gold)
        add("cluster_precision", precision)
        add("cluster_recall", recall)
        add("cluster_f1", score)

        # A digest or ranked list may name an event once; repeats earn nothing.
        def gains(entries: Sequence[Sequence[int]]) -> tuple[list[float], set[str]]:
            seen: set[str] = set()
            result: list[float] = []
            for entry in entries:
                present = [identifier for identifier in entry if identifier in known]
                if not present:
                    result.append(0.0)
                    continue
                best = max(present, key=lambda value: (event_grade[gold[value]], -value))
                event = gold[best]
                result.append(0.0 if event in seen else max(0.0, event_grade[event] - UNLABELLED_GRADE))
                seen.update(gold[value] for value in present)
            return result, seen

        ideal = [max(0.0, value - UNLABELLED_GRADE) for value in event_grade.values()]
        ranked: list[list[int]] = []
        groups: dict[str, list[int]] = {}
        for identifier in ids:
            groups.setdefault(output.clusters.get(identifier, f"single:{identifier}"), []).append(identifier)
        ranked = sorted(groups.values(), key=lambda members: (
            -max(output.scores.get(value, 0.0) for value in members), min(members)))
        add("rank_ndcg30", ndcg(gains(ranked)[0], ideal, 30))
        major = {event for event, value in event_grade.items() if value >= MAJOR_GRADE}
        add("major_events", float(len(major)))
        if output.digest:
            digest_gains, covered = gains(output.digest)
            size = len(output.digest)
            add("digest_items", float(size))
            add("digest_ndcg", ndcg(digest_gains, ideal, 30))
            add("digest_worthy", sum(value >= WORTHY_GRADE - UNLABELLED_GRADE for value in digest_gains) / size)
            add("digest_major", sum(value >= MAJOR_GRADE - UNLABELLED_GRADE for value in digest_gains) / size)
            if major:
                add("digest_major_recall", len(major & covered) / len(major))
        if output.pushes:
            push_gains, _ = gains([[value] for value in output.pushes])
            add("push_precision", sum(value >= MAJOR_GRADE - UNLABELLED_GRADE for value in push_gains)
                / len(output.pushes))
        add("pushes", float(len(output.pushes)))
        if output.seen is not None and major:
            add("gate_recall", len({event for value, event in gold.items() if event in major and value in output.seen}) / len(major))
            add("night_pushes", float(output.night_pushes))
            add("repeats", float(output.repeats))
        top = {event for event, value in event_grade.items() if value >= 4.5}
        if top:
            pushed = {gold[value] for value in (*output.pushes, *output.told) if value in known}
            add("push_top_recall", len(top & pushed) / len(top))
    for name, numbers in accumulated.items():
        values[name] = sum(numbers) / len(numbers)
    return metrics


def average(days: Sequence[DayMetrics]) -> dict[str, float]:
    names = {name for day in days for name in day.values}
    result = {}
    for name in sorted(names):
        numbers = [day.values[name] for day in days if name in day.values and not math.isnan(day.values[name])]
        if numbers:
            result[name] = sum(numbers) / len(numbers)
    return result
