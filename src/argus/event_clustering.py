"""Reviewed facts that keep reports apart, and the stable name of a new event.

Which reports belong together is decided by weighted wording in
``event_similarity`` and, for doubtful pairs, by a model in ``event_linker``.
What stands here is what neither may override: two official decisions, two
ministries or two earthquakes are different events however alike they read.
"""

from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Iterable, Mapping

from .event_identity import (
    event_occurrences_compatible, identify_event_occurrence, identify_semantic_event,
)


_SPACE_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_NUMBER_RE = re.compile(
    r"(?P<number>\d+(?:[.,]\d+)?)\s*(?P<unit>%|％|bp|bps|basis\s+points?|基点|个基点|亿元|万亿元|亿|万亿|百万|十亿|"
    r"trillion|billion|million|thousand|bn|mn|tn)?",
    re.IGNORECASE,
)
_CJK_RUN_RE = re.compile(r"[\u3400-\u9fff]{2,}")
_STOPWORDS = frozenset(
    "表示 发布 关于 相关 记者 消息 最新 今日 日前 将在 以及 进行 召开".split()
)
_GENERIC_TITLES = frozenset({
    "politics", "business", "world", "news", "technology", "the weekly cartoon",
    "latest news", "breaking news", "新闻", "国际新闻", "财经", "时政", "科技",
})

# A small, explicit vocabulary makes the deterministic matcher useful across
# the languages used by the reviewed source set.  It is deliberately limited
# to stable institutions, actions and event nouns; it must never become a
# machine translation system or turn a shared generic word into an event key.
_MULTILINGUAL_ALIASES = (
    ("federal reserve", "entity_federal_reserve"),
    ("fomc", "entity_federal_reserve"),
    ("fed", "entity_federal_reserve"),
    ("federal funds", "policy_rate"),
    ("interest rate", "policy_rate"),
    ("bank of japan", "entity_bank_of_japan"),
    ("boj", "entity_bank_of_japan"),
    ("european central bank", "entity_european_central_bank"),
    ("ecb", "entity_european_central_bank"),
    ("people's bank of china", "entity_people_bank_of_china"),
    ("peoples bank of china", "entity_people_bank_of_china"),
    ("pboc", "entity_people_bank_of_china"),
    ("industrial and commercial bank of china", "entity_icbc"),
    ("icbc", "entity_icbc"),
    ("central bank", "central_bank"),
    ("美联储", "entity_federal_reserve"),
    ("联储", "entity_federal_reserve"),
    ("日银", "entity_bank_of_japan"),
    ("日銀", "entity_bank_of_japan"),
    ("日本银行", "entity_bank_of_japan"),
    ("日本銀行", "entity_bank_of_japan"),
    ("欧洲央行", "entity_european_central_bank"),
    ("中国人民银行", "entity_people_bank_of_china"),
    ("工商银行", "entity_icbc"),
    ("中国工商银行", "entity_icbc"),
    ("日本央行", "entity_bank_of_japan"),
    ("日元", "entity_japanese_yen"),
    ("日圆", "entity_japanese_yen"),
    ("央行", "central_bank"),
    ("加息", "action_rate_hike"),
    ("上调利率", "action_rate_hike"),
    ("利上げ", "action_rate_hike"),
    ("rate hike", "action_rate_hike"),
    ("rate hikes", "action_rate_hike"),
    ("raises rates", "action_rate_hike"),
    ("raise rates", "action_rate_hike"),
    ("raises interest rates", "action_rate_hike"),
    ("raise interest rates", "action_rate_hike"),
    ("hikes interest rates", "action_rate_hike"),
    ("hike interest rates", "action_rate_hike"),
    ("raises policy rate", "action_rate_hike"),
    ("raise policy rate", "action_rate_hike"),
    ("hikes policy rate", "action_rate_hike"),
    ("raised rates", "action_rate_hike"),
    ("hiked rates", "action_rate_hike"),
    ("提高利率", "action_rate_hike"),
    ("利率上调", "action_rate_hike"),
    ("降息", "action_rate_cut"),
    ("下调利率", "action_rate_cut"),
    ("利下げ", "action_rate_cut"),
    ("rate cut", "action_rate_cut"),
    ("rate cuts", "action_rate_cut"),
    ("cuts rates", "action_rate_cut"),
    ("cuts interest rates", "action_rate_cut"),
    ("cut interest rates", "action_rate_cut"),
    ("lowers interest rates", "action_rate_cut"),
    ("lower interest rates", "action_rate_cut"),
    ("cuts policy rate", "action_rate_cut"),
    ("cut policy rate", "action_rate_cut"),
    ("lowers policy rate", "action_rate_cut"),
    ("lowers rates", "action_rate_cut"),
    ("cut rates", "action_rate_cut"),
    ("降低利率", "action_rate_cut"),
    ("利率下调", "action_rate_cut"),
    ("维持利率", "action_rate_hold"),
    ("利率不变", "action_rate_hold"),
    ("rate hold", "action_rate_hold"),
    ("holds rates", "action_rate_hold"),
    ("keeps policy rate", "action_rate_hold"),
    ("holds policy rate", "action_rate_hold"),
    ("rate unchanged", "action_rate_hold"),
    ("unchanged", "action_rate_hold"),
    ("据え置き", "action_rate_hold"),
    ("维持政策利率", "action_rate_hold"),
    ("利率上げ", "action_rate_hike"),
    ("注资", "action_capital_injection"),
    ("增资", "action_capital_injection"),
    ("増資", "action_capital_injection"),
    ("capital injection", "action_capital_injection"),
    ("injects", "action_capital_injection"),
    ("event decision", "action_decision"),
    ("policy decision", "action_decision"),
    ("decision", "action_decision"),
    ("决议", "action_decision"),
    ("会合", "action_decision"),
    ("earthquake", "event_earthquake"),
    ("地震", "event_earthquake"),
    ("explosion", "event_explosion"),
    ("爆炸", "event_explosion"),
    ("resigns", "event_resignation"),
    ("resignation", "event_resignation"),
    ("辞职", "event_resignation"),
    ("sanctions", "event_sanctions"),
    ("制裁", "event_sanctions"),
    ("ceasefire", "event_ceasefire"),
    ("停火", "event_ceasefire"),
    ("election", "event_election"),
    ("选举", "event_election"),
    ("大选", "event_election"),
    ("tariff", "event_tariff"),
    ("tariffs", "event_tariff"),
    ("关税", "event_tariff"),
)

