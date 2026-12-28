"""When a weekly or monthly review is due, what goes into it, and who is told.

Monday at half past eight for the week that ended on Sunday, the first of a
month at the same time for the month before. A review waits for a model for
some hours; then the plain list of what weighed most goes out, and the written
one follows when a model answers again.

The same desk keeps the ledger: once a day the events of the last days, and
once a week how much was written about what.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote

from .agenda import agenda_dates
from .ai_models import KIND_OUTPUT, KIND_REFUSED, AiUnavailable
from .market_course import period_course
from .market_watch import GROUP_NAMES, lookup, price_text, quote_group, signed_change
from .models import AlertCandidate
from .review_material import (
    DAY, FLOOR, TREND_WEEKS, WEEK, Happening, count_week, find_trends, join_stories, latest_news, ledger_entries, rate_decisions, read_events, sample, spread, week_of, week_start,
)
from .review_writer import Material
from .sqlite_reviews import KINDS

if TYPE_CHECKING:
    from .database import Database

LOGGER = logging.getLogger("argus.review")
SETTINGS, STATE, KEPT = "reviews", "review_state", "ledger_kept"
PUBLISH = timedelta(hours=8, minutes=30)
# After this the news is told, and the next review is near.
LATEST = 3 * DAY
PLAIN_AFTER = 4 * 3600
RETRY, MAX_UNUSABLE = 900, 6
EVENTS = {"weekly": 150, "monthly": 260}
OLDER = 56 * DAY
TOP = 10
LEDGER_LOOK = 5 * DAY
MESSAGE_BYTES = 3600
NAMES = {"weekly": "周报", "monthly": "月报"}


class Writer(Protocol):
    async def write(self, material: Material) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Due:
    key: str
    kind: str
    start: int
    end: int
    at: int


def _midnight(moment: datetime) -> datetime:
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)


def latest_periods(now: int, zone: Any) -> list[Due]:
    """The last week and the last month that are over."""
    today = _midnight(datetime.fromtimestamp(now, zone))
    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    periods = (("weekly", monday - timedelta(days=7), monday), ("monthly", (first - timedelta(days=1)).replace(day=1), first))
    return [Due(f"{kind}:{(end - timedelta(days=1)).date().isoformat()}", kind, int(start.timestamp()), int(end.timestamp()), int((end + PUBLISH).timestamp()))
            for kind, start, end in periods]


def period_name(kind: str, start: int, end: int, zone: Any) -> str:
    first, last = datetime.fromtimestamp(start, zone), datetime.fromtimestamp(end - 1, zone)
    return f"{first.month}月" if kind == "monthly" else f"{first.month}月{first.day}日–{last.month}月{last.day}日"


def phone_message(name: str, payload: Mapping[str, Any]) -> tuple[str, str]:
    """The whole text where it fits; a long one loses its last paragraphs and says so."""
    blocks = [f"【{point['title']}】{point['text']}" for point in payload["points"]] or [f"· {item['title']}" for item in payload["events"]]
    tail = [f"【行情】{payload['market']}"] if payload["market"] else []
    tail += ["\n".join(["接下来", *(f"· {item['when']}：{item['text']}" for item in payload["watch"])])] if payload["watch"] else []
    joint = "\n\n" if payload["points"] else "\n"

    def text(kept: Sequence[str]) -> str:
        more = len(blocks) - len(kept)
        return "\n\n".join(part for part in (payload["lead"], joint.join(kept), *tail, f"还有 {more} 段，点开看全文" if more else "") if part)

    kept = list(blocks)
    while len(kept) > 1 and len(text(kept).encode("utf-8")) > MESSAGE_BYTES:
        kept.pop()
    return name, text(kept)


def review_settings(database: Database) -> dict[str, bool]:
    """Both are written until the owner says otherwise."""
    saved = database.preferences.get(SETTINGS)
    return {kind: not (isinstance(saved, dict) and saved.get(kind) is False) for kind in KINDS}


class ReviewDesk:
    def __init__(self, database: Database, *, topic: str, base_url: str = "", writer: Writer | None = None) -> None:
        self.database = database
        self.topic = topic
        self.base_url = base_url
        self.writer = writer

    async def process_once(self, now: int) -> str | None:
        """The key of the review that was published, if one was."""
        if await self._keep_ledger(now):
            return None  # the review reads what is being counted: first the one, then the other
        enabled = review_settings(self.database)
        for due in latest_periods(now, self.database.zone):
            if enabled[due.kind] and due.at <= now < due.at + LATEST and await self._publish(due, now):
                return due.key
        return None

    # One review
    def _state(self, key: str) -> dict[str, int]:
        saved = self.database.preferences.get(STATE)
        state = saved.get(key) if isinstance(saved, dict) else None
        return state if isinstance(state, dict) else {"unusable": 0, "next": 0}

    async def _publish(self, due: Due, now: int) -> bool:
        known = self.database.reviews.get(due.key)
        state = self._state(due.key)
        if (known is not None and known["written"]) or now < state["next"]:
            return False
        overdue = now - due.at >= PLAIN_AFTER or self.writer is None
        if self.writer is None or state["unusable"] >= MAX_UNUSABLE:
            return known is None and self._save(due, await self._material(due, now), None, now)
        material = await self._material(due, now)
        try:
            text = await self.writer.write(material)
        except AiUnavailable as exc:
            LOGGER.warning("review_failed key=%s kind=%s error=%s", due.key, exc.kind, exc)
            unusable = state["unusable"] + int(exc.kind in {KIND_OUTPUT, KIND_REFUSED})
            # Only the review at hand is remembered: older ones are over.
            self.database.preferences.set(STATE, {due.key: {"unusable": unusable, "next": now + RETRY}}, "engine", now)
            return known is None and (overdue or unusable >= MAX_UNUSABLE) and self._save(due, material, None, now)
        return self._save(due, material, text, now)

    async def _material(self, due: Due, now: int) -> Material:
        """Reads beside the service: a month takes some seconds."""
        path, zone = self.database.path, self.database.zone
        weeks = self.database.reviews.weeks(range(week_of(due.end - 1) - TREND_WEEKS + 1, week_of(due.end - 1) + 1))

        def read() -> tuple[list[Happening], list[Happening], list[str], tuple[Any, Any]]:
            events = join_stories(read_events(path, due.start, due.end, until=due.end))
            older = join_stories(read_events(path, due.start - OLDER, due.start, floor=FLOOR + 5, until=due.end))
            return spread(events, EVENTS[due.kind], zone), older, latest_news(path, due.end, now, zone), find_trends(path, weeks, due.start, due.end, zone)

        events, older, since, (rising, falling) = await asyncio.to_thread(read)
        return Material(due.kind, events, older, rising, falling, rate_decisions([*older, *events], zone), since, self._price_lines(due), agenda_dates(self.database, now, now + 31 * DAY, zone, 30), zone)

    def _price_lines(self, due: Due) -> list[str]:
        """``恒指 22,697，这段时间 +3.1%，再往前四周 -2.6%；每周收在 …`` for every watched instrument."""
        lines = []
        history = self.database.markets.history(due.start - 5 * WEEK)
        for row in self.database.markets.latest():
            code, readings = str(row["symbol"]), history.get(str(row["symbol"]), [])
            now = period_course(code, float(row["threshold"]), due.start, due.end, readings)
            if now is None:
                continue
            line = f"{lookup(code).label if lookup(code).name != code else row['name']} {price_text(code, now[0])}，这段时间 {signed_change(code, now[1].change)}"
            before = period_course(code, float(row["threshold"]), due.start - 4 * WEEK, due.start, readings)
            if before is not None:
                line += f"，再往前四周 {signed_change(code, before[1].change)}"
            closes = [price for week in range(week_of(due.start), week_of(due.end - 1) + 1)
                      if (price := next((value for at, value in reversed(readings) if week_start(week) <= at < min(week_start(week + 1), due.end)), None)) is not None]
            lines.append(line + (f"；每周收在 {'、'.join(price_text(code, price) for price in closes)}" if len(closes) > 2 else ""))
        return lines

    def _price_tiles(self, due: Due) -> list[dict[str, Any]]:
        """The same as pictures, in the groups of the first page."""
        history = self.database.markets.history(due.start - 2 * WEEK)
        groups: dict[str, list[dict[str, Any]]] = {name: [] for name in GROUP_NAMES}
        for row in self.database.markets.latest():
            code = str(row["symbol"])
            found = period_course(code, float(row["threshold"]), due.start, due.end, history.get(code, []))
            if found is not None:
                price, course = found
                groups[quote_group(code)].append({
                    "code": code, "name": row["name"], "title": row["name"], "price": price_text(code, price), "at": due.end, "live": False, "unusual": False,
                    "day": course.payload(code), "month": None, "mood": None})
        return [{"id": group, "name": GROUP_NAMES[group], "items": items} for group, items in groups.items() if items]

    def _save(self, due: Due, material: Material, text: Mapping[str, Any] | None, now: int) -> bool:
        top = sorted(material.events, key=lambda item: (-item.importance, -item.score, item.event_key))[:TOP]
        name = period_name(due.kind, due.start, due.end, material.zone)
        payload: dict[str, Any] = {
            "name": name, "lead": "AI 暂时用不了，先列出这段时间最重要的事，写好后再发给你。", "points": [], "market": "", "watch": [], "evidence": {},
            "events": [{"event_key": item.event_key, "title": item.headline or item.title, "at": item.first_at, "publishers": item.publishers} for item in top],
            "event_count": len(material.events), "prices": self._price_tiles(due)}
        if text is not None:
            cited = {ref for point in text["points"] for ref in point["refs"]}
            payload |= {name: text[name] for name in ("lead", "points", "market", "watch", "model")}
            payload["evidence"] = {str(ref): {
                "event_key": material.numbered[ref].event_key, "title": material.numbered[ref].headline or material.numbered[ref].title,
                "reports": [list(report) for report in sample(material.numbered[ref].reports, 5)]} for ref in sorted(cited)}
        title, message = phone_message(f"{NAMES[due.kind]} · {name}", payload)
        with self.database.unit_of_work():
            self.database.reviews.save(due.key, due.start, due.end, payload, written=text is not None, now=now)
            self.database._insert_alert(AlertCandidate(
                rule_id=f"review.{due.kind}", dedupe_key=f"review:{due.key}:{int(text is not None)}", title=title, message=message, priority=3,
                tags=("newspaper", "eye"), click_url=f"{self.base_url}/digests/{quote(due.key, safe='')}" if self.base_url else "", topic=self.topic,
                category="news", evidence=(f"review {due.key}",)), None, now)
        LOGGER.info("review_published key=%s written=%s events=%d", due.key, text is not None, len(material.events))
        return True

    # The ledger
    async def _keep_ledger(self, now: int) -> bool:
        """One small step, if there is one to take: after an upgrade it catches up over some minutes."""
        path, store = self.database.path, self.database.reviews
        week = next((week for week in range(week_of(now) - TREND_WEEKS, week_of(now)) if week not in store.counted_weeks()), None)
        counting = week is not None and now >= week_start(week + 1) + 6 * 3600
        if week is not None and counting:
            total, terms = await asyncio.to_thread(count_week, path, week)
            with self.database.unit_of_work():
                store.keep_week(week, total, terms)
        until = int(self.database.preferences.get(KEPT) or now - 88 * DAY)
        if now - until < DAY:
            return counting
        # Events of the last days may still have grown or been joined with others.
        start, end = until - LEDGER_LOOK, min(now, until + WEEK)
        events = await asyncio.to_thread(read_events, path, start, end)
        with self.database.unit_of_work():
            self.database.connection.execute("DELETE FROM event_ledger WHERE first_at>=? AND first_at<?", (start, end))
            store.keep_events(ledger_entries(events))
            self.database.preferences.set(KEPT, end, "engine", now)
        return True
