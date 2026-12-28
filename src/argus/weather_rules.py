"""What in a forecast deserves a message, and when to send it.

Pure functions: forecasts and memory in, notices and memory out. Thresholds
were chosen on two years of past forecasts and station readings; the numbers
are in ``docs/evidence/2026-12-28-weather.md``.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .weather import (
    AirQuality, OfficialWeatherAlert, WeatherAlertSettings, WeatherNotice, WeatherNowcast,
    aqi_category, clock_time, degrees, format_clock, wind_scale,
)
from .weather_blend import SLEET_CELSIUS, SNOW_CELSIUS, DayOutlook, weather_date

HOUR = 3600
WEEKDAYS = "一二三四五六日"
# A hazard is told ahead of time only after two forecasts at least this far apart agree.
CONFIRM_SECONDS = 25 * 60
RAIN_SHARE = 60
MAYBE_SHARE = 35
SNOW_SHARE = 45
ECHO_SHARE = 25
HEAVY_RAIN_MM = 20.0
TORRENTIAL_RAIN_MM = 45.0
# When 90 % of the models expect rain it falls 84 % of the time, at 60 % 48 %.
SHARE_TO_CHANCE = 0.87
WINDY_KMH, STORMY_KMH, VIOLENT_KMH = 50, 60, 89
# How many days ahead a kind may be announced early; day-3 heavy rain is right only 4 times in 10.
EARLY_DAYS = {"rain": 2}
# A shower after two dry hours is a new event, a shorter pause is not.
RAIN_GAP_SECONDS = 2 * HOUR


@dataclass(frozen=True, slots=True)
class Hazard:
    """Something about one day worth knowing. Level 0 is mentioned, 1 told, 2 told early, 3 severe."""

    kind: str
    date: str
    level: int
    phrase: str
    detail: str
    value: float = 0.0
    starts_at: int | None = None
    ends_at: int | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.date}"


@dataclass(slots=True)
class WeatherMemory:
    """Everything needed to avoid repeating or forgetting a message across restarts."""

    told: dict[str, dict[str, Any]] = field(default_factory=dict)
    seen: dict[str, dict[str, Any]] = field(default_factory=dict)
    alerts: dict[str, dict[str, Any]] = field(default_factory=dict)
    alerts_ready: bool = False
    rain: dict[str, Any] = field(default_factory=dict)
    evening_date: str = ""
    outage_told: bool = False

    @classmethod
    def load(cls, raw: str | None) -> WeatherMemory:
        try:
            value = json.loads(raw or "{}")
        except ValueError:
            return cls()
        if not isinstance(value, dict) or value.get("version") != 2:
            return cls()
        memory = cls()
        for name in ("told", "seen", "alerts", "rain"):
            stored = value.get(name)
            if isinstance(stored, dict):
                setattr(memory, name, stored)
        memory.alerts_ready = bool(value.get("alerts_ready"))
        memory.outage_told = bool(value.get("outage_told"))
        memory.evening_date = str(value.get("evening_date") or "")
        return memory

    def dump(self) -> str:
        return json.dumps({"version": 2, **asdict(self)}, ensure_ascii=False, separators=(",", ":"))

    def tell(self, hazard: Hazard, now: int, how: str) -> None:
        old = self.told.get(hazard.key, {})
        self.told[hazard.key] = {"level": max(hazard.level, int(old.get("level", 0))), "at": now, "how": how,
                                 "value": hazard.value, "kind": hazard.kind, "date": hazard.date}

    def told_level(self, hazard: Hazard, hazards: Sequence[Hazard] = (), today: date | None = None) -> int:
        """The highest level told for this day.

        A front often slips by a few hours into the next day. What was told for the
        day before counts as well, if that day is not over and no longer holds the
        event itself. One that comes a day earlier than told is news.
        """
        day = date.fromisoformat(hazard.date)
        levels = [int(entry.get("level", 0))] if (entry := self.told.get(hazard.key)) else []
        if hazard.kind in ("cold", "wind") and today is not None:
            present = {other.key for other in hazards if other.level >= 1}
            key = f"{hazard.kind}:{day - timedelta(1)}"
            if day > today and key not in present and key in self.told:
                levels.append(int(self.told[key].get("level", 0)))
        return max(levels, default=-1)

    def prune(self, today: date, now: int) -> None:
        limit = (today - timedelta(3)).isoformat()
        self.told = {key: value for key, value in self.told.items() if str(value.get("date", "")) >= limit}
        self.seen = {key: value for key, value in self.seen.items() if str(value.get("date", "")) >= today.isoformat()}
        self.alerts = {key: value for key, value in self.alerts.items()
                       if int(value.get("expires", 0)) >= now - 7 * 86400}


def day_name(day: str, today: date) -> str:
    value = date.fromisoformat(day)
    offset = (value - today).days
    names = {0: "今天", 1: "明天", 2: "后天"}
    weekday = f"周{WEEKDAYS[value.weekday()]}"
    return f"{names[offset]}（{weekday}）" if offset in names else f"{weekday}（{value.month}月{value.day}日）"


def span_text(starts_at: int | None, ends_at: int | None, zone: ZoneInfo) -> str:
    if starts_at is None:
        return ""
    start = datetime.fromtimestamp(starts_at, zone)
    if ends_at is None or ends_at - starts_at <= HOUR:
        return f"{start.hour} 点前后"
    end = datetime.fromtimestamp(ends_at, zone)
    if ends_at - starts_at >= 21 * HOUR:
        return "全天"
    if end.date() > start.date() and end.hour > 0:
        return f"{start.hour} 点到次日 {end.hour} 点"
    return f"{start.hour}–{end.hour or 24} 点"


def _after_midnight(day: DayOutlook, zone: ZoneInfo) -> bool:
    """A weather day ends at six in the morning: its last hours have the next date."""
    return day.wet_from is not None and datetime.fromtimestamp(day.wet_from, zone).date() > date.fromisoformat(day.date)


def rain_word(amount: float) -> str:
    """Chinese grades for a day's rain."""
    return "小雨" if amount < 10 else "中雨" if amount < 25 else "大雨" if amount < 50 else "暴雨"


