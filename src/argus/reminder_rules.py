"""When a reminder is due: one rule per reminder and one function that finds the next time."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time as datetime_time, timedelta
import re
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .calendar_zh import ends_lunar_month, is_workday, lunar_date, lunar_name

MAX_FUTURE_SECONDS = 20 * 366 * 86400
WORKDAY_NOTE = "工作日按国务院公布的放假和调休安排计算；还没公布的年份先按周一到周五。"
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_WEEKDAYS = "一二三四五六日"
# Beyond a lunar leap year plus the longest advance notice nothing is left to find.
_HORIZON_DAYS = 460
_FIELDS: dict[str, tuple[str, ...]] = {
    "once": ("at",), "every": ("seconds", "at"), "daily": ("time", "every", "start"), "workdays": ("time",),
    "weekly": ("time", "days"), "monthly": ("time", "days", "before"), "yearly": ("time", "month", "day", "before"),
    "lunar": ("time", "month", "day", "before"),
}


class ReminderError(ValueError):
    """Says in the owner's words why a reminder cannot be saved."""


@dataclass(frozen=True, slots=True)
class ReminderRule:
    """``kind`` decides which of the other fields count; see ``_FIELDS``."""

    kind: str
    at: int = 0  # once: the moment; every: the first moment
    seconds: int = 0
    time: str = ""  # HH:MM on the clock of the reminder's time zone
    every: int = 1  # daily: every n-th day counted from ``start``
    start: str = ""
    days: tuple[int, ...] = ()  # weekly 1 (Monday) to 7, monthly 1 to 31
    month: int = 0
    day: int = 0
    before: int = 0  # so many days ahead of the day itself

    def payload(self) -> dict[str, Any]:
        values = {name: getattr(self, name) for name in _FIELDS[self.kind]}
        return {"kind": self.kind, **{name: list(value) if isinstance(value, tuple) else value for name, value in values.items()}}


def _number(data: Mapping[str, Any], name: str, low: int, high: int, default: int | None = None) -> int:
    value = data.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ReminderError(f"提醒规则里的 {name} 必须是 {low} 到 {high} 之间的整数")
    return value


def parse_rule(data: Mapping[str, Any]) -> ReminderRule:
    """Validate a rule that came from a page or from storage."""
    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in _FIELDS:
        raise ReminderError("不认识这种重复方式")
    unknown = set(data) - {"kind", *_FIELDS[kind]}
    if unknown:
        raise ReminderError(f"提醒规则里有多余的内容：{'、'.join(sorted(unknown))}")
    fields: dict[str, Any] = {}
    if "at" in _FIELDS[kind]:
        fields["at"] = _number(data, "at", 1, 2**40)
    if kind == "every":
        fields["seconds"] = _number(data, "seconds", 60, 366 * 86400)
    if "time" in _FIELDS[kind]:
        fields["time"] = data.get("time")
        if not isinstance(fields["time"], str) or not _CLOCK.fullmatch(fields["time"]):
            raise ReminderError("时间要写成 09:00 这样的 24 小时制")
    if kind == "daily":
        fields["every"] = _number(data, "every", 1, 366, 1)
        fields["start"] = data.get("start", "")
        if fields["every"] > 1:
            try:
                date.fromisoformat(str(fields["start"]))
            except ValueError as exc:
                raise ReminderError("隔几天一次的提醒要有开始的日期") from exc
    if "days" in _FIELDS[kind]:
        limit = 7 if kind == "weekly" else 31
        days = data.get("days")
        if (not isinstance(days, (list, tuple)) or not days
                or not all(isinstance(day, int) and not isinstance(day, bool) and 1 <= day <= limit for day in days)):
            raise ReminderError("请选至少一天")
        fields["days"] = tuple(sorted(set(days)))
    if "month" in _FIELDS[kind]:
        fields["month"] = _number(data, "month", 1, 12)
        longest = 30 if kind == "lunar" else calendar.monthrange(2024, fields["month"])[1]
        fields["day"] = _number(data, "day", 1, longest)
    if "before" in _FIELDS[kind]:
        fields["before"] = _number(data, "before", 0, 60, 0)
    return ReminderRule(kind, **fields)


def resolve_local(day: date, wall_time: datetime_time, timezone: ZoneInfo) -> datetime:
    """Resolve a local wall time, choosing the first occurrence across DST changes.

    Ambiguous fall-back times use ``fold=0`` and therefore fire once at the first
    occurrence. Nonexistent spring-forward times move to the first valid minute
    after the gap.
    """
    naive = datetime.combine(day, wall_time)
    for offset in range(181):
        candidate_naive = naive + timedelta(minutes=offset)
        candidate = candidate_naive.replace(tzinfo=timezone, fold=0)
        round_trip = candidate.astimezone(UTC).astimezone(timezone).replace(tzinfo=None)
        if round_trip == candidate_naive:
            return candidate
    raise ReminderError("这个时区里没有这个时间")


