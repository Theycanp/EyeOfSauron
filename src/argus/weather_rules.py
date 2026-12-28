"""What in a forecast deserves a message, and when to send it.

Pure functions: forecasts and memory in, notices and memory out. Thresholds
were chosen on two years of past forecasts and station readings; the numbers
are in ``docs/evidence/2026-12-28-weather.md``.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

from .weather import (
    AirQuality, OfficialWeatherAlert, WeatherAlertSettings, WeatherNotice, WeatherNowcast,
    aqi_category, clock_time, degrees, format_clock, wind_scale,
)
from .weather_blend import SLEET_CELSIUS, SNOW_CELSIUS, DayOutlook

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
# When 90 % of the models expect rain it falls 83 % of the time, at 50 % 43 %.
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
        memory.evening_date = str(value.get("evening_date") or "")
        return memory

    def dump(self) -> str:
        return json.dumps({"version": 2, **asdict(self)}, ensure_ascii=False, separators=(",", ":"))

    def tell(self, hazard: Hazard, now: int, how: str) -> None:
        old = self.told.get(hazard.key, {})
        self.told[hazard.key] = {"level": max(hazard.level, int(old.get("level", 0))), "at": now, "how": how,
                                 "value": hazard.value, "kind": hazard.kind, "date": hazard.date}

    def told_level(self, hazard: Hazard) -> int:
        """The highest level told for this day, or for the day next to it: fronts shift by hours."""
        day = date.fromisoformat(hazard.date)
        levels = [int(entry.get("level", 0)) for shift in (0, -1, 1)
                  if (entry := self.told.get(f"{hazard.kind}:{day + timedelta(shift)}"))
                  and (shift == 0 or hazard.kind in ("cold", "wind"))]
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
    hour = 24 if end.hour == 0 and end.date() > start.date() else end.hour
    return "全天" if start.hour <= 1 and hour >= 23 else f"{start.hour}–{hour} 点"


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
    prefix = f"{when}，" if when else ""
    night_low = min([day.low] + ([following.low] if following else []))
    ice = f"；气温会降到 {degrees(night_low)}℃，路面可能结冰" if night_low <= -1 else ""
    span = {"starts_at": day.wet_from, "ends_at": day.wet_until}
    if day.snow_probability >= MAYBE_SHARE and day.snow_amount >= 0.2 and day.snow_amount >= day.precipitation / 2:
        sure = day.snow_probability >= SNOW_SHARE
        word = snow_word(day.snow_amount)
        level = 0 if not sure else 3 if day.snow_amount >= 8 else 2
        depth = f"，约合积雪 {degrees(max(1, day.snow_amount))} 厘米" if day.snow_amount >= 1 else ""
        return [Hazard("snow", day.date, level, f"有{word}" if sure else "可能有小雪",
                       f"{prefix}{word}，概率约 {chance(day.snow_probability)}%{depth}{ice}",
                       day.snow_amount, **span)]
    if day.wet_probability < MAYBE_SHARE or day.precipitation < 0.2:
        return []
    amount = _range(max(0.0, day.precipitation), max(day.precipitation, day.heavy_amount))
    thunder = "，可能打雷" if day.weather_code is not None and day.weather_code >= 95 else ""
    if day.wet_probability < RAIN_SHARE or day.precipitation < 0.5:
        return [Hazard("rain", day.date, 0, "可能有雨", f"可能有小雨，概率约 {chance(day.wet_probability)}%", day.precipitation, **span)]
    if day.heavy_amount >= TORRENTIAL_RAIN_MM and day.precipitation >= 25:
        level, phrase = 3, "可能有暴雨"
    elif day.heavy_amount >= HEAVY_RAIN_MM and day.precipitation >= 10:
        level, phrase = 2, "可能有大雨"
    else:
        level, phrase = 1, ("有中雨" if day.precipitation >= 10 else "有雨" if day.wet_probability >= 75 else "可能有雨")
    peak = "，雨最大时一小时可能超过 10 毫米" if day.peak_hour_rain >= 8 else ""
    return [Hazard("rain", day.date, level, phrase,
                   f"{prefix}{rain_word(day.precipitation)}，约 {amount}，概率约 {chance(day.wet_probability)}%{thunder}{peak}{ice}",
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
        if day.high >= 34.5:
            level = 3 if day.high >= 39.5 else 2 if day.high >= 37 else 1
            hazards.append(Hazard("heat", day.date, level, f"高温 {degrees(day.high)}℃", f"最高 {degrees(day.high)}℃", day.high))
    if air is not None:
        hazards.extend(_air_hazards(air, zone, today))
    return hazards


def _air_hazards(air: AirQuality, zone: ZoneInfo, today: date) -> list[Hazard]:
    by_day: dict[date, list[int]] = {}
    for hour in air.hours:
        by_day.setdefault(datetime.fromtimestamp(hour.at, zone).date(), []).append(hour.aqi)
    by_day.setdefault(datetime.fromtimestamp(air.observed_at, zone).date(), []).append(air.aqi)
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
        claims=tuple(hazard.key for hazard in hazards))


def _priority(level: int) -> int:
    return 5 if level >= 3 else 4 if level == 2 else 3


def observe(memory: WeatherMemory, hazards: Sequence[Hazard], issued_at: int) -> None:
    """Remember how long each hazard has been in the forecast, one step per forecast."""
    current = {hazard.key: hazard for hazard in hazards}
    for key, hazard in current.items():
        old = memory.seen.get(key)
        if old is None or int(old.get("missing", 0)) >= 2:
            memory.seen[key] = {"since": issued_at, "last": issued_at, "level": hazard.level, "missing": 0,
                                "date": hazard.date, "level_since": issued_at}
        elif issued_at > int(old["last"]):
            changed = hazard.level != old["level"]
            old.update(last=issued_at, level=hazard.level, missing=0,
                       level_since=issued_at if changed and hazard.level > old["level"] else old["level_since"])
    for key, old in memory.seen.items():
        if key not in current and issued_at > int(old["last"]):
            old.update(last=issued_at, missing=int(old.get("missing", 0)) + 1)


def _confirmed(memory: WeatherMemory, hazard: Hazard) -> bool:
    seen = memory.seen.get(hazard.key)
    return seen is not None and int(seen["last"]) - int(seen["level_since"]) >= CONFIRM_SECONDS


def _due(now: int, zone: ZoneInfo, at: str, latest: str) -> bool:
    local = datetime.fromtimestamp(now, zone).time()
    return clock_time(at) <= local < clock_time(latest)


def evening_notice(hazards: Sequence[Hazard], days: Sequence[DayOutlook], memory: WeatherMemory,
                   settings: WeatherAlertSettings, place: str, zone: ZoneInfo, now: int) -> WeatherNotice | None:
    """One message about tomorrow, and only when tomorrow needs one."""
    today = datetime.fromtimestamp(now, zone).date()
    latest = "23:59" if settings.evening_time >= "22:00" else "23:00"
    if (not settings.evening_enabled or memory.evening_date == today.isoformat()
            or not _due(now, zone, settings.evening_time, latest)):
        return None
    memory.evening_date = today.isoformat()
    tomorrow = (today + timedelta(1)).isoformat()
    relevant = sorted((hazard for hazard in hazards if hazard.date == tomorrow), key=lambda hazard: -hazard.level)
    if not any(hazard.level >= 1 and not _continues(hazard, hazards, today) for hazard in relevant):
        return None
    outlook = {day.date: day for day in days}
    lines = [f"• {hazard.detail}" for hazard in relevant]
    if tomorrow in outlook and not any(hazard.kind == "cold" for hazard in relevant):
        day = outlook[tomorrow]
        lines.append(f"• 气温 {degrees(day.low)}~{degrees(day.high)}℃")
    beyond = [hazard for hazard in hazards if hazard.level >= 2 and hazard.date > tomorrow]
    lines += [f"再往后：{day_name(hazard.date, today)}{hazard.phrase}" for hazard in beyond[:2]]
    level = max(hazard.level for hazard in relevant)
    notice = _notice("evening", f"evening:{tomorrow}", relevant,
                     f"明天{'，'.join(hazard.phrase for hazard in relevant[:3])} · {place}", lines, min(4, _priority(level)))
    for hazard in relevant + beyond[:2]:
        memory.tell(hazard, now, "evening")
    return notice


def _continues(hazard: Hazard, hazards: Sequence[Hazard], today: date) -> bool:
    """Heat or haze that is already here at the same level is not news."""
    return hazard.kind in ("heat", "air") and any(
        other.kind == hazard.kind and other.date == today.isoformat() and other.level >= hazard.level for other in hazards)


def early_notices(hazards: Sequence[Hazard], memory: WeatherMemory, settings: WeatherAlertSettings,
                  place: str, zone: ZoneInfo, now: int, official: frozenset[str] = frozenset()) -> list[WeatherNotice]:
    """Serious weather up to three days ahead, as soon as two forecasts agree."""
    today = datetime.fromtimestamp(now, zone).date()
    if settings.quiet(now, zone):
        return []
    local = datetime.fromtimestamp(now, zone)
    evening = datetime.combine(today, clock_time(settings.evening_time), zone)
    pending = []
    for hazard in hazards:
        lead = (date.fromisoformat(hazard.date) - today).days
        if (not 1 <= lead <= (3 if hazard.level >= 3 else EARLY_DAYS.get(hazard.kind, 3)) or hazard.level < 2
                or (lead == 1 and hazard.kind in official)):
            continue
        if memory.told_level(hazard) >= hazard.level or not _confirmed(memory, hazard):
            continue
        if _continues(hazard, hazards, today):
            continue
        # The evening message is about to say it, together with everything else.
        if (lead == 1 and hazard.level == 2 and settings.evening_enabled
                and timedelta(0) <= evening - local <= timedelta(hours=3)):
            continue
        pending.append(hazard)
    notices = []
    for day in sorted({hazard.date for hazard in pending}):
        group = sorted((hazard for hazard in pending if hazard.date == day), key=lambda hazard: -hazard.level)
        upgraded = any(memory.told_level(hazard) >= 0 for hazard in group)
        level = max(hazard.level for hazard in group)
        notices.append(_notice(
            "early", f"early:{day}:{'+'.join(sorted(hazard.kind for hazard in group))}:{level}", group,
            f"{day_name(day, today)}{'，'.join(hazard.phrase for hazard in group)} · {place}",
            [f"• {hazard.detail}" for hazard in group] + (["比之前的预报更强了。"] if upgraded else []),
            _priority(level)))
        for hazard in group:
            memory.tell(hazard, now, "early")
    return notices


def today_notices(hazards: Sequence[Hazard], memory: WeatherMemory, settings: WeatherAlertSettings,
                  place: str, zone: ZoneInfo, now: int, official: frozenset[str] = frozenset(),
                  raining: bool = False) -> list[WeatherNotice]:
    """Today's forecast turned out different from what the user was last told."""
    today = datetime.fromtimestamp(now, zone).date()
    quiet = settings.quiet(now, zone)
    group = []
    for hazard in hazards:
        if hazard.date != today.isoformat() or hazard.level < 1 or hazard.kind in official:
            continue
        if memory.told_level(hazard) >= hazard.level or not _confirmed(memory, hazard):
            continue
        if quiet and hazard.level < 3:
            continue
        if hazard.kind in ("rain", "snow"):
            if raining and hazard.level < 2:
                continue  # It is already wet; the minute forecast speaks for itself.
            if hazard.starts_at is not None and hazard.starts_at < now + HOUR and hazard.level < 2:
                continue  # Left to the minute forecast, which knows the time.
        if hazard.kind == "cold" and datetime.fromtimestamp(now, zone).hour >= 14:
            continue  # The day is nearly over; tomorrow is the evening message's job.
        group.append(hazard)
    if not group:
        return []
    group.sort(key=lambda hazard: -hazard.level)
    level = max(hazard.level for hazard in group)
    notice = _notice("today", f"today:{today}:{'+'.join(sorted(hazard.key for hazard in group))}:{level}", group,
                     f"今天{'，'.join(hazard.phrase for hazard in group)} · {place}",
                     ["预报有变化："] + [f"• {hazard.detail}" for hazard in group], _priority(level))
    for hazard in group:
        memory.tell(hazard, now, "today")
    return [notice]


