"""Which model does which job, and what to do when one does not answer.

This module is pure policy. The gateway is shared with other work of the owner,
so running out of quota is a normal state, not an exception: every task has an
ordered chain of models, a failing model rests for a while, and callers always
have a rule-based answer to fall back to.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence


TASK_TRIAGE = "triage"
TASK_REVIEW = "review"
TASK_LINK = "link"
TASK_SOCIAL = "social"
TASK_DIGEST = "digest"
TASKS = (TASK_TRIAGE, TASK_REVIEW, TASK_LINK, TASK_SOCIAL, TASK_DIGEST)
# Chosen on ten labelled days; see docs/evidence/2026-12-28-ai-and-sources.md.
DEFAULT_CHAINS: Mapping[str, tuple[str, ...]] = {
    TASK_TRIAGE: ("gpt-6-luna", "gpt-5.6-luna"),
    TASK_REVIEW: ("gpt-6.1-terra", "gpt-6-luna", "gpt-5.6-luna"),
    TASK_LINK: ("gpt-5.6-luna", "gpt-6-luna", "gpt-6.1-terra"),
    TASK_SOCIAL: ("gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra"),
    TASK_DIGEST: ("gpt-6.1-sol", "gpt-6-astra", "gpt-5.6-luna"),
}
MAX_CHAIN = 5
# Some models think in the same allowance they answer in; with too little of it
# the answer comes back empty. Only tokens really used are billed.
ANSWER_TOKENS = 2500
SWITCHES = ("triage_headlines", "review_pushes", "review_digest", "link_events", "sort_hot_topics")
LATEST_PREFIX = "latest:"

def digest_chain(configured: Iterable[str]) -> tuple[str, ...]:
    """The models of the older configuration first, then a cheap last resort."""
    last = DEFAULT_CHAINS[TASK_DIGEST][-1]
    return (*list(dict.fromkeys(item for item in configured if item and item != last))[:MAX_CHAIN - 1], last)


_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
_FAMILY_RE = re.compile(r"^(?P<stem>[a-z]+)-(?P<major>\d+)(?:\.(?P<minor>\d+))?-(?P<family>[a-z]+)$")
_KIND_PATTERNS = (
    ("image", re.compile(r"image|dall-?e|sora|video", re.IGNORECASE)),
    ("audio", re.compile(r"audio|realtime|tts|whisper|transcri|speech", re.IGNORECASE)),
    ("other", re.compile(r"embed|moderation|rerank|auto-review", re.IGNORECASE)),
)


def model_kind(identifier: str) -> str:
    """The gateway does not say what a model can do; its name does."""
    return next((kind for kind, pattern in _KIND_PATTERNS if pattern.search(identifier)), "text")


def model_family(identifier: str) -> tuple[str, tuple[int, int]] | None:
    match = _FAMILY_RE.match(identifier)
    if match is None or model_kind(identifier) != "text":
        return None
    return match["family"], (int(match["major"]), int(match["minor"] or 0))


def latest_in_family(family: str, identifiers: Iterable[str]) -> str | None:
    ranked = [(parsed[1], item) for item in identifiers if (parsed := model_family(item)) is not None and parsed[0] == family]
    return max(ranked)[1] if ranked else None


@dataclass(frozen=True, slots=True)
class AiSettings:
    """Reader-controlled model use. Stored in SQLite and editable at runtime."""

    triage_headlines: bool = True
    review_pushes: bool = False
    review_digest: bool = False
    link_events: bool = False
    sort_hot_topics: bool = False
    # A guard against a runaway loop, not a working budget.
    daily_calls: int = 3000
    # Empty means the shipped default. Entries are model names or "latest:<family>".
    models: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in SWITCHES:
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"AI setting {name} must be a boolean")
        if type(self.daily_calls) is not int or not 0 <= self.daily_calls <= 20000:
            raise ValueError("AI setting daily_calls must be between 0 and 20000")
        if set(self.models) - set(TASKS):
            raise ValueError("AI settings name an unknown task")
        for task, chain in self.models.items():
            if (not isinstance(chain, tuple) or len(chain) > MAX_CHAIN or len(set(chain)) != len(chain)
                    or any(not isinstance(item, str) or not _MODEL_RE.match(item) for item in chain)):
                raise ValueError(f"AI model list for {task} is invalid")
            if any(not item.startswith(LATEST_PREFIX) and model_kind(item) != "text" for item in chain):
                raise ValueError(f"AI model list for {task} contains a model that cannot read text")

    def to_payload(self) -> dict[str, Any]:
        return {"triage_headlines": self.triage_headlines, "review_pushes": self.review_pushes, "review_digest": self.review_digest, "link_events": self.link_events,
                "sort_hot_topics": self.sort_hot_topics, "daily_calls": self.daily_calls, "models": {task: list(chain) for task, chain in sorted(self.models.items())}}

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> AiSettings:
        unknown = set(payload) - {*SWITCHES, "daily_calls", "models"}
        if unknown:
            raise ValueError(f"unknown AI settings: {', '.join(sorted(unknown))}")
        values = dict(payload)
        models = values.get("models", {})
        if not isinstance(models, Mapping) or any(not isinstance(chain, (list, tuple)) for chain in models.values()):
            raise ValueError("AI model lists are invalid")
        values["models"] = {str(task): tuple(chain) for task, chain in models.items() if chain}
        return cls(**values)

    @classmethod
    def from_json(cls, payload: str) -> AiSettings:
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("AI settings payload is invalid")
        return cls.from_payload(data)


def resolve_chain(configured: Sequence[str], available: Iterable[str]) -> tuple[str, ...]:
    """Concrete models in order. A model the gateway no longer lists goes last:
    the list itself may be outdated, but it must not be the first choice."""
    listed = {item for item in available}
    resolved: list[str] = []
    for item in configured:
        name = latest_in_family(item[len(LATEST_PREFIX):], listed) if item.startswith(LATEST_PREFIX) else item
        if name is not None and name not in resolved:
            resolved.append(name)
    if listed:
        resolved.sort(key=lambda name: name not in listed)
    return tuple(resolved)


# --- failures ---------------------------------------------------------------

KIND_QUOTA = "quota"
KIND_AUTH = "auth"
KIND_RATE = "rate"
KIND_MISSING = "missing"
KIND_NETWORK = "network"
KIND_SERVER = "server"
KIND_OUTPUT = "output"
KIND_REFUSED = "refused"
# The question is at fault, not the model or the account: ask it differently.
QUESTION_KINDS = frozenset({KIND_OUTPUT, KIND_REFUSED})
# First pause and the longest one, in seconds. Quota is probed often enough to
# notice a refill within ten minutes and never hammers an empty account.
_PAUSES: Mapping[str, tuple[int, int]] = {
    KIND_QUOTA: (300, 1800), KIND_AUTH: (900, 7200), KIND_RATE: (30, 900), KIND_MISSING: (3600, 21600),
    KIND_NETWORK: (30, 600), KIND_SERVER: (30, 900), KIND_OUTPUT: (0, 1800), KIND_REFUSED: (0, 0),
}
_QUOTA_RE = re.compile(
    r"quota|insufficient|balance|billing|credit|(?:usage|spending|daily|weekly|monthly)[ _-]?limit|exceeded your (?:current|plan)|"
    r"no available (?:account|channel)|额度|余额|限额|用量已", re.IGNORECASE)
_MODEL_MISSING_RE = re.compile(r"model.{0,60}(?:not found|not exist|unsupported|not supported|unavailable|no access)|"
                               r"(?:unknown|invalid|unsupported) model|model_not_found", re.IGNORECASE)


class ModelError(RuntimeError):
    """One model did not give a usable answer."""

    def __init__(self, kind: str, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


class AiUnavailable(RuntimeError):
    """No configured model can answer now; the caller keeps its own decision."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


