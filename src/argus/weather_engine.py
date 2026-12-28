"""Collect weather, combine it and send what matters.

One loop owns every weather request. Each channel has its own clock, daily
budget and quick retry; a slow or broken one delays only what depends on it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Protocol, Sequence

from .runtime_io import run_network_call
from .sqlite_weather import CHANNEL_DEFAULTS, SQLiteWeather
from .util import now_epoch, sanitize_error
from .weather import (
    OPEN_METEO_CREDIT, QWEATHER_CREDIT, AirQuality, CurrentWeather, OfficialWeatherAlert, ProviderDay,
    WeatherAlertSettings, WeatherNotice, WeatherNowcast, WeatherSubscription, clock_time,
)
from .weather_blend import Blend, ForecastMember, blend, daily_extremes, weather_date
from .weather_report import daily_notice, snapshot, with_early
from .weather_rules import (
    Hazard, WeatherMemory, early_notices, evening_notice, find_hazards, nowcast_notice, observe, official_covers, official_notices,
    today_notices, warnings_in_force,
)

LOGGER = logging.getLogger(__name__)
HOUR = 3600
FRESH_FORECAST = 3 * HOUR
FRESH_CURRENT = 5400
FRESH_WET = 2400
RETRY_FIRST = 30
# A third of the failed requests fell in the first minute of an hour.
HOUR_MARGIN = 90
STALE_NOTICE = 3 * HOUR
# How long one round waits for slow replies before it uses the ones it has.
PATIENCE = 5.0


class ForecastSource(Protocol):
    def fetch_members(self, subscription: WeatherSubscription) -> tuple[ForecastMember, ...]: ...
    def fetch_air_quality(self, subscription: WeatherSubscription) -> AirQuality: ...


class LocalSource(Protocol):
    def fetch_current(self, subscription: WeatherSubscription) -> CurrentWeather: ...
    def fetch_minutely(self, subscription: WeatherSubscription) -> WeatherNowcast: ...
    def fetch_alerts(self, subscription: WeatherSubscription) -> tuple[OfficialWeatherAlert, ...]: ...
    def fetch_hourly(self, subscription: WeatherSubscription) -> ForecastMember: ...
    def fetch_daily(self, subscription: WeatherSubscription) -> tuple[ProviderDay, ...]: ...
    def fetch_air_quality(self, subscription: WeatherSubscription) -> AirQuality: ...
    def resolve_station(self, subscription: WeatherSubscription) -> str: ...
    def fetch_history(self, subscription: WeatherSubscription, station: str, day: Any) -> tuple[CurrentWeather, ...]: ...


class WeatherStore(Protocol):
    """The parts of the repository the engine needs besides its own tables."""

    @property
    def weather(self) -> SQLiteWeather: ...
    def list_weather_provider_policies(self, subscription_id: str = "home") -> list[dict[str, Any]]: ...
    def reserve_weather_provider_request(self, provider: str, kind: str, *, now: int,
                                         subscription_id: str = "home", count: int = 1) -> bool: ...
    def record_weather_provider_error(self, provider: str, kind: str, error: BaseException | str, *, now: int,
                                      subscription_id: str = "home") -> None: ...
    def record_weather_provider_availability(self, provider: str, *, configured: bool, now: int) -> None: ...


@dataclass(slots=True)
class _Clock:
    next_at: int = 0
    failures: int = 0
    signature: tuple[Any, ...] = ()


@dataclass(slots=True)
class _Latest:
    """What the last successful replies said; a restart simply asks again."""

    members: tuple[ForecastMember, ...] = ()
    members_at: int = 0
    hourly: ForecastMember | None = None
    hourly_at: int = 0
    days: tuple[ProviderDay, ...] = ()
    current: CurrentWeather | None = None
    air: AirQuality | None = None
    nowcast: WeatherNowcast | None = None
    station: str = ""
    blend: Blend | None = None
    blend_issued_at: int = 0
    hazards: list[Hazard] = field(default_factory=list)


class WeatherEngine:
    def __init__(self, store: WeatherStore, forecast: ForecastSource, local: LocalSource | None, *,
                 topic: str, click_url: str, stop: asyncio.Event,
                 clock: Callable[[], int] = now_epoch,
                 call: Callable[..., Awaitable[Any]] = run_network_call) -> None:
        self.store = store
        self.forecast = forecast
        self.local = local
        self.topic = topic
        self.click_url = click_url
        self.stop = stop
        self.clock = clock
        self.call = call
        self.clocks = {key: _Clock() for key in CHANNEL_DEFAULTS if key[0] == "open_meteo" or local is not None}
        self.latest = _Latest()
        self.revision: int | None = None
        self.dirty = False
        self.started_at = self.watching_since = clock()
        self.in_flight: dict[tuple[str, str], tuple[int, asyncio.Task[Any]]] = {}
        self.logged_date = ""
        self.decided_minute = 0

    @property
    def repository(self) -> SQLiteWeather:
        return self.store.weather

    # Collection

    async def run(self) -> None:
        now = self.clock()
        self.store.record_weather_provider_availability("open_meteo", configured=True, now=now)
        self.store.record_weather_provider_availability("qweather", configured=self.local is not None, now=now)
        try:
            while not self.stop.is_set():
                try:
                    await self.step()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    LOGGER.error("weather_step_failed error=%s", sanitize_error(exc))
                    await self._pause(10)
                await self._pause(1)
        finally:
            for _, task in self.in_flight.values():
                task.cancel()

    async def _pause(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def step(self) -> int:
        """Ask what is due, take what has arrived, then decide. Returns the number of messages queued."""
        subscription = self.repository.subscription()
        if subscription.revision != self.revision:
            # A new place or schedule: old replies may describe somewhere else.
            self.revision = subscription.revision
            self.latest = _Latest()
            for _, task in self.in_flight.values():
                task.cancel()  # it would hold its channel until the next regular poll
            self.in_flight.clear()
            self.watching_since = self.clock()
            for clock in self.clocks.values():
                clock.next_at = 0
        for key in self._due_channels(self.clock()):
            self.in_flight[key] = (subscription.revision, asyncio.create_task(self._poll(subscription, key), name=f"weather:{key[1]}"))
        queued = 0
        arrived: dict[tuple[str, str], Any] = {}
        if self.in_flight:
            # A slow channel keeps running; an official warning does not wait for it.
            await asyncio.wait([task for _, task in self.in_flight.values()], timeout=PATIENCE)
            for key, (revision, task) in list(self.in_flight.items()):
                if not task.done():
                    continue
                del self.in_flight[key]
                try:
                    value = task.result()
                except Exception as exc:
                    # What else arrived in this round, an official warning perhaps, still counts.
                    LOGGER.error("weather_reply_lost provider=%s kind=%s error=%s", *key, sanitize_error(exc))
                    self.clocks[key].next_at = self.clock() + RETRY_FIRST
                    continue
                if value is not None and revision == subscription.revision:
                    arrived[key] = value
            if arrived:
                queued += self._apply(subscription, arrived)
        minute = self.clock() // 60
        if arrived or minute != self.decided_minute:
            self.decided_minute = minute
            queued += self.decide(subscription)
        return queued

    def _due_channels(self, now: int) -> list[tuple[str, str]]:
        policies = {(item["provider"], item["kind"]): item for item in self.store.list_weather_provider_policies()}
        due = []
        for key, clock in self.clocks.items():
            policy = policies.get(key)
            if policy is None or not policy["enabled"] or key in self.in_flight:
                continue
            signature = (policy["interval_seconds"], policy["daily_budget"], policy["updated_at"])
            if clock.signature != signature:
                clock.signature, clock.next_at = signature, min(clock.next_at, now)
            if key == ("open_meteo", "air_quality") and self._local_air_is_fresh(now):
                continue
            if now >= clock.next_at:
                due.append(key)
        return due

    def _local_air_is_fresh(self, now: int) -> bool:
        air = self.latest.air
        waiting = self.local is not None and now - self.started_at < 600
        return waiting or (air is not None and air.source == "QWeather" and now - air.observed_at < 3 * HOUR)

    async def _poll(self, subscription: WeatherSubscription, key: tuple[str, str]) -> Any | None:
        provider, kind = key
        clock = self.clocks[key]
        interval = int(clock.signature[0])
        now = self.clock()
        if key == ("qweather", "history"):
            return await self._poll_history(subscription, clock, interval)
        requests = 2 if key == ("qweather", "air_quality") else 1
        if not self.store.reserve_weather_provider_request(provider, kind, now=now, count=requests):
            clock.next_at = min(now + interval, (now // 86400 + 1) * 86400 + HOUR_MARGIN)
            LOGGER.info("weather_poll_skipped provider=%s kind=%s reason=budget", provider, kind)
            return None
        source: Any = self.forecast if provider == "open_meteo" else self.local
        name = "fetch_members" if kind == "forecast" else f"fetch_{kind}"
        try:
            value = await self.call(getattr(source, name), subscription)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._failed(subscription, key, clock, interval, exc)
            return None
        self._succeeded(subscription, key, clock, interval)
        return value

    def _succeeded(self, subscription: WeatherSubscription, key: tuple[str, str], clock: _Clock, interval: int) -> None:
        now = self.clock()
        if clock.failures:
            LOGGER.info("weather_poll_recovered provider=%s kind=%s failures=%d", *key, clock.failures)
        clock.failures = 0
        clock.next_at = _off_the_hour(now + interval)
        self.repository.channel_succeeded(subscription, *key, now)

    def _failed(self, subscription: WeatherSubscription, key: tuple[str, str], clock: _Clock, interval: int,
                error: BaseException) -> None:
        now = self.clock()
        clock.failures += 1
        clock.next_at = now + min(interval, RETRY_FIRST * 2 ** (clock.failures - 1))
        self.repository.channel_failed(subscription, *key, error, now)
        self.store.record_weather_provider_error(*key, error, now=now)
        LOGGER.warning("weather_poll_failed provider=%s kind=%s failures=%d error=%s", *key, clock.failures,
                       sanitize_error(error))

    async def _poll_history(self, subscription: WeatherSubscription, clock: _Clock, interval: int) -> Any | None:
        """Fill days without readings, so that a new place or a long outage is corrected at once."""
        assert self.local is not None
        key = ("qweather", "history")
        now = self.clock()
        missing = self.repository.days_missing_readings(subscription, now)
        if not missing:
            clock.next_at = _off_the_hour(now + interval)
            return None
        readings: list[CurrentWeather] = []
        try:
            if not self.latest.station:
                if not self.store.reserve_weather_provider_request(*key, now=now):
                    clock.next_at = now + interval
                    return None
                self.latest.station = await self.call(self.local.resolve_station, subscription)
            for day in missing:
                if not self.store.reserve_weather_provider_request(*key, now=now):
                    break
                readings.extend(await self.call(self.local.fetch_history, subscription, self.latest.station, day))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._failed(subscription, key, clock, interval, exc)
            return readings or None
        self._succeeded(subscription, key, clock, interval)
        return readings

    # Decisions

    def _apply(self, subscription: WeatherSubscription, arrived: dict[tuple[str, str], Any]) -> int:
        """Take in replies; readings first, because the rest is judged against them."""
        now, latest = self.clock(), self.latest
        if readings := arrived.get(("qweather", "history")):
            self.repository.record_observations(subscription, readings)
            self.dirty = True
        if current := arrived.get(("qweather", "current")):
            latest.current = current
            self.repository.record_observations(subscription, [current])
            self.dirty = True
        if members := arrived.get(("open_meteo", "forecast")):
            latest.members, latest.members_at, self.dirty = members, now, True
        if hourly := arrived.get(("qweather", "hourly")):
            latest.hourly, latest.hourly_at, self.dirty = hourly, now, True
        if days := arrived.get(("qweather", "daily")):
            latest.days, self.dirty = days, True
        for provider in ("open_meteo", "qweather"):
            if air := arrived.get((provider, "air_quality")):
                if not air.hours and latest.air is not None and latest.air.source == air.source:
                    air = replace(air, hours=latest.air.hours)  # The hourly part is a separate request and may fail alone.
                latest.air, self.dirty = air, True
        notices: list[WeatherNotice] = []
        settings, memory = self.repository.settings(subscription.id), self.repository.memory(subscription.id)
        zone, place = subscription.zone, subscription.place
        # While messages are off nothing is marked as told, so that switching them on catches up.
        if ("qweather", "alerts") in arrived and subscription.alerts_enabled:
            notices += official_notices(arrived[("qweather", "alerts")], memory, settings, place, zone, now)
        if nowcast := arrived.get(("qweather", "minutely")):
            latest.nowcast = nowcast
            current = self._current(now)
            if subscription.alerts_enabled and settings.nowcast_enabled:
                notice = nowcast_notice(nowcast, memory, settings, place, zone, now,
                                        temperature=None if current is None else current.temperature,
                                        raining=_is_wet(current, now), model_share=self._share_now(now))
                if notice is not None:
                    notices.append(notice)
        if ("qweather", "alerts") not in arrived and nowcast is None:
            return 0
        return self._commit(subscription, notices, memory, now)

    def decide(self, subscription: WeatherSubscription) -> int:
        """Rebuild the forecast when something changed and send whatever is due by the clock."""
        now = self.clock()
        repository, latest, zone, place = self.repository, self.latest, subscription.zone, subscription.place
        settings, memory = repository.settings(subscription.id), repository.memory(subscription.id)
        today = weather_date(now, zone)
        members = self._usable_members(now)
        notices = self._outage(subscription, memory, now)
        if not members:
            return self._commit(subscription, notices, memory, now)
        memory.prune(today, now)
        since = int(datetime.combine(today - timedelta(31), datetime.min.time(), zone).timestamp())
        temperatures = repository.temperatures(subscription.id, since)
        past = {day.isoformat(): value for day, value in daily_extremes(temperatures.items(), zone).items() if day < today}
        page: dict[str, Any] | None = None
        current = self._current(now)
        air = latest.air if latest.air is not None and now - latest.air.observed_at < 6 * HOUR else None
        if self.dirty or latest.blend is None or (latest.blend.days and latest.blend.days[0].date != today.isoformat()):
            latest.blend = blend(
                members, temperatures, zone=zone, now=now, current=None if current is None else current.temperature,
                on_record={"qweather": repository.logged_ranges(subscription.id, "qweather", today - timedelta(30))})
            latest.blend_issued_at = max(latest.members_at, latest.hourly_at)
            latest.hazards = find_hazards(latest.blend.days, past, settings, zone, today, air)
            observe(memory, latest.hazards, latest.blend_issued_at)
            self.dirty = False
            page = {}
        hazards, days = latest.hazards, latest.blend.days
        official = official_covers(memory, now)
        early = early_notices(hazards, memory, settings, place, zone, now, official) if subscription.alerts_enabled else []
        daily = daily_notice(subscription, days, hazards, past, current, air, latest.days, now, warnings_in_force(memory, now))
        daily_date = None
        if daily is not None and self._daily_is_due(subscription, now):
            daily_date = datetime.fromtimestamp(now, zone).date().isoformat()
            notices.append(with_early(daily, early))
            early = []
            for hazard in hazards:
                if hazard.date == daily_date:
                    memory.tell(hazard, now, "daily")
        if subscription.alerts_enabled:
            # After a start the first reply may come from one provider alone; wait for the models.
            settled = latest.members_at > 0 or now - self.watching_since >= 600
            if settled and (evening := evening_notice(hazards, days, memory, settings, place, zone, now)):
                notices.append(evening)
            notices += early
            notices += today_notices(
                hazards, memory, settings, place, zone, now, official, raining=_is_wet(current, now),
                minute_rain=sum(slot.precipitation for slot in latest.nowcast.slots if slot.at >= now - 300)
                if settings.nowcast_enabled and latest.nowcast is not None and now - latest.nowcast.issued_at < 2400 else None,
                minimum_level=1 if self._morning_is_over(subscription, now, daily_date) else 3)
        if page is not None:
            page = snapshot(subscription, latest.blend, hazards, current, air, latest.days,
                            issued_at=latest.blend_issued_at, now=now, sources=[member.name for member in members])
            page["nowcast"] = self._nowcast_page(now)
            page["preview"] = None if daily is None else {"title": daily.title, "message": daily.message}
        self._log_forecasts(subscription, settings, today, now)
        return self._commit(subscription, notices, memory, now, page, daily_date)

    def _commit(self, subscription: WeatherSubscription, notices: Sequence[WeatherNotice], memory: WeatherMemory, now: int,
                page: dict[str, Any] | None = None, daily_date: str | None = None) -> int:
        queued = self.repository.commit(
            subscription, notices, memory, now=now, topic=self.topic, click_url=self.click_url, credit=self._credit(),
            snapshot=page, daily_date=daily_date)
        for notice in notices:
            LOGGER.info("weather_notice_queued kind=%s level=%d priority=%d", notice.kind, notice.level, notice.priority)
        return queued

    def _credit(self) -> str:
        names = []
        if self.latest.members:
            names.append(OPEN_METEO_CREDIT)
        if self.local is not None:
            names.append(QWEATHER_CREDIT)
        return "数据：" + "；".join(names or [OPEN_METEO_CREDIT])

    def _usable_members(self, now: int) -> list[ForecastMember]:
        members = list(self.latest.members) if now - self.latest.members_at < 2 * FRESH_FORECAST else []
        if self.latest.hourly is not None and now - self.latest.hourly_at < FRESH_FORECAST:
            members.append(self.latest.hourly)
        return members

    def _current(self, now: int) -> CurrentWeather | None:
        current = self.latest.current
        return current if current is not None and now - current.observed_at <= FRESH_CURRENT else None

    def _share_now(self, now: int) -> float | None:
        """Share of models expecting rain about now; unknown without a forecast from several of them."""
        value = self.latest.blend
        if value is None or len(value.skills) < 3:
            return None
        return max((hour.rain_probability for hour in value.hours if now - HOUR <= hour.at <= now + 2 * HOUR), default=None)

    def _daily_is_due(self, subscription: WeatherSubscription, now: int) -> bool:
        if not subscription.daily_enabled:
            return False
        local = datetime.fromtimestamp(now, subscription.zone)
        if self.repository.last_daily_date(subscription.id) == local.date().isoformat():
            return False
        # A late start still gets a morning message, but not one at night about a day that is over.
        due = datetime.combine(local.date(), clock_time(subscription.daily_time), subscription.zone)
        if local < due or (local.hour >= 20 and due.hour < 20):
            return False
        settled = self.latest.members_at > 0 and (self.local is None or self._current(now) is not None)
        return settled or local >= due + timedelta(minutes=10)

    def _morning_is_over(self, subscription: WeatherSubscription, now: int, daily_date: str | None) -> bool:
        """Changes are measured against the morning message, once it is out, switched off or no longer coming."""
        local = datetime.fromtimestamp(now, subscription.zone)
        return (not subscription.daily_enabled or daily_date is not None or local.hour >= 20
                or self.repository.last_daily_date(subscription.id) == local.date().isoformat())

    def _outage(self, subscription: WeatherSubscription, memory: WeatherMemory, now: int) -> list[WeatherNotice]:
        """One message when the module has gone blind, one when it sees again."""
        if now - self.started_at < 600:
            return []  # Give the first requests and their retries a chance.
        enabled = {(item["provider"], item["kind"]) for item in self.store.list_weather_provider_policies()
                   if item["enabled"] and (item["provider"], item["kind"]) in self.clocks}
        success = {(item["provider"], item["kind"]): int(item["last_success_at"] or 0)
                   for item in self.repository.channels(subscription.id)}

        def age(*keys: tuple[str, str]) -> int:
            """Seconds without news; a place that was never reached counts from when it was set."""
            return min((now - (success.get(key) or self.watching_since) for key in keys if key in enabled), default=0)
        silent = {"天气预报": age(("open_meteo", "forecast"), ("qweather", "hourly")), "官方预警": age(("qweather", "alerts"))}
        # Channels fail minutes apart in one outage: name everything that is nearly due as well.
        blind = [name for name, age in silent.items() if age > STALE_NOTICE - HOUR] if max(silent.values()) > STALE_NOTICE else []
        if blind and not memory.outage_told:
            memory.outage_told = True
            return [WeatherNotice("outage", f"outage:{now // 3600}", 0, f"{'和'.join(blind)}已中断 {STALE_NOTICE // HOUR} 小时",
                                  "天气提醒可能延迟或缺失；恢复后会再通知一次。", 3, ("warning",), category="system")]
        if memory.outage_told and max(silent.values()) < HOUR:
            memory.outage_told = False
            return [WeatherNotice("recovered", f"recovered:{now // 3600}", 0, "天气数据已恢复", "天气提醒恢复正常。",
                                  2, ("white_check_mark",), category="system")]
        return []

    def _nowcast_page(self, now: int) -> dict[str, Any] | None:
        value = self.latest.nowcast
        if value is None or now - value.issued_at > 2400:
            return None
        return {"issued_at": value.issued_at, "total": round(sum(slot.precipitation for slot in value.slots), 1),
                "slots": [[slot.at, slot.precipitation] for slot in value.slots]}

    def _log_forecasts(self, subscription: WeatherSubscription, settings: WeatherAlertSettings, today: Any, now: int) -> None:
        """Every evening, put the forecasts for the next days on record."""
        local = datetime.fromtimestamp(now, subscription.zone)
        if local.hour != 20 or self.logged_date == today.isoformat() or self.latest.blend is None:
            return
        self.logged_date = today.isoformat()
        self.repository.log_forecast(subscription, "eos", self.latest.blend.days, today, now)
        if self.latest.hourly is not None:
            alone = blend([self.latest.hourly], {}, zone=subscription.zone, now=now)
            self.repository.log_forecast(subscription, "qweather", alone.days, today, now)
        if self.latest.members:
            alone = blend([self.latest.members[0]], {}, zone=subscription.zone, now=now)
            self.repository.log_forecast(subscription, "single_model", alone.days, today, now)


def _is_wet(current: CurrentWeather | None, now: int) -> bool:
    """Whether it is raining or snowing now; the measured amount only tells about the past hour."""
    return current is not None and now - current.observed_at <= FRESH_WET and any(word in current.text for word in "雨雪")


def _off_the_hour(at: int) -> int:
    return at + HOUR_MARGIN if at % HOUR < HOUR_MARGIN else at