def withdrawn_notices(hazards: Sequence[Hazard], memory: WeatherMemory, settings: WeatherAlertSettings,
                      place: str, zone: ZoneInfo, now: int) -> list[WeatherNotice]:
    """Say so, silently, when serious weather that was announced early is no longer expected."""
    today = datetime.fromtimestamp(now, zone).date()
    if settings.quiet(now, zone):
        return []
    levels = {hazard.key: hazard.level for hazard in hazards}
    names = {"rain": "大雨", "snow": "降雪", "cold": "明显降温", "wind": "大风", "heat": "高温", "air": "空气污染"}
    result = []
    for key, entry in memory.told.items():
        day = date.fromisoformat(str(entry["date"]))
        kind = str(entry["kind"])
        if entry.get("withdrawn") or int(entry.get("level", 0)) < 2 or day <= today:
            continue
        near = [levels.get(f"{kind}:{day + timedelta(shift)}", 0) for shift in ((0, -1, 1) if kind in ("cold", "wind") else (0,))]
        seen = memory.seen.get(key)
        # Two more forecasts have to miss it before it is taken back.
        if max(near) > 0 or seen is None or int(seen.get("missing", 0)) < 3:
            continue
        entry.update(withdrawn=True, level=0)
        result.append(WeatherNotice(
            kind="withdrawn", key=f"withdrawn:{key}", level=0, priority=2, tags=("arrows_counterclockwise",),
            title=f"预报调整：{day_name(day.isoformat(), today)}不再有{names.get(kind, '恶劣天气')} · {place}",
            message="之前提醒过，但最近几次预报都不再支持。"))
    return result


