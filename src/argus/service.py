from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import random
import socket
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from . import __version__
from .adapters import build_collector
from .ai_gateway import ModelRouter
from .ai_models import AiUnavailable, ModelError
from .ai_trial import run_trial
from .analysis import NEWS_SOURCE_KINDS, analyze_observation
from .analysis_orchestrator import AnalysisOrchestrator
from .attention_engine import AttentionEngine
from .coverage_model import MODEL_KIND, CoverageExample, CoverageModel, bundled_coverage_model, train_coverage_model
from .content import ContentFetchError, PublicDocumentFetcher
from .digest import DigestScheduler
from .event_judge import EventJudge, RoutedEventJudge
from .event_linker import EventLinker, RoutedLinkJudge
from .event_pool import EventPoolProjector
from .hot_boards import BOARD_FORMATS
from .social_topics import BATCH as SOCIAL_BATCH, SocialDesk
from .event_fact_projection import EventFactProjector
from .config import AppConfig, parse_source_config
from .persistence import RuntimeRepository
from .models import FeedFetchResult, Observation, SourceState
from .notifier import Notifier, delivery_error_details
from .rules import RuleSet
from .runtime_io import run_local_call, run_network_call
from .util import now_epoch, sanitize_error
from .weather import (
    LocalWeatherProvider, WeatherAirQuality, WeatherProvider, WeatherRequestDenied, WeatherSubscription,
    nowcast_signal, validate_forecast,
)


LOGGER = logging.getLogger("argus")
EVENT_POOL_VERSION = "2"
EVENT_POOL_REBUILD_SECONDS = 48 * 3600
MODEL_LIST_SECONDS = 6 * 3600
# Other sources cover a news feed that is away for less than this.
NEWS_OUTAGE_SECONDS = 3600
# How often the day's leading events are reviewed ahead of the digest.
ROLLING_REVIEW_SECONDS = 1800
# The bundled prior saw three months of news; only a comparable local sample
# may replace it.
MINIMUM_LOCAL_EXAMPLES = 8000


