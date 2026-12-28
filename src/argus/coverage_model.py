"""A small, self-trained vocabulary prior for news importance.

Independent editors choosing the same story is a strong and free signal, but it
arrives only after several publishers have reported. This model learns, from
the local archive, which words have tended to appear in stories that several
publishers covered, and lends that experience to a report nobody else has
confirmed yet. It is a plain logistic regression over title tokens: no external
service, no dependency, and every weight can be read by a person.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections import Counter
from dataclasses import dataclass
from importlib import resources
from typing import Mapping, Sequence

from .news_text import extract_features


MODEL_KIND = "coverage-lr-1"
MIN_TRAINING_EXAMPLES = 2000


def _usable(token: str) -> bool:
    return not token.startswith("n:")

_CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


@dataclass(frozen=True, slots=True)
class CoverageExample:
    title: str
    publishers: int


@dataclass(frozen=True, slots=True)
class CoverageModel:
    bias: float
    weights: Mapping[str, float]
    mean: float = 0.0
    spread: float = 1.0
    examples: int = 0

    def score(self, title: str) -> float:
        """Standardised log-odds, clipped to a bounded influence."""
        known = [self.weights[token] for token in set(extract_features(title).tokens) if _usable(token) and token in self.weights]
        if not known:
            return 0.0  # nothing learned about these words is no reason to rank them lower
        raw = self.bias + sum(known)
        return max(-2.0, min(2.5, (raw - self.mean) / self.spread))

    def to_json(self) -> str:
        return json.dumps({
            "kind": MODEL_KIND, "bias": round(self.bias, 5), "mean": round(self.mean, 5),
            "spread": round(self.spread, 5), "examples": self.examples,
            "weights": {token: round(value, 4) for token, value in sorted(self.weights.items())},
        }, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, payload: str) -> CoverageModel:
        data = json.loads(payload)
        if not isinstance(data, dict) or data.get("kind") != MODEL_KIND or not isinstance(data.get("weights"), dict):
            raise ValueError("coverage model payload is not supported")
        numbers = [data[name] for name in ("bias", "mean", "spread")] + list(data["weights"].values())
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in numbers) or data["spread"] <= 0 or len(data["weights"]) > 50000:
            raise ValueError("coverage model payload is invalid")
        return cls(float(data["bias"]), {str(key): float(value) for key, value in data["weights"].items()},
                   float(data["mean"]), float(data["spread"]), int(data.get("examples", 0)))


def bundled_coverage_model() -> CoverageModel:
    """Starting point shipped with a release: token weights only, no text."""
    return CoverageModel.from_json(resources.files("argus").joinpath("news_prior.json").read_text(encoding="utf-8"))


def train_coverage_model(examples: Sequence[CoverageExample], *, epochs: int = 6, l2: float = 3e-4,
                         rate: float = 0.25, minimum_count: int = 6, seed: int = 20261227) -> CoverageModel | None:
    """Fit P(at least two independent publishers | title words) with AdaGrad."""
    # Newsrooms writing in different scripts are seldom grouped without a model;
    # "nobody else ran it" would be learned from the script, not from the news.
    examples = [example for example in examples if len(_CJK_RE.findall(example.title)) < 6]
    if len(examples) < MIN_TRAINING_EXAMPLES:
        return None
    rows = [(tuple(sorted({token for token in extract_features(example.title).tokens if _usable(token)})),
             1.0 if example.publishers >= 2 else 0.0) for example in examples]
    counts: Counter[str] = Counter(token for tokens, _ in rows for token in tokens)
    vocabulary = {token for token, count in counts.items() if count >= minimum_count}
    rows = [(tuple(token for token in tokens if token in vocabulary), label) for tokens, label in rows]
    positives = sum(label for _, label in rows)
    if not 0.02 <= positives / len(rows) <= 0.98:
        return None
    bias = math.log(positives / (len(rows) - positives))
    weights = dict.fromkeys(vocabulary, 0.0)
    squares = dict.fromkeys(vocabulary, 1.0)
    bias_square = 1.0
    order = list(range(len(rows)))
    # Reproducible shuffling only; nothing here is security sensitive.
    generator = random.Random(seed)  # nosec B311
    for _ in range(epochs):
        generator.shuffle(order)
        for index in order:
            tokens, label = rows[index]
            margin = bias + sum(weights[token] for token in tokens)
            error = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, margin)))) - label
            bias_square += error * error
            bias -= rate * error / math.sqrt(bias_square)
            for token in tokens:
                gradient = error + l2 * len(rows) / counts[token] * weights[token] * 0.1
                squares[token] += gradient * gradient
                weights[token] -= rate * gradient / math.sqrt(squares[token])
    kept = {token: value for token, value in weights.items() if abs(value) >= 0.02}
    margins = [bias + sum(kept.get(token, 0.0) for token in tokens) for tokens, _ in rows]
    mean = sum(margins) / len(margins)
    spread = math.sqrt(sum((value - mean) ** 2 for value in margins) / len(margins)) or 1.0
    return CoverageModel(bias, kept, mean, spread, len(rows))