_FINANCE_MINISTRY_RE = re.compile(
    r"\b(?:finance ministry|ministry of finance|treasury department)\b|财政部|財政部|财务省|財務省"
)
_FINANCE_MINISTRY_ALIASES = (
    ("CN", r"(?:\b(?:china(?:['’]s)?|chinese)\s+(?:finance ministry|ministry of finance)\b|"
           r"\bministry of finance (?:of |in )?china\b|(?:中国|中國|中华人民共和国|中華人民共和國)(?:财政部|財政部))"),
    ("JP", r"(?:\b(?:japan(?:['’]s)?|japanese)\s+(?:finance ministry|ministry of finance)\b|"
           r"\bministry of finance (?:of |in )?japan\b|(?:日本)?(?:财务省|財務省)|日本(?:财政部|財政部))"),
    ("US", r"(?:\b(?:u\.?s\.?|united states|american)\s+(?:finance ministry|ministry of finance|treasury(?: department)?)\b|"
           r"\b(?:finance ministry|ministry of finance|treasury department) of (?:the )?united states\b|"
           r"(?:美国|美國)(?:财政部|財政部))"),
    ("GB", r"\b(?:british|uk|united kingdom)\s+(?:finance ministry|ministry of finance)\b|英国财政部|英國財政部"),
    ("DE", r"\b(?:german|germany'?s)\s+(?:finance ministry|ministry of finance)\b|德国财政部|德國財政部"),
    ("FR", r"\b(?:french|france'?s)\s+(?:finance ministry|ministry of finance)\b|法国财政部|法國財政部"),
    ("IN", r"\b(?:indian|india'?s)\s+(?:finance ministry|ministry of finance)\b|印度财政部|印度財政部"),
    ("AU", r"\b(?:australian|australia(?:['’]s)?)\s+(?:finance ministry|ministry of finance|treasury)\b|澳大利亚财政部|澳大利亞財政部"),
    ("CA", r"\b(?:canadian|canada(?:['’]s)?)\s+(?:finance ministry|ministry of finance)\b|加拿大财政部|加拿大財政部"),
    ("KR", r"\b(?:south korean|south korea(?:['’]s)?)\s+(?:finance ministry|ministry of finance)\b|韩国财政部|韓國財政部"),
    ("SG", r"\b(?:singaporean|singapore(?:['’]s)?)\s+(?:finance ministry|ministry of finance)\b|新加坡财政部|新加坡財政部"),
)
_FINANCE_COUNTRY_REGIONS = frozenset({"CN", "JP", "US", "GB", "DE", "FR", "IN", "AU", "CA", "KR", "SG"})


