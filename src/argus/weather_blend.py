"""One local forecast from many weather models, corrected by local readings.

A single global model is a grid average several kilometres wide. Near Beijing it
runs about 1 C cold in the afternoon and misses night lows by several degrees.
Measured over two years against station readings (``scripts/evaluation``):

* removing each model's own recent error, then averaging the models with more
  weight on the recently accurate ones, cuts the day-ahead error of the daily
  high by a third;
* the share of models that expect rain is already an honest probability;
* the present reading improves the next few hours and fades out after that.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

BIAS_DAYS = 30
MINIMUM_BIAS_DAYS = 4
# A day's low and high are only trusted from a nearly complete day of readings.
MINIMUM_DAY_HOURS = 20
NUDGE_HOURS = 6.0
WET_HOUR_MM = 0.2
WET_PERIOD_MM = 0.3
# Station gusts against the gusts of grid models on the Beijing plain, 2024-12 to 2026-12.
GUST_FACTORS = {"gfs_seamless": 1.13, "cma_grapes_global": 1.27, "ukmo_seamless": 1.23}
DEFAULT_GUST_FACTOR = 1.35
SNOW_CELSIUS = 1.5
SLEET_CELSIUS = 3.0


@dataclass(frozen=True, slots=True)
class MemberHour:
    """Temperature at ``at``; rain and gusts of the hour that begins then."""

    at: int
    temperature: float | None
    precipitation: float | None
    wind_gust: float | None = None
    weather_code: int | None = None


@dataclass(frozen=True, slots=True)
class ForecastMember:
    """One model's run, including the past days needed to know its error."""

    name: str
    hours: tuple[MemberHour, ...]


@dataclass(frozen=True, slots=True)
class BlendedHour:
    at: int
    temperature: float | None
    precipitation: float
    rain_probability: float
    wind_gust: float | None
    weather_code: int | None


@dataclass(frozen=True, slots=True)
class DayOutlook:
    """One weather day, 06:00 to 06:00; ``low`` and ``high`` include hours already observed."""

    date: str
    low: float
    high: float
    precipitation: float
    snow_amount: float
    wet_probability: float
    snow_probability: float
    heavy_amount: float
    wind_gust: float | None
    weather_code: int | None
    wet_from: int | None = None
    wet_until: int | None = None
    peak_hour_rain: float = 0.0
    models: int = 10  # how many forecasts the shares above are shares of


@dataclass(frozen=True, slots=True)
class MemberSkill:
    name: str
    days: int
    low_bias: float
    high_bias: float
    weight_low: float
    weight_high: float


@dataclass(frozen=True, slots=True)
class Blend:
    hours: tuple[BlendedHour, ...]
    days: tuple[DayOutlook, ...]
    skills: tuple[MemberSkill, ...]


def _mean(values: Iterable[float]) -> float:
    items = list(values)
    return sum(items) / len(items)


DAY_STARTS = 6


def weather_date(at: int, zone: ZoneInfo) -> date:
    """The user's weather day runs from 06:00 to 06:00: a night belongs to the day before it."""
    local = datetime.fromtimestamp(at, zone)
    return local.date() if local.hour >= DAY_STARTS else local.date() - timedelta(1)


def day_start(day: date, zone: ZoneInfo) -> int:
    return int(datetime.combine(day, time(DAY_STARTS), zone).timestamp())


def daily_extremes(hours: Iterable[tuple[int, float]], zone: ZoneInfo,
                   minimum: int = MINIMUM_DAY_HOURS) -> dict[date, tuple[float, float]]:
    days: dict[date, list[float]] = {}
    for at, value in hours:
        days.setdefault(weather_date(at, zone), []).append(value)
    return {day: (min(values), max(values)) for day, values in days.items() if len(values) >= minimum}


