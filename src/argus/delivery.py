"""How long a message is worth sending, when it may ring, and what to say about a gap.

A message used to be dropped after twelve attempts, which is two and a half
hours: one evening with the push server down lost the digest, the morning
weather and even the note that the server was down. Now only the usefulness of
the message itself ends the attempts, and the owner is told what was missed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Sequence
from zoneinfo import ZoneInfo

HOUR = 3600
DAY = 86400
LATE_AFTER = 15 * 60
# A shorter gap is not worth a message of its own unless something was lost.
GAP_WORTH_TELLING = HOUR // 2
CHANNEL_RETRY_SECONDS = 300
# The server or the way to it is at fault, not the message.
CHANNEL_FAULTS = frozenset({"transport", "remote_transient", "transient_unknown", "channel_rejected"})
_USEFUL = (
    ("weather.nowcast", 45 * 60), ("weather.daily", 11 * HOUR), ("weather.evening", 10 * HOUR), ("weather.official", 12 * HOUR),
    ("weather.", DAY), ("market.brief", 6 * HOUR), ("reminder.", 7 * DAY), ("digest.", 2 * DAY),
)


def useful_until(rule_id: str, created_at: int) -> int:
    """A rain warning is worthless after an hour, a reminder is not."""
    return created_at + next((seconds for prefix, seconds in _USEFUL if rule_id.startswith(prefix)), DAY)


def night_priority(category: str, priority: int, *, wakes: bool = False) -> int:
    """At night only the gravest news rings; the rest waits silently in the drawer
    and is listed once in the morning.

    Weather decides for itself what may wake the owner, and a reminder rings
    because the owner asked for that minute.
    """
    return priority if wakes or category in {"weather", "reminders"} else min(priority, 2)


def clock(at: int, now: int, zone: ZoneInfo) -> str:
    """"10:15" today, "昨天 10:15", else "10月3日 10:15"."""
    moment, today = datetime.fromtimestamp(at, zone), datetime.fromtimestamp(now, zone).date()
    days = (today - moment.date()).days
    day = "" if days == 0 else "昨天 " if days == 1 else f"{moment.month}月{moment.day}日 "
    return f"{day}{moment:%H:%M}"


def lasting(seconds: int) -> str:
    if seconds < HOUR:
        return f"{max(1, round(seconds / 60))} 分钟"
    if seconds < 2 * DAY:
        return f"{round(seconds / HOUR)} 小时"
    return f"{round(seconds / DAY)} 天"


def late_note(created_at: int, now: int, zone: ZoneInfo) -> str:
    """Said at the top of a message that arrives long after it was written."""
    return f"（{clock(created_at, now, zone)} 的消息，通知中断后补发）\n" if now - created_at >= LATE_AFTER else ""


def _titles(titles: Sequence[str]) -> str:
    shown = "\n".join(f"· {title}" for title in titles[:8])
    return shown + (f"\n· 另有 {len(titles) - 8} 条" if len(titles) > 8 else "")


def channel_gap_message(since: int, until: int, expired: Sequence[str], zone: ZoneInfo) -> tuple[str, str]:
    """Told once the phone can be reached again."""
    span = f"{clock(since, until, zone)} 到 {clock(until, until, zone)} 通知发不到手机，现在已恢复。"
    if not expired:
        return f"通知中断了 {lasting(until - since)}，已恢复", f"{span}这段时间的消息都已补发。"
    return (f"通知中断了 {lasting(until - since)}，有 {len(expired)} 条已过时",
            f"{span}还有用的已补发，这些已经过时，没有再发：\n{_titles(expired)}")


def morning_message(titles: Sequence[str]) -> tuple[str, str]:
    """What arrived silently during the night, once, when the day begins."""
    first = titles[0] if len(titles) == 1 else f"{titles[0]} 等 {len(titles)} 条"
    return f"昨夜要闻：{first}", _titles(titles)


def absence_message(since: int, until: int, zone: ZoneInfo, *, detail: str = "") -> tuple[str, str]:
    """Told after EOS itself was off: silence must not look like a quiet day."""
    return (f"EOS 停了 {lasting(until - since)}，刚恢复",
            f"{clock(since, until, zone)} 到 {clock(until, until, zone)} 没有采集新闻和天气，也没有提醒。"
            f"正在补收这段时间的内容，重要的会照常通知。{detail}")