def snow_word(amount: float) -> str:
    return "小雪" if amount < 2.5 else "中雪" if amount < 5 else "大雪" if amount < 10 else "暴雪"


def chance(share: float) -> int:
    """Observed frequency behind a share of models, to the nearest 5 %."""
    return round(share * SHARE_TO_CHANCE / 5) * 5


def gust_text(gust: float) -> str:
    """Station gusts exceed these forecasts by a grade about half of the time."""
    return f"{wind_scale(gust)}–{wind_scale(gust) + 1} 级"


def _range(low: float, high: float) -> str:
    a, b = round(low), round(high)
    return f"{a} 毫米" if a == b else f"{a}–{b} 毫米"


def _wet_hazards(day: DayOutlook, following: DayOutlook | None, zone: ZoneInfo) -> list[Hazard]:
    when = span_text(day.wet_from, day.wet_until, zone)
    night = ""
    if day.wet_from is not None and _after_midnight(day, zone):
        when, night = f"{datetime.fromtimestamp(day.wet_from, zone).day} 日凌晨 {when}", "夜里"
    prefix = f"{when}，" if when else ""

    def odds(share: float) -> str:
        """A share of one or two models is no probability."""
        return f"，概率约 {chance(share)}%" if day.models >= 3 else ""
    night_low = min([day.low] + ([following.low] if following else []))
    ice = f"；气温会降到 {degrees(night_low)}℃，路面可能结冰" if night_low <= -1 else ""
    span = {"starts_at": day.wet_from, "ends_at": day.wet_until}
    if day.snow_probability >= MAYBE_SHARE and day.snow_amount >= 0.2 and day.snow_amount >= day.precipitation / 2:
        sure = day.snow_probability >= SNOW_SHARE
        word = snow_word(day.snow_amount)
        level = 0 if not sure else 3 if day.snow_amount >= 8 else 2 if day.snow_amount >= 1 else 1
        depth = f"，约合积雪 {degrees(max(1, day.snow_amount))} 厘米" if day.snow_amount >= 1 else ""
        certain = sure and chance(day.snow_probability) >= 60
        return [Hazard("snow", day.date, level, f"{night}{'有' if certain else '可能有'}{word if sure else '小雪'}",
                       f"{prefix}{word}{odds(day.snow_probability)}{depth}{ice}",
                       day.snow_amount, **span)]
    if day.wet_probability < MAYBE_SHARE or day.precipitation < 0.2:
        return []
    amount = _range(max(0.0, day.precipitation), max(day.precipitation, day.heavy_amount))
    thunder = "，可能打雷" if day.weather_code is not None and day.weather_code >= 95 else ""
    if day.wet_probability < RAIN_SHARE or day.precipitation < 0.5:
        return [Hazard("rain", day.date, 0, f"{night}可能有雨", f"可能有小雨{odds(day.wet_probability)}", day.precipitation, **span)]
    if day.heavy_amount >= TORRENTIAL_RAIN_MM and day.precipitation >= 25:
        level, phrase = 3, "可能有暴雨"
    elif day.heavy_amount >= HEAVY_RAIN_MM and day.precipitation >= 10:
        level, phrase = 2, "可能有大雨"
    else:
        level, phrase = 1, ("有" if day.wet_probability >= 75 else "可能有") + ("中雨" if day.precipitation >= 10 else "雨")
    # What the title warns of must stand in the text as well.
    word, most = rain_word(day.precipitation), rain_word(max(day.precipitation, day.heavy_amount))
    if level >= 2 and most != word:
        word = f"{word}，可能到{most}"
    turning = "，后期可能转成雪" if day.snow_probability >= MAYBE_SHARE and day.snow_amount >= 0.5 else ""
    peak = "，雨最大时一小时可能超过 10 毫米" if day.peak_hour_rain >= 8 else ""
    return [Hazard("rain", day.date, level, f"{night}{phrase}",
                   f"{prefix}{word}，约 {amount}{odds(day.wet_probability)}{turning}{thunder}{peak}{ice}",
                   day.precipitation, **span)]


