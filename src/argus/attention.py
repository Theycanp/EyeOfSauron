"""Decide which events may interrupt the reader.

Rules used to notify on a single headline match, which pushed "record-breaking"
summaries at top priority and stayed silent on events no pattern described.
Here the unit is the event: how much it matters, how many independent
publishers confirm it, whether something actually happened, whether it is
fresh, and whether the reader was already told about the same story.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Mapping, Sequence

from .news_assessment import (
    KIND_DATA, KIND_EVENT, KIND_MEDIA, ReportSignal, event_salience, independent_voices,
)


@dataclass(frozen=True, slots=True)
class AttentionSettings:
    """Reader-facing policy. Stored in SQLite and editable from the console."""

    enabled: bool = True
    push_score: float = 66.0
    corroborated_score: float = 60.0
    corroborated_publishers: int = 3
    urgent_score: float = 84.0
    max_age_minutes: int = 480
    daily_limit: int = 8
    story_cooldown_hours: int = 20
    # A silent message at eight in the morning about the night's session.
    market_brief: bool = True
    # Broad headline rules only hint; they no longer notify by themselves.
    # Rules not listed here are explicit subscriptions and still notify directly.
    gated_rules: tuple[str, ...] = (
        "bloomberg_breaking", "global_breaking", "official_news_critical", "fed_policy_release")

    def __post_init__(self) -> None:
        bounds: tuple[tuple[str, float, float], ...] = (
            ("push_score", 30, 100), ("corroborated_score", 30, 100), ("corroborated_publishers", 2, 10),
            ("urgent_score", 40, 100), ("max_age_minutes", 10, 2880), ("daily_limit", 0, 50),
            ("story_cooldown_hours", 0, 168),
        )
        for name, low, high in bounds:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"attention setting {name} must be between {low} and {high}")
        for name in ("corroborated_publishers", "max_age_minutes", "daily_limit", "story_cooldown_hours"):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"attention setting {name} must be an integer")
        if type(self.enabled) is not bool or type(self.market_brief) is not bool:
            raise ValueError("attention switches must be boolean")
        if self.corroborated_score > self.push_score or self.urgent_score < self.push_score:
            raise ValueError("attention scores must satisfy corroborated <= push <= urgent")
        if len(self.gated_rules) > 100 or any(not isinstance(item, str) or not 1 <= len(item) <= 64 for item in self.gated_rules):
            raise ValueError("attention gated rules are invalid")

    def to_payload(self) -> dict[str, Any]:
        return {**asdict(self), "gated_rules": list(self.gated_rules)}

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> AttentionSettings:
        known = {item.name for item in fields(cls)}
        unknown = set(payload) - known
        if unknown:
            raise ValueError(f"unknown attention settings: {', '.join(sorted(unknown))}")
        values = dict(payload)
        if "gated_rules" in values:
            if not isinstance(values["gated_rules"], (list, tuple)):
                raise ValueError("attention gated rules are invalid")
            values["gated_rules"] = tuple(values["gated_rules"])
        return cls(**values)

    @classmethod
    def from_json(cls, payload: str) -> AttentionSettings:
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("attention settings payload is invalid")
        return cls.from_payload(data)


@dataclass(frozen=True, slots=True)
class AttentionReport:
    observation_id: int
    title: str
    summary: str
    url: str
    publisher: str
    source_id: str
    source_tier: str
    published_at: int
    fetched_at: int
    salience: float
    kind: str
    realized: bool
    reasons: tuple[str, ...] = ()
    rule_hint: str | None = None
    notifiable: bool = True
    casualties: int = 0

    @property
    def interruptible(self) -> bool:
        return self.notifiable and self.realized and self.kind in {KIND_EVENT, KIND_DATA}


@dataclass(frozen=True, slots=True)
class EventJudgement:
    """Optional model opinion about one event, already validated."""

    importance: int
    interrupt: bool
    headline_zh: str
    reason_zh: str
    # What happened since the reader was last told, and how much that changes:
    # 0 nothing, 1 a detail, 2 worth knowing, 3 another situation.
    news_zh: str = ""
    change: int = 0
    certainty: str = "confirmed"  # confirmed | claimed | disputed
    # Another event the reader was told about that this one repeats or continues.
    same_as: str | None = None
    wake: bool = False  # worth waking the reader for


@dataclass(frozen=True, slots=True)
class RecentPush:
    event_key: str
    pushed_at: int
    score: float
    similarity: float
    # Strongest single report the reader was shown; more publishers repeating
    # the same fact later must not count as a new development.
    salience: float = 60.0
    # How often the reader was told about this event in the last day.
    times: int = 1
    # Highest toll known when it was pushed, also from reports too old to be weighed now.
    toll: int = 0


@dataclass(frozen=True, slots=True)
class AttentionDecision:
    outcome: str  # push | hold | suppress
    score: float
    priority: int | None
    publishers: int
    reasons: tuple[str, ...]
    headline: AttentionReport
    # True when only a model opinion is missing before the event could be pushed.
    judgement_useful: bool = False
    # The reader knows the event; this is about what has changed since.
    follow_up: bool = False
    # May ring at night.
    wakes: bool = False


# How far below the confirmed-push line an event may be and still be reviewed.
REVIEW_MARGIN = 25.0
_AI_LEVELS = {1: 8.0, 2: 26.0, 3: 46.0, 4: 66.0, 5: 90.0}


# A second message about the same event needs a real turn, and some distance.
FOLLOW_UP_AFTER = 600
# For one story, however many events it was split into; the second needs the gravest kind of news.
FOLLOW_UPS_A_DAY = 2


def toll_exploded(told: int, now_known: int) -> bool:
    """The reader's picture of a disaster is wrong, not merely out of date."""
    return now_known >= 10 and (now_known >= 3 * max(1, told) or any(told < mark <= now_known for mark in (100, 1000, 10000)))


