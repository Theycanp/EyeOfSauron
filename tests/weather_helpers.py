"""Builders for weather tests: a plain day that single values can disturb."""

from __future__ import annotations

import math
from datetime import datetime
from zoneinfo import ZoneInfo

from argus.weather import CurrentWeather, NowcastSlot, OfficialWeatherAlert, WeatherNowcast
from argus.weather_blend import DayOutlook, ForecastMember, MemberHour

ZONE = ZoneInfo("Asia/Shanghai")
MIDNIGHT = int(datetime(2026, 12, 28, tzinfo=ZONE).timestamp())
HOUR, DAY = 3600, 86400


def at(day: int, hour: float) -> int:
    return MIDNIGHT + day * DAY + int(hour * HOUR)


def curve(moment: int, low: float, high: float) -> float:
    """Coldest at 03:00, warmest at 15:00."""
    hour = (moment - MIDNIGHT) % DAY / HOUR
    return (low + high) / 2 - (high - low) / 2 * math.cos((hour - 3) / 12 * math.pi)


def member(name: str, *, low: float = -5, high: float = 5, bias: float = 0, past: int = 10, days: int = 5,
           rain: dict[int, float] | None = None, gust: float = 10, by_day: dict[int, tuple[float, float]] | None = None,
           code: int = 0) -> ForecastMember:
    hours = []
    for moment in range(at(-past, 0), at(days, 0), HOUR):
        a, b = (by_day or {}).get((moment - MIDNIGHT) // DAY, (low, high))
        hours.append(MemberHour(moment, curve(moment, a, b) + bias, (rain or {}).get(moment, 0.0), gust, code))
    return ForecastMember(name, tuple(hours))


def readings(*, low: float = -5, high: float = 5, past: int = 10, until: int = MIDNIGHT) -> dict[int, float]:
    return {moment: curve(moment, low, high) for moment in range(at(-past, 0), until, HOUR)}


def outlook(date: str, **values: object) -> DayOutlook:
    base: dict[str, object] = dict(
        low=-5.0, high=5.0, low_spread=0.5, high_spread=0.5, precipitation=0.0, snow_amount=0.0, wet_probability=0,
        snow_probability=0, heavy_amount=0.0, wind_gust=20.0, weather_code=0)
    return DayOutlook(date=date, **{**base, **values})  # type: ignore[arg-type]


def nowcast(now: int, wet: dict[int, float], phase: str = "rain") -> WeatherNowcast:
    """``wet`` maps minutes from now to millimetres in five minutes."""
    start = now // 300 * 300
    return WeatherNowcast(now, tuple(
        NowcastSlot(start + index * 300, next((amount for minute, amount in wet.items() if minute // 5 == index), 0.0), phase)
        for index in range(24)))


def current(now: int, temperature: float = 0.0, **values: object) -> CurrentWeather:
    return CurrentWeather(observed_at=now, temperature=temperature, **values)  # type: ignore[arg-type]


def warning(identifier: str, now: int, *, color: str = "yellow", kind: str = "大风", message: str = "alert",
            supersedes: tuple[str, ...] = (), sender: str = "东城区气象台", hours: float = 12) -> OfficialWeatherAlert:
    return OfficialWeatherAlert(
        alert_id=identifier, issued_at=now, expires_at=now + int(hours * HOUR), message_type=message, supersedes=supersedes,
        severity="", color=color, kind=kind, headline=f"{sender}发布{kind}预警", description=f"{sender}预计有{kind}。",
        sender=sender, instruction="1. 关好门窗。2. 远离广告牌。")