def _cold_hazard(day: DayOutlook, before: tuple[float, float] | None, earlier: tuple[float, float] | None,
                 lead: int, threshold: int) -> Hazard | None:
    if before is None:
        return None
    low_drop, high_drop = before[0] - day.low, before[1] - day.high
    drop = max(low_drop, high_drop)
    two_days = 0.0 if earlier is None else max(earlier[0] - day.low, earlier[1] - day.high)
    # Errors grow with lead time, so a distant drop has to look larger.
    needed = threshold + {0: -1.0, 1: -1.0, 2: 0.0}.get(lead, 1.0)
    if drop < needed and (two_days < threshold + 3 or drop < threshold / 2):
        return None
    size = drop if drop >= needed else two_days
    level = 3 if size >= 12 else 2 if size >= threshold + 1.5 else 1
    if day.high >= 26:
        level = 1  # Relief from heat, not a cold wave.
    against = "前一天" if drop >= needed else "两天前"
    base = before if drop >= needed or earlier is None else earlier
    which = f"最低 {degrees(day.low)}℃" if base[0] - day.low >= base[1] - day.high else f"最高只有 {degrees(day.high)}℃"
    detail = (f"气温 {degrees(day.low)}~{degrees(day.high)}℃，比{against}（{degrees(base[0])}~{degrees(base[1])}℃）"
              f"降 {degrees(size)}℃左右")
    return Hazard("cold", day.date, level, f"降温 {degrees(size)}℃，{which}", detail, round(size, 1))


def find_hazards(days: Sequence[DayOutlook], past: Mapping[str, tuple[float, float]],
                 settings: WeatherAlertSettings, zone: ZoneInfo, today: date,
                 air: AirQuality | None = None) -> list[Hazard]:
    """Everything notable from today on. ``past`` holds measured lows and highs by date."""
    by_date = {day.date: day for day in days}
    ranges: dict[str, tuple[float, float]] = {**past, **{day.date: (day.low, day.high) for day in days}}
    hazards: list[Hazard] = []
    for day in days:
        value = date.fromisoformat(day.date)
        lead = (value - today).days
        if lead < 0:
            continue
        following = by_date.get((value + timedelta(1)).isoformat())
        hazards.extend(_wet_hazards(day, following, zone))
        cold = _cold_hazard(day, ranges.get((value - timedelta(1)).isoformat()),
                            ranges.get((value - timedelta(2)).isoformat()), lead, settings.cold_drop)
        if cold is not None:
            hazards.append(cold)
        if day.wind_gust is not None and day.wind_gust >= WINDY_KMH:
            level = 3 if day.wind_gust >= VIOLENT_KMH else 2 if day.wind_gust >= STORMY_KMH else 1
            hazards.append(Hazard("wind", day.date, level, f"阵风 {gust_text(day.wind_gust)}",
                                  f"阵风可达 {gust_text(day.wind_gust)}，当心高空坠物和临时搭建物" if level >= 2
                                  else f"阵风可达 {gust_text(day.wind_gust)}", day.wind_gust))
        if day.high >= 34.6:
            level = 3 if day.high >= 39.5 else 2 if day.high >= 37 else 1
            hazards.append(Hazard("heat", day.date, level, f"高温 {degrees(day.high)}℃", f"最高 {degrees(day.high)}℃", day.high))
    if air is not None:
        hazards.extend(_air_hazards(air, zone, today))
    return hazards


