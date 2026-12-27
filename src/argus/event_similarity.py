"""Corpus-weighted similarity and incremental grouping of news reports.

Two reports describe the same event when they share *unusual* words, names and
figures within a short time. How unusual a token is comes from the recent
corpus itself, so a name that dominates a whole news cycle loses weight on its
own instead of needing a hand-kept stop list.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Callable, Iterable, Mapping, Sequence

from .news_text import TextFeatures, extract_features


_KIND_WEIGHT = {"c": 0.55, "o": 1.0, "p": 0.9, "b": 1.0, "k": 0.8, "n": 1.1}
SUMMARY_WEIGHT = 0.35
# Different words for the same kind of act when stories are compared.
_FORCE = frozenset({"~attack", "~kill", "k:strike", "k:missile", "k:drone", "~explosion"})
SUMMARY_TOKENS = 45


BACKGROUND_DOCUMENTS = 3000


@lru_cache(maxsize=1)
def _background() -> Mapping[str, float]:
    """Share of ordinary headlines containing a token; counts only, no text."""
    payload = json.loads(resources.files("argus").joinpath("news_background.json").read_text(encoding="utf-8"))
    documents = float(payload["documents"])
    return {str(token): float(count) / documents for token, count in payload["frequencies"].items()}


class CorpusWeights:
    """Inverse document frequency over recent titles on a stable background.

    The bundled background keeps a fresh installation and a quiet weekend
    sensible. Recent titles are added on top, so the weights follow the news.
    """

    def __init__(self) -> None:
        self.documents = 0
        self.frequencies: Counter[str] = Counter()

    @classmethod
    def from_titles(cls, titles: Iterable[str]) -> CorpusWeights:
        weights = cls()
        for title in titles:
            weights.add(extract_features(title))
        return weights

    def add(self, features: TextFeatures) -> None:
        self.documents += 1
        self.frequencies.update(set(features.tokens))

    def weight(self, token: str) -> float:
        documents = self.documents + BACKGROUND_DOCUMENTS
        expected = _background().get(token, 0.0) * BACKGROUND_DOCUMENTS
        rarity = math.log((documents + 1) / (self.frequencies.get(token, 0) + expected + 1))
        kind = _KIND_WEIGHT.get(token[0], 1.0) if token[1:2] == ":" else (0.75 if token[0] == "~" else 1.0)
        if ord(token[0]) >= 0x3400:
            kind = 0.6  # overlapping bigrams repeat the same information
        return max(0.05, rarity) * kind


@dataclass(frozen=True, slots=True)
class ReportVector:
    title: Mapping[str, float]
    full: Mapping[str, float]
    title_norm: float
    full_norm: float
    features: TextFeatures


def _norm(values: Mapping[str, float]) -> float:
    return math.sqrt(sum(value * value for value in values.values()))


def vectorize(title: str, summary: str, weights: CorpusWeights, *, issuer: str = "") -> ReportVector:
    """Weight one report. ``issuer`` names an official source that its own
    headlines usually leave out ("Monetary policy decisions")."""
    features = extract_features(title)
    head = {token: weights.weight(token) for token in features.tokens}
    for token in extract_features(issuer).names if issuer else ():
        head.setdefault(token, weights.weight(token))
    full = dict(head)
    for token in extract_features(summary[:600]).tokens[:SUMMARY_TOKENS]:
        if token not in full:
            full[token] = weights.weight(token) * SUMMARY_WEIGHT
    return ReportVector(head, full, _norm(head), _norm(full), features)


def report_issuer(row: Mapping[str, object]) -> str:
    return str(row.get("publisher", "")) if row.get("source_tier") == "primary" else ""


def _dot(left: Mapping[str, float], right: Mapping[str, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right[token] for token, value in left.items() if token in right)


def cosine(left: Mapping[str, float], right: Mapping[str, float], left_norm: float, right_norm: float) -> float:
    return _dot(left, right) / (left_norm * right_norm) if left_norm and right_norm else 0.0


def report_similarity(left: ReportVector, right: ReportVector) -> float:
    title = cosine(left.title, right.title, left.title_norm, right.title_norm)
    full = cosine(left.full, right.full, left.full_norm, right.full_norm)
    return max(title, 0.45 * title + 0.55 * full)


@dataclass(slots=True)
class EventGroup:
    key: str
    first_at: int
    last_at: int
    members: list[tuple[str, ReportVector, int]] = field(default_factory=list)
    centroid: dict[str, float] = field(default_factory=dict)
    publishers: set[str] = field(default_factory=set)
    centroid_square: float = 0.0
    rows: list[Mapping[str, object]] = field(default_factory=list)

    def add(self, identifier: str, vector: ReportVector, at: int, publisher: str) -> None:
        self.members.append((identifier, vector, at))
        for token, value in vector.full.items():
            before = self.centroid.get(token, 0.0)
            self.centroid[token] = before + value
            self.centroid_square += value * (2 * before + value)
        self.first_at, self.last_at = min(self.first_at, at), max(self.last_at, at)
        self.publishers.add(publisher)


    def subject(self) -> frozenset[str]:
        """Names and actions carried by at least half of the headlines."""
        counts: Counter[str] = Counter(token for _, vector, _ in self.members for token in vector.title)
        return frozenset("k:force" if token in _FORCE else token for token, count in counts.items()
                         if 2 * count >= len(self.members) and (token[1:2] == ":" or token[0] == "~"))


@dataclass(frozen=True, slots=True)
class GroupingPolicy:
    link: float = 0.24
    centroid: float = 0.19
    window_seconds: int = 48 * 3600
    # A running saga is a chain of events, not one ever-growing event: a new
    # turn must be able to surface instead of vanishing into last week's item.
    span_seconds: int = 72 * 3600
    # Large groups have a diffuse centre that attracts anything on the topic.
    growth: float = 0.02
    growth_from: int = 8
    decay: float = 0.12
    recent_members: int = 40


def group_score(vector: ReportVector, group: EventGroup, at: int, policy: GroupingPolicy) -> tuple[float, float]:
    centre = cosine(vector.full, group.centroid, vector.full_norm, math.sqrt(group.centroid_square))
    required = policy.centroid + policy.growth * max(0.0, math.log2(max(1, len(group.members)) / policy.growth_from))
    if centre < required:
        return 0.0, centre
    best = 0.0
    for _, member, member_at in group.members[-policy.recent_members:]:
        gap = min(1.0, abs(member_at - at) / policy.window_seconds)
        best = max(best, report_similarity(vector, member) * (1.0 - policy.decay * gap))
    return best, centre


class EventGrouper:
    """Incremental single-pass grouping with an inverted index for recall."""

    def __init__(self, weights: CorpusWeights, policy: GroupingPolicy | None = None) -> None:
        self.weights = weights
        self.policy = policy or GroupingPolicy()
        self.groups: dict[str, EventGroup] = {}
        self._index: dict[str, set[str]] = {}

    def candidates(self, vector: ReportVector, at: int, limit: int = 60) -> list[EventGroup]:
        votes: Counter[str] = Counter()
        for token, value in vector.title.items():
            for key in self._index.get(token, ()):
                votes[key] += value * value  # type: ignore[assignment]
        window = self.policy.window_seconds
        ranked = sorted(votes.items(), key=lambda item: (-item[1], item[0]))
        result = []
        for key, _ in ranked:
            group = self.groups[key]
            if (at - group.last_at <= window and group.first_at - at <= window
                    and max(group.last_at, at) - min(group.first_at, at) <= self.policy.span_seconds):
                result.append(group)
                if len(result) == limit:
                    break
        return result

    def match(self, vector: ReportVector, at: int,
              accept: Callable[[EventGroup], bool] | None = None) -> tuple[EventGroup | None, float]:
        best: tuple[float, EventGroup] | None = None
        for group in self.candidates(vector, at):
            link, centre = group_score(vector, group, at, self.policy)
            if link < self.policy.link:
                continue
            score = 0.6 * link + 0.4 * centre
            if (best is None or (score, group.key) > (best[0], best[1].key)) and (accept is None or accept(group)):
                best = (score, group)
        return (best[1], best[0]) if best else (None, 0.0)

    def insert(self, key: str, identifier: str, vector: ReportVector, at: int, publisher: str,
               row: Mapping[str, object] | None = None) -> EventGroup:
        group = self.groups.get(key)
        if group is None:
            group = self.groups[key] = EventGroup(key, at, at)
        group.add(identifier, vector, at, publisher)
        if row is not None:
            group.rows.append(row)
        for token in vector.title:
            self._index.setdefault(token, set()).add(key)
        return group

    def merge(self, sources: Sequence[str], target: str) -> None:
        """Move the members of ``sources`` into ``target``."""
        for key in sources:
            group = self.groups.pop(key, None)
            if group is None:
                continue
            for _, vector, _ in group.members:
                for token in vector.title:
                    keys = self._index.get(token)
                    if keys is not None:
                        keys.discard(key)
                        if not keys:
                            del self._index[token]
            rows = {str(row["id"]): row for row in group.rows}
            for identifier, vector, at in group.members:
                row = rows.get(identifier)
                self.insert(target, identifier, vector, at, str(row.get("publisher", "")) if row is not None else "", row)

    def expire(self, before: int) -> int:
        old = [key for key, group in self.groups.items() if group.last_at < before]
        for key in old:
            for member in self.groups.pop(key).members:
                for token in member[1].title:
                    keys = self._index.get(token)
                    if keys is not None:
                        keys.discard(key)
                        if not keys:
                            del self._index[token]
        return len(old)


def group_reports(rows: Sequence[Mapping[str, object]], weights: CorpusWeights,
                  policy: GroupingPolicy | None = None) -> dict[int, str]:
    """Group rows in publication order; used by replay and evaluation."""
    grouper = EventGrouper(weights, policy)
    result: dict[int, str] = {}
    for row in sorted(rows, key=lambda item: (int(item["published_at"]), int(item["id"]))):  # type: ignore[call-overload]
        at, identifier = int(row["published_at"]), int(row["id"])  # type: ignore[call-overload]
        vector = vectorize(str(row["title"]), str(row.get("summary", "")), weights, issuer=report_issuer(row))
        group, _ = grouper.match(vector, at)
        key = group.key if group is not None else f"g{identifier}"
        grouper.insert(key, str(identifier), vector, at, str(row.get("publisher", "")))
        result[identifier] = key
    return result