def nowcast_notice(nowcast: WeatherNowcast, memory: WeatherMemory, settings: WeatherAlertSettings, place: str,
                   zone: ZoneInfo, now: int, *, temperature: float | None = None, raining: bool = False,
                   model_share: float | None = None) -> WeatherNotice | None:
    """Rain or snow about to start, or about to turn heavy: once per spell."""
    slots = [slot for slot in nowcast.slots if now - 300 <= slot.at <= now + 2 * HOUR]
    wet = [slot for slot in slots if slot.precipitation >= 0.05]
    total = sum(slot.precipitation for slot in wet)
    state = memory.rain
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
    heavier = told and peak >= 8 and peak >= 2.5 * float(state.get("told_peak", 0))
    # Of 19 earlier alerts, all 9 with 40 % or more of the models wet came true at the
    # airport and none of the 8 below 20 % did. A strong echo counts by itself, because
    # models miss summer showers; a weak one that no model supports does not.
    likely = model_share is None or model_share >= ECHO_SHARE or peak >= 2.5 or total >= 1.5
    near = minutes <= 15 or now - first_seen >= 240 or (model_share or 0) >= MAYBE_SHARE
    trusted = raining or (likely and near)
    if (told and not heavier) or not trusted:
        return None
    # The user already sees it falling: only a change to heavy rain is worth a message.
    since = int(state.get("raining_since", 0)) if raining else 0
    if raining and not since:
        since = state["raining_since"] = now
    if not raining:
        state.pop("raining_since", None)
    if raining and now - since > 1800 and peak < 8:
        return None
    phase = _phase(wet, temperature)
    word = {"snow": "雪", "sleet": "雨夹雪", "rain": "雨"}[phase]
    strength = ("短时强降雨" if peak >= 20 else "大雨" if peak >= 8 else "中雨" if peak >= 2.5 else "小雨") if phase == "rain" else (
        f"较大的{word}" if peak >= 2 else f"小{word}" if phase == "snow" else word)
    end = wet[-1].at + 300
    lasts = ("两小时内不会停" if end >= slots[-1].at - 300
             else f"预计 {format_clock(end, zone)} 前后停")
    if raining or minutes <= 5:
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
        kind="nowcast", key=f"nowcast:{phase}:{now // 900}", level=level, title=title, priority=priority,
        message=f"{when}，{strength}，{lasts}{ice}。\n未来两小时累计约 {total:.1f} 毫米。",
        tags=(ICONS["snow" if phase == "snow" else "rain"],), starts_at=start, ends_at=end,
        claims=(f"{'snow' if phase == 'snow' else 'rain'}:{datetime.fromtimestamp(start, zone).date()}",))