def _air_hazards(air: AirQuality, zone: ZoneInfo, today: date) -> list[Hazard]:
    by_day: dict[date, list[int]] = {}
    for hour in air.hours:
        by_day.setdefault(weather_date(hour.at, zone), []).append(hour.aqi)
    by_day.setdefault(weather_date(air.observed_at, zone), []).append(air.aqi)
    result = []
    for day, values in sorted(by_day.items()):
        # A single bad hour is noise; the third-highest hour is not.
        worst = sorted(values)[-min(3, len(values))]
        if day >= today and worst > 150:
            result.append(Hazard("air", day.isoformat(), 3 if worst > 300 else 2 if worst > 200 else 1,
                                 f"空气{aqi_category(worst)}", f"空气质量预计达到{aqi_category(worst)}（AQI 约 {worst}）", float(worst)))
    return result


ICONS = {"rain": "umbrella", "snow": "snowflake", "cold": "cold_face", "wind": "dash", "heat": "hot_face", "air": "mask"}


def _notice(kind: str, key: str, hazards: Sequence[Hazard], title: str, lines: Iterable[str],
            priority: int) -> WeatherNotice:
    first = hazards[0]
    return WeatherNotice(
        kind=kind, key=key, level=max(hazard.level for hazard in hazards), title=title,
        message="\n".join(lines), priority=priority,
        tags=tuple(dict.fromkeys(ICONS.get(hazard.kind, "warning") for hazard in hazards)),
        starts_at=first.starts_at, ends_at=first.ends_at,
        claims=tuple(hazard.key for hazard in hazards if hazard.level >= 1))  # "perhaps" promises nothing


def _priority(level: int) -> int:
    return 5 if level >= 3 else 4 if level == 2 else 3


def observe(memory: WeatherMemory, hazards: Sequence[Hazard], issued_at: int) -> None:
    """Remember how long each hazard has been in the forecast, one step per forecast."""
    current = {hazard.key: hazard for hazard in hazards}
    for key, hazard in current.items():
        old = memory.seen.get(key)
        if old is None or int(old.get("missing", 0)) >= 2:
            memory.seen[key] = {"last": issued_at, "level": hazard.level, "missing": 0, "date": hazard.date, "level_since": issued_at}
        elif issued_at > int(old["last"]):
            old.update(last=issued_at, missing=0, level_since=issued_at if hazard.level > int(old["level"]) else old["level_since"],
                       level=hazard.level)
    for key, old in memory.seen.items():
        if key not in current and issued_at > int(old["last"]):
            old.update(last=issued_at, missing=int(old.get("missing", 0)) + 1)


def _confirmed(memory: WeatherMemory, hazard: Hazard) -> bool:
    seen = memory.seen.get(hazard.key)
    return seen is not None and int(seen["last"]) - int(seen["level_since"]) >= CONFIRM_SECONDS


def _due(now: int, zone: ZoneInfo, at: str) -> bool:
    """From the set time until two and a half hours later, but not into the next day."""
    local = datetime.fromtimestamp(now, zone)
    late = local - datetime.combine(local.date(), clock_time(at), zone)
    return timedelta(0) <= late <= timedelta(hours=2, minutes=30)


def evening_notice(hazards: Sequence[Hazard], days: Sequence[DayOutlook], memory: WeatherMemory,
                   settings: WeatherAlertSettings, place: str, zone: ZoneInfo, now: int) -> WeatherNotice | None:
    """One message about tomorrow, and only when tomorrow needs one."""
    today = weather_date(now, zone)
    if (not settings.evening_enabled or memory.evening_date == today.isoformat()
            or not _due(now, zone, settings.evening_time)):
        return None
    memory.evening_date = today.isoformat()
    tomorrow = (today + timedelta(1)).isoformat()
    relevant = sorted((hazard for hazard in hazards if hazard.date == tomorrow), key=lambda hazard: -hazard.level)
    tonight = [hazard for hazard in hazards if hazard.date == today.isoformat() and hazard.kind in ("rain", "snow")
               and hazard.level >= 1 and (hazard.starts_at or 0) > now]
    if (not any(memory.told_level(hazard) < hazard.level for hazard in tonight)
            and not any(hazard.level >= 1 and not _continues(hazard, hazards) for hazard in relevant)):
        return None
    outlook = {day.date: day for day in days}
    lines = [f"• 今晚：{hazard.detail}" for hazard in tonight] + [f"• {hazard.detail}" for hazard in relevant]
    if tomorrow in outlook and not any(hazard.kind == "cold" for hazard in relevant):
        day = outlook[tomorrow]
        lines.append(f"• 气温 {degrees(day.low)}~{degrees(day.high)}℃")
    beyond = [hazard for hazard in hazards if hazard.level >= 2 and hazard.date > tomorrow]
    fresh = [hazard for hazard in relevant if memory.told_level(hazard, hazards, today) < hazard.level]
    lines += [f"再往后：{day_name(hazard.date, today)}{hazard.phrase}" for hazard in beyond[:2]]
    # Serious weather that was already announced early is a reminder now, not an alarm.
    level = max((hazard.level for hazard in relevant + tonight if hazard in fresh + tonight or hazard.level >= 3), default=1)
    parts = [f"今晚{hazard.phrase.removeprefix('夜里')}" for hazard in tonight]
    if relevant:
        parts.append(f"明天{'，'.join(hazard.phrase for hazard in relevant[:3])}")
    notice = _notice("evening", f"evening:{tomorrow}", tonight + relevant, f"{'；'.join(parts)} · {place}", lines,
                     min(4, max(3, _priority(level))))
    for hazard in tonight + relevant + beyond[:2]:
        memory.tell(hazard, now, "evening")
    return notice


