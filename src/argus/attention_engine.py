"""Application service that turns event changes into at most a few pushes."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Mapping, Protocol, Sequence

from .attention import (
    AttentionDecision, AttentionReport, AttentionSettings, EventJudgement, RecentPush, attention_message,
    decide_attention, with_similarity,
)
from .event_judge import JUDGE_PROMPT, EventJudge, JudgeCandidate
from .runtime_io import run_network_call
from .sqlite_attention import SQLiteAttention, StoredJudgement
from .util import now_epoch, sanitize_error


LOGGER = logging.getLogger("argus.attention")
REPORT_WINDOW_SECONDS = 24 * 3600
PUSH_BATCH = 8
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
                judgement: EventJudgement | None) -> AttentionDecision:
        return decide_attention(pending.reports, now=now, settings=settings, recent_pushes=pending.recent,
                                previous_push=pending.previous, judgement=judgement)

    async def review(self, candidates: Sequence[JudgeCandidate], *, purpose: str, settings: AttentionSettings,
                     now: int) -> Mapping[str, EventJudgement]:
        """One bounded model call; any failure leaves the rules in charge."""
        if self.judge is None or not candidates:
            return {}
        call = self.repository.reserve_judge_call(purpose, len(candidates), daily_limit=settings.ai_daily_calls, now=now)
        if call is None:
            LOGGER.info("event_judge_budget_exhausted purpose=%s", purpose)
            return {}
        started = time.monotonic()
        try:
            judgements, usage = await run_network_call(self.judge.judge, candidates)
        except Exception as exc:
            error = sanitize_error(exc)
            self.repository.finish_judge_call(call, model=None, input_tokens=None, output_tokens=None,
                                              duration_ms=int((time.monotonic() - started) * 1000), error=error)
            LOGGER.warning("event_judge_failed purpose=%s events=%d error=%s", purpose, len(candidates), error)
            return {}
        self.repository.finish_judge_call(
            call, model=usage.model, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            duration_ms=int((time.monotonic() - started) * 1000))
        self.repository.save_judgements(
            judgements, model=usage.model, prompt_version=JUDGE_PROMPT.version, now=now_epoch(),
            counts={item.event_key: (item.report_count, len(item.publishers), item.strongest) for item in candidates})
        return judgements

    async def review_digest_window(self, since: int, until: int, now: int) -> None:
        """Ask for an opinion on the leading events before a digest is composed."""
        settings, _ = self.repository.load_settings()
        if not settings.ai_digest_enabled or self.judge is None:
            return
        page = self.repository.database.list_event_page(
            since=since, until=until, sort="importance", limit=DIGEST_REVIEW_EVENTS, reports_per_event=1)
        keys = [item.event.event_key for item in page.items]
        stored = self.repository.get_judgements(keys)
        candidates = []
        for key in keys:
            reports = self.repository.list_attention_reports(key, since=since)
            publishers = len({report.publisher for report in reports})
            if reports and not judgement_is_current(
                    stored.get(key), len(reports), publishers, max(report.salience for report in reports)):
                candidates.append(judge_candidate(key, reports, now))
        for offset in range(0, len(candidates), DIGEST_REVIEW_BATCH):
            await self.review(candidates[offset:offset + DIGEST_REVIEW_BATCH], purpose="digest", settings=settings, now=now)

    async def process_once(self, now: int | None = None) -> int:
        """Consider every event that changed; returns the number of pushes queued."""
        now = now_epoch() if now is None else now
        settings, _ = self.repository.load_settings()
        keys, reached = self.repository.list_changed_events()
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
            if (settings.ai_push_enabled and self.judge is not None and judgement is None
                    and (decision.judgement_useful or decision.outcome == "push")):
                waiting.append((pending, decision))
                continue
            pushed += self._record(pending, decision, judgement, now)
        waiting.sort(key=lambda item: -item[1].score)
        for offset in range(0, len(waiting), PUSH_BATCH):
            batch = waiting[offset:offset + PUSH_BATCH]
            judgements = await self.review(
                [judge_candidate(item.event_key, item.reports, now) for item, _ in batch],
                purpose="push", settings=settings, now=now)
            for item, fallback in batch:
                judgement = judgements.get(item.event_key)
                if judgement is None:
                    pushed += self._record(item, fallback, None, now)
                    continue
                # Earlier members of this batch may just have been pushed.
                refreshed = self._pending(item.event_key, now, settings) or item
                pushed += self._record(refreshed, self._decide(refreshed, now, settings, judgement), judgement, now)
        if keys or self.repository.get_state("report_watermark") is None:
            self.repository.set_state("report_watermark", str(reached), now)
        return pushed

    def _record(self, pending: _Pending, decision: AttentionDecision, judgement: EventJudgement | None, now: int) -> int:
        title, message = attention_message(decision, pending.reports, judgement)
        alert_id = self.repository.record_decision(
            pending.event_key, decision, now=now, topic=self.topic, title=title, message=message)
        if alert_id is None:
            return 0
        LOGGER.info("attention_push event=%s alert_id=%d score=%.1f priority=%d publishers=%d ai=%s",
                    pending.event_key, alert_id, decision.score, decision.priority, decision.publishers, judgement is not None)
        return 1
