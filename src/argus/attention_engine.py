"""Application service that turns event changes into at most a few pushes."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, replace
from typing import Collection, Mapping, Protocol, Sequence

from .ai_gateway import MAX_REFUSALS, ask_in_parts
from .ai_models import AiUnavailable
from .attention import (
    AttentionDecision, AttentionReport, AttentionSettings, EventJudgement, RecentPush, attention_message,
    decide_attention, with_similarity,
)
from .event_judge import JUDGE_PROMPT, EventJudge, JudgeCandidate
from .sqlite_attention import SQLiteAttention, StoredJudgement
from .util import now_epoch


LOGGER = logging.getLogger("argus.attention")
REPORT_WINDOW_SECONDS = 24 * 3600
PUSH_BATCH = 8
# An event the model skipped is asked about again, but not every few seconds.
REVIEW_RETRY_SECONDS = 300
# Added to the push line while a wanted model review cannot be had.
UNREVIEWED_MARGIN = 6.0
DIGEST_REVIEW_EVENTS = 40
DIGEST_REVIEW_BATCH = 20


class EventSimilarityIndex(Protocol):
    def event_similarity(self, event_key: str, others: Sequence[str]) -> Mapping[str, float]: ...


@dataclass(frozen=True, slots=True)
class _Pending:
    event_key: str
    reports: tuple[AttentionReport, ...]
    recent: tuple[RecentPush, ...]
    previous: RecentPush | None


def judge_candidate(event_key: str, reports: Sequence[AttentionReport], now: int) -> JudgeCandidate:
    ranked = sorted(reports, key=lambda item: (-item.salience, -item.published_at, item.observation_id))
    titles: list[str] = []
    seen: set[str] = set()
    for report in ranked:
        if report.publisher not in seen or len(titles) < 2:
            titles.append(report.title)
            seen.add(report.publisher)
    return JudgeCandidate(
        event_key, tuple(dict.fromkeys(titles))[:4], next((item.summary for item in ranked if item.summary), ""),
        tuple(dict.fromkeys(item.publisher for item in ranked)),
        max(0, (now - max(item.published_at for item in ranked)) // 60), len(reports), ranked[0].salience)


def judgement_is_current(stored: StoredJudgement | None, reports: int, publishers: int, strongest: float) -> bool:
    """Ask again only when the evidence grew enough to change an editor's mind."""
    return (stored is not None and publishers <= stored.publishers + 1 and reports < max(4, stored.report_count * 3)
            and strongest < stored.strongest + 12.0)