def _continues(hazard: Hazard, hazards: Sequence[Hazard]) -> bool:
    """Heat, haze or wind that is just as bad the day before is the same event going on."""
    before = (date.fromisoformat(hazard.date) - timedelta(1)).isoformat()
    return hazard.kind in ("heat", "air", "wind") and any(
        other.kind == hazard.kind and other.date == before and other.level >= hazard.level for other in hazards)


def _covered(hazard: Hazard, official: Mapping[str, int]) -> bool:
    """An official warning told to the user speaks for ours only if it is as serious."""
    return official.get(hazard.kind, 0) >= max(1, hazard.level)


def early_notices(hazards: Sequence[Hazard], memory: WeatherMemory, settings: WeatherAlertSettings,
                  place: str, zone: ZoneInfo, now: int, official: Mapping[str, int] | None = None) -> list[WeatherNotice]:
    """Serious weather up to three days ahead in one message, as soon as two forecasts agree."""
    today = weather_date(now, zone)
    local = datetime.fromtimestamp(now, zone)
    # Nothing that begins tomorrow or later is lost by waiting for the morning,
    # also where nights are not silent.
    if settings.quiet(now, zone) or not 7 <= local.hour < 23:
        return []
    evening = datetime.combine(today, clock_time(settings.evening_time), zone)
    pending = []
    for hazard in hazards:
        lead = (date.fromisoformat(hazard.date) - today).days
        if (not 1 <= lead <= (3 if hazard.level >= 3 else EARLY_DAYS.get(hazard.kind, 3)) or hazard.level < 2
                or (lead == 1 and _covered(hazard, official or {}))):
            continue
        if memory.told_level(hazard, hazards, today) >= hazard.level or not _confirmed(memory, hazard):
            continue
        if _continues(hazard, hazards):
            continue
        # The evening message is about to say it, together with everything else.
        if (lead == 1 and settings.evening_enabled and memory.evening_date != today.isoformat()
                and timedelta(hours=-2.5) <= evening - local <= timedelta(hours=3)):
            continue
        pending.append(hazard)
    if not pending:
        return []
    pending.sort(key=lambda hazard: (hazard.date, -hazard.level))
    first = [hazard for hazard in pending if hazard.date == pending[0].date]
    days = len({hazard.date for hazard in pending})
    upgraded = any(memory.told_level(hazard, hazards, today) >= 1 for hazard in pending)
    lines = [f"• {day_name(hazard.date, today) + '：' if days > 1 else ''}{hazard.detail}" for hazard in pending]
    notice = _notice(
        "early", f"early:{now // 60}", pending,
        f"{day_name(first[0].date, today)}{'，'.join(hazard.phrase for hazard in first)}{'，之后还有' if days > 1 else ''} · {place}",
        lines + (["比之前的预报更强了。"] if upgraded else []),
        min(4, _priority(max(hazard.level for hazard in pending))))  # The loudest level is for what is happening.
    for hazard in pending:
        memory.tell(hazard, now, "early")
    return [notice]