def _sd_notify(message: str) -> None:
    """Send a best-effort systemd readiness/watchdog datagram."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.settimeout(1.0)
            client.connect(address)
            client.sendall(message.encode("utf-8"))
    except OSError as exc:
        LOGGER.debug("systemd_notify_failed error=%s", sanitize_error(exc))



class AlreadyRunningError(RuntimeError):
    pass


class _ServiceStopRequested(Exception):
    """Cancel the TaskGroup when a controlled stop is requested."""


class ProcessLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.fd: int | None = None

    def __enter__(self) -> "ProcessLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self.fd)
            self.fd = None
            raise AlreadyRunningError("another Argus process holds the service lock") from exc
        os.ftruncate(self.fd, 0)
        os.write(self.fd, f"{os.getpid()}\n".encode("ascii"))
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:  # type: ignore[no-untyped-def]
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


def retry_delay(attempts: int, maximum: int) -> int:
    exponent = min(max(attempts - 1, 0), 10)
    return min(maximum, 5 * (2**exponent))


def first_seen_time(stated: datetime, received: datetime) -> datetime:
    """Best publication time for an item that only states its day.

    A source polled every few minutes shows a new item soon after publication:
    on the stated day the first sight is the time, later the end of that day is.
    """
    return min(received, stated + timedelta(days=1, seconds=-1))


class ArgusService:
    def __init__(
        self,
        config: AppConfig,
        database: RuntimeRepository,
        collectors: dict[str, object],
        rules: RuleSet,
        notifier: Notifier | None,
        config_revision: int | None = None,
        analysis_orchestrator: AnalysisOrchestrator | None = None,
        digest_scheduler: DigestScheduler | None = None,
        content_fetcher: PublicDocumentFetcher | None = None,
        weather_provider: WeatherProvider | None = None,
        local_weather_provider: LocalWeatherProvider | None = None,
        event_judge: EventJudge | None = None,
        model_router: ModelRouter | None = None,
    ) -> None:
        self.config = config
        self.database = database
        self.collectors = collectors
        self.rules = rules
        self.notifier = notifier
        self.stop_event = asyncio.Event()
        self.config_revision = config_revision
        self.analysis_orchestrator = analysis_orchestrator
        self.digest_scheduler = digest_scheduler
        self.event_pool = EventPoolProjector(database)
        self.attention = AttentionEngine(
            database.attention, self.event_pool, topic=config.ntfy.default_topic,
            judge=event_judge or (RoutedEventJudge(model_router) if model_router is not None else None))
        self.model_router = model_router
        self.social_desk = SocialDesk(
            database.social, model_router, link_judge=RoutedLinkJudge(model_router) if model_router is not None else None)
        self.event_linker = EventLinker(
            database.attention, self.event_pool, RoutedLinkJudge(model_router) if model_router is not None else None)
        if digest_scheduler is not None:
            # One projector owns the live grouping; digest preparation only
            # asks it to catch up.
            digest_scheduler.builder.projector = self.event_pool
            digest_scheduler.event_reviewer = self.attention.review_digest_window
            digest_scheduler.item_reviewer = self.attention.review_digest_events
        self.event_facts = EventFactProjector(database)
        self.content_fetcher = content_fetcher
        self.weather_provider = weather_provider
        self.local_weather_provider = local_weather_provider
        availability = getattr(database, "record_weather_provider_availability", None)
        if callable(availability):
            availability("open_meteo", configured=weather_provider is not None, now=now_epoch())
            availability("qweather", configured=local_weather_provider is not None, now=now_epoch())
        self.instance_id = uuid.uuid4().hex
        self._source_slots = asyncio.Semaphore(config.service.max_source_concurrency)
        self._local_source_slots = asyncio.Semaphore(1)
        self._jitter = random.SystemRandom()
        self.reload_requested = False
        self._event_pool_settled = False

    async def poll_source_once(self, source_id: str) -> bool:
        collector = self.collectors[source_id]
        source_config = next(source for source in self.config.sources if source.id == source_id)
        state = self.database.get_source_state(source_id)
        started = time.monotonic()
        now = now_epoch()
        self.database.mark_source_runtime(
            source_id, "degraded" if state.consecutive_failures else "active", now
        )
        result: FeedFetchResult | None = None
        last_error: Exception | None = None
        for attempt in range(1, source_config.request_attempts + 1):
            try:
                if source_config.kind == "host":
                    async with self._local_source_slots:
                        result = await run_local_call(collector.fetch, state)  # type: ignore[attr-defined]
                else:
                    async with self._source_slots:
                        result = await run_network_call(collector.fetch, state)  # type: ignore[attr-defined]
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
                if attempt < source_config.request_attempts:
                    delay = source_config.retry_base_seconds * (2 ** (attempt - 1))
                    LOGGER.debug(
                        "source_poll_retry source=%s attempt=%d delay_seconds=%d error=%s",
                        source_id,
                        attempt,
                        delay,
                        sanitize_error(exc),
                    )
                    await asyncio.sleep(delay)

        if result is None:
            assert last_error is not None
            alert_queued = self.database.record_source_failure(
                source_id,
                last_error,
                self.config.service.source_failure_alert_after,
                self.config.ntfy.default_topic,
                now,
                duration_ms=int((time.monotonic() - started) * 1000),
                error_kind=type(last_error).__name__,
                min_outage_seconds=NEWS_OUTAGE_SECONDS if source_config.kind in {*NEWS_SOURCE_KINDS, "hot_board"} else 0,
            )
            self.database.mark_source_runtime(source_id, "degraded", now_epoch(), last_error)
            LOGGER.warning(
                "source_poll_failed source=%s alert_queued=%s error=%s",
                source_id,
                alert_queued,
                sanitize_error(last_error),
            )
            return False

        # Attach source provenance once at the service boundary so every
        # collector (RSS, market, mail, and future adapters) shares one
        # information-classification contract.
        received_at = datetime.fromtimestamp(now, ZoneInfo("UTC"))
        annotated = tuple(
            replace(
                item,
                published_at=(first_seen_time(item.published_at, received_at)
                              if state.initialized and item.attributes.get("published_date_only")
                              # Some official pages carry a scheduled or mistyped future
                              # date. Nothing was published after it was collected.
                              else min(item.published_at, received_at)),
                attributes={
                    "region": source_config.region,
                    "source_tier": source_config.source_tier,
                    "importance": source_config.default_importance,
                    "topic": str(source_config.settings.get("topic", item.topic)),
                    "source_kind": source_config.kind,
                    **item.attributes,
                },
            )
            for item in result.observations
        )
        result = replace(result, observations=annotated)
        report = self.database.record_source_success(
            source_id,
            result,
            self.rules,
            now,
            self.config.ntfy.default_topic,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        self.database.mark_source_runtime(
            source_id,
            "degraded" if result.warnings else "active",
            now_epoch(),
            "; ".join(result.warnings) if result.warnings else None,
        )
        if result.hot_entries:
            board = BOARD_FORMATS[str(source_config.settings["board_format"])]
            label = source_config.publisher if source_config.publisher != "谷歌趋势" else f"谷歌趋势（{source_config.section}）"
            created = self.database.social.record_board(label, board.region, board.weight, result.hot_entries, now)
            LOGGER.debug("hot_board_read source=%s entries=%d new=%d", source_id, len(result.hot_entries), created)
        if result.warnings:
            LOGGER.warning(
                "source_poll_degraded source=%s warnings=%s",
                source_id,
                ",".join(result.warnings),
            )

        if report.baseline_created:
            LOGGER.info(
                "source_baseline_created source=%s observations=%d",
                source_id,
                report.inserted_observations,
            )
        elif report.inserted_observations or report.queued_alerts:
            LOGGER.info(
                "source_updated source=%s observations=%d alerts=%d",
                source_id,
                report.inserted_observations,
                report.queued_alerts,
            )
        else:
            LOGGER.debug("source_unchanged source=%s", source_id)
        return True

    async def deliver_one(self) -> bool:
        if self.notifier is None:
            return False
        now = now_epoch()
        alert = self.database.claim_due_alert(now, self.config.service.delivery_lease_seconds)
        if alert is None:
            return False
        try:
            await run_network_call(self.notifier.publish, alert)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            delay = retry_delay(alert.attempts, self.config.service.max_delivery_retry_seconds)
            failed_at = now_epoch()
            retryable, failure_kind = delivery_error_details(exc)
            state = self.database.mark_delivery_failure(
                alert.id,
                failed_at,
                failed_at + delay,
                exc,
                retryable=retryable,
                failure_kind=failure_kind,
                max_attempts=self.config.service.max_delivery_attempts,
                max_age_seconds=self.config.service.max_delivery_age_seconds,
            )
            log = LOGGER.error if state == "dead" else LOGGER.warning
            log(
                "notification_failed alert_id=%d attempts=%d state=%s retry_seconds=%d kind=%s error=%s",
                alert.id, alert.attempts, state, delay, failure_kind, sanitize_error(exc),
            )
            return False
        self.database.mark_delivered(alert.id, now_epoch())
        LOGGER.info("notification_delivered alert_id=%d topic=%s attempts=%d", alert.id, alert.topic, alert.attempts)
        return True

    def process_reminders_once(self) -> int:
        now = now_epoch()
        click_base_url = self.config.admin.public_base_url or self.config.digest.public_base_url
        queued = self.database.enqueue_due_reminders(
            now,
            self.config.ntfy.default_topic,
            click_base_url=click_base_url,
        )
        if queued:
            LOGGER.info("reminders_queued count=%d", queued)
        return queued

    async def process_content_fetch_once(self) -> bool:
        if self.content_fetcher is None:
            return False
        item = self.database.claim_content_fetch(now_epoch(), lease_seconds=180)
        if item is None:
            return False
        try:
            document = await run_network_call(self.content_fetcher.fetch, item)
        except asyncio.CancelledError:
            raise
        except ContentFetchError as exc:
            failed_at = now_epoch()
            state = self.database.fail_content_fetch(
                item,
                exc,
                failed_at,
                failed_at + retry_delay(item.attempts, 3600),
                retryable=exc.retryable,
                failure_kind=exc.kind,
                max_attempts=5,
            )
            # Inaccessible/unsupported public text is an enrichment limitation;
            # the independently saved Feed remains usable and source health is intact.
            expected = exc.kind in {"http_403", "http_404", "http_410", "empty_content", "unsupported_type", "unsupported_pdf"}
            log = LOGGER.warning if expected or state != "dead" else LOGGER.error
            log(
                "content_fetch_failed job_id=%d observation_id=%d attempts=%d state=%s "
                "kind=%s error=%s",
                item.id,
                item.observation_id,
                item.attempts,
                state,
                exc.kind,
                sanitize_error(exc),
            )
            return True
        except Exception as exc:
            failed_at = now_epoch()
            state = self.database.fail_content_fetch(
                item,
                exc,
                failed_at,
                failed_at + retry_delay(item.attempts, 3600),
                retryable=True,
                failure_kind=type(exc).__name__.lower(),
                max_attempts=5,
            )
            LOGGER.warning(
                "content_fetch_failed job_id=%d observation_id=%d attempts=%d state=%s "
                "kind=unexpected error=%s",
                item.id,
                item.observation_id,
                item.attempts,
                state,
                sanitize_error(exc),
            )
            return True
        if self.database.complete_content_fetch(item, document, now_epoch()):
            LOGGER.info(
                "content_fetch_completed job_id=%d observation_id=%d level=%s",
                item.id,
                item.observation_id,
                document.level.value,
            )
        else:
            LOGGER.warning(
                "content_fetch_lease_lost job_id=%d observation_id=%d",
                item.id,
                item.observation_id,
            )
        return True

    async def _source_loop(
        self, source_id: str, interval: int, initial_delay: float = 0.0
    ) -> None:
        if initial_delay > 0:
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=initial_delay)
            except TimeoutError:
                pass
        while not self.stop_event.is_set():
            try:
                await self.poll_source_once(source_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.database.record_source_failure(
                    source_id, exc, self.config.service.source_failure_alert_after,
                    self.config.ntfy.default_topic, now_epoch(),
                    error_kind=type(exc).__name__,
                )
                self.database.mark_source_runtime(source_id, "degraded", now_epoch(), exc)
                LOGGER.error(
                    "source_supervisor_caught source=%s error=%s",
                    source_id,
                    sanitize_error(exc),
                )
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _delivery_loop(self) -> None:
        while not self.stop_event.is_set():
            delivered = await self.deliver_one()
            if delivered:
                continue
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=1.0)
            except TimeoutError:
                pass

    async def _reminder_loop(self) -> None:
        while not self.stop_event.is_set():
            self.process_reminders_once()
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=1.0)
            except TimeoutError:
                pass

    async def _content_fetch_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                processed = await self.process_content_fetch_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("content_fetch_worker_failed error=%s", sanitize_error(exc))
                processed = False
            if processed:
                continue
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=2.0)
            except TimeoutError:
                pass

    async def _analysis_loop(self) -> None:
        assert self.analysis_orchestrator is not None
        while not self.stop_event.is_set():
            processed = await self.analysis_orchestrator.process_once()
            if processed:
                LOGGER.info("analysis_batch_processed count=%d", processed)
                continue
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=2.0)
            except TimeoutError:
                pass

    async def _digest_loop(self) -> None:
        assert self.digest_scheduler is not None
        while not self.stop_event.is_set():
            try:
                published = await self.digest_scheduler.process_once_async(now_epoch())
                if published is not None:
                    LOGGER.debug(
                        "digest_checked key=%s version=%d", published.digest_key, published.version
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("digest_generation_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=60.0)
            except TimeoutError:
                pass

    async def _maintenance_loop(self) -> None:
        while not self.stop_event.is_set():
            now = now_epoch()
            cutoff = now - self.config.service.retention_days * 86400
            deleted_alerts, deleted_observations = self.database.cleanup(
                cutoff,
                incident_cutoff=now - self.config.service.incident_retention_days * 86400,
                audit_cutoff=now - self.config.service.audit_retention_days * 86400,
                dead_cutoff=now - self.config.service.dead_letter_retention_days * 86400,
            )
            if deleted_alerts or deleted_observations:
                LOGGER.info(
                    "retention_cleanup alerts=%d observations=%d",
                    deleted_alerts,
                    deleted_observations,
                )
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=86400)
            except TimeoutError:
                pass

    async def _event_pool_loop(self) -> None:
        """Backfill and retry projections independently of source schedules."""
        while not self.stop_event.is_set():
            try:
                # Yield after every observation so large source bursts cannot
                # starve source polling, delivery, shutdown or the watchdog.
                projected = self.process_event_pool_once(limit=1)
                self._event_pool_settled = self._event_pool_settled or not projected
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                projected = 0
                LOGGER.error("event_pool_projection_failed error=%s", sanitize_error(exc))
            delay = 0.0 if projected else 10.0
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def _event_fact_loop(self) -> None:
        while not self.stop_event.is_set():
            processed = 0
            try:
                for _ in range(10):
                    if self.stop_event.is_set() or not self.event_facts.process_once(now_epoch()):
                        break
                    processed += 1
                    await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("event_fact_worker_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=1.0 if processed else 10.0)
            except TimeoutError:
                pass

    async def process_weather_once(self, *, poll_primary: bool = True) -> bool:
        if self.weather_provider is None:
            return False
        subscription = self.database.get_weather_subscription()
        base_url = self.config.admin.public_base_url or self.config.digest.public_base_url
        click_url = f"{base_url}/#/weather" if base_url else ""
        now = now_epoch()
        forecast: Any | None = None
        primary_error: BaseException | None = None
        reuse_latest = False
        if poll_primary and self._reserve_weather_request("open_meteo", "forecast", now):
            try:
                candidate = await run_network_call(self.weather_provider.fetch, subscription)
                validate_forecast(candidate, now_epoch())
                forecast = candidate
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                primary_error = exc
                self._record_weather_provider_error("open_meteo", "forecast", exc)
                LOGGER.warning("weather_poll_primary_failed error=%s", sanitize_error(exc))
        else:
            LOGGER.info("weather_poll_skipped provider=open_meteo kind=forecast reason=%s",
                        "schedule" if not poll_primary else "policy")
            reuse_latest = self._latest_weather_is_fresh(now)

        # QWeather hourly data is a conditional fallback.  It never runs after
        # a valid Open-Meteo result, so probabilities and rain episodes are not
        # averaged or emitted twice.
        hourly = getattr(self.local_weather_provider, "fetch_hourly", None)
        hourly_due = self._weather_channel_due("qweather", "hourly", now, 3600)
        if (forecast is None and not reuse_latest and callable(hourly) and hourly_due
                and self._reserve_weather_request("qweather", "hourly", now)):
            try:
                candidate = await run_network_call(hourly, subscription)
                validate_forecast(candidate, now_epoch())
                forecast = candidate
                LOGGER.info("weather_poll_fallback_succeeded provider=qweather")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if primary_error is None:
                    primary_error = exc
                self._record_weather_provider_error("qweather", "hourly", exc)
                LOGGER.warning("weather_poll_fallback_failed error=%s", sanitize_error(exc))
        elif forecast is None and not reuse_latest and callable(hourly):
            LOGGER.info("weather_poll_skipped provider=qweather kind=hourly reason=policy")

        await self._process_air_quality_once(subscription, now)
        if forecast is None:
            if reuse_latest or self._latest_weather_is_fresh(now):
                return True
            if primary_error is None:
                return False
            error = primary_error or RuntimeError("no weather forecast provider is available")
            self.database.record_weather_failure(
                subscription, error, now_epoch(), topic=self.config.ntfy.default_topic,
                click_url=click_url,
            )
            LOGGER.warning("weather_poll_failed error=%s", sanitize_error(error))
            return False
        queued = self.database.record_weather_forecast(
            subscription, forecast, now=now_epoch(), topic=self.config.ntfy.default_topic,
            click_url=click_url,
        )
        LOGGER.info("weather_poll_succeeded location=%s queued=%d", subscription.id, queued)
        return True

    def _latest_weather_is_fresh(self, now: int) -> bool:
        latest = self.database.get_weather_status().get("latest")
        return bool(isinstance(latest, dict) and isinstance(latest.get("observed_at"), int)
                    and now - 7200 <= latest["observed_at"] <= now + 900
                    and isinstance(latest.get("forecast_end_at"), int)
                    and latest["forecast_end_at"] >= now + 23 * 3600)

    def _weather_channel_due(self, provider: str, kind: str, now: int, default: int) -> bool:
        policy = self._weather_policy(provider, kind)
        if policy and not policy.get("enabled"):
            return False
        last_request = policy.get("last_request_at") if policy else None
        return not isinstance(last_request, int) or now - last_request >= self._weather_interval(provider, kind, default)

    async def _process_air_quality_once(self, subscription: WeatherSubscription, now: int) -> None:
        fetch_air_quality = getattr(self.weather_provider, "fetch_air_quality", None)
        if (not callable(fetch_air_quality)
                or not self._weather_channel_due("open_meteo", "air_quality", now, 3600)
                or not self._reserve_weather_request("open_meteo", "air_quality", now)):
            return
        try:
            air_quality = await run_network_call(fetch_air_quality, subscription)
            if isinstance(air_quality, WeatherAirQuality):
                self.database.record_weather_air_quality(subscription, air_quality, now=now_epoch())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_weather_provider_error("open_meteo", "air_quality", exc)
            LOGGER.warning("air_quality_poll_failed error=%s", sanitize_error(exc))

    def _weather_policy(self, provider: str, kind: str) -> dict[str, Any] | None:
        listing = getattr(self.database, "list_weather_provider_policies", None)
        if not callable(listing):
            return None
        try:
            return next((item for item in listing() if item.get("provider") == provider
                         and item.get("kind") == kind), None)
        except Exception as exc:
            LOGGER.warning("weather_policy_read_failed provider=%s kind=%s error=%s",
                           provider, kind, sanitize_error(exc))
            return None

    def _weather_interval(self, provider: str, kind: str, default: int) -> int:
        policy = self._weather_policy(provider, kind)
        value = policy.get("interval_seconds") if policy else None
        return int(value) if isinstance(value, int) and value >= 60 else default

    def _reserve_weather_request(self, provider: str, kind: str, now: int) -> bool:
        reserve = getattr(self.database, "reserve_weather_provider_request", None)
        if not callable(reserve):
            return True
        try:
            return bool(reserve(provider, kind, now=now))
        except Exception as exc:
            LOGGER.warning("weather_policy_reservation_failed provider=%s kind=%s error=%s",
                           provider, kind, sanitize_error(exc))
            return False

    def _record_weather_provider_error(self, provider: str, kind: str, error: BaseException) -> None:
        record = getattr(self.database, "record_weather_provider_error", None)
        if callable(record):
            try:
                record(provider, kind, error, now=now_epoch())
            except Exception as exc:
                LOGGER.warning("weather_provider_error_record_failed provider=%s kind=%s error=%s",
                               provider, kind, sanitize_error(exc))

    async def _reserve_astronomy_request(self) -> None:
        if not self._reserve_weather_request("qweather", "astronomy", now_epoch()):
            raise WeatherRequestDenied("QWeather astronomy request budget unavailable")

    async def _weather_loop(self) -> None:
        revision: int | None = None
        policy_signature: tuple[Any, ...] | None = None
        hourly_signature: tuple[Any, ...] | None = None
        primary_next_at = 0
        next_at = 0
        budget_day: int | None = None
        primary_budget_exhausted = False
        hourly_budget_exhausted = False
        primary_failed = False
        while not self.stop_event.is_set():
            current_budget_day = now_epoch() // 86400
            if budget_day is not None and current_budget_day != budget_day:
                if primary_budget_exhausted:
                    primary_next_at = 0
                if primary_budget_exhausted or hourly_budget_exhausted:
                    next_at = 0
            budget_day = current_budget_day
            current_revision = self.database.get_weather_subscription().revision
            if current_revision != revision:
                revision = current_revision
                primary_next_at = 0
                next_at = 0
            policy = self._weather_policy("open_meteo", "forecast")
            current_policy_signature = tuple(policy.get(key) for key in (
                "enabled", "interval_seconds", "daily_budget", "updated_at"
            )) if policy else ()
            hourly_policy = self._weather_policy("qweather", "hourly")
            current_hourly_signature = tuple(hourly_policy.get(key) for key in (
                "enabled", "interval_seconds", "daily_budget", "updated_at"
            )) if hourly_policy else ()
            if current_policy_signature != policy_signature:
                policy_signature = current_policy_signature
                primary_next_at = 0
                next_at = 0
            if current_hourly_signature != hourly_signature:
                hourly_signature = current_hourly_signature
                next_at = 0
            if now_epoch() >= next_at:
                poll_primary = now_epoch() >= primary_next_at
                try:
                    healthy = (await self.process_weather_once() if poll_primary else
                               await self.process_weather_once(poll_primary=False))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.error("weather_worker_failed error=%s", sanitize_error(exc))
                    healthy = False
                now = now_epoch()
                if poll_primary:
                    primary_next_at = now + self._weather_interval(
                        "open_meteo", "forecast", 3600 if healthy else 1200
                    )
                next_at = primary_next_at
                policy = self._weather_policy("open_meteo", "forecast")
                hourly_policy = self._weather_policy("qweather", "hourly")
                latest = self.database.get_weather_status().get("latest")
                if poll_primary:
                    primary_failed = bool(policy and policy.get("last_error"))
                primary_budget_exhausted = bool(policy and policy.get("enabled")
                    and policy.get("requests", 0) >= policy.get("daily_budget", 0))
                hourly_budget_exhausted = bool(hourly_policy and hourly_policy.get("enabled")
                    and hourly_policy.get("requests", 0) >= hourly_policy.get("daily_budget", 0))
                primary_unavailable = bool(policy and (
                    not policy.get("enabled") or policy.get("configured") == 0
                    or primary_budget_exhausted
                ))
                hourly_available = bool(hourly_policy and hourly_policy.get("enabled")
                    and hourly_policy.get("configured") != 0
                    and not hourly_budget_exhausted
                    and callable(getattr(self.local_weather_provider, "fetch_hourly", None)))
                # A fallback wake must not advance the independent primary clock.
                if hourly_available and (primary_unavailable or primary_failed or not healthy or
                        isinstance(latest, dict) and latest.get("provider") == "QWeather"):
                    next_at = min(next_at, now + self._weather_interval("qweather", "hourly", 3600))
                if primary_budget_exhausted or hourly_budget_exhausted:
                    next_at = min(next_at, (now // 86400 + 1) * 86400)
            else:
                await self._process_air_quality_once(self.database.get_weather_subscription(), now_epoch())
            try:
                # The admin process updates the subscription in SQLite.  A
                # one-second revision check makes a location change trigger a
                # fresh fetch promptly across processes without a fragile
                # in-memory signal or a schema-only wake column.
                await asyncio.wait_for(self.stop_event.wait(), timeout=min(1, max(1, next_at - now_epoch())))
            except TimeoutError:
                pass

    async def _local_weather_loop(self) -> None:
        assert self.local_weather_provider is not None
        revision: int | None = None
        due = {"minutely": 0, "alerts": 0, "astronomy": 0}
        policy_signatures: dict[str, tuple[Any, ...]] = {}
        astronomy_schedule_date: str | None = None
        budget_day: int | None = None
        while not self.stop_event.is_set():
            subscription = self.database.get_weather_subscription()
            if subscription.revision != revision:
                revision = subscription.revision
                due = {"minutely": 0, "alerts": 0, "astronomy": 0}
                astronomy_schedule_date = None
            now = now_epoch()
            local_date = datetime.fromtimestamp(now, ZoneInfo(subscription.timezone)).strftime("%Y%m%d")
            # A six-hour cadence can cross local midnight without becoming due.
            # Refresh once for the new calendar date, while retaining the normal
            # backoff after a failed attempt.
            if astronomy_schedule_date != local_date:
                astronomy_schedule_date = local_date
                due["astronomy"] = 0
            if budget_day != now // 86400:
                budget_day = now // 86400
                # Budget days are UTC, independently of local astronomy dates.
                due = {"minutely": 0, "alerts": 0, "astronomy": 0}
            base_url = self.config.admin.public_base_url or self.config.digest.public_base_url
            click_url = f"{base_url}/#/weather" if base_url else ""
            for kind in ("minutely", "alerts", "astronomy"):
                policy = self._weather_policy("qweather", kind)
                signature = tuple(policy.get(key) for key in (
                    "enabled", "interval_seconds", "daily_budget", "updated_at"
                )) if policy else ()
                if signature != policy_signatures.get(kind):
                    policy_signatures[kind] = signature
                    due[kind] = 0
                if now_epoch() < due[kind]:
                    continue
                interval = self._weather_interval(
                    "qweather", kind, 600 if kind != "astronomy" else 21600
                )
                budgeted_astronomy = (kind == "astronomy" and callable(
                    getattr(type(self.local_weather_provider), "fetch_astronomy_budgeted", None)
                ))
                if not budgeted_astronomy and not self._reserve_weather_request("qweather", kind, now_epoch()):
                    LOGGER.info("weather_poll_skipped provider=qweather kind=%s reason=policy", kind)
                    due[kind] = now_epoch() + interval
                    continue
                try:
                    if kind == "minutely":
                        nowcast = await run_network_call(self.local_weather_provider.fetch_minutely, subscription)
                        now = now_epoch()
                        queued = self.database.record_weather_nowcast(
                            subscription, nowcast, now=now, topic=self.config.ntfy.default_topic,
                            click_url=click_url,
                        )
                        if nowcast_signal(nowcast, now) is not None:
                            interval = min(interval, 300)
                    elif kind == "alerts":
                        alerts = await run_network_call(self.local_weather_provider.fetch_alerts, subscription)
                        queued = self.database.record_official_weather_alerts(
                            subscription, alerts, now=now_epoch(), topic=self.config.ntfy.default_topic,
                            click_url=click_url,
                        )
                    else:
                        if budgeted_astronomy:
                            event_loop = asyncio.get_running_loop()
                            def before_request() -> None:
                                asyncio.run_coroutine_threadsafe(
                                    self._reserve_astronomy_request(), event_loop
                                ).result(timeout=15)
                            method = getattr(self.local_weather_provider, "fetch_astronomy_budgeted")
                            astronomy = await run_network_call(method, subscription, local_date, before_request)
                        else:
                            astronomy = await run_network_call(
                                self.local_weather_provider.fetch_astronomy, subscription, local_date
                            )
                        now = now_epoch()
                        self.database.record_weather_astronomy(subscription, astronomy, now=now)
                        queued = self.database.record_qweather_success(
                            subscription, "astronomy", now, topic=self.config.ntfy.default_topic,
                            click_url=click_url,
                        )
                    LOGGER.info("qweather_poll_succeeded kind=%s queued=%d", kind, queued)
                except asyncio.CancelledError:
                    raise
                except WeatherRequestDenied:
                    LOGGER.info("weather_poll_skipped provider=qweather kind=%s reason=policy", kind)
                except Exception as exc:
                    self._record_weather_provider_error("qweather", kind, exc)
                    interval = min(interval, 300 if kind != "astronomy" else 3600)
                    try:
                        self.database.record_qweather_failure(
                            subscription, kind, exc, now_epoch(), topic=self.config.ntfy.default_topic,
                            click_url=click_url,
                        )
                    except Exception as persistence_exc:
                        LOGGER.error("qweather_failure_record_failed kind=%s error=%s",
                                     kind, sanitize_error(persistence_exc))
                    LOGGER.warning("qweather_poll_failed kind=%s error=%s", kind, sanitize_error(exc))
                due[kind] = now_epoch() + interval
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=min(1, max(1, min(due.values()) - now_epoch())))
            except TimeoutError:
                pass

    def process_event_pool_once(self, *, limit: int = 50) -> int:
        """Project one deliberately small batch to protect daemon heartbeats."""
        return self.event_pool.project_pending(now=now_epoch(), limit=limit)

    def _news_source_ids(self) -> list[str]:
        return [source.id for source in self.config.sources if source.kind in NEWS_SOURCE_KINDS]

    def prepare_news_quality(self, now: int) -> None:
        """Load the learned prior and let the attention engine take over broad rules."""
        store = self.database.attention
        saved = store.get_news_model(MODEL_KIND)
        self.database.coverage_model = bundled_coverage_model()
        if saved is not None:
            try:
                self.database.coverage_model = CoverageModel.from_json(saved[0])
            except (ValueError, KeyError, TypeError) as exc:
                LOGGER.warning("coverage_model_ignored error=%s", sanitize_error(exc))
        settings, _ = store.load_settings()
        self.database.gated_rules = frozenset(settings.gated_rules) if settings.enabled else frozenset()
        if store.get_state("event_pool_version") != EVENT_POOL_VERSION:
            # Assess the reports about to be regrouped first; otherwise routine
            # notices would re-enter the pool under their old classification.
            for _ in range(25):
                if self.reassess_backlog_once(limit=100) < 100:
                    break
            released = store.reset_recent_events(now - EVENT_POOL_REBUILD_SECONDS, now)
            store.set_state("event_pool_version", EVENT_POOL_VERSION, now)
            LOGGER.info("event_pool_rebuild_scheduled reports=%d", released)

    def reassess_backlog_once(self, *, limit: int = 100) -> int:
        """Give reports collected by older versions a real assessment."""
        sources = {source.id: source for source in self.config.sources if source.kind in NEWS_SOURCE_KINDS}

        def assess(item: Mapping[str, Any]):  # type: ignore[no-untyped-def]
            source = sources[str(item["source_id"])]
            attributes = {**item["attributes"], "source_kind": source.kind, "importance": source.default_importance}
            return analyze_observation(Observation(
                source_id=str(item["source_id"]), publisher=str(item["publisher"]), dedupe_scope="", external_id="",
                published_at=datetime.fromtimestamp(int(item["published_at"]), ZoneInfo("UTC")), title=str(item["title"]),
                summary=str(item["summary"]), url="", attributes=attributes, region=str(item["region"]),
                topic=str(item["topic"]), source_tier=str(item["source_tier"]), confidence=float(item["confidence"]),
            ), coverage=self.database.coverage_model)

        return self.database.attention.reassess_backlog(list(sources), assess, limit=limit)

    async def train_coverage_once(self, now: int) -> bool:
        """Relearn the vocabulary prior from the archive once a day."""
        store = self.database.attention
        saved = store.get_news_model(MODEL_KIND)
        if saved is not None and now - saved[1] < 86400:
            return False
        # Events grouped by an older pool version are not evidence of coverage.
        regrouped_at = store.get_state_time("event_pool_version") or now
        rows = store.list_coverage_examples(
            max(now - 60 * 86400, regrouped_at - EVENT_POOL_REBUILD_SECONDS), now - 36 * 3600, limit=30000)
        if len(rows) < MINIMUM_LOCAL_EXAMPLES:
            return False
        examples = [CoverageExample(title, publishers) for title, publishers in rows]
        model = await asyncio.to_thread(train_coverage_model, examples)
        if model is None:
            return False
        store.save_news_model(MODEL_KIND, model.to_json(), model.examples, now)
        self.database.coverage_model = model
        LOGGER.info("coverage_model_trained examples=%d tokens=%d", model.examples, len(model.weights))
        return True

    async def _news_quality_loop(self) -> None:
        next_training = now_epoch() + 600
        while not self.stop_event.is_set():
            busy = False
            try:
                busy = self.reassess_backlog_once() > 0
                if not busy and now_epoch() >= next_training:
                    next_training = now_epoch() + 3600
                    await self.train_coverage_once(now_epoch())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("news_quality_worker_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=0.5 if busy else 60.0)
            except TimeoutError:
                pass

    async def _rolling_review_loop(self) -> None:
        """Review the day's leading events ahead of the digest, beside the push
        decisions so that neither waits for the other."""
        delay = 300.0
        while not self.stop_event.is_set():
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass
            delay = float(ROLLING_REVIEW_SECONDS)
            if self.stop_event.is_set():
                return
            try:
                now = now_epoch()
                await self.attention.review_digest_window(now - 86400, now, now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("rolling_review_failed error=%s", sanitize_error(exc))

    async def _social_loop(self) -> None:
        """Sort new hot-list topics into matters of public concern and the rest."""
        while not self.stop_event.is_set():
            sorted_now = 0
            try:
                settings, _ = self.database.ai.load_settings()
                self.social_desk.enabled = settings.sort_hot_topics
                sorted_now = await self.social_desk.process_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("social_worker_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=5.0 if sorted_now >= SOCIAL_BATCH else 120.0)
            except TimeoutError:
                pass

    async def refresh_models(self, now: int) -> list[str]:
        """Ask the gateway what it offers, so new models can be chosen."""
        assert self.model_router is not None
        try:
            models = await run_network_call(self.model_router.transport.list_models, timeout=20)
        except ModelError as exc:
            raise AiUnavailable(exc.kind, str(exc)) from exc
        added = self.database.ai.save_catalogue(models, now)
        if added:
            LOGGER.info("ai_models_added count=%d models=%s", len(added), ",".join(added)[:300])
        return added

    async def _model_loop(self) -> None:
        """Keep the model list current and serve requests of the AI page."""
        next_refresh = 0
        while not self.stop_event.is_set():
            try:
                now = now_epoch()
                if now >= next_refresh:
                    next_refresh = now + MODEL_LIST_SECONDS
                    try:
                        await self.refresh_models(now)
                    except AiUnavailable as exc:
                        next_refresh = now + 900
                        LOGGER.warning("ai_model_list_failed kind=%s error=%s", exc.kind, sanitize_error(exc))
                await self.process_model_job_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.error("ai_model_worker_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=2.0)
            except TimeoutError:
                pass

    async def process_model_job_once(self) -> bool:
        assert self.model_router is not None
        store = self.database.ai
        job = self.database.claim_admin_job("ai_refresh", now_epoch())
        if job is not None:
            try:
                added = await self.refresh_models(now_epoch())
                self.database.finish_admin_job(str(job["id"]), now_epoch(), result={"added": added})
            except AiUnavailable as exc:
                self.database.finish_admin_job(str(job["id"]), now_epoch(), error=exc)
            return True
        job = self.database.claim_admin_job("ai_trial", now_epoch())
        if job is None:
            return False
        request = job.get("request")
        model = str(request.get("model", "")) if isinstance(request, Mapping) else ""
        settings, _ = store.load_settings()
        call = store.begin_call("trial", 1, model=model, daily_limit=settings.daily_calls, now=now_epoch())
        if call is None:
            self.database.finish_admin_job(str(job["id"]), now_epoch(), error=RuntimeError("已达到每日调用上限"))
            return True
        result = {**await run_network_call(run_trial, self.model_router.transport, model), "tested_at": now_epoch()}
        failed = result.get("error_kind")
        store.finish_call(call, input_tokens=result["input_tokens"], output_tokens=result["output_tokens"],
                          duration_ms=result["duration_ms"], error_kind=failed, error=result.get("error"))
        if failed:
            self.model_router.report_failure(model, ModelError(failed, str(result["error"])))
        else:
            self.model_router.report_success(model)
        store.save_trial(model, result)
        self.database.finish_admin_job(str(job["id"]), now_epoch(), result=result)
        return True

    async def _attention_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                if not self._event_pool_settled:
                    # Regrouping after an upgrade re-creates report rows. Deciding
                    # now would announce yesterday's events as new ones.
                    await asyncio.wait_for(self.stop_event.wait(), timeout=1.0)
                    continue
                settings, _ = self.database.attention.load_settings()
                self.database.gated_rules = frozenset(settings.gated_rules) if settings.enabled else frozenset()
                try:
                    await self.event_linker.process_once()
                except Exception as exc:
                    # Linking improves decisions; it must never prevent them.
                    LOGGER.error("event_linker_failed error=%s", sanitize_error(exc))
                grown = self.event_linker.grown()
                await self.attention.process_once(also=grown)
                self.event_linker.settle_grown(grown)
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                continue
            except Exception as exc:
                LOGGER.error("attention_worker_failed error=%s", sanitize_error(exc))
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=5.0)
            except TimeoutError:
                pass

    async def _heartbeat_loop(self) -> None:
        interval = self.config.service.heartbeat_interval_seconds
        while not self.stop_event.is_set():
            now = now_epoch()
            state = "running" if len(self.collectors) == sum(s.enabled for s in self.config.sources) else "degraded"
            self.database.heartbeat_engine(self.instance_id, now, state=state)
            _sd_notify(f"WATCHDOG=1\nSTATUS=Argus running; heartbeat={now}")
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _config_revision_loop(self) -> None:
        """Request a controlled process restart when the desired revision changes."""
        while not self.stop_event.is_set():
            active = self.database.get_active_config_revision()
            desired_revision = int(active["revision"]) if active is not None else None
            if desired_revision != self.config_revision:
                self.reload_requested = True
                LOGGER.info(
                    "configuration_reload_requested applied_revision=%s desired_revision=%s",
                    self.config_revision,
                    desired_revision,
                )
                _sd_notify(f"STATUS=Argus is restarting for configuration revision {desired_revision}")
                self.stop_event.set()
                return
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=5.0)
            except TimeoutError:
                pass

    async def _admin_job_loop(self) -> None:
        while not self.stop_event.is_set():
            job = self.database.claim_admin_job("test_source", now_epoch())
            if job is None:
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=1.0)
                except TimeoutError:
                    pass
                continue
            job_id = str(job["id"])
            try:
                request = job.get("request")
                if not isinstance(request, Mapping) or not isinstance(request.get("source"), Mapping):
                    raise ValueError("test-source job requires a source object")
                raw_source: dict[str, Any] = dict(request["source"])
                raw_source["enabled"] = True
                source = parse_source_config(raw_source)
                settings = dict(source.settings)
                if source.kind == "imap":
                    settings["batch_size"] = 1
                elif source.kind == "x":
                    settings["max_pages_per_poll"] = 1
                elif source.kind == "market":
                    settings["symbols"] = settings["symbols"][:1]
                source = replace(source, settings=settings, request_timeout_seconds=min(15, source.request_timeout_seconds))
                collector = build_collector(source)
                if collector is None:
                    raise RuntimeError("source has no active collector")
                started = time.monotonic()
                result = await run_network_call(
                    collector.fetch,
                    SourceState(source.id, False, None, None, None, None, 0, False, None),
                )
                self.database.finish_admin_job(
                    job_id,
                    now_epoch(),
                    result={
                        "observations": len(result.observations) or len(result.hot_entries),
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "not_modified": result.not_modified,
                        "warnings": list(result.warnings),
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.database.finish_admin_job(job_id, now_epoch(), error=exc)
                LOGGER.warning(
                    "admin_job_failed job_id=%s kind=test_source error=%s",
                    job_id,
                    sanitize_error(exc),
                )

    async def run_forever(self) -> bool:
        enabled_sources = [source for source in self.config.sources if source.enabled]
        runtime_rows = [
            (source.id, source.kind, source.enabled, source.poll_interval_seconds)
            for source in self.config.sources
        ]
        self.database.sync_source_runtime(
            runtime_rows,
            set(self.collectors),
            config_revision=self.config_revision,
            now=now_epoch(),
        )
        self.database.register_engine(
            self.instance_id,
            started_at=now_epoch(),
            applied_revision=self.config_revision,
            code_version=__version__,
            configured_sources=len(enabled_sources),
            active_sources=len(self.collectors),
        )
        self.prepare_news_quality(now_epoch())
        _sd_notify("READY=1\nSTATUS=Argus watcher engine is ready")
        LOGGER.info(
            "service_started sources=%d revision=%s instance=%s",
            len(self.collectors),
            self.config_revision,
            self.instance_id,
        )
        terminal_error: BaseException | None = None
        try:
            async with asyncio.TaskGroup() as group:
                for source in self.config.sources:
                    if source.id in self.collectors:
                        jitter = self._jitter.uniform(
                            0, self.config.service.source_start_jitter_seconds
                        )
                        group.create_task(
                            self._source_loop(source.id, source.poll_interval_seconds, jitter),
                            name=f"source:{source.id}",
                        )
                group.create_task(self._delivery_loop(), name="delivery")
                group.create_task(self._reminder_loop(), name="reminders")
                if self.content_fetcher is not None:
                    group.create_task(self._content_fetch_loop(), name="content-fetch")
                if self.analysis_orchestrator is not None:
                    group.create_task(self._analysis_loop(), name="analysis")
                if self.digest_scheduler is not None:
                    group.create_task(self._digest_loop(), name="digest")
                group.create_task(self._maintenance_loop(), name="maintenance")
                group.create_task(self._event_pool_loop(), name="event-pool")
                group.create_task(self._event_fact_loop(), name="event-facts")
                group.create_task(self._attention_loop(), name="attention")
                group.create_task(self._news_quality_loop(), name="news-quality")
                group.create_task(self._social_loop(), name="social-topics")
                group.create_task(self._rolling_review_loop(), name="rolling-review")
                if self.model_router is not None:
                    group.create_task(self._model_loop(), name="ai-models")
                if self.weather_provider is not None:
                    group.create_task(self._weather_loop(), name="weather")
                if self.local_weather_provider is not None:
                    group.create_task(self._local_weather_loop(), name="local-weather")
                group.create_task(self._heartbeat_loop(), name="heartbeat")
                group.create_task(self._admin_job_loop(), name="admin-jobs")
                group.create_task(self._config_revision_loop(), name="config-revision")
                await self.stop_event.wait()
                raise _ServiceStopRequested
        except* _ServiceStopRequested:
            pass
        except* BaseException as exc:
            terminal_error = exc
            raise
        finally:
            _sd_notify("STOPPING=1\nSTATUS=Argus watcher engine is stopping")
            self.database.stop_engine(
                self.instance_id,
                now_epoch(),
                error=sanitize_error(terminal_error) if terminal_error is not None else None,
            )
            LOGGER.info("service_stopped")
        return self.reload_requested

    async def run_once(self, deliver: bool = False) -> None:
        await asyncio.gather(*(self.poll_source_once(source.id) for source in self.config.sources if source.id in self.collectors))
        self.process_event_pool_once()
        await self.event_linker.process_once()
        grown = self.event_linker.grown()
        await self.attention.process_once(also=grown)
        self.event_linker.settle_grown(grown)
        if self.analysis_orchestrator is not None:
            await self.analysis_orchestrator.process_once()
        while await self.process_content_fetch_once():
            pass
        if self.digest_scheduler is not None:
            await self.digest_scheduler.process_once_async(now_epoch())
        self.process_reminders_once()
        if deliver:
            while await self.deliver_one():
                pass

    def request_stop(self) -> None:
        self.stop_event.set()
