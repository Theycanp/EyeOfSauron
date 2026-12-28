"""How a price got to where it is: the small line beside every number.

Pure: readings in, a picture of up to 48 points out. A line is drawn against
the price it is compared with, and both axes are whole numbers from 0 to 100, so
33 of them stay small. Two things keep it honest:

- A quiet day looks quiet. The height covers at least a fifth of the move that
  would be news for this instrument, so 0.1 % never fills the picture.
- The day of an exchange has its full width from the opening bell, so at eleven
  the line has only come as far as eleven. What trades around the clock shows
  its last 24 hours.

``heat`` says how rare a move is for this instrument, not how large it is: ten
basis points of a Japanese bond are as warm as five percent of Tesla.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .market_watch import VIX, is_yield, lookup, market_of, price_text, signed_change

DAY = 86400
MONTH_DAYS = 30
MONTH_CLOSES = 10  # fewer do not show a month
SLOTS = 48
LIVE_SECONDS = 900
# A month is 21 trading days, and moves grow with the square root of time.
_MONTH_SCALE = math.sqrt(21)
_QUIET = 0.2
# Opening and closing in the minutes of the local day, breaks included.
_SESSIONS = {
    "us": ("America/New_York", 570, 960), "hk": ("Asia/Hong_Kong", 570, 970), "cn": ("Asia/Shanghai", 570, 900),
    "jp": ("Asia/Tokyo", 540, 930), "kr": ("Asia/Seoul", 540, 930),
}
_VIX_USUAL = 30.0
_MOODS = ((15, "平静"), (20, "正常"), (30, "紧张"), (40, "恐慌"), (math.inf, "极度恐慌"))
_GAUGE = (10.0, 50.0)

Reading = tuple[int, float]


@dataclass(frozen=True, slots=True)
class Course:
    change: float
    heat: float
    points: tuple[tuple[int, int], ...]
    base: int

    def payload(self, code: str) -> dict[str, Any]:
        text = signed_change(code, self.change)
        # A move that is written as nothing has no direction either.
        direction = 0 if text[0] not in "+-" else 1 if self.change > 0 else -1
        return {"change": text, "direction": direction, "heat": self.heat, "points": [list(point) for point in self.points], "base": self.base}


def _session(code: str, at: int) -> tuple[int, int] | None:
    """Opening and closing bell of the day this price is from; None for what has no bell."""
    if is_yield(code) or code.startswith(("wh", "hf_", ".")):
        return None
    hours = _SESSIONS.get("kr" if code.startswith("gzKS") else market_of(code))
    if hours is None:
        return None
    zone, opens, closes = hours
    day = datetime.fromtimestamp(at, ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0)
    start = int(day.timestamp())
    return start + opens * 60, start + closes * 60


def _is_trading(code: str, at: int, now: int) -> bool:
    """A fresh price between the bells; some indices keep renewing their time after the close."""
    session = _session(code, now)
    return now - at < LIVE_SECONDS and (session is None or session[0] <= now <= session[1])


def _move(code: str, price: float, base: float) -> float:
    return (price - base) * 100 if is_yield(code) else (price / base - 1) * 100


def _heat(change: float, usual: float) -> float:
    return round(min(1.0, math.sqrt(abs(change) / usual)), 2)


def _drawn(code: str, readings: Sequence[Reading], start: int, end: int, base: float, least: float) -> tuple[tuple[tuple[int, int], ...], int]:
    slots: dict[int, float] = {}
    for at, price in readings:
        share = min(1.0, max(0.0, (at - start) / max(1, end - start)))
        slots[round(share * (SLOTS - 1))] = _move(code, price, base)
    low, high = min(0.0, *slots.values()), max(0.0, *slots.values())
    if (missing := least - (high - low)) > 0:
        low, high = low - missing / 2, high + missing / 2
    return tuple((round(slot * 100 / (SLOTS - 1)), round((value - low) * 100 / (high - low))) for slot, value in sorted(slots.items())), \
        round(-low * 100 / (high - low))


def day_course(code: str, price: float, change: float, threshold: float, at: int, readings: Sequence[Reading], now: int) -> Course:
    """The day of the latest price against the close before it. Without readings there is only the number."""
    usual = _VIX_USUAL if code == VIX else threshold
    base = price - change / 100 if is_yield(code) else price / (1 + change / 100)
    session = _session(code, at)
    start, end = session or (at - DAY, at)
    # Quotes after the bell are the closing price once more.
    seen = [reading for reading in readings if start <= reading[0] <= at]
    if len(seen) < 3:
        return Course(change, _heat(change, usual), (), 0)
    if session is None:
        start = seen[0][0]
    elif now >= end:
        end = seen[-1][0]  # over, on some days before the usual hour
    points, line = _drawn(code, seen, start, end, base, usual * _QUIET)
    return Course(change, _heat(change, usual), points, line)


def month_course(code: str, price: float, threshold: float, at: int, readings: Sequence[Reading]) -> Course | None:
    """Thirty days of closes and the latest price, against the first of them."""
    usual = (_VIX_USUAL if code == VIX else threshold) * _MONTH_SCALE
    closes: dict[int, Reading] = {}
    for reading in (*readings, (at, price)):
        if at - MONTH_DAYS * DAY <= reading[0] <= at:
            closes[reading[0] // DAY] = reading
    if len(closes) < MONTH_CLOSES:
        return None
    days = sorted(closes.values())
    change = _move(code, price, days[0][1])
    points, line = _drawn(code, days, days[0][0], at, days[0][1], usual * _QUIET)
    return Course(change, _heat(change, usual), points, line)


def period_course(code: str, threshold: float, start: int, end: int, readings: Sequence[Reading]) -> tuple[float, Course] | None:
    """A week or a month by its closes, against the close before it began: the last price and the course."""
    before = [reading for reading in readings if reading[0] < start]
    closes: dict[int, Reading] = {}
    for reading in readings:
        if start <= reading[0] < end:
            closes[reading[0] // DAY] = reading
    if not before or not closes:
        return None
    base, days = before[-1][1], sorted(closes.values())
    # Five trading days in a week, and moves grow with the square root of time.
    usual = (_VIX_USUAL if code == VIX else threshold) * math.sqrt(max(1.0, (end - start) / DAY * 5 / 7))
    change = _move(code, days[-1][1], base)
    points, line = _drawn(code, [(start, base), *days], start, days[-1][0], base, usual * _QUIET)
    return days[-1][1], Course(change, _heat(change, usual), points, line)


def mood(price: float) -> dict[str, Any]:
    """Where fear stands on a scale from 10 to 50, and the word for it."""
    low, high = _GAUGE
    return {"position": round(min(1.0, max(0.0, (price - low) / (high - low))) * 100), "word": next(word for limit, word in _MOODS if price < limit)}


def price_tile(row: Mapping[str, Any], readings: Sequence[Reading], now: int) -> dict[str, Any]:
    """One instrument as the console draws it, from a row of ``SQLiteMarkets.latest()``."""
    code, price, at, threshold = str(row["symbol"]), float(row["price"]), int(row["quoted_at"]), float(row["threshold"])
    month = month_course(code, price, threshold, at, readings)
    return {
        "code": code, "name": row["name"], "title": lookup(code).name if lookup(code).name != code else row["name"],
        "price": price_text(code, price), "at": at, "live": _is_trading(code, at, now), "unusual": bool(row["unusual"]),
        "day": day_course(code, price, float(row["change_percent"]), threshold, at, readings, now).payload(code),
        "month": None if month is None else month.payload(code),
        "mood": mood(price) if code == VIX else None,
    }