def today_notices(hazards: Sequence[Hazard], memory: WeatherMemory, settings: WeatherAlertSettings,
                  place: str, zone: ZoneInfo, now: int, official: Mapping[str, int] | None = None, *,
                  raining: bool = False, minute_rain: float | None = None, minimum_level: int = 1) -> list[WeatherNotice]:
    """Today's forecast turned out different from what the user was last told.

    ``minute_rain`` is the water the minute forecast sees in the next two hours, None
    without one; ``minimum_level`` is 3 before the morning message, which will tell the rest.
    """
    today = weather_date(now, zone)
    local = datetime.fromtimestamp(now, zone)
    if settings.quiet(now, zone):
        minimum_level = 3
    group = []
    for hazard in hazards:
        if hazard.date != today.isoformat() or hazard.level < max(1, minimum_level) or _covered(hazard, official or {}):
            continue
        if memory.told_level(hazard, hazards, today) >= hazard.level or not _confirmed(memory, hazard):
            continue
        if hazard.kind in ("rain", "snow") and hazard.level < 2:
            if raining:
                continue  # It is already wet; the user can see it.
            # The minute forecast knows the time better, but its radar misses light snow.
            if (minute_rain is not None and hazard.starts_at is not None and hazard.starts_at < now + HOUR
                    and (hazard.kind == "rain" or minute_rain >= 0.3)):
                continue
            tomorrow = memory.told.get(f"{hazard.kind}:{today + timedelta(1)}")
            if tomorrow is not None and int(tomorrow.get("level", 0)) >= hazard.level and (hazard.starts_at or 0) > now + HOUR:
                continue  # One spell across six in the morning, told as tomorrow's.
        if hazard.kind in ("cold", "heat") and (local.hour >= 13 or hazard.kind == "heat" and hazard.level < 2):
            continue  # The warmest hour is here or near, and 35 after 34 degrees is no change.
        group.append(hazard)
    if not group:
        return []
    group.sort(key=lambda hazard: -hazard.level)
    notice = _notice("today", f"today:{now // 60}", group,
                     f"{'今晚' if local.hour >= 18 or local.hour < 6 else '今天'}{'，'.join(hazard.phrase for hazard in group)} · {place}".replace("今晚夜里", "今晚"),
                     ["预报有变化："] + [f"• {hazard.detail}" for hazard in group], _priority(group[0].level))
    for hazard in group:
        memory.tell(hazard, now, "today")
    return [notice]


def nowcast_notice(nowcast: WeatherNowcast, memory: WeatherMemory, settings: WeatherAlertSettings, place: str,
                   zone: ZoneInfo, now: int, *, temperature: float | None = None, raining: bool = False,
                   model_share: float | None = None) -> WeatherNotice | None:
    """Rain or snow about to start, or about to turn heavy: once per spell."""
    slots = [slot for slot in nowcast.slots if now - 300 <= slot.at <= now + 2 * HOUR]
    wet = [slot for slot in slots if slot.precipitation >= 0.05]
    total = sum(slot.precipitation for slot in wet)
    state = memory.rain
    if raining:
        state.setdefault("raining_since", now)
    else:
        state.pop("raining_since", None)
    if raining or (wet and wet[0].at <= now + 300):
        state["wet_at"] = now
    spell = now - int(state.get("wet_at", 0)) < RAIN_GAP_SECONDS or now - int(state.get("told_at", 0)) < RAIN_GAP_SECONDS
    if not spell:
        for name in ("told_at", "told_peak"):
            state.pop(name, None)
    if not wet or total < 0.3 or wet[0].at > now + HOUR:
        state.pop("signal_at", None)
        return None
    first_seen = int(state.setdefault("signal_at", now))
    start = max(wet[0].at, now)
    minutes = max(0, round((start - now) / 300) * 5)
    peak = max(slot.precipitation for slot in wet) * 12
    told = "told_at" in state
    before = float(state.get("told_peak", 0))
    heavier = told and peak >= 8 and (peak >= 2.5 * before or peak >= 20 > before)
    if heavier:
        # When it grows, not when it rains: it may be raining already.
        stronger = 20.0 if peak >= 20 > before else max(8.0, 2 * before)
        start = max(next(slot.at for slot in wet if slot.precipitation * 12 >= min(peak, stronger)), now)
        minutes = max(0, round((start - now) / 300) * 5)
    # Of 19 earlier alerts, all 9 with 40 % or more of the models wet came true at the
    # airport and none of the 8 below 20 % did. A strong echo counts by itself, because
    # models miss summer showers; a weak one that no model supports does not.
    likely = model_share is None or model_share >= ECHO_SHARE or peak >= 2.5 or total >= 1.5
    near = minutes <= 15 or now - first_seen >= 240 or (model_share or 0) >= MAYBE_SHARE
    trusted = raining or (likely and near)
    if (told and not heavier) or not trusted:
        return None
    # The user already sees it falling: only a change to heavy rain is worth a message.
    if raining and minutes <= 5 and now - int(state["raining_since"]) > 1800 and peak < 8:
        return None
    phase = _phase(wet, temperature)
    word = {"snow": "雪", "sleet": "雨夹雪", "rain": "雨"}[phase]
    strength = ("短时强降雨" if peak >= 20 else "大雨" if peak >= 8 else "中雨" if peak >= 2.5 else "小雨") if phase == "rain" else (
        f"较大的{word}" if peak >= 2 else f"小{word}" if phase == "snow" else word)
    end = wet[-1].at + 300
    lasts = ("两小时内不会停" if end >= slots[-1].at - 300
             else f"预计 {format_clock(end, zone)} 前后停")
    if minutes <= 5:
        title = f"{'雨要变大' if heavier else f'正在下{word}'} · {place}"
        when = "已经开始" if not heavier else "接下来会明显变大"
    else:
        title = f"约 {minutes} 分钟后{'雨要变大' if heavier else f'下{word}'} · {place}"
        when = f"{format_clock(start, zone)} 前后开始"
    level = 2 if peak >= 8 or (phase != "rain" and peak >= 1) else 1
    priority = _priority(level)
    if settings.quiet(now, zone) and level < 2:
        priority = 2
    state.update(told_at=now, told_peak=max(peak, float(state.get("told_peak", 0))))
    ice = "；地面温度低，小心结冰" if temperature is not None and temperature <= 0 else ""
    return WeatherNotice(
        kind="nowcast", key=f"nowcast:{phase}:{now // 60}", level=level, title=title, priority=priority,
        message=f"{when}，{strength}，{lasts}{ice}。\n未来两小时累计约 {total:.1f} 毫米。",
        tags=(ICONS["snow" if phase == "snow" else "rain"],), starts_at=start, ends_at=end,
        claims=(f"{'snow' if phase == 'snow' else 'rain'}:{weather_date(start, zone)}",))