def classify_http_failure(status: int, body: str) -> str:
    """Gateways disagree about status codes, so the text decides first."""
    if _QUOTA_RE.search(body) and status in {400, 402, 403, 429, 500, 503}:
        return KIND_QUOTA
    if status == 402:
        return KIND_QUOTA
    if status in {400, 403, 404, 503} and _MODEL_MISSING_RE.search(body) or status == 404:
        return KIND_MISSING
    if status in {401, 403}:
        return KIND_AUTH
    if status == 429:
        return KIND_RATE
    if status in {400, 413, 422}:
        return KIND_REFUSED
    return KIND_SERVER


def pause_seconds(kind: str, failures: int, retry_after: int | None = None) -> int:
    """How long to leave a model alone after its Nth failure in a row."""
    first, longest = _PAUSES.get(kind, _PAUSES[KIND_SERVER])
    if kind == KIND_REFUSED:
        return 0
    if kind == KIND_OUTPUT:
        # A malformed answer is often a one-off; a habit is not.
        return 0 if failures < 3 else min(longest, 300 * 2 ** min(failures - 3, 6))
    pause = min(longest, first * 2 ** min(max(failures, 1) - 1, 10))
    if retry_after is not None:
        pause = max(pause, min(longest, max(1, retry_after)))
    return pause


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def json_object(text: str) -> dict[str, Any]:
    """The JSON object of an answer, tolerating a code fence or a stray sentence."""
    content = _FENCE_RE.sub("", text).strip()
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        raise ModelError(KIND_OUTPUT, "model answer holds no JSON object")
    try:
        data = json.loads(content[start:end + 1])
    except ValueError as exc:
        raise ModelError(KIND_OUTPUT, "model answer is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ModelError(KIND_OUTPUT, "model answer is not a JSON object")
    return data


def parse_groups(content: str, count: int) -> list[list[int]]:
    """Groups of numbers from 1 to ``count``; whatever is not one is left out."""
    groups = json_object(content).get("groups")
    if not isinstance(groups, list):
        raise ModelError(KIND_OUTPUT, "groups are missing")
    result: list[list[int]] = []
    seen: set[int] = set()
    for group in groups:
        members = [item for item in group if type(item) is int and 1 <= item <= count] if isinstance(group, list) else []
        members = [item for item in dict.fromkeys(members) if item not in seen]
        if 2 <= len(members) <= 12:
            seen.update(members)
            result.append(members)
    return result
