"""Types, limits and wording shared by the weather module."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, time
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_LOCATION = ("北京邮电大学沙河校区", 40.1561163, 116.2835626)
OPEN_METEO_CREDIT = "Open-Meteo (CC BY 4.0) https://open-meteo.com/"
QWEATHER_CREDIT = "和风天气 https://developer.qweather.com/attribution.html"

_TIME = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class WeatherError(ValueError):
    """A weather value or setting outside its contract."""


@dataclass(frozen=True, slots=True)
class WeatherSubscription:
    id: str
    label: str
    latitude: float
    longitude: float
    timezone: str
    daily_time: str
    daily_enabled: bool
    alerts_enabled: bool
    revision: int

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def place(self) -> str:
        """The most specific part of a label such as ``北京市 · 昌平``."""
        parts = [part.strip() for part in self.label.split("·") if part.strip()]
        return parts[-1] if parts else self.label


@dataclass(frozen=True, slots=True)
class WeatherAlertSettings:
    """What the user wants to be told, separate from where."""

    evening_enabled: bool = True
    evening_time: str = "20:30"
    nowcast_enabled: bool = True
    quiet_start: str = "23:00"
    quiet_end: str = "07:00"
    cold_drop: int = 6
    revision: int = 1

    def quiet(self, now: int, zone: ZoneInfo) -> bool:
        local = datetime.fromtimestamp(now, zone).time()
        start, end = clock_time(self.quiet_start), clock_time(self.quiet_end)
        return (start <= local < end) if start <= end else (local >= start or local < end)


@dataclass(frozen=True, slots=True)
class CurrentWeather:
    """A reading near the subscribed place, not a forecast."""

    observed_at: int
    temperature: float
    text: str = ""
    precipitation: float | None = None
    humidity: float | None = None
    wind_speed: float | None = None
    wind_direction: float | None = None
    feels_like: float | None = None
    visibility: float | None = None
    source: str = "QWeather"


@dataclass(frozen=True, slots=True)
class ProviderDay:
    """A daily forecast published by a provider, including the sky calendar."""

    date: str
    low: float
    high: float
    precipitation: float | None
    text_day: str
    text_night: str
    uv_index: float | None = None
    sunrise: str | None = None
    sunset: str | None = None
    moonrise: str | None = None
    moonset: str | None = None
    moon_phase: str | None = None


@dataclass(frozen=True, slots=True)
class AirHour:
    at: int
    aqi: int
    category: str


@dataclass(frozen=True, slots=True)
class AirQuality:
    """Air quality on the Chinese scale where available; ``model`` marks a grid estimate."""

    observed_at: int
    aqi: int
    category: str
    pollutant: str = ""
    pm2_5: float | None = None
    pm10: float | None = None
    scale: str = "cn"
    source: str = "QWeather"
    hours: tuple[AirHour, ...] = ()


@dataclass(frozen=True, slots=True)
class NowcastSlot:
    at: int
    precipitation: float
    phase: str


@dataclass(frozen=True, slots=True)
class WeatherNowcast:
    issued_at: int
    slots: tuple[NowcastSlot, ...]


@dataclass(frozen=True, slots=True)
class OfficialWeatherAlert:
    alert_id: str
    issued_at: int
    expires_at: int
    message_type: str
    supersedes: tuple[str, ...]
    severity: str
    color: str
    kind: str
    headline: str
    description: str
    sender: str
    instruction: str = ""


@dataclass(frozen=True, slots=True)
class WeatherNotice:
    """One message to the user, with what it claims so that it can be checked later."""

    kind: str
    key: str
    level: int
    title: str
    message: str
    priority: int
    tags: tuple[str, ...] = ()
    starts_at: int | None = None
    ends_at: int | None = None
    category: str = "weather"
    claims: tuple[str, ...] = field(default=())


def clock_time(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour, minute)


def parse_weather_subscription(data: Mapping[str, Any], previous: WeatherSubscription) -> WeatherSubscription:
    allowed = {"label", "latitude", "longitude", "timezone", "daily_time",
               "daily_enabled", "alerts_enabled", "revision"}
    if set(data) != allowed:
        raise WeatherError("weather settings must contain exactly label, coordinates, timezone, schedule, toggles and revision")
    label = data["label"]
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
        raise WeatherError("location label must contain 1 to 100 characters")
    latitude, longitude = data["latitude"], data["longitude"]
    if (type(latitude) not in (float, int) or type(longitude) not in (float, int)
            or not math.isfinite(latitude) or not math.isfinite(longitude)
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
        raise WeatherError("latitude or longitude is invalid")
    timezone = data["timezone"]
    if not isinstance(timezone, str) or not 1 <= len(timezone) <= 80:
        raise WeatherError("timezone must be an IANA name")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise WeatherError("timezone must be an IANA name") from exc
    daily_time = _clock(data["daily_time"], "daily_time")
    if type(data["daily_enabled"]) is not bool or type(data["alerts_enabled"]) is not bool:
        raise WeatherError("weather toggles must be boolean")
    if type(data["revision"]) is not int or data["revision"] != previous.revision:
        raise WeatherError("weather settings changed; reload before saving")
    return WeatherSubscription(
        id=previous.id, label=label.strip(), latitude=float(latitude), longitude=float(longitude),
        timezone=timezone, daily_time=daily_time, daily_enabled=data["daily_enabled"],
        alerts_enabled=data["alerts_enabled"], revision=previous.revision + 1,
    )


def _clock(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise WeatherError(f"{name} must use HH:MM")
    return value


def parse_alert_settings(data: Mapping[str, Any], previous: WeatherAlertSettings) -> WeatherAlertSettings:
    if set(data) != set(asdict(previous)):
        raise WeatherError("weather alert settings have missing or unknown fields")
    for name in ("evening_enabled", "nowcast_enabled"):
        if type(data[name]) is not bool:
            raise WeatherError("weather toggles must be boolean")
    cold_drop = data["cold_drop"]
    if type(cold_drop) is not int or not 4 <= cold_drop <= 15:
        raise WeatherError("cold_drop must be a whole number from 4 to 15")
    if type(data["revision"]) is not int or data["revision"] != previous.revision:
        raise WeatherError("weather settings changed; reload before saving")
    return WeatherAlertSettings(
        evening_enabled=data["evening_enabled"], evening_time=_clock(data["evening_time"], "evening_time"),
        nowcast_enabled=data["nowcast_enabled"], quiet_start=_clock(data["quiet_start"], "quiet_start"),
        quiet_end=_clock(data["quiet_end"], "quiet_end"), cold_drop=cold_drop, revision=previous.revision + 1,
    )


def validate_nowcast(nowcast: WeatherNowcast, now: int) -> None:
    if not now - 1800 <= nowcast.issued_at <= now + 900 or not 12 <= len(nowcast.slots) <= 48:
        raise WeatherError("near-term forecast is stale or incomplete")
    if nowcast.slots[0].at > now + 600 or nowcast.slots[-1].at < now + 3600:
        raise WeatherError("near-term forecast has insufficient coverage")
    if any(right.at - left.at != 300 for left, right in zip(nowcast.slots, nowcast.slots[1:])):
        raise WeatherError("near-term forecast time slots are discontinuous")
    if any(not math.isfinite(slot.precipitation) or not 0 <= slot.precipitation <= 100
           or slot.phase not in {"rain", "snow"} for slot in nowcast.slots):
        raise WeatherError("near-term forecast contains invalid precipitation")


def weather_description(code: int | None) -> str:
    if code is None:
        return "天气待确认"
    if code <= 1:
        return "晴"
    if code == 2:
        return "多云"
    if code == 3:
        return "阴"
    if code in {45, 48}:
        return "有雾"
    if code in {51, 53, 55, 56, 57}:
        return "毛毛雨"
    if code in {61, 80}:
        return "小雨"
    if code in {63, 81}:
        return "中雨"
    if code in {65, 82}:
        return "大雨"
    if code in {66, 67, 68, 69}:
        return "雨夹雪"
    if code in {71, 77, 85}:
        return "小雪"
    if code == 73:
        return "中雪"
    if code in {75, 86}:
        return "大雪"
    if code in {95, 96, 99}:
        return "雷雨"
    return "天气变化"


_BEAUFORT = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)


def wind_scale(speed_kmh: float) -> int:
    """Chinese wind force from km/h."""
    return sum(speed_kmh >= limit for limit in _BEAUFORT)


def wind_direction_name(direction: float | None) -> str:
    if direction is None or not math.isfinite(direction):
        return "—"
    labels = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
    return labels[int((direction % 360 + 22.5) // 45) % 8]


def uv_level(value: float) -> str:
    return "极强" if value >= 11 else "很强" if value >= 8 else "强" if value >= 6 else "中等" if value >= 3 else "弱"


def aqi_category(value: int) -> str:
    return ("优" if value <= 50 else "良" if value <= 100 else "轻度污染" if value <= 150
            else "中度污染" if value <= 200 else "重度污染" if value <= 300 else "严重污染")


def format_clock(timestamp: int | None, zone: ZoneInfo) -> str:
    return "—" if timestamp is None else datetime.fromtimestamp(timestamp, zone).strftime("%H:%M")


def degrees(value: float) -> str:
    """Rounded without producing ``-0``."""
    return f"{round(value) + 0:d}"