def _phase(wet: Sequence[Any], temperature: float | None) -> str:
    snow = sum(slot.precipitation for slot in wet if slot.phase == "snow") >= sum(slot.precipitation for slot in wet) / 2
    if temperature is None:
        return "snow" if snow else "rain"
    if temperature <= SNOW_CELSIUS and (snow or temperature <= 0):
        return "snow"
    return "sleet" if temperature <= SLEET_CELSIUS else "rain"


COLOURS = {4: "红色", 3: "橙色", 2: "黄色", 1: "蓝色"}
_OFFICIAL_KINDS = (
    ("thunder", ("雷", "强对流", "冰雹")), ("wind", ("大风", "台风")), ("snow", ("暴雪", "大雪", "降雪")), ("ice", ("结冰", "冰冻", "霜冻")),
    ("cold", ("寒潮", "低温", "降温", "寒冷")), ("heat", ("高温", "热浪")), ("air", ("空气", "霾", "重污染")),
    ("dust", ("沙尘",)), ("fog", ("雾",)), ("rain", ("雨",)),
)


def official_kind(alert: OfficialWeatherAlert) -> str:
    text = alert.kind or alert.headline
    return next((kind for kind, words in _OFFICIAL_KINDS if any(word in text for word in words)), text or "other")


def _warning_name(alert: OfficialWeatherAlert) -> str:
    return re.sub(r"(?:[蓝黄橙红]色?)?预警(?:信号)?$", "", alert.kind or "天气") or "天气"


def official_level(alert: OfficialWeatherAlert) -> int:
    colour = {"red": 4, "orange": 3, "yellow": 2, "amber": 2, "blue": 1}.get(alert.color)
    return colour if colour is not None else {"extreme": 4, "severe": 3, "moderate": 2}.get(alert.severity, 1)


def _in_force(entry: Mapping[str, Any], now: int) -> bool:
    return bool(entry.get("active")) and int(entry.get("expires", 0)) > now


def warning_stands(entry: Mapping[str, Any], now: int) -> bool:
    """In force and still on the provider's list; one that vanished without a word has probably ended."""
    return _in_force(entry, now) and bool(entry.get("listed", True))


def warnings_in_force(memory: WeatherMemory, now: int) -> list[tuple[int, str, int]]:
    """Level, name and end of every official warning that holds now, the gravest first and each name once."""
    found: dict[str, tuple[int, str, int]] = {}
    for entry in memory.alerts.values():
        if warning_stands(entry, now) and entry.get("title"):
            item = (int(entry["level"]), str(entry["title"]), int(entry["expires"]))
            name = str(entry.get("name") or entry["title"])
            found[name] = max(found.get(name, item), item)
    return sorted(found.values(), key=lambda item: (-item[0], item[1]))


