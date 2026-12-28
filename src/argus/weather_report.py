"""The morning message and the snapshot shown on the weather page."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from .calendar_zh import calendar_context
from .solar import solar_day, solar_position
from .weather import (
    AirQuality, CurrentWeather, ProviderDay, WeatherNotice, WeatherSubscription, degrees, format_clock,
    uv_level, weather_description, wind_direction_name, wind_scale,
)
from .weather_blend import Blend, DayOutlook, day_start, precipitation_phase, weather_date
from .weather_rules import WEEKDAYS, Hazard, chance, day_name


def _sky(day: DayOutlook, hazards: Sequence[Hazard]) -> str:
    wet = next((hazard for hazard in hazards if hazard.date == day.date and hazard.kind in ("rain", "snow")), None)
    return wet.phrase if wet is not None else weather_description(day.weather_code)


def _compared(day: DayOutlook, yesterday: tuple[float, float] | None) -> str:
    if yesterday is None:
        return ""
    change = round(day.high - yesterday[1])
    if abs(change) < 2:
        return "，和昨天差不多"
    return f"，白天比昨天{'高' if change > 0 else '低'} {abs(change)}℃"


def _until(ends_at: int, now: int, zone: ZoneInfo) -> str:
    end = datetime.fromtimestamp(ends_at, zone)
    return f"{end:%H:%M}" if end.date() == datetime.fromtimestamp(now, zone).date() else f"{end.month}月{end.day}日 {end:%H:%M}"


def daily_notice(subscription: WeatherSubscription, days: Sequence[DayOutlook], hazards: Sequence[Hazard],
                 past: Mapping[str, tuple[float, float]], current: CurrentWeather | None, air: AirQuality | None,
                 provider_days: Sequence[ProviderDay], now: int, warnings: Sequence[tuple[int, str, int]] = ()) -> WeatherNotice | None:
    zone = subscription.zone
    today = datetime.fromtimestamp(now, zone).date()
    day = next((item for item in days if item.date == today.isoformat()), None)
    if day is None:
        return None
    mine = sorted((hazard for hazard in hazards if hazard.date == day.date), key=lambda hazard: -hazard.level)
    extra = [hazard.phrase for hazard in mine if hazard.kind not in ("rain", "snow") and hazard.level >= 1]
    # The headline names what an office warns of; a blue warning is a line below.
    extra = [name for level, name, _ in warnings if level >= 2] + extra
    title = f"今天 {degrees(day.low)}~{degrees(day.high)}℃ {'，'.join([_sky(day, hazards), *extra[:2]])} · {subscription.place}"
    lines = [f"⚠ {name}生效中，到 {_until(ends_at, now, zone)}" for _, name, ends_at in warnings]
    lines += [f"⚠ {hazard.detail}" for hazard in mine]
    if any(hazard.kind == "rain" and hazard.level >= 1 and not hazard.phrase.startswith("夜里") for hazard in mine):
        lines.append("出门记得带伞。")
    now_text = [f"现在 {degrees(current.temperature)}℃{current.text and ' ' + current.text}"] if current is not None else []
    if current is not None and current.feels_like is not None and abs(current.feels_like - current.temperature) >= 3:
        now_text.append(f"体感 {degrees(current.feels_like)}℃")
    if current is not None and current.wind_speed is not None:
        direction = wind_direction_name(current.wind_direction) if current.wind_direction is not None else ""
        now_text.append(f"{direction}风 {wind_scale(current.wind_speed)} 级")
    if current is not None and current.humidity is not None:
        now_text.append(f"湿度 {current.humidity:.0f}%")
    lines.append("，".join(now_text) + _compared(day, past.get((today - timedelta(1)).isoformat())) if now_text
                 else _compared(day, past.get((today - timedelta(1)).isoformat())).lstrip("，"))
    life = []
    if air is not None and not any(hazard.kind == "air" and "AQI" in hazard.detail for hazard in mine):
        life.append(f"空气{air.category}（AQI {air.aqi}{'' if air.scale == 'cn' else '，模型估计'}）")
    provided = next((item for item in provider_days if item.date == day.date), None)
    if provided is not None and provided.uv_index is not None:
        life.append(f"紫外线{uv_level(provided.uv_index)}")
    if day.wind_gust is not None and day.wind_gust >= 39 and not any(hazard.kind == "wind" for hazard in mine):
        life.append(f"阵风 {wind_scale(day.wind_gust)} 级")
    lines.append(" · ".join(life))
    ahead = [item for item in days if today < date.fromisoformat(item.date) <= today + timedelta(3)]
    if ahead:
        lines.append("未来三天：")
        for item in ahead:
            notes = [hazard.phrase for hazard in hazards
                     if hazard.date == item.date and hazard.kind not in ("rain", "snow") and hazard.level >= 1]
            lines.append(f"{day_name(item.date, today)} {degrees(item.low)}~{degrees(item.high)}℃ "
                         f"{'，'.join([_sky(item, hazards), *notes])}")
    noon = int(datetime.combine(today, datetime.min.time(), zone).timestamp()) + 12 * 3600
    sun = solar_day(noon, subscription.latitude, subscription.longitude)
    calendar = calendar_context(today)
    festival = calendar["festivals"].removeprefix("节日：").rstrip("。")
    lines.append(" · ".join(part for part in (
        f"日出 {format_clock(sun.sunrise, zone)} 日落 {format_clock(sun.sunset, zone)}",
        provided.moon_phase or "" if provided is not None else "",
        calendar["lunar"].split("年")[-1].join(("农历", "")), festival) if part))
    level = max([hazard.level for hazard in mine] + [min(3, name_level - 1) for name_level, _, _ in warnings], default=0)
    return WeatherNotice(kind="daily", key=f"daily:{day.date}", level=level, title=title,
                         message="\n".join(line for line in lines if line), priority=4 if level >= 2 else 3,
                         tags=("sunny",) if level == 0 else ("warning",),
                         claims=tuple(hazard.key for hazard in mine if hazard.level >= 1))


def with_early(daily: WeatherNotice, early: Sequence[WeatherNotice]) -> WeatherNotice:
    """Put early announcements that are due at the same moment into the morning message."""
    if not early:
        return daily
    lines = [f"⚠ 提前注意：{notice.title.rsplit(' · ', 1)[0]}" for notice in early]
    claims = tuple(claim for notice in early for claim in notice.claims)
    return replace(daily, message="\n".join([*lines, daily.message]), level=max(daily.level, *(notice.level for notice in early)),
                   priority=max(daily.priority, *(notice.priority for notice in early)), claims=daily.claims + claims)


def snapshot(subscription: WeatherSubscription, blend: Blend, hazards: Sequence[Hazard],
             current: CurrentWeather | None, air: AirQuality | None, provider_days: Sequence[ProviderDay],
             *, issued_at: int, now: int, sources: Sequence[str]) -> dict[str, Any]:
    """Everything the page draws, computed once with the forecast."""
    zone = subscription.zone
    today = datetime.fromtimestamp(now, zone).date()
    noon = int(datetime.combine(today, datetime.min.time(), zone).timestamp()) + 12 * 3600
    sun = solar_day(noon, subscription.latitude, subscription.longitude)
    elevation, azimuth = solar_position(now, subscription.latitude, subscription.longitude)
    provided = {item.date: item for item in provider_days}
    own = provided.get(today.isoformat())
    days = []
    for day in blend.days:
        value = date.fromisoformat(day.date)
        if value < weather_date(now, zone):
            continue
        extra = provided.get(day.date)
        days.append({**asdict(day), "starts_at": day_start(value, zone), "wet_chance": chance(day.wet_probability), "condition": _sky(day, hazards), "weekday": f"周{WEEKDAYS[value.weekday()]}",
                     "gust_scale": None if day.wind_gust is None else wind_scale(day.wind_gust),
                     "uv_index": None if extra is None else extra.uv_index})
    return {
        "issued_at": issued_at, "generated_at": now, "date": today.isoformat(), "weather_date": weather_date(now, zone).isoformat(), "sources": list(sources),
        "current": None if current is None else {
            **asdict(current), "wind_scale": None if current.wind_speed is None else wind_scale(current.wind_speed),
            "wind_direction_name": wind_direction_name(current.wind_direction)},
        "hours": [{**asdict(hour), "phase": precipitation_phase(hour.temperature),
                   "condition": weather_description(hour.weather_code)}
                  for hour in blend.hours if hour.at < now + 7 * 86400],
        "days": days,
        "hazards": [asdict(hazard) for hazard in hazards],
        "air_quality": None if air is None else asdict(air),
        "sun": {"sunrise": sun.sunrise, "sunset": sun.sunset, "noon_at": sun.noon_at,
                "noon_elevation": round(sun.noon_elevation, 1), "elevation": round(elevation, 1),
                "azimuth": round(azimuth, 1)},
        "moon": None if own is None else {"phase": own.moon_phase, "moonrise": own.moonrise, "moonset": own.moonset},
        "calendar": calendar_context(today),
        "skills": [asdict(skill) for skill in blend.skills],
    }