class AttentionEngine:
    def __init__(self, repository: SQLiteAttention, similarity: EventSimilarityIndex, *, topic: str,
                 judge: EventJudge | None = None) -> None:
        self.repository = repository
        self.similarity = similarity
        self.topic = topic
        self.judge = judge
        self._refused: Counter[str] = Counter()

    def _pending(self, event_key: str, now: int, settings: AttentionSettings) -> _Pending | None:
        reports = tuple(self.repository.list_attention_reports(event_key, since=now - REPORT_WINDOW_SECONDS))
        if not reports:
            return None
        horizon = now - max(24, settings.story_cooldown_hours) * 3600
        pushes = self.repository.list_recent_pushes(horizon)
        previous = next((push for push in pushes if push.event_key == event_key), None)
        previous = previous or self.repository.direct_alert(event_key, now - REPORT_WINDOW_SECONDS)
        others = [push for push in pushes if push.event_key != event_key]
        similar = self.similarity.event_similarity(event_key, [push.event_key for push in others])
        return _Pending(event_key, reports, with_similarity(others, similar), previous)

    def _decide(self, pending: _Pending, now: int, settings: AttentionSettings,
                judgement: EventJudgement | None, *, unreviewed: bool = False) -> AttentionDecision:
        if unreviewed:
            # Rules alone are wrong more often, and the review is only delayed.
            settings = replace(
                settings, push_score=min(settings.urgent_score, settings.push_score + UNREVIEWED_MARGIN),
                corroborated_score=min(settings.urgent_score, settings.corroborated_score + UNREVIEWED_MARGIN))
        return decide_attention(pending.reports, now=now, settings=settings, recent_pushes=pending.recent,
                                previous_push=pending.previous, judgement=judgement)

    async def review(self, candidates: Sequence[JudgeCandidate], *, purpose: str) -> Mapping[str, EventJudgement]:
        """One bounded question; any failure leaves the rules in charge."""
        if self.judge is None or not candidates:
            return {}
        judge, gathered = self.judge, {}  # type: ignore[var-annotated]

        async def ask(part: Sequence[JudgeCandidate]) -> Collection[str]:
            judgements, model = await judge.judge(part, purpose=purpose)
            self.repository.save_judgements(
                judgements, model=model, prompt_version=JUDGE_PROMPT.version, now=now_epoch(),
                counts={item.event_key: (item.report_count, len(item.publishers), item.strongest) for item in part})
            gathered.update(judgements)
            return judgements.keys()

        try:
            await ask_in_parts(ask, candidates, lambda item: item.event_key, self._refused)
        except AiUnavailable as exc:
            LOGGER.warning("event_judge_unavailable purpose=%s events=%d kind=%s", purpose, len(candidates), exc.kind)
        return gathered

    async def review_digest_window(self, since: int, until: int, now: int) -> None:
        """Ask for an opinion on the leading events before a digest is composed.

        Also called through the day, so a digest does not depend on the gateway
        answering at the one minute it is written.
        """
        page = self.repository.database.list_event_page(
            since=since, until=until, sort="importance", limit=DIGEST_REVIEW_EVENTS, reports_per_event=1)
        await self.review_digest_events([item.event.event_key for item in page.items], since, now)

    async def review_digest_events(self, keys: Sequence[str], since: int, now: int) -> None:
        """Ask about these events unless a current opinion is stored."""
        settings, _ = self.repository.database.ai.load_settings()
        if not keys or not settings.review_digest or self.judge is None or not self.judge.ready():
            return
        stored = self.repository.get_judgements(keys)
        candidates = []
        for key in keys:
            reports = self.repository.list_attention_reports(key, since=since)
            publishers = len({report.publisher for report in reports})
            if reports and not judgement_is_current(
                    stored.get(key), len(reports), publishers, max(report.salience for report in reports)):
                candidates.append(judge_candidate(key, reports, now))
        for offset in range(0, len(candidates), DIGEST_REVIEW_BATCH):
            await self.review(candidates[offset:offset + DIGEST_REVIEW_BATCH], purpose="digest")

    async def process_once(self, now: int | None = None, *, also: Sequence[str] = ()) -> int:
        """Consider every event that changed; returns the number of pushes queued.
        ``also`` names events that changed without receiving a new report."""
        now = now_epoch() if now is None else now
        settings, _ = self.repository.load_settings()
        ai, _ = self.repository.database.ai.load_settings()
        wanted = ai.review_pushes and self.judge is not None
        ready = wanted and self.judge is not None and self.judge.ready()
        changed, reached = self.repository.list_changed_events()
        keys = list(dict.fromkeys([*changed, *also]))
        if not wanted:
            # Review was switched off: what waited for it is decided by the rules.
            keys.extend(key for key in self.repository.list_events_needing_review(
                since=now - settings.max_age_minutes * 60) if key not in keys)
        elif ready:
            # The gateway answers again: look once more at what the rules alone
            # held back while it did not, as long as it is still news.
            waiting_since = now - settings.max_age_minutes * 60
            keys.extend(key for key in self.repository.list_events_needing_review(
                since=waiting_since, until=now - REVIEW_RETRY_SECONDS) if key not in keys)
        pushed = 0
        waiting: list[tuple[_Pending, AttentionDecision]] = []
        for key in keys:
            pending = self._pending(key, now, settings)
            if pending is None:
                continue
            stored = self.repository.get_judgements([key]).get(key)
            publishers = len({item.publisher for item in pending.reports})
            judgement = stored.judgement if stored is not None and judgement_is_current(
                stored, len(pending.reports), publishers, max(item.salience for item in pending.reports)) else None
            decision = self._decide(pending, now, settings, judgement)
            useful = (wanted and judgement is None and self._refused[key] < MAX_REFUSALS
                      and (decision.judgement_useful or decision.outcome == "push"))
            if useful and ready:
                waiting.append((pending, decision))
                continue
            if useful:
                decision = self._decide(pending, now, settings, None, unreviewed=True)
            pushed += self._record(pending, decision, judgement, now, unreviewed=useful)
        waiting.sort(key=lambda item: -item[1].score)
        for offset in range(0, len(waiting), PUSH_BATCH):
            batch = waiting[offset:offset + PUSH_BATCH]
            judgements = await self.review(
                [judge_candidate(item.event_key, item.reports, now) for item, _ in batch], purpose="push")
            for item, _ in batch:
                judgement = judgements.get(item.event_key)
                # Earlier members of this batch may just have been pushed, and an
                # event may have been merged away while the model was thinking.
                refreshed = self._pending(item.event_key, now, settings)
                if refreshed is None:
                    continue
                if judgement is None:
                    pushed += self._record(refreshed, self._decide(refreshed, now, settings, None, unreviewed=True), None, now, unreviewed=True)
                    continue
                pushed += self._record(refreshed, self._decide(refreshed, now, settings, judgement), judgement, now)
        if changed or self.repository.get_state("report_watermark") is None:
            self.repository.set_state("report_watermark", str(reached), now)
        return pushed

    def _record(self, pending: _Pending, decision: AttentionDecision, judgement: EventJudgement | None, now: int,
                *, unreviewed: bool = False) -> int:
        if unreviewed:
            decision = replace(decision, reasons=(*decision.reasons, "AI 暂不可用，按规则判断"))
        title, message = attention_message(decision, pending.reports, judgement)
        alert_id = self.repository.record_decision(
            pending.event_key, decision, now=now, topic=self.topic, title=title, message=message,
            needs_review=unreviewed and decision.outcome == "hold")
        if alert_id is None:
            return 0
        LOGGER.info("attention_push event=%s alert_id=%d score=%.1f priority=%d publishers=%d ai=%s",
                    pending.event_key, alert_id, decision.score, decision.priority, decision.publishers, judgement is not None)
        return 1
