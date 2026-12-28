"""Application service that turns event changes into at most a few pushes."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Collection, Mapping, Protocol, Sequence
from zoneinfo import ZoneInfo

from .ai_gateway import MAX_REFUSALS, ask_in_parts
from .ai_models import AiUnavailable
from .attention import (
    UNREVIEWED, AttentionDecision, AttentionReport, AttentionSettings, EventJudgement, RecentPush, attention_message,
    decide_attention, reported_tolls, with_similarity,
)
from .event_linker import LinkCandidate
from .event_judge import JUDGE_PROMPT, EventJudge, JudgeCandidate, ToldItem
from .sqlite_attention import SQLiteAttention, StoredJudgement
from .util import now_epoch, sanitize_error


LOGGER = logging.getLogger("argus.attention")
REPORT_WINDOW_SECONDS = 24 * 3600
EVENT_LIFE_SECONDS = 96 * 3600
TOLD_SECONDS = 72 * 3600
PUSH_BATCH = 8
# A pushed event is read again when something new is reported, but not each time.
FOLLOW_SECONDS = 2700
JUDGED_REPORTS = 8
# An event the model skipped is asked about again, but not every few seconds.
REVIEW_RETRY_SECONDS = 300
# Added to the push line while a wanted model review cannot be had.
UNREVIEWED_MARGIN = 6.0
# From this closeness on, a push may have told the reader this story too.
RELATED = 0.15
DIGEST_REVIEW_EVENTS = 40
DIGEST_REVIEW_BATCH = 20


class EventSimilarityIndex(Protocol):
    def event_similarity(self, event_key: str, others: Sequence[str]) -> Mapping[str, float]: ...

    def nominate(self, title: str, detail: str, at: int, *, floor: float, limit: int) -> Sequence[LinkCandidate]: ...


@dataclass(frozen=True, slots=True)
class _Pending:
    event_key: str
    reports: tuple[AttentionReport, ...]
    recent: tuple[RecentPush, ...]
    previous: RecentPush | None
    printed_at: int | None = None


def judge_candidate(event_key: str, reports: Sequence[AttentionReport], now: int, *, zone: ZoneInfo = ZoneInfo("Asia/Shanghai"),
                    known: tuple[str, int] | None = None) -> JudgeCandidate:
    """The reports a reader would need: the strongest voices and the newest, in order of time."""
    def when(at: int) -> str:
        return datetime.fromtimestamp(at, zone).strftime("%m-%d %H:%M")

    ranked = sorted(reports, key=lambda item: (-item.salience, -item.published_at, item.observation_id))
    newest = sorted(reports, key=lambda item: (-item.published_at, item.observation_id))
    chosen: dict[str, AttentionReport] = {}
    for group in (newest[:3], ranked):
        for report in group:
            if len(chosen) < JUDGED_REPORTS and report.title not in chosen and (
                    report.publisher not in {item.publisher for item in chosen.values()} or len(chosen) < 5):
                chosen[report.title] = report
    lines = sorted(chosen.values(), key=lambda item: (item.published_at, item.observation_id))
    latest = next((item.summary for item in newest if item.summary), "")
    return JudgeCandidate(
        event_key, tuple((when(item.published_at), item.publisher, item.title) for item in lines),
        next((item.summary for item in ranked if item.summary), "") if known is None else latest,
        tuple(dict.fromkeys(item.publisher for item in ranked)), len(reports),
        None if known is None else (known[0], when(known[1])), ranked[0].salience)


def judgement_is_current(stored: StoredJudgement | None, reports: Sequence[AttentionReport], *, since: int = 0,
                         told_at: int | None = None, now: int = 0) -> bool:
    """Ask again when the evidence grew enough to change an editor's mind, or
    when what was written then may no longer be what is happening."""
    if stored is None:
        return False
    fresh = [item for item in reports if item.fetched_at > stored.judged_at]
    if not fresh:
        return True
    if any(item.interruptible for item in fresh) and not any(item.interruptible for item in reports if item.fetched_at <= stored.judged_at):
        return False  # what was a plan or a rumour has happened
    before, after = reported_tolls(reports, stored.judged_at)
    if after >= max(3, 1.5 * before) or stored.judged_at < since:
        return False
    if told_at is not None and now - max(stored.judged_at, told_at) >= FOLLOW_SECONDS:
        return False
    return (len({item.publisher for item in reports}) <= stored.publishers + 1 and len(reports) < max(4, stored.report_count * 3)
            and max(item.salience for item in reports) < stored.strongest + 12.0)


def _close_push(pending: _Pending, since: int) -> bool:
    """Whether something pushed since then shares enough wording to be the same matter."""
    return any(push.pushed_at >= since and push.similarity >= RELATED for push in pending.recent)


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
        previous = self.repository.last_push(event_key) or self.repository.direct_alert(event_key, now - EVENT_LIFE_SECONDS)
        others = [push for push in pushes if push.event_key != event_key]
        similar = self.similarity.event_similarity(event_key, [push.event_key for push in others])
        printed = self.repository.database.briefs.printed([event_key], since=now - TOLD_SECONDS).get(event_key)
        return _Pending(event_key, reports, with_similarity(others, similar), previous, printed)

    def _decide(self, pending: _Pending, now: int, settings: AttentionSettings,
                judgement: EventJudgement | None, *, unreviewed: bool = False) -> AttentionDecision:
        if unreviewed:
            # Rules alone are wrong more often, and the review is only delayed.
            settings = replace(
                settings, push_score=min(settings.urgent_score, settings.push_score + UNREVIEWED_MARGIN),
                corroborated_score=min(settings.urgent_score, settings.corroborated_score + UNREVIEWED_MARGIN))
        # One story may have come in as several events; what the reader was told about any of them counts.
        same = judgement.same_as if judgement is not None else None
        previous = self.repository.story_push([pending.event_key, *([same] if same is not None else [])], now - TOLD_SECONDS) or pending.previous
        if previous is None and same is not None:
            previous = self.repository.last_push(same) or self.repository.direct_alert(same, now - TOLD_SECONDS)
        decision = decide_attention(pending.reports, now=now, settings=settings, recent_pushes=pending.recent,
                                    previous_push=previous, judgement=judgement, printed_at=pending.printed_at)
        if unreviewed and decision.outcome == "push" and previous is None and (
                _close_push(pending, now - TOLD_SECONDS) or self._told_in_other_words(decision.headline, now)):
            # Perhaps what was just told, in other words or another language. It waits for one who can read both.
            return replace(decision, outcome="hold", priority=None, reasons=(*decision.reasons, "可能和已推送的是同一件事"))
        return decision

    def _told_in_other_words(self, headline: AttentionReport, now: int) -> bool:
        """Whether this one headline is close to an event that was pushed; an event may have
        gathered reports of another matter that hide the likeness."""
        told = {push.event_key for push in self.repository.list_recent_pushes(now - TOLD_SECONDS)}
        return any(item.event_key in told for item in self.similarity.nominate(headline.title, headline.summary, now, floor=RELATED, limit=12))

    async def review(self, events: Mapping[str, Sequence[AttentionReport]], *, purpose: str, now: int) -> Mapping[str, EventJudgement]:
        """One bounded question; any failure leaves the rules in charge."""
        if self.judge is None or not events:
            return {}
        judge, gathered = self.judge, {}  # type: ignore[var-annotated]
        zone = self.repository.database.zone
        told = self.repository.database.briefs.told(list(events))
        candidates = [judge_candidate(key, reports, now, zone=zone, known=told.get(key)) for key, reports in events.items()]
        # Also before a digest: that opinion is the one a push is decided by.
        messages = [ToldItem(key, datetime.fromtimestamp(at, zone).strftime("%m-%d %H:%M"), headline)
                    for key, at, headline in self.repository.told_recently(now - TOLD_SECONDS)]
        newest = {key: max(report.published_at for report in reports) for key, reports in events.items()}

        async def ask(part: Sequence[JudgeCandidate]) -> Collection[str]:
            judgements, model = await judge.judge(part, purpose=purpose, told=messages)
            self.repository.save_judgements(
                # Dated when the question was put: what arrived since was not in it.
                judgements, model=model, prompt_version=JUDGE_PROMPT.version, now=now, newest=newest,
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
        events = {}
        for key in keys:
            # What was collected late may have been published before this window.
            reports = (self.repository.list_attention_reports(key, since=since)
                       or self.repository.list_attention_reports(key, since=since - REPORT_WINDOW_SECONDS))
            if reports and not judgement_is_current(stored.get(key), reports, since=since):
                events[key] = reports
        waiting = list(events)
        for offset in range(0, len(waiting), DIGEST_REVIEW_BATCH):
            await self.review({key: events[key] for key in waiting[offset:offset + DIGEST_REVIEW_BATCH]}, purpose="digest", now=now)

    async def process_once(self, now: int | None = None, *, also: Sequence[str] = ()) -> int:
        """Consider every event that changed; returns the number of pushes queued.
        ``also`` names events that changed without receiving a new report."""
        now = now_epoch() if now is None else now
        settings, _ = self.repository.load_settings()
        ai, _ = self.repository.database.ai.load_settings()
        wanted = ai.review_pushes and self.judge is not None
        ready = wanted and self.judge is not None and self.judge.ready()
        changed, reached = self.repository.list_changed_events()
        followed = self.repository.list_events_to_follow(
            since=now - REPORT_WINDOW_SECONDS, now=now, wait=FOLLOW_SECONDS, retry=REVIEW_RETRY_SECONDS)
        keys = list(dict.fromkeys([*changed, *also, *followed]))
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
            try:
                pending = self._pending(key, now, settings)
            except Exception as exc:
                # One event that cannot be read must not silence all others.
                LOGGER.error("attention_event_skipped event=%s error=%s", key, sanitize_error(exc))
                continue
            if pending is None:
                continue
            stored = self.repository.get_judgements([key]).get(key)
            told_at = pending.previous.pushed_at if pending.previous is not None else None
            judgement = stored.judgement if stored is not None and judgement_is_current(
                stored, pending.reports, told_at=told_at, now=now) else None
            if judgement is not None and stored is not None and pending.previous is None and any(
                    push.pushed_at > stored.judged_at and push.similarity >= RELATED for push in pending.recent):
                judgement = None  # the reader has since been told something close to it
            if judgement is not None and stored is not None and stored.judged_at <= max(told_at or -1, pending.printed_at or -1):
                judgement = replace(judgement, change=0)  # what it calls new is what the reader was told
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
            judgements = await self.review({item.event_key: item.reports for item, _ in batch}, purpose="push", now=now)
            twins: list[_Pending] = []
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
                if judgement.same_as is None and _close_push(refreshed, now):
                    # Told a moment ago, after the question was put: the model could not know.
                    twins.append(refreshed)
                    continue
                pushed += self._record(refreshed, self._decide(refreshed, now, settings, judgement), judgement, now)
            if twins:
                judgements = await self.review({item.event_key: item.reports for item in twins}, purpose="push", now=now)
            for item in twins:
                judgement = judgements.get(item.event_key)
                if (refreshed := self._pending(item.event_key, now, settings)) is not None:
                    pushed += self._record(refreshed, self._decide(refreshed, now, settings, judgement, unreviewed=judgement is None), judgement, now,
                                           unreviewed=judgement is None)
        if changed or self.repository.get_state("report_watermark") is None:
            self.repository.set_state("report_watermark", str(reached), now)
        return pushed

    def _record(self, pending: _Pending, decision: AttentionDecision, judgement: EventJudgement | None, now: int,
                *, unreviewed: bool = False) -> int:
        if unreviewed:
            decision = replace(decision, reasons=(*decision.reasons, UNREVIEWED))
        title, message = attention_message(decision, pending.reports, judgement)
        alert_id = self.repository.record_decision(
            pending.event_key, decision, now=now, topic=self.topic, title=title, message=message,
            needs_review=unreviewed and decision.outcome == "hold")
        if alert_id is None:
            return 0
        LOGGER.info("attention_push event=%s alert_id=%d score=%.1f priority=%d publishers=%d ai=%s",
                    pending.event_key, alert_id, decision.score, decision.priority, decision.publishers, judgement is not None)
        return 1