def _phase(wet: Sequence[Any], temperature: float | None) -> str:
    snow = sum(slot.precipitation for slot in wet if slot.phase == "snow") >= sum(slot.precipitation for slot in wet) / 2
    if temperature is None:
        return "snow" if snow else "rain"
    if temperature <= SNOW_CELSIUS and (snow or temperature <= 0):
        return "snow"
    return "sleet" if temperature <= SLEET_CELSIUS else "rain"


_OFFICIAL_KINDS = (
    ("wind", ("大风", "台风")), ("snow", ("暴雪", "大雪", "降雪")), ("ice", ("结冰", "冰冻", "霜冻")),
    ("cold", ("寒潮", "低温", "降温", "寒冷")), ("heat", ("高温", "热浪")), ("air", ("空气", "霾", "重污染")),
    ("dust", ("沙尘",)), ("fog", ("雾",)), ("rain", ("雨", "雷电", "雷暴", "强对流", "冰雹")),
)


def official_kind(alert: OfficialWeatherAlert) -> str:
    text = alert.kind or alert.headline
    return next((kind for kind, words in _OFFICIAL_KINDS if any(word in text for word in words)), text or "other")


def official_level(alert: OfficialWeatherAlert) -> int:
    colour = {"red": 4, "orange": 3, "yellow": 2, "amber": 2, "blue": 1}.get(alert.color)
    return colour if colour is not None else {"extreme": 4, "severe": 3, "moderate": 2}.get(alert.severity, 1)