def official_covers(memory: WeatherMemory, now: int) -> dict[str, int]:
    """Kinds of weather the user has been officially warned of, with the level (yellow is 2)."""
    result: dict[str, int] = {}
    for entry in memory.alerts.values():
        if entry.get("announced") and warning_stands(entry, now):
            result[str(entry["kind"])] = max(result.get(str(entry["kind"]), 0), int(entry["level"]))
    return result


def official_notices(alerts: Sequence[OfficialWeatherAlert], memory: WeatherMemory, settings: WeatherAlertSettings,
                     place: str, zone: ZoneInfo, now: int) -> list[WeatherNotice]:
    """Pass official warnings on: new ones, upgrades and the end, but not the same thing from two offices."""
    notices: list[WeatherNotice] = []
    listed = {alert.alert_id for alert in alerts}
    for identifier, entry in memory.alerts.items():
        entry["listed"] = identifier in listed
    for alert in sorted(alerts, key=lambda item: (item.issued_at, item.alert_id)):
        cancelled = alert.message_type == "cancel"
        known_entry = memory.alerts.get(alert.alert_id)
        if known_entry is not None and known_entry["kind"] == "earlier":
            # Carried over from before schema 33, which did not keep what the warning was about.
            level = official_level(alert)
            known_entry.update(kind=official_kind(alert), name=_warning_name(alert), active=not cancelled,
                               title=f"{_warning_name(alert)}{COLOURS[level]}预警")
        if (not alert.alert_id or alert.alert_id in memory.alerts or alert.issued_at > now + 900
                or (not cancelled and alert.expires_at <= now) or (cancelled and alert.issued_at < now - 6 * HOUR)):
            continue
        prior = [memory.alerts[key] for key in alert.supersedes if key in memory.alerts]
        level, name = official_level(alert), _warning_name(alert)
        known = max((int(entry["level"]) for entry in prior if _in_force(entry, now) and entry.get("announced")), default=0)
        for entry in prior:
            entry["active"] = False
        # City and district warn of the same thing under the same name; lightning is not a rainstorm.
        same = [entry for entry in memory.alerts.values() if entry.get("name") == name]
        others = [entry for entry in same if warning_stands(entry, now)]
        covered = max((int(entry["level"]) for entry in others if entry.get("announced")), default=0)
        told = any(entry.get("announced") and not entry.get("ended") and int(entry["expires"]) > now - 6 * HOUR
                   for entry in [*prior, *same])
        age = now - alert.issued_at
        announce, title, priority = False, "", 2
        if cancelled:
            announce = told and not others
            title = f"{name}预警已解除 · {place}"
            if announce:
                for entry in [*prior, *same]:
                    entry["ended"] = True
        elif not memory.alerts_ready and (level < 3 or age > 6 * HOUR):
            announce = False  # Already in force when this place was first watched.
        elif level > max(known, covered):
            announce = age <= 12 * HOUR or level >= 3
            title = f"{name}{COLOURS[level]}预警{'（升级）' if known or covered else ''} · {place}"
            priority = {4: 5, 3: 5, 2: 4}.get(level, 3)
            if settings.quiet(now, zone) and level == 1:
                priority = 2
        elif level < known and not covered:
            announce, title = True, f"{name}预警降为{COLOURS[level]} · {place}"
        memory.alerts[alert.alert_id] = {
            "kind": official_kind(alert), "name": name, "level": level, "active": not cancelled, "listed": True,
            "announced": not cancelled and (announce or max(known, covered) >= level),
            "expires": max(alert.expires_at, now if cancelled else 0), "title": f"{name}{COLOURS[level]}预警"}
        if not announce:
            continue
        lines = [alert.description[:500] or alert.headline]
        if cancelled:
            lines = [alert.headline or f"{alert.sender}已解除这条预警。"]
        elif priority >= 3 and alert.instruction:
            lines.append(f"建议：{_short(alert.instruction, 160)}")
        if not cancelled:
            lines.append(f"{alert.sender or '气象机构'} {format_clock(alert.issued_at, zone)} 发布，有效至 "
                         f"{datetime.fromtimestamp(alert.expires_at, zone):%m-%d %H:%M}")
        notices.append(WeatherNotice(
            kind="official", key=f"official:{alert.alert_id}", level=level, title=title, message="\n".join(lines),
            priority=priority, tags=("white_check_mark",) if cancelled else ("rotating_light" if level >= 3 else "warning",),
            starts_at=alert.issued_at, ends_at=alert.expires_at))
    memory.alerts_ready = True
    return notices


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = max(text.rfind(mark, 0, limit) for mark in "。；")
    return text[:cut + 1] if cut >= 40 else text[:limit] + "…"