def _finance_ministry_scope(item: Mapping[str, Any]) -> tuple[bool, frozenset[str]]:
    text = _text(f"{item.get('title', '')} {item.get('summary', '')}")
    countries = frozenset(country for country, pattern in _FINANCE_MINISTRY_ALIASES if re.search(pattern, text))
    present = bool(countries or _FINANCE_MINISTRY_RE.search(text))
    if present and not countries:
        region = str(item.get("region", "")).upper().strip()
        if region in _FINANCE_COUNTRY_REGIONS:
            countries = frozenset({region})
    return present, countries


def _finance_region(item: Mapping[str, Any]) -> str:
    _, countries = _finance_ministry_scope(item)
    return next(iter(countries)) if len(countries) == 1 else ""


def _canonical_terms(value: Any, finance_region: str = "") -> frozenset[str]:
    """Return reviewed multi-word signals before they are split into tokens."""
    return frozenset(
        term
        for term in re.findall(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+", _canonicalize(value, finance_region))
        if term.startswith(("entity_", "action_", "event_", "policy_"))
    )


_ALIAS_PATTERNS = tuple(
    (re.compile(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])" if alias.isascii() else re.escape(alias)), f" {canonical} ")
    for alias, canonical in sorted(_MULTILINGUAL_ALIASES, key=lambda pair: len(pair[0]), reverse=True)
)
_FINANCE_MINISTRY_PATTERNS = tuple(
    (re.compile(pattern), f" entity_finance_ministry_{country.lower()} ") for country, pattern in _FINANCE_MINISTRY_ALIASES
)


@lru_cache(maxsize=8192)
def _canonicalize_text(value: str, finance_region: str) -> str:
    text = _text(value)
    for expression, canonical in _FINANCE_MINISTRY_PATTERNS:
        text = expression.sub(canonical, text)
    text = _FINANCE_MINISTRY_RE.sub(
        f" entity_finance_ministry_{finance_region.lower()} " if finance_region else " finance_ministry ", text
    )
    for expression, canonical in _ALIAS_PATTERNS:
        text = expression.sub(canonical, text)
    return _SPACE_RE.sub(" ", text).strip()


def _canonicalize(value: Any, finance_region: str = "") -> str:
    """Replace only reviewed cross-language aliases with stable signal terms."""
    return _canonicalize_text(str(value or ""), finance_region)


def generic_event_title(title: str) -> bool:
    return _text(title) in _GENERIC_TITLES


# Public vocabulary used by the persistence and presentation layers.  The
# implementation name remains explicit for callers that need to distinguish a
# clustered projection from a future persisted Event aggregate.


def _text(value: Any) -> str:
    return _SPACE_RE.sub(" ", unicodedata.normalize("NFKC", str(value or "")).casefold()).strip()


def _tokens(value: str) -> frozenset[str]:
    normalized = _canonicalize(value)
    raw = _TOKEN_RE.findall(normalized)
    result = {token for token in raw if token and token not in _STOPWORDS}
    cjk = "".join(token for token in raw if len(token) == 1 and ord(token) >= 0x3400)
    result.update(cjk[index : index + 2] for index in range(max(0, len(cjk) - 1)))
    for run in _CJK_RUN_RE.findall(normalized):
        if run not in _STOPWORDS and len(run) <= 12:
            result.add(run)
    return frozenset(result)


def _numbers(item: Mapping[str, Any]) -> frozenset[str]:
    """Return unit-normalized figures while preserving incompatible values."""
    text = _text(f"{item.get('title', '')} {item.get('summary', '')}")
    multipliers = {
        "万亿元": Decimal("1e12"), "trillion": Decimal("1e12"), "tn": Decimal("1e12"),
        "亿元": Decimal("1e8"), "billion": Decimal("1e9"), "bn": Decimal("1e9"), "十亿": Decimal("1e9"),
        "亿": Decimal("1e8"), "million": Decimal("1e6"), "mn": Decimal("1e6"), "百万": Decimal("1e6"),
        "万亿": Decimal("1e12"), "thousand": Decimal("1e3"),
    }
    values: set[str] = set()
    for match in _NUMBER_RE.finditer(text):
        try:
            number = Decimal(match.group("number").replace(",", ""))
        except InvalidOperation:
            continue
        unit = (match.group("unit") or "").replace("％", "%").lower().replace(" ", "")
        if unit == "%":
            values.add(f"pct:{number.normalize()}")
        elif unit in {"bp", "bps", "basispoints", "basispoint", "基点", "个基点"}:
            values.add(f"bp:{number.normalize()}")
        elif unit in multipliers:
            values.add(f"amount:{(number * multipliers[unit]).normalize()}")
        else:
            values.add(f"number:{number.normalize()}")
    return frozenset(values)


def _entities(item: Mapping[str, Any]) -> frozenset[str]:
    finance_region = _finance_region(item)
    attrs = item.get("attributes")
    if isinstance(attrs, Mapping):
        explicit = attrs.get("entities")
        if isinstance(explicit, (list, tuple, set)):
            values = {_canonicalize(value, finance_region) for value in explicit if str(value).strip()}
            if values:
                return frozenset(values) | frozenset(
                    term for term in _canonical_terms(
                        f"{item.get('title', '')} {item.get('summary', '')}", finance_region
                    ) if term.startswith("entity_")
                )
    title = _canonicalize(f"{item.get('title', '')} {item.get('summary', '')}", finance_region)
    # Keep longer CJK runs as coarse entities.  This is intentionally light;
    # richer NER can be layered on later without changing this interface.
    return (
        frozenset(run for run in _CJK_RUN_RE.findall(title) if run not in _STOPWORDS)
        | frozenset(term for term in _canonical_terms(title) if term.startswith("entity_"))
    )


def _canonical_actions(item: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(
        term for term in _canonical_terms(
            f"{item.get('title', '')} {item.get('summary', '')}"
        ) if term.startswith("action_")
    )




def _explicit_entities(item: Mapping[str, Any]) -> frozenset[str]:
    attributes = item.get("attributes")
    values = attributes.get("entities") if isinstance(attributes, Mapping) else None
    if not isinstance(values, (list, tuple, set)):
        return frozenset()
    region = _finance_region(item)
    return frozenset(_canonicalize(value, region) for value in values if str(value).strip())


def _first_published(item: Mapping[str, Any]) -> int:
    """A corrected report is dated by its correction, what it is about is not."""
    attributes = item.get("attributes")
    first = attributes.get("first_published_at") if isinstance(attributes, Mapping) else None
    return first if type(first) is int else int(item.get("published_at", 0) or 0)


def reports_conflict(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Reviewed facts that make two reports different events however similar they read."""
    left_at, right_at = _first_published(left), _first_published(right)
    if event_occurrences_compatible(identify_event_occurrence(left), identify_event_occurrence(right), apart=abs(left_at - right_at)) is False:
        return True
    # Section headings and recurring columns identify a format, not an event.
    if generic_event_title(str(left.get("title", ""))) or generic_event_title(str(right.get("title", ""))):
        return True
    finance_left, countries_left = _finance_ministry_scope(left)
    finance_right, countries_right = _finance_ministry_scope(right)
    if finance_left and finance_right and countries_left and countries_right and countries_left != countries_right:
        return True
    entities_left, entities_right = _explicit_entities(left), _explicit_entities(right)
    if entities_left and entities_right and 3 * len(entities_left & entities_right) < len(entities_left | entities_right):
        return True
    semantic_left = identify_semantic_event(str(left.get("title", "")), str(left.get("summary", "")))
    semantic_right = identify_semantic_event(str(right.get("title", "")), str(right.get("summary", "")))
    if semantic_left is not None and semantic_right is not None:
        return not semantic_left.compatible(semantic_right, left_at, right_at)
    decisive_left = {term for term in _title_actions(left) if term.startswith("action_rate_")}
    decisive_right = {term for term in _title_actions(right) if term.startswith("action_rate_")}
    return bool(decisive_left and decisive_right and decisive_left.isdisjoint(decisive_right))


def _title_actions(item: Mapping[str, Any]) -> frozenset[str]:
    return frozenset(term for term in _canonical_terms(str(item.get("title", ""))) if term.startswith("action_"))


def _report_id(item: Mapping[str, Any]) -> str:
    external = str(item.get("external_id", "")).strip()
    identity = external or str(item.get("url", "")).strip() or f"{item.get('source_id', '')}|{item.get('title', '')}|{item.get('published_at', 0)}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _tier(value: Any) -> str:
    tier = str(value or "secondary").strip().lower()
    return tier if tier in {"primary", "secondary", "social"} else "secondary"


def event_evidence_score(
    importance: Any = 3, urgency: Any = 2, relevance: Any = 3, confidence: Any = 0.5
) -> float:
    """Score durable triage evidence with the same defaults for every projection."""
    def numeric(value: Any, default: float) -> float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result = float(value)
            if math.isfinite(result):
                return result
        return default

    return (
        numeric(importance, 3) * 0.35
        + numeric(urgency, 2) * 0.15
        + numeric(relevance, 3) * 0.25
        + max(0.0, min(1.0, numeric(confidence, 0.5))) * 0.5
    )


def event_aggregate_score(base_score: float, independent_source_count: int) -> float:
    """Add bounded independent-source corroboration to the strongest evidence."""
    return round(
        base_score + min(0.75, 0.25 * math.log2(max(1, independent_source_count))), 4
    )


def _score(item: Mapping[str, Any]) -> float:
    return event_evidence_score(
        item.get("importance", 3), item.get("urgency", 2),
        item.get("relevance", 3), item.get("confidence", 0.5),
    )


def _bounded_score(value: Any, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(1, min(5, value))


def _bounded_float(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(0.0, min(1.0, float(value)))


def event_fingerprint(item: Mapping[str, Any]) -> str:
    """The name under which a report opens an event. Reports are grouped by
    ``event_similarity``; this only has to be stable for the same headline."""
    title, summary = str(item.get("title", "")).strip(), str(item.get("summary", ""))
    published_at = int(item.get("published_at", 0) or 0)
    occurrence = identify_event_occurrence(item)
    semantic = identify_semantic_event(title, summary)
    if occurrence is not None:
        value = occurrence.key
    elif semantic is not None:
        value = f"{semantic.dated_key(published_at)}:{semantic.action}:{published_at // 21600}"
    else:
        region = _finance_region(item)
        signals = sorted(_tokens(f"{title} {summary}") | _canonical_terms(f"{title} {summary}", region) | _numbers(item) | _entities(item))
        value = "|".join([",".join(signals or sorted(_tokens(title))[:24]), _text(item.get("topic", "general")),
                          _text(item.get("region", "GLOBAL")).upper(), str(published_at // 86400)])
        if generic_event_title(title[:500]):
            value += f"|{_report_id(item)}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def report_relation(item: Mapping[str, Any], known_sources: Iterable[str]) -> str:
    """How a report stands to its event: official word, another newsroom, or one we had already."""
    tier = _tier(item.get("source_tier"))
    if tier == "primary":
        return "primary"
    if str(item.get("source_id", "")) in set(known_sources):
        return "updates"
    return "social" if tier == "social" else "corroborates"
