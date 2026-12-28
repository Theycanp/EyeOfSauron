"""When a digest is written, what happens when no model answers, and who is told.

The first evening message never waits for a model: without an overview the
leading entries themselves are sent, and the overview follows when it can.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .ai_models import KIND_OUTPUT, KIND_REFUSED, AiUnavailable
from .config import DigestConfig
from .digest import (
    DIGEST_RETRY_INTERVAL_SECONDS, DIGEST_RETRY_WINDOW_SECONDS, DigestBuilder, DigestDocument, DigestRetryState, DigestWindow,
)
from .reminders import next_daily_occurrence
from .util import sanitize_error


LOGGER = logging.getLogger("argus.digest")
DAY = 86400
# How soon to look again when the gateway could not be asked at all.
WAIT_SECONDS = 600
MAX_ATTEMPTS = 5
# News of a longer standstill is history, not a digest.
MAX_WINDOW_SECONDS = 3 * DAY
ITEM_REVIEW_PASSES = 3
# After a start the sources get this long to bring what was missed.
CATCH_UP_SECONDS = 600
LATE_SECONDS = 1800
PROJECTION_BATCH = 50


class Overview(Protocol):
    async def write(self, digest: DigestDocument) -> tuple[str, str]: ...


def with_overview(digest: DigestDocument, text: str, *, created_at: int) -> DigestDocument:
    """A new version of the same digest; versions are never changed in place."""
    return replace(digest, version=0, summary=text.strip(), generation_kind="api", created_at=created_at, status="draft", published_at=None)


class DigestScheduler:
    """Publishes one digest per day, exactly once, however often it is asked."""

    def __init__(self, config: DigestConfig, repository: Any, *, topic: str, source_ids: Sequence[str] | None = None,
                 region_weights: Mapping[str, int] | None = None, writer: Overview | None = None) -> None:
        self.config = config
        self.repository = repository
        self.topic = topic
        self.source_ids = tuple(source_ids) if source_ids is not None else None
        self.writer = writer
        self.builder = DigestBuilder(repository, region_weights=region_weights, observation_limit=config.observation_limit,
                                     item_limit=config.item_limit)
        # Model review of the day's leading events, and of what is about to be printed.
        self.event_reviewer: Callable[[int, int, int], Awaitable[None]] | None = None
        self.item_reviewer: Callable[[Sequence[str], int, int], Awaitable[None]] | None = None
        # Whether the sources have been asked since the service started.
        self.collected: Callable[[], bool] = lambda: True
        self._started_at: int | None = None

    async def process_once_async(self, now: int) -> DigestDocument | None:
        self._started_at = now if self._started_at is None else self._started_at
        self._close_expired_retries(now)
        key, window = self._due(now)
        if key is None or window is None:
            return None
        document = self.repository.get_digest(key, published_only=True)
        if document is None:
            if not self.collected() and now - self._started_at < CATCH_UP_SECONDS:
                return None
            try:
                document = await self._prepare(key, window, now)
            except Exception as exc:
                self.repository.record_digest_preparation_failure(key, stage="build", error=exc, now=now)
                if now - window.end >= LATE_SECONDS and self.config.notify:
                    self.repository.enqueue_digest_late_notification(key, topic=self.topic, now=now)
                raise
            return await self._publish_first(document, now)
        # Publishing and queueing the message are two steps; repeat the second
        # one in case the service stopped between them.
        self._announce(document, now)
        return await self._continue(document, now)

    async def _prepare(self, key: str, window: DigestWindow, now: int) -> DigestDocument:
        for _ in range(self.builder.observation_limit // PROJECTION_BATCH + 1):
            since = max(0, window.start - DAY // 2)
            if self.builder.projector.project_pending(now=now, since=since, until=window.end, limit=PROJECTION_BATCH) == 0:
                break
            await asyncio.sleep(0)  # other workers need the loop too
        try:
            await self._review(key, window, now)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # An opinion improves the digest; it must never prevent it.
            LOGGER.error("digest_review_failed key=%s error=%s", key, sanitize_error(exc))
        document = self.builder.build(
            digest_key=key, window=window, timezone=self.config.timezone, created_at=now, source_ids=self.source_ids,
            title=f"日报 {key.removeprefix('daily:')}")
        self.repository.clear_digest_preparation_failure(key)
        return document

    async def _review(self, key: str, window: DigestWindow, now: int) -> None:
        if self.event_reviewer is not None:
            await self.event_reviewer(window.start, window.end, now)
        if self.item_reviewer is None:
            return
        # What is about to be printed is read once more: it gets a Chinese
        # headline, and what does not belong there drops out. Whatever takes
        # its place is read in turn.
        read: set[str] = set()
        for _ in range(ITEM_REVIEW_PASSES):
            chosen = [item.cluster_key for item in self.builder.select(key, window, self.source_ids) if item.cluster_key not in read]
            if not chosen:
                break
            read.update(chosen)
            await self.item_reviewer(chosen, window.start, now)

    async def _publish_first(self, document: DigestDocument, now: int) -> DigestDocument:
        if not document.items or self.writer is None:
            return self._publish(document, now)
        try:
            finished = with_overview(document, await self._write(document, now), created_at=now)
        except AiUnavailable as exc:
            LOGGER.warning("digest_overview_failed key=%s kind=%s error=%s", document.digest_key, exc.kind, exc)
            published = self._publish(document, now)
            self.repository.start_digest_retry(
                published.digest_key, published.version, now, now + DIGEST_RETRY_WINDOW_SECONDS, last_error=sanitize_error(exc))
            retry = self.repository.get_digest_retry(published.digest_key)
            if retry is not None:
                self._wait(retry, exc, now)
            return published
        published = self._publish(finished, now)
        self.repository.record_digest_success(now=now)
        return published

    async def _continue(self, document: DigestDocument, now: int) -> DigestDocument:
        """The overview that could not be written with the first message."""
        retry = self.repository.get_digest_retry(document.digest_key)
        if retry is None or retry.status != "pending" or self.writer is None:
            return document
        if document.generation_kind == "api":
            self._finish(retry, now)
            return document
        if now > retry.retry_deadline_at:
            self._give_up(retry, now)
            return document
        if retry.next_attempt_at is not None and now < retry.next_attempt_at:
            return document
        try:
            finished = with_overview(document, await self._write(document, now), created_at=now)
        except AiUnavailable as exc:
            LOGGER.warning("digest_overview_failed key=%s kind=%s error=%s", document.digest_key, exc.kind, exc)
            self._wait(retry, exc, now)
            return document
        published = self._publish(finished, now)
        self._finish(retry, now)
        return published

    async def _write(self, document: DigestDocument, now: int) -> str:
        assert self.writer is not None
        attempt = self.repository.start_digest_attempt(document.digest_key, now=now)
        try:
            text, model = await self.writer.write(document)
        except BaseException as exc:
            self.repository.finish_digest_attempt(
                attempt, status="interrupted" if isinstance(exc, asyncio.CancelledError) else "failed", now=now, error=sanitize_error(exc))
            if isinstance(exc, (AiUnavailable, asyncio.CancelledError)) or not isinstance(exc, Exception):
                raise
            raise AiUnavailable(KIND_OUTPUT, sanitize_error(exc)) from exc
        self.repository.finish_digest_attempt(attempt, status="succeeded", now=now, providers=({"model": model, "status": "succeeded"},))
        return text

    # Retries. A gateway that cannot be asked is looked at again soon and costs
    # no attempt; an answer nobody can use is worth only a few.
    def _wait(self, retry: DigestRetryState, error: AiUnavailable, now: int) -> None:
        unusable = error.kind in {KIND_OUTPUT, KIND_REFUSED}
        attempts = retry.attempts + int(unusable)
        if attempts >= MAX_ATTEMPTS or now >= retry.retry_deadline_at:
            self._give_up(replace(retry, attempts=attempts, last_error=sanitize_error(error)), now)
            return
        self.repository.record_digest_retry(
            retry.digest_key, attempts=attempts, status="pending", last_error=sanitize_error(error), now=now,
            next_attempt_at=min(retry.retry_deadline_at, now + (DIGEST_RETRY_INTERVAL_SECONDS if unusable else WAIT_SECONDS)))

    def _finish(self, retry: DigestRetryState, now: int) -> None:
        self.repository.record_digest_retry(
            retry.digest_key, attempts=retry.attempts, status="succeeded", next_attempt_at=None, last_error=None, now=now)
        self.repository.record_digest_success(now=now)

    def _give_up(self, retry: DigestRetryState, now: int) -> None:
        error = retry.last_error or "没有可用的模型"
        self.repository.record_digest_retry(
            retry.digest_key, attempts=retry.attempts, status="failed", next_attempt_at=None, last_error=error, now=now)
        streak, notify = self.repository.record_digest_failure(retry.digest_key, now=now)
        LOGGER.error("digest_overview_given_up key=%s attempts=%d error=%s", retry.digest_key, retry.attempts, error)
        if notify and self.config.notify:
            self.repository.enqueue_digest_failure_notification(
                digest_key=retry.digest_key, streak=streak, error=error, topic=self.topic, click_url=self._url(retry.digest_key), now=now)

    def _close_expired_retries(self, now: int) -> None:
        for retry in self.repository.list_expired_digest_retries(now):
            published = self.repository.get_digest(retry.digest_key, published_only=True)
            if published is not None and published.generation_kind == "api":
                self._announce(published, now)
                self._finish(retry, now)
            else:
                self._give_up(retry, now)

    # Publication
    def _publish(self, document: DigestDocument, now: int) -> DigestDocument:
        saved = self.repository.save_digest(document)
        published: DigestDocument = self.repository.publish_digest(saved.digest_key, saved.version, now)
        self._announce(published, now)
        return published

    def _announce(self, document: DigestDocument, now: int) -> None:
        if self.config.notify:
            self.repository.enqueue_digest_notification(document, topic=self.topic, click_url=self._url(document.digest_key), now=now)

    def _url(self, digest_key: str) -> str:
        return f"{self.config.public_base_url}/digests/{quote(digest_key, safe='')}"

    # The day a digest covers
    def _due(self, now: int) -> tuple[str | None, DigestWindow | None]:
        """The latest digest that should exist, and the time it covers: from the
        end of the last one, so that a day without service loses nothing."""
        end = self._latest_occurrence(now) if self.config.enabled else None
        if end is None:
            return None, None
        key = f"daily:{datetime.fromtimestamp(end, ZoneInfo(self.config.timezone)).date().isoformat()}"
        previous = self.repository.last_published_digest(before=end)
        if previous is None:
            return key, DigestWindow(self._latest_occurrence(end - 1) or end - DAY, end)
        return key, DigestWindow(max(previous[0], end - MAX_WINDOW_SECONDS), end, previous[1])

    def _latest_occurrence(self, at_or_before: int) -> int | None:
        cursor, latest = at_or_before - 3 * DAY, None
        while (candidate := next_daily_occurrence(self.config.daily_time, self.config.timezone, cursor)) <= at_or_before:
            latest = cursor = candidate
        return latest