def _month_end(day: date) -> int:
    return calendar.monthrange(day.year, day.month)[1]


def _falls_on(rule: ReminderRule, day: date) -> bool:
    """A day a month does not have is its last day: nobody means "skip February"."""
    target = day + timedelta(days=rule.before)
    if rule.kind == "daily":
        return rule.every == 1 or (day - date.fromisoformat(rule.start)).days % rule.every == 0
    if rule.kind == "workdays":
        return is_workday(day)
    if rule.kind == "weekly":
        return day.isoweekday() in rule.days
    if rule.kind == "monthly":
        return target.day in {min(wanted, _month_end(target)) for wanted in rule.days}
    if rule.kind == "yearly":
        return target.month == rule.month and target.day == min(rule.day, _month_end(target))
    _, month, lunar_day, leap = lunar_date(target)
    # A birthday is kept in the ordinary month, also in a year with a leap one.
    return month == rule.month and not leap and (
        lunar_day == rule.day or (rule.day == 30 and lunar_day == 29 and ends_lunar_month(target)))


def next_time(rule: ReminderRule, zone: ZoneInfo, after: int) -> int | None:
    """The first moment later than ``after``; None when there is none."""
    if rule.kind == "once":
        return rule.at if rule.at > after else None
    if rule.kind == "every":
        return rule.at if rule.at > after else rule.at + ((after - rule.at) // rule.seconds + 1) * rule.seconds
    wall_time = datetime_time.fromisoformat(rule.time)
    first = datetime.fromtimestamp(after, zone).date()
    for offset in range(_HORIZON_DAYS):
        day = first + timedelta(days=offset)
        if _falls_on(rule, day):
            moment = int(resolve_local(day, wall_time, zone).timestamp())
            if moment > after:
                return moment
    return None


def next_times(rule: ReminderRule, zone: ZoneInfo, after: int, count: int = 3) -> list[int]:
    found: list[int] = []
    while len(found) < count:
        moment = next_time(rule, zone, found[-1] if found else after)
        if moment is None:
            break
        found.append(moment)
    return found


def day_label(day: date) -> str:
    return f"{day.month}月{day.day}日 周{_WEEKDAYS[day.weekday()]}"


def moment_label(at: int, zone: ZoneInfo, now: int) -> str:
    moment = datetime.fromtimestamp(at, zone)
    year = "" if moment.year == datetime.fromtimestamp(now, zone).year else f"{moment.year}年"
    return f"{year}{day_label(moment.date())} {moment:%H:%M}"


def _span(seconds: int) -> str:
    for size, name in ((86400, "天"), (3600, "小时"), (60, "分钟")):
        if seconds % size == 0:
            return f"每{name}" if seconds == size else f"每 {seconds // size} {name}"
    return f"每 {seconds} 秒"


def describe_rule(rule: ReminderRule, zone: ZoneInfo, now: int) -> str:
    """The schedule in words, for the list and the preview."""
    if rule.kind == "once":
        return moment_label(rule.at, zone, now)
    if rule.kind == "every":
        return _span(rule.seconds)
    if rule.kind == "daily":
        weekday = f"周{_WEEKDAYS[date.fromisoformat(rule.start).weekday()]}" if rule.every > 1 else ""
        when = "每天" if rule.every == 1 else f"每 {rule.every} 天" if rule.every % 7 else f"每 {rule.every // 7} 周的{weekday}"
    elif rule.kind == "workdays":
        when = "每个工作日"
    elif rule.kind == "weekly":
        when = "周末" if rule.days == (6, 7) else "周一到周五" if rule.days == (1, 2, 3, 4, 5) else (
            "周" + "、周".join(_WEEKDAYS[day - 1] for day in rule.days))
        when = f"每{when}" if rule.days != (1, 2, 3, 4, 5) else when
    elif rule.kind == "monthly":
        when = "每月" + "、".join("最后一天" if day == 31 else f" {day} 号" for day in rule.days).replace("、 ", "、")
    elif rule.kind == "yearly":
        when = f"每年 {rule.month}月{rule.day}日"
    else:
        when = "每年除夕" if (rule.month, rule.day) == (12, 30) else f"每年农历{lunar_name(rule.month, rule.day)}"
    ahead = f"，提前 {rule.before} 天" if rule.before else ""
    return f"{when}{ahead} {rule.time}"


def advance_note(rule: ReminderRule, scheduled_for: int, zone: ZoneInfo) -> str:
    """For a reminder that comes ahead of its day: which day that is."""
    if not rule.before:
        return ""
    target = datetime.fromtimestamp(scheduled_for, zone).date() + timedelta(days=rule.before)
    _, month, day, leap = lunar_date(target)
    lunar = f"（农历{lunar_name(month, day, leap)}）" if rule.kind == "lunar" else ""
    return f"还有 {rule.before} 天：{day_label(target)}{lunar}"