def member_skill(member: ForecastMember, observed: Mapping[date, tuple[float, float]],
                 zone: ZoneInfo, today: date,
                 on_record: Mapping[date, tuple[float, float]] | None = None) -> MemberSkill:
    """Recent error of one member: from its own past days, or from its forecasts on record."""
    predicted = on_record if on_record is not None else daily_extremes(
        ((hour.at, hour.temperature) for hour in member.hours if hour.temperature is not None), zone)
    days = [day for day in predicted if day in observed and today - timedelta(BIAS_DAYS) <= day < today]
    if len(days) < MINIMUM_BIAS_DAYS:
        return MemberSkill(member.name, len(days), 0.0, 0.0, 0.0, 0.0)
    sides = []
    for side in (0, 1):
        errors = [predicted[day][side] - observed[day][side] for day in days]
        centre = _mean(errors)
        spread = _mean((error - centre) ** 2 for error in errors)
        # The two extra days pull a short history towards "no correction".
        sides.append((sum(errors) / (len(errors) + 2), 1 / (spread + 0.3) ** 2))
    return MemberSkill(member.name, len(days), sides[0][0], sides[1][0], sides[0][1], sides[1][1])


def _with_default_weight(skills: Mapping[str, MemberSkill]) -> dict[str, MemberSkill]:
    """A member without a record counts like a typical one."""
    known = [skill for skill in skills.values() if skill.weight_low > 0]
    low = sorted(skill.weight_low for skill in known)[len(known) // 2] if known else 1.0
    high = sorted(skill.weight_high for skill in known)[len(known) // 2] if known else 1.0
    return {name: skill if skill.weight_low > 0 else replace(skill, weight_low=low, weight_high=high)
            for name, skill in skills.items()}


def _weighted(values: Sequence[tuple[float, float]]) -> tuple[float, float]:
    total = sum(weight for _, weight in values)
    centre = sum(value * weight for value, weight in values) / total
    return centre, math.sqrt(sum(weight * (value - centre) ** 2 for value, weight in values) / total)


def precipitation_phase(temperature: float | None) -> str:
    """Rain or snow from air temperature.

    Of 331 wet airport reports below 7 C in 2024-2026, 232 of 234 at 1 C or
    less were snow and 52 of 59 at 3 C or more were rain; 2 C was even.
    """
    if temperature is None or temperature > SLEET_CELSIUS:
        return "rain"
    return "snow" if temperature <= SNOW_CELSIUS else "sleet"


def _phase_code(amount: float, thunder: float, temperature: float | None) -> int:
    phase = precipitation_phase(temperature)
    if phase == "snow":
        return 75 if amount >= 1.0 else 73 if amount >= 0.4 else 71
    if phase == "sleet":
        return 68
    if thunder >= 0.4:
        return 95
    return 65 if amount >= 8 else 63 if amount >= 2.5 else 61


def _sky_code(codes: Sequence[int]) -> int | None:
    dry = [0 if code <= 1 else 45 if code in (45, 48) else code if code <= 3 else 3 for code in codes]
    if not dry:
        return None
    common = Counter(dry).most_common()
    return max((code for code, count in common if count == common[0][1]))


def blend(members: Sequence[ForecastMember], observations: Mapping[int, float], *,
          zone: ZoneInfo, now: int, current: float | None = None,
          on_record: Mapping[str, Mapping[date, tuple[float, float]]] | None = None) -> Blend:
    """Combine ``members``; ``observations`` maps whole hours to measured temperature.

    ``on_record`` holds earlier day-ahead lows and highs of members whose reply
    contains no past days, so that they are judged and corrected as well.
    """
    today = weather_date(now, zone)
    observed = daily_extremes(observations.items(), zone)
    usable = [member for member in members if member.hours]
    record = on_record or {}
    skills = _with_default_weight({
        member.name: member_skill(member, observed, zone, today, record.get(member.name)) for member in usable})
    # Tables by hour, restricted to today and later.
    corrected: dict[int, list[tuple[float, float, float]]] = {}
    member_days: dict[date, list[tuple[float, float, float, float]]] = {}
    future: dict[int, list[MemberHour]] = {}
    gusts: dict[int, list[float]] = {}
    for member in usable:
        skill = skills[member.name]
        by_day: dict[date, list[MemberHour]] = {}
        for hour in member.hours:
            day = weather_date(hour.at, zone)
            if day < today:
                continue
            by_day.setdefault(day, []).append(hour)
            future.setdefault(hour.at, []).append(hour)
            if hour.wind_gust is not None:
                gusts.setdefault(hour.at, []).append(
                    hour.wind_gust * GUST_FACTORS.get(member.name, DEFAULT_GUST_FACTOR))
        for day, hours in by_day.items():
            values = [hour.temperature for hour in hours if hour.temperature is not None]
            if not values:
                continue
            low, high = min(values), max(values)
            span = max(high - low, 0.5)
            for hour in hours:
                if hour.temperature is None:
                    continue
                # A few late hours do not show where in the day's range they lie.
                share = (hour.temperature - low) / span if len(values) >= 6 else 0.5
                shift = skill.low_bias + share * (skill.high_bias - skill.low_bias)
                corrected.setdefault(hour.at, []).append(
                    (hour.temperature - shift, skill.weight_low, skill.weight_high))
            if len(values) >= MINIMUM_DAY_HOURS:
                member_days.setdefault(day, []).append(
                    (low - skill.low_bias, high - skill.high_bias, skill.weight_low, skill.weight_high))
    times = sorted(at for at, rows in corrected.items() if len(rows) >= max(1, len(usable) // 3))
    temperature = {at: _weighted([(value, (low + high) / 2) for value, low, high in corrected[at]])[0]
                   for at in times}
    _match_daily_range(temperature, member_days, zone)
    _nudge(temperature, now, current)
    for at, value in observations.items():
        if at in temperature and at <= now:
            temperature[at] = value  # What was measured needs no forecast.
    amounts = {member.name: {hour.at: hour.precipitation for hour in member.hours
                             if hour.precipitation is not None} for member in usable}
    hours_out = _blend_hours(times, temperature, future, gusts, tuple(amounts.values()))
    days_out = _blend_days(hours_out, member_days, usable, observations, zone, today, now)
    return Blend(hours_out, days_out, tuple(sorted(skills.values(), key=lambda skill: skill.name)))


def _match_daily_range(temperature: dict[int, float],
                       member_days: Mapping[date, list[tuple[float, float, float, float]]],
                       zone: ZoneInfo) -> None:
    """Averaging models that peak at different hours flattens the day; undo that."""
    by_day: dict[date, list[int]] = {}
    for at in temperature:
        by_day.setdefault(weather_date(at, zone), []).append(at)
    for day, times in by_day.items():
        rows = member_days.get(day)
        if not rows or len(times) < MINIMUM_DAY_HOURS:
            continue
        low = _weighted([(row[0], row[2]) for row in rows])[0]
        high = _weighted([(row[1], row[3]) for row in rows])[0]
        current_low = min(temperature[at] for at in times)
        current_high = max(temperature[at] for at in times)
        if high <= low or current_high - current_low < 0.5:
            continue
        scale = (high - low) / (current_high - current_low)
        for at in times:
            temperature[at] = low + (temperature[at] - current_low) * scale


def _nudge(temperature: dict[int, float], now: int, current: float | None) -> None:
    if current is None or not temperature:
        return
    nearest = min(temperature, key=lambda at: abs(at - now))
    if abs(nearest - now) > 3600:
        return
    offset = max(-8.0, min(8.0, current - temperature[nearest]))
    for at in temperature:
        if at >= now - 1800:
            temperature[at] += offset * math.exp(-max(0, at - now) / 3600 / NUDGE_HOURS)


def _blend_hours(times: Sequence[int], temperature: Mapping[int, float],
                 future: Mapping[int, list[MemberHour]],
                 gusts: Mapping[int, list[float]],
                 member_rain: Sequence[Mapping[int, float]]) -> tuple[BlendedHour, ...]:
    result = []
    for at in times:
        rows = future[at]
        amounts = [hour.precipitation for hour in rows if hour.precipitation is not None]
        codes = [hour.weather_code for hour in rows if hour.weather_code is not None]
        # Models disagree by an hour or two about timing: look one hour around.
        wet = [max(rain.get(at + step, 0.0) for step in (-3600, 0, 3600)) >= WET_HOUR_MM
               for rain in member_rain if at in rain]
        probability = 100 * _mean(wet) if wet else 0.0
        amount = _mean(amounts) if amounts else 0.0
        thunder = _mean(code >= 95 for code in codes) if codes else 0.0
        value = temperature.get(at)
        is_wet = probability >= 45 and amount >= 0.1
        code = (_phase_code(amount, thunder, value) if is_wet else _sky_code(codes))
        gust = _mean(gusts[at]) if gusts.get(at) else None
        result.append(BlendedHour(
            at=at, temperature=None if value is None else round(value, 1), precipitation=round(amount, 2),
            rain_probability=round(probability), weather_code=code,
            wind_gust=None if gust is None else round(gust, 1)))
    return tuple(result)


def _blend_days(hours: Sequence[BlendedHour],
                member_days: Mapping[date, list[tuple[float, float, float, float]]],
                members: Sequence[ForecastMember],
                observations: Mapping[int, float], zone: ZoneInfo, today: date, now: int) -> tuple[DayOutlook, ...]:
    by_day: dict[date, list[BlendedHour]] = {}
    for hour in hours:
        by_day.setdefault(weather_date(hour.at, zone), []).append(hour)
    seen = {at: value for at, value in observations.items() if weather_date(at, zone) == today}
    result = []
    for day in sorted(by_day):
        rows = by_day[day]
        remaining = [hour for hour in rows if hour.at > now - 3600]
        ahead = [hour.temperature for hour in remaining if hour.temperature is not None]
        if day == today:
            # Measured where there is a reading, corrected forecast for the hours without one.
            values = list(seen.values()) + ahead + [
                hour.temperature for hour in rows if hour.at not in seen and hour.temperature is not None]
        else:
            values = [hour.temperature for hour in rows if hour.temperature is not None]
            if len(rows) < MINIMUM_DAY_HOURS:
                continue
        if not values:
            continue
        start, end = remaining[0].at if remaining else rows[-1].at, rows[-1].at
        freezing = {hour.at for hour in remaining if precipitation_phase(hour.temperature) == "snow"}
        totals, snow_totals = _member_totals(members, start, end, freezing)
        wet_probability = 100 * _mean(total >= WET_PERIOD_MM for total in totals) if totals else 0.0
        snow_probability = 100 * _mean(total >= WET_HOUR_MM for total in snow_totals) if snow_totals else 0.0
        wet_hours = [hour for hour in remaining if hour.rain_probability >= 45 and hour.precipitation >= 0.1] or _core(remaining)
        gust = max((hour.wind_gust for hour in remaining if hour.wind_gust is not None), default=None)
        ordered = sorted(totals)
        result.append(DayOutlook(
            date=day.isoformat(), low=round(min(values), 1), high=round(max(values), 1),
            precipitation=round(_mean(totals), 1) if totals else 0.0,
            snow_amount=round(_mean(snow_totals), 1) if snow_totals else 0.0,
            wet_probability=round(wet_probability), snow_probability=round(snow_probability),
            heavy_amount=round(ordered[max(0, math.ceil(len(ordered) * 0.75) - 1)], 1) if ordered else 0.0,
            wind_gust=gust, weather_code=_day_code(remaining or rows),
            wet_from=wet_hours[0].at if wet_hours else None,
            wet_until=wet_hours[-1].at + 3600 if wet_hours else None,
            peak_hour_rain=max((hour.precipitation for hour in remaining), default=0.0), models=len(totals)))
    return tuple(result)


def _core(hours: Sequence[BlendedHour]) -> list[BlendedHour]:
    """The shortest stretch with most of the day's water, for a day that is wet although no hour is."""
    total = sum(hour.precipitation for hour in hours)
    if total < 0.2:
        return []
    best: list[BlendedHour] = []
    for first in range(len(hours)):
        amount = 0.0
        for last in range(first, min(len(hours), first + 12)):
            amount += hours[last].precipitation
            if amount >= 0.7 * total:
                if not best or last - first + 1 < len(best):
                    best = list(hours[first:last + 1])
                break
    return best


def _member_totals(members: Sequence[ForecastMember], start: int, end: int,
                   freezing: set[int]) -> tuple[list[float], list[float]]:
    """Water per member over a period, and the part of it that falls while it is cold enough to snow."""
    totals, snows = [], []
    for member in members:
        rows = [(hour.at, hour.precipitation) for hour in member.hours
                if start <= hour.at <= end and hour.precipitation is not None]
        if len(rows) < max(1, ((end - start) // 3600 + 1) * 0.8):
            continue
        totals.append(sum(amount for _, amount in rows))
        snows.append(sum(amount for at, amount in rows if at in freezing))
    return totals, snows


def _day_code(rows: Sequence[BlendedHour]) -> int | None:
    codes = [hour.weather_code for hour in rows if hour.weather_code is not None]
    if not codes:
        return None
    wet = [code for code in codes if code >= 51]
    return max(wet) if wet else _sky_code(codes)