def reported_tolls(reports: Sequence[AttentionReport], since: int) -> tuple[int, int]:
    """Highest toll reported up to ``since`` and the one two publishers, or an
    official source, state afterwards."""
    before = max((report.casualties for report in reports if report.published_at <= since), default=0)
    later = sorted((report.casualties for report in reports if report.published_at > since and report.casualties), reverse=True)
    voices = {report.publisher for report in reports if report.published_at > since and report.casualties > before}
    official = any(report.source_tier == "primary" and report.casualties > before for report in reports if report.published_at > since)
    if not later or (len(voices) < 2 and not official):
        return before, before
    return before, later[0] if official or len(later) < 2 else later[1]


def blended_score(score: float, judgement: EventJudgement | None) -> float:
    """A model opinion counts as much as the rules, never more."""
    return score if judgement is None else round(0.5 * score + 0.5 * _AI_LEVELS[judgement.importance], 2)


def decide_attention(
    reports: Sequence[AttentionReport], *, now: int, settings: AttentionSettings,
    recent_pushes: Sequence[RecentPush] = (), previous_push: RecentPush | None = None,
    judgement: EventJudgement | None = None, printed_at: int | None = None,
) -> AttentionDecision:
    """Pure policy: the same evidence always yields the same decision."""
    if not reports:
        raise ValueError("an attention decision needs at least one report")
    base, evidence = event_salience([
        ReportSignal(report.salience, report.publisher, report.published_at, report.kind, report.source_tier, report.title)
        for report in reports
    ])
    confirming = [report for report in reports if report.kind not in {"routine", "lifestyle"} and report.publisher.strip()]
    publishers = len({report.publisher.strip().casefold() for report in confirming})
    # A reprinted agency story is one confirmation, whoever prints it.
    voices = independent_voices([(report.publisher, report.title) for report in confirming])
    fresh = [report for report in reports
             if report.interruptible and 0 <= now - report.published_at <= settings.max_age_minutes * 60]
    headline = max(fresh or reports, key=lambda report: (
        report.salience + (5.0 if report.interruptible else 0.0), report.published_at, -report.observation_id))
    reasons = [*headline.reasons[:4], *evidence]
    score = base
    if any(report.rule_hint for report in fresh):
        score = min(100.0, score + 4.0)
        reasons.append("命中突发规则")
    if judgement is not None:
        score = blended_score(score, judgement)
        reasons.append(f"AI 评估重要度 {judgement.importance}/5")

    def result(outcome: str, reason: str, *, priority: int | None = None, useful: bool = False,
               follow_up: bool = False) -> AttentionDecision:
        wakes = judgement.wake if judgement is not None else priority == 5 and voices >= settings.corroborated_publishers
        return AttentionDecision(outcome, round(score, 2), priority, publishers,
                                 tuple(dict.fromkeys([*reasons, reason])), headline, useful, follow_up, wakes)

    if not settings.enabled:
        return result("hold", "推送策略已停用")
    if not fresh:
        return result("hold", "没有新近已落地的报道")
    day = [push for push in recent_pushes if now - push.pushed_at < 86400]
    # Once half of the daily allowance is used, later events must earn more.
    pressure = max(0, len(day) - settings.daily_limit // 2) * 2.0
    needed = settings.push_score
    if voices >= settings.corroborated_publishers:
        needed = settings.corroborated_score
    needed += pressure
    strongest = max(report.salience for report in fresh)
    # The rules must find an event plausible before a model is asked, and an
    # approval lowers the bar instead of replacing it.
    useful = judgement is None and score >= settings.corroborated_score - REVIEW_MARGIN
    minimum = 40.0
    # The gravest events are never lost to wording the rules do not know, nor to
    # a busy day. One unproven voice alone still has to wait for a second.
    grave = judgement is not None and judgement.interrupt and judgement.importance == 5 and (
        voices >= 2 or headline.source_tier == "primary" or base >= settings.corroborated_score - REVIEW_MARGIN
        or judgement.certainty == "confirmed")
    if judgement is not None and judgement.interrupt and base >= settings.corroborated_score - REVIEW_MARGIN:
        needed -= 14.0 if judgement.importance == 5 else 6.0
        minimum = 20.0
    elif judgement is not None and judgement.importance >= 4:
        # On labelled days four in ten "important, but can wait" events were
        # major ones, so that answer raises the bar instead of closing it.
        needed += 8.0
    if previous_push is not None:
        # The reader already knows; only another situation is worth a second push.
        told, toll = reported_tolls(reports, previous_push.pushed_at)
        told = max(told, previous_push.toll)
        turned = judgement is not None and judgement.change >= 3 and judgement.interrupt and judgement.importance >= 4
        # Numbers speak for themselves unless a model has read them and disagrees.
        exploded = toll_exploded(told, toll) and (judgement is None or judgement.change >= 2)
        unread = judgement is None and any(report.published_at > previous_push.pushed_at for report in fresh)
        # A stronger headline is mostly another outlet's wording, so without a model that has read
        # both there is no second message; when it answers again, it is asked.
        if not turned and not exploded:
            return result("suppress", "本事件已推送过", useful=unread)
        if now - previous_push.pushed_at < FOLLOW_UP_AFTER:
            return result("hold", "刚推送过，稍后再看是否有变化")
        if previous_push.times > FOLLOW_UPS_A_DAY or (previous_push.times == FOLLOW_UPS_A_DAY and judgement is not None and judgement.importance < 5):
            return result("suppress", "这件事今天已续报过")
        return result("push", "有重大变化", priority=5 if score >= settings.urgent_score else 4, useful=unread, follow_up=True)
    if printed_at is not None and not (judgement is not None and judgement.change >= 3):
        # A digest has told it already. Without a model only news from after it counts.
        if judgement is not None or not any(report.published_at > printed_at for report in fresh):
            return result("suppress", "日报里已经写过，没有重大进展")
    related = max((push for push in recent_pushes
                   if push.similarity >= 0.24 and now - push.pushed_at < settings.story_cooldown_hours * 3600),
                  key=lambda push: push.similarity, default=None)
    # Shared words are the fallback; a model that read both headlines knows better.
    if judgement is None and previous_push is None and related is not None and (
            score < max(needed + 10.0, related.score + 6.0) or strongest < related.salience + 10.0):
        return result("suppress", "同一话题近期已推送", useful=False)
    if grave and len(day) < 3 * max(1, settings.daily_limit):
        return result("push", "重大事件", priority=5 if score >= settings.urgent_score or voices >= 2 else 4)
    if len(day) >= settings.daily_limit and score < settings.urgent_score + 6.0:
        return result("hold", "已达到每日推送上限", useful=useful)
    if judgement is not None and judgement.importance <= 3 and score < settings.urgent_score:
        return result("hold", "AI 认为不必打断")
    if score < needed or strongest < minimum:
        return result("hold", f"未达到推送线 {needed:.0f}", useful=useful)
    priority = 5 if score >= settings.urgent_score else 4
    return result("push", "达到推送线", priority=priority, useful=useful)


UNREVIEWED = "AI 暂不可用，按规则判断"
_DOUBT = {"claimed": "目前只有一方说法，尚未得到证实。", "disputed": "各方说法不一，情况还不清楚。"}


def attention_message(decision: AttentionDecision, reports: Sequence[AttentionReport],
                      judgement: EventJudgement | None = None) -> tuple[str, str]:
    """What the phone shows: what happened, why it matters, how sure it is, who says so."""
    headline = decision.headline
    title = judgement.headline_zh if judgement is not None and judgement.headline_zh else headline.title
    if decision.follow_up:
        title = f"续报：{title}"
    publishers = list(dict.fromkeys(report.publisher for report in sorted(
        reports, key=lambda item: item.published_at) if report.publisher and report.kind != KIND_MEDIA)) or [headline.publisher]
    parts = []
    if judgement is not None and judgement.reason_zh:
        if decision.follow_up and judgement.news_zh:
            parts.append(f"新进展：{judgement.news_zh}")
        parts.append(judgement.reason_zh)
        if judgement.certainty in _DOUBT:
            parts.append(_DOUBT[judgement.certainty])
    elif headline.summary:
        summary = " ".join(headline.summary.split())
        parts.append(summary if len(summary) <= 300 else summary[:299].rstrip() + "…")
    if judgement is None and UNREVIEWED in decision.reasons:
        parts.append("（AI 暂时不可用，这条按规则推送，未经核对和翻译）")
    shown = "、".join(publishers[:4])
    parts.append(f"来源：{shown}" + (f" 等 {len(publishers)} 家" if len(publishers) > 4 else ""))
    return title[:220], "\n".join(parts)


def with_similarity(pushes: Sequence[RecentPush], similarity: Mapping[str, float]) -> tuple[RecentPush, ...]:
    return tuple(replace(push, similarity=similarity.get(push.event_key, 0.0)) for push in pushes)
