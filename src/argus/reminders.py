"""Reminders as the owner enters them: checked, with a title that says what it is about."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .reminder_rules import MAX_FUTURE_SECONDS, ReminderError, ReminderRule, describe_rule, next_time, parse_rule
from .reminder_text import TITLE_LENGTH, parse_reminder_text

DEFAULT_TIMEZONE = "Asia/Shanghai"
# What older pages sent when the owner left the title alone. It says nothing.
EMPTY_TITLE = "定时提醒"
_REMINDER_ID_RE = re.compile(r"^rem_[a-f0-9]{16}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_+-]{1,64}$")


@dataclass(frozen=True, slots=True)
class ReminderSpec:
    id: str
    title: str
    message: str
    rule: ReminderRule
    timezone: str
    enabled: bool
    priority: int
    tags: tuple[str, ...]
    ack_enabled: bool = False
    repeat_interval_seconds: int | None = None
    repeat_max_attempts: int = 0

    @property
    def schedule_kind(self) -> str:
        return self.rule.kind

    @property
    def run_at(self) -> int | None:
        return self.rule.at if self.rule.kind == "once" else None


def new_reminder_id() -> str:
    return f"rem_{secrets.token_hex(8)}"


def _text(data: Mapping[str, Any], key: str, name: str, maximum: int) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ReminderError(f"{name}必须是文字")
    value = value.strip()
    if len(value) > maximum:
        raise ReminderError(f"{name}太长了，最多 {maximum} 个字")
    return value


def reminder_zone(name: Any) -> ZoneInfo:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 128:
        raise ReminderError("请选一个时区，例如 Asia/Shanghai")
    try:
        return ZoneInfo(name.strip())
    except (OSError, ValueError, KeyError) as exc:  # "Asia" is a directory, "../x" is refused
        raise ReminderError(f"没有这个时区：{name.strip()}") from exc


def next_daily_occurrence(daily_time: str, timezone_name: str, after: int) -> int:
    """The next time a daily clock shows ``daily_time``; the digest uses it too."""
    moment = next_time(parse_rule({"kind": "daily", "time": daily_time}), reminder_zone(timezone_name), after)
    assert moment is not None
    return moment


def title_from(message: str) -> str:
    """The first words of the text, for a reminder without a title of its own."""
    first = re.split(r"[\n。！？!?；;]", message.strip(), maxsplit=1)[0].strip() or message.strip()
    if len(first) > 30:
        first = re.split(r"[，,]", first, maxsplit=1)[0]
    return first if len(first) <= TITLE_LENGTH else first[:TITLE_LENGTH - 1] + "…"


def preview_reminder(data: Mapping[str, Any], now: int) -> dict[str, Any]:
    """What one line of text would become, for the page to show before saving."""
    return parse_reminder_text(str(data.get("text") or ""), now, reminder_zone(data.get("timezone", DEFAULT_TIMEZONE))).payload()


def _legacy_rule(data: Mapping[str, Any], now: int) -> ReminderRule:
    """The three fixed kinds the page offered before there were rules."""
    kind = data.get("schedule_kind")
    if kind == "after":
        delay = data.get("delay_seconds")
        if not isinstance(delay, int) or isinstance(delay, bool) or not 1 <= delay <= MAX_FUTURE_SECONDS:
            raise ReminderError("请写清楚多久以后提醒，最多 20 年")
        return ReminderRule("once", at=now + delay)
    if kind == "once":
        return parse_rule({"kind": "once", "at": data.get("run_at")})
    if kind == "daily":
        return parse_rule({"kind": "daily", "time": data.get("daily_time")})
    raise ReminderError("请选什么时候提醒")


def parse_reminder(data: Mapping[str, Any], now: int) -> ReminderSpec:
    allowed = {
        "id", "title", "message", "schedule_kind", "run_at", "delay_seconds",
        "daily_time", "timezone", "enabled", "priority", "tags",
        "ack_enabled", "repeat_interval_seconds", "repeat_max_attempts", "text", "rule",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ReminderError(f"提醒里有不认识的内容：{'、'.join(unknown)}")

    identifier = data.get("id") or new_reminder_id()
    if not isinstance(identifier, str) or not _REMINDER_ID_RE.fullmatch(identifier):
        raise ReminderError("提醒的编号不对")
    timezone = reminder_zone(data.get("timezone", DEFAULT_TIMEZONE))
    title = _text(data, "title", "标题", 128)
    message = _text(data, "message", "内容", 4096)
    if data.get("text") is not None:
        text = _text(data, "text", "提醒", 500)
        parsed = parse_reminder_text(text, now, timezone)
        rule = parsed.rule
        title = parsed.title if title in ("", EMPTY_TITLE) else title
        message = message or text
    else:
        raw_rule = data.get("rule")
        if raw_rule is not None and not isinstance(raw_rule, Mapping):
            raise ReminderError("请选什么时候提醒")
        rule = _legacy_rule(data, now) if raw_rule is None else parse_rule(raw_rule)
    if rule.kind == "once" and rule.at <= now:
        raise ReminderError("这个时间已经过去了")
    if rule.kind in ("once", "every") and rule.at > now + MAX_FUTURE_SECONDS:
        raise ReminderError("最多提前 20 年设置提醒")
    if next_time(rule, timezone, now) is None:
        raise ReminderError("按这个规则找不到下一次提醒的时间")
    if not title and not message:
        raise ReminderError("还没写要提醒什么事")
    if message and title in ("", EMPTY_TITLE):
        title = title_from(message)
    message = message or describe_rule(rule, timezone, now)
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ReminderError("启用只能是开或关")
    priority = data.get("priority", 3)
    if not isinstance(priority, int) or isinstance(priority, bool) or not 1 <= priority <= 5:
        raise ReminderError("提醒的响铃程度是 1 到 5")
    raw_tags = data.get("tags", ["alarm_clock"])
    if (
        not isinstance(raw_tags, list)
        or not 1 <= len(raw_tags) <= 5
        or not all(isinstance(tag, str) and _TAG_RE.fullmatch(tag) for tag in raw_tags)
    ):
        raise ReminderError("图标标签要有一到五个")

    ack_enabled = data.get("ack_enabled", False)
    if not isinstance(ack_enabled, bool):
        raise ReminderError("需要确认只能是开或关")
    raw_interval = data.get("repeat_interval_seconds")
    if raw_interval is not None and (
        not isinstance(raw_interval, int) or isinstance(raw_interval, bool)
        or not 60 <= raw_interval <= 30 * 86400
    ):
        raise ReminderError("没确认时再提醒的间隔是 1 分钟到 30 天")
    repeat_max_attempts = data.get("repeat_max_attempts", 0)
    if (
        not isinstance(repeat_max_attempts, int)
        or isinstance(repeat_max_attempts, bool)
        or not 0 <= repeat_max_attempts <= 100
    ):
        raise ReminderError("再提醒的次数是 0 到 100，0 表示一直提醒")
    if ack_enabled and raw_interval is None:
        raise ReminderError("需要确认的提醒要写隔多久再提醒")

    return ReminderSpec(
        id=identifier,
        title=title,
        message=message,
        rule=rule,
        timezone=timezone.key,
        enabled=enabled,
        priority=priority,
        tags=tuple(raw_tags),
        ack_enabled=ack_enabled,
        repeat_interval_seconds=raw_interval,
        repeat_max_attempts=repeat_max_attempts,
    )
