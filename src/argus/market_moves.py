"""When an unusual move becomes a message, and what the message says.

A crash moves everything at once. Told one by one it would be ten messages in
an afternoon, so moves are gathered:

- After a message the next ones wait an hour and go out together. (Longer waits
  were tried on five years of days and saved nothing.)
- Only what changes the picture breaks through: something at twice its threshold
  when nothing was before, or the index of a market that has not been named yet.
- What only repeats the news is no reason for a message, it joins the next one:
  Apple falling with the Nasdaq, the thirty-year bond after the ten-year one.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .market_watch import (
    DOLLAR, GROUPS, INDICES, MOOD, TEN_YEARS, VIX, YIELDS, Reading, is_coin, is_yield, lookup, price_text, signed_change, spoken_change,
    with_unit,
)
from .models import Observation

if TYPE_CHECKING:
    from .database import Database

GATHER_SECONDS = 3600
# A price older than this belongs to a day that is over; one that only comes along
# with another message must still be moving.
FRESH_SECONDS = 86400
TRADING_SECONDS = 3600
# Without a session a coin has no daily close to compare with; the exchange
# reports the last 24 hours, and a told move is over once half of it is gone.
_ROLLING = -1.0
_TITLE_CHARACTERS = 52
_LISTED_MOVES = 12
NEWS_WINDOW = 12 * 3600
NEWS_LINES = 2


@dataclass(frozen=True, slots=True)
class Memory:
    """What was told: per instrument the session (its last close) and the signed
    level, then when the last message went out and how grave it was."""

    told: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    sent_at: int = 0
    gravity: int = 0

    def dump(self) -> str:
        return json.dumps({"told": {code: list(entry) for code, entry in self.told.items()}, "sent_at": self.sent_at, "gravity": self.gravity},
                          sort_keys=True)


def load_memory(cursor: str | None) -> Memory:
    """Reads its own form and the older one, which held nothing but the told moves."""
    try:
        saved = json.loads(cursor or "{}")
    except ValueError:
        return Memory()
    if not isinstance(saved, dict):
        return Memory()
    told = saved["told"] if isinstance(saved.get("told"), dict) else saved
    entries = {str(code): (float(entry[0]), float(entry[1])) for code, entry in told.items()
               if isinstance(entry, list) and len(entry) == 2 and all(isinstance(part, (int, float)) for part in entry)}
    sent_at, gravity = (value if isinstance(value, int) else 0 for value in (saved.get("sent_at"), saved.get("gravity")))
    return Memory(entries, sent_at, gravity)


def _session(reading: Reading) -> float:
    return _ROLLING if is_coin(reading.item.code) else reading.reference


def _told_level(reading: Reading, before: tuple[float, float] | None) -> int:
    """The level already told in this session and direction; 0 once the move is over."""
    if before is None or not math.isclose(before[0], _session(reading), rel_tol=1e-6):
        return 0
    if reading.item.code == VIX:
        return int(abs(before[1]))
    same_move = before[1] * reading.change > 0 and abs(reading.change) >= reading.item.threshold / 2
    return int(abs(before[1])) if same_move else 0


def _gravity(reading: Reading) -> int:
    """1 for a threshold, 2 for twice of it, 3 when an index or VIX goes that far."""
    if reading.level < 2:
        return 1
    return 3 if reading.item.group in (INDICES, MOOD) else 2


def _repeats(reading: Reading, told: Mapping[str, tuple[float, float]]) -> bool:
    """Whether the index of its market, or a bond of its country, has told as much already."""
    direction = -reading.change if reading.item.group == MOOD else reading.change
    for code, (_, level) in told.items():
        other = lookup(code)
        if (other.market and other.market == reading.item.market and other.group in (INDICES, YIELDS)
                and level * direction > 0 and abs(level) >= reading.level):
            return True
    return False


def gather(readings: Sequence[Reading], memory: Memory, now: int, *, watching: bool = True) -> tuple[list[Reading], Memory]:
    """The moves to tell now, and what to remember.

    A move that has to wait is not remembered: it is looked at again with every
    reading, and one that is gone when the time is over was not worth a word.
    ``watching`` is False on the very first look; what moved before is no news.
    """
    seen = {reading.item.code for reading in readings}
    told = {code: entry for code, entry in memory.told.items() if code not in seen}
    waiting: list[Reading] = []
    for reading in readings:
        level = _told_level(reading, memory.told.get(reading.item.code))
        if reading.level > level:
            if watching and now - reading.at < FRESH_SECONDS:
                waiting.append(reading)
            else:
                level = reading.level
        if level:
            told[reading.item.code] = (_session(reading), math.copysign(level, reading.change))
    news = [reading for reading in waiting if not _repeats(reading, told)]
    if not news:
        return [], replace(memory, told=told)
    told_before = memory.gravity if now - memory.sent_at < GATHER_SECONDS else 0
    named = {lookup(code).market for code in told if lookup(code).group == INDICES}
    gravity = max(map(_gravity, news))
    if gravity <= told_before and all(reading.item.group != INDICES or reading.item.market in named for reading in news):
        return [], replace(memory, told=told)
    moves = [reading for reading in waiting if reading in news or now - reading.at < TRADING_SECONDS]
    told.update({reading.item.code: (_session(reading), math.copysign(reading.level, reading.change)) for reading in moves})
    order = sorted(moves, key=lambda reading: (GROUPS.index(reading.item.group), -abs(reading.change) / reading.item.threshold))
    return order, Memory(told, now, max(gravity, told_before))


# --- the message -----------------------------------------------------------------------

def _fact(reading: Reading, *, alone: bool = False) -> str:
    item = reading.item
    if item.code == VIX:
        mark = item.threshold + (reading.level - 1) * 10
        return f"{item.name}升破 {mark:.0f}" + (f"，现为 {reading.price:.1f}" if alone else "")
    if is_yield(item.code):
        change = spoken_change(item.code, reading.change)
        return f"{item.name}{change}，至 {price_text(item.code, reading.price)}" if alone else f"{item.label}收益率{change}"
    return f"{item.name}{spoken_change(item.code, reading.change)}"


def title(moves: Sequence[Reading]) -> str:
    """The largest facts that fit on a phone; what is left out is counted."""
    if len(moves) == 1:
        return _fact(moves[0], alone=True)
    shown = [_fact(moves[0])]
    for reading in moves[1:]:
        if len("，".join([*shown, _fact(reading)])) > _TITLE_CHARACTERS - 6:
            break
        shown.append(_fact(reading))
    return "，".join(shown) + (f" 等 {len(moves)} 项" if len(moves) > len(shown) else "")


def _detail(reading: Reading) -> str:
    item = reading.item
    if item.code == VIX:
        return f"{item.name} {reading.price:.1f}（上次收盘 {reading.reference:.1f}）"
    name = f"{item.label}收益率" if is_yield(item.code) else item.name
    span = "24 小时" if is_coin(item.code) else ""
    return f"{name} {with_unit(item, reading.price)}（{span}{spoken_change(item.code, reading.change)}）"


def _surroundings(moves: Sequence[Reading], readings: Sequence[Reading], now: int) -> str:
    """The other indices of this day, ten-year Treasuries, VIX and the dollar."""
    moved = {reading.item.code for reading in moves}
    others = [reading for reading in readings if reading.item.code not in moved and now - reading.at < FRESH_SECONDS]
    indices = [f"{reading.item.label} {signed_change(reading.item.code, reading.change)}" for reading in others if reading.item.group == INDICES]
    rest = [f"{reading.item.label} {price_text(code, reading.price)}" + ("" if code == VIX else f"（{signed_change(code, reading.change)}）")
            for code in (TEN_YEARS, VIX, DOLLAR) for reading in others if reading.item.code == code]
    return "；".join("，".join(part) for part in (indices, rest) if part)


def summary(moves: Sequence[Reading], readings: Sequence[Reading], now: int) -> str:
    lines = ["；".join(map(_detail, moves[:_LISTED_MOVES])) + (f"；另有 {len(moves) - _LISTED_MOVES} 项" if len(moves) > _LISTED_MOVES else "") + "。"]
    surroundings = _surroundings(moves, readings, now)
    if surroundings:
        lines.append(f"其他：{surroundings}。")
    return "\n".join(lines)


def priority(moves: Sequence[Reading]) -> int:
    """5 when whole markets move: an index at twice its threshold, VIX at 40, three indices at once."""
    grave = any(_gravity(reading) == 3 for reading in moves)
    return 5 if grave or sum(reading.item.group == INDICES for reading in moves) >= 3 else 4


def attributes(moves: Sequence[Reading], moment: datetime) -> dict[str, Any]:
    """The message writes itself, so it also names its own priority, like the checks of this server."""
    return {
        "importance": priority(moves), "notification_priority": priority(moves),
        "incident_key": "market-move:" + ",".join(f"{reading.item.code}*{reading.level}" for reading in moves) + f":{moment:%Y%m%d%H}",
        "symbols": [reading.item.code for reading in moves], "names": [reading.item.name for reading in moves]}


def market_context(database: Database, observation: Observation, now: int) -> Observation:
    """Add what the news said meanwhile, before the message is stored.

    Headlines that name what moved come first; for indices and yields, which
    have no name in the news, the weightiest reports on the economy and the
    markets follow. They stood in the same hours, nothing more is claimed.
    """
    symbols = [str(code) for code in observation.attributes.get("symbols", [])]
    names = [str(name) for name in observation.attributes.get("names", [])]
    if not symbols:
        return observation
    items = [lookup(code) for code in symbols]
    words = [item.words or (re.escape(name) if item.group not in (INDICES, YIELDS, MOOD) else "") for item, name in zip(items, names, strict=False)]
    pattern = "|".join(dict.fromkeys(word for word in words if word))
    events = database.markets.recent_events(now - NEWS_WINDOW)
    # ASCII: in “Meta发布” the word ends where the Chinese begins.
    named = [event for event in events if pattern and re.search(pattern, f"{event.headline}\n{event.title}", re.IGNORECASE | re.ASCII)]
    everybody = any(item.group in (INDICES, YIELDS, MOOD) or item.code == DOLLAR for item in items)
    broad = [event for event in events if everybody and event.economic and event.importance >= 3]
    headlines = list(dict.fromkeys(event.headline for event in [*named, *broad]))[:NEWS_LINES]
    if not headlines:
        return observation
    return replace(observation, summary=f"{observation.summary}\n同时段的新闻：{'；'.join(headlines)}")