def official_covers(memory: WeatherMemory, now: int) -> frozenset[str]:
    """Kinds of weather an official warning in force already covers."""
    return frozenset(str(entry["kind"]) for entry in memory.alerts.values()
                     if entry.get("active") and int(entry.get("expires", 0)) > now)


def official_notices(alerts: Sequence[OfficialWeatherAlert], memory: WeatherMemory, settings: WeatherAlertSettings,
                     place: str, zone: ZoneInfo, now: int) -> list[WeatherNotice]:
    """Pass official warnings on: new ones, upgrades and the end, but not the same thing from two offices."""
    notices: list[WeatherNotice] = []
    colours = {4: "红色", 3: "橙色", 2: "黄色", 1: "蓝色"}
    for alert in sorted(alerts, key=lambda item: (item.issued_at, item.alert_id)):
        cancelled = alert.message_type == "cancel"
        if (not alert.alert_id or alert.alert_id in memory.alerts or alert.issued_at > now + 900
                or (not cancelled and alert.expires_at <= now) or (cancelled and alert.issued_at < now - 6 * HOUR)):
            continue
        prior = [memory.alerts[key] for key in alert.supersedes if key in memory.alerts]
        kind, level = official_kind(alert), official_level(alert)
        known = max((int(entry["level"]) for entry in prior if entry.get("active")), default=0)
        told = any(entry.get("announced") for entry in prior)
        for entry in prior:
            entry["active"] = False
        others = [entry for entry in memory.alerts.values()
                  if entry.get("active") and entry["kind"] == kind and int(entry["expires"]) > now]
        covered = max((int(entry["level"]) for entry in others if entry.get("announced")), default=0)
        name = (alert.kind or "天气").removesuffix("预警")
        age = now - alert.issued_at
        announce, title, priority = False, "", 2
        if cancelled:
            announce = told and not others
            title = f"{name}预警已解除 · {place}"
        elif not memory.alerts_ready and (level < 3 or age > 6 * HOUR):
            announce = False  # Already in force when this place was first watched.
        elif level > max(known, covered):
            announce = age <= 12 * HOUR or level >= 3
            title = f"{name}{colours[level]}预警{'（升级）' if known or covered else ''} · {place}"
            priority = {4: 5, 3: 5, 2: 4}.get(level, 3)
            if settings.quiet(now, zone) and level == 1:
                priority = 2
        elif told and level < known:
            announce, title = True, f"{name}预警降为{colours[level]} · {place}"
        memory.alerts[alert.alert_id] = {
            "kind": kind, "level": level, "active": not cancelled, "announced": announce or told,
            "expires": max(alert.expires_at, now if cancelled else 0), "title": f"{name}{colours[level]}预警"}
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
