"""What comes next: releases, central banks and the reports of the largest companies.

Two public calendars without a key. The economic calendar is one weekly file,
asked about every two hours (it answers 429 to anybody more eager) and only for
what changed. The earnings calendar has one page a day; a week of them is read
once a day.

This is no news source. It brings no reports and nothing here becomes an event;
the good reading replaces the one before in ``preferences``, and while a
calendar cannot be read the last one stays.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .agenda_names import figure, name_company, name_release, spaced
from .http_fetch import FetchError, fetch_url
from .market_watch import INDICES, lookup, price_text, signed_change
from .models import AgendaEntry, FeedFetchResult, SourceState

if TYPE_CHECKING:
    from .config import SourceConfig
    from .database import Database

PREFERENCE = "agenda"
CALENDAR, EARNINGS = "calendar", "earnings"
CALENDAR_HOST, EARNINGS_HOST = "nfs.faireconomy.media", "api.nasdaq.com"
# A restart asks every source again; this one has been asked recently enough.
CALENDAR_SECONDS = 3600
EARNINGS_DAYS = 8
LARGE_COMPANY, GIANT_COMPANY = 300e9, 1e12
MAX_ENTRIES = 200
_KEEP_PAST = 86400
_NEW_YORK = ZoneInfo("America/New_York")
# Prices of a day that is over say nothing about this evening.
_TODAY_SECONDS = 16 * 3600
_READ_RECENTLY = 6 * 3600

_FOLLOWED = frozenset({"USD", "EUR", "GBP", "JPY", "CNY"})
_DECISION = re.compile(
    r"Federal Funds Rate|FOMC Statement|Main Refinancing Rate|Monetary Policy (?:Statement|Summary)|BOJ Policy Rate|Official Bank Rate|"
    r"Loan Prime Rate|(?:Official )?Cash Rate|Overnight Rate|SNB (?:Policy Rate|Monetary Policy Assessment)|(?:RBA|BOC|RBNZ) Rate Statement")
_ALWAYS_US = re.compile(
    r"(?:Core )?CPI [my]/[my]|(?:Core )?PCE Price Index [my]/[my]|Non-Farm Employment Change|Unemployment Rate|Average Hourly Earnings m/m|"
    r"(?:Advance|Prelim|Final) GDP q/q|FOMC (?!Member).*")
_LEADING_US = re.compile(r"(?:Core )?(?:CPI|PCE)|Non-Farm|Unemployment Rate|Average Hourly")


@dataclass(frozen=True, slots=True)
class Release:
    """What the reader sees as one thing: the lines of one minute, the companies of one evening."""

    at: int
    text: str
    weight: int
    session: str = ""


# --- reading ---------------------------------------------------------------------------

def _weight(currency: str, title: str) -> int:
    if _DECISION.search(title):
        return 5 if currency in _FOLLOWED else 3
    if currency == "USD" and _LEADING_US.match(title):
        return 5
    return 4 if "GDP" in title or "FOMC" in title or "Fed Chair" in title else 3


def read_calendar(body: bytes) -> tuple[AgendaEntry, ...]:
    """High impact for the five large currencies, every decision on rates, and the American figures that move everything."""
    rows = json.loads(body)
    if not isinstance(rows, list) or not rows:
        raise ValueError("the economic calendar is empty")
    entries = []
    for row in rows:
        currency, title, impact = str(row["country"]), " ".join(str(row["title"]).split()), str(row["impact"])
        if not (impact == "High" and currency in _FOLLOWED or impact != "Holiday" and _DECISION.search(title)
                or currency == "USD" and _ALWAYS_US.fullmatch(title)):
            continue
        name = name_release(currency, title)
        entries.append(AgendaEntry(
            int(datetime.fromisoformat(str(row["date"])).timestamp()), CALENDAR, name.title, name.subject, name.measure,
            figure(str(row.get("forecast") or "")), figure(str(row.get("previous") or "")), _weight(currency, title), name.place))
    return tuple(entries)


def _amount(value: Any) -> float:
    digits = re.sub(r"[$,\s]", "", str(value or ""))
    return float(digits) if re.fullmatch(r"\d+(?:\.\d+)?", digits) else 0.0


# When the day of a report is known but not its side: sorted behind the close, where most large companies report.
_SESSIONS = {"time-pre-market": ("before", time(8, 0)), "time-after-hours": ("after", time(16, 5))}


def read_earnings(body: bytes, day: date) -> tuple[AgendaEntry, ...]:
    data = json.loads(body)["data"]
    entries: dict[str, AgendaEntry] = {}
    for row in data["rows"] or ():
        value = _amount(row.get("marketCap"))
        if value <= LARGE_COMPANY:
            continue
        name = name_company(str(row["symbol"]), str(row["name"]))
        session, clock = _SESSIONS.get(str(row.get("time")), ("unknown", time(16, 5)))
        entries.setdefault(name, AgendaEntry(  # Alphabet has two shares and one report
            int(datetime.combine(day, clock, _NEW_YORK).timestamp()), EARNINGS, spaced(name, "财报"), name,
            weight=4 if value >= GIANT_COMPANY else 3, place=len(entries), session=session))
    return tuple(entries.values())


class AgendaCollector:
    def __init__(self, config: SourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self._opener = opener
        self._resolver = resolver

    def fetch(self, state: SourceState) -> FeedFetchResult:
        moment = datetime.now(UTC)
        now, today = int(moment.timestamp()), moment.astimezone(_NEW_YORK).date()
        try:
            saved = json.loads(state.cursor or "{}")
        except ValueError:
            saved = {}
        cursor: dict[str, Any] = saved if isinstance(saved, dict) else {}
        etag, last_modified = state.etag, state.last_modified
        agenda: dict[str, tuple[AgendaEntry, ...]] = {}
        failures: list[tuple[str, Exception]] = []
        asked = 0
        last_read = cursor.get("calendar_at")
        if not isinstance(last_read, int) or now - last_read >= CALENDAR_SECONDS:
            asked += 1
            try:
                headers = {name: value for name, value in (("If-None-Match", etag), ("If-Modified-Since", last_modified)) if value}
                answer = self._get(CALENDAR_HOST, "ff_calendar_thisweek.json", headers)
                if answer.status != 304:
                    agenda[CALENDAR] = read_calendar(answer.body)
                    etag, last_modified = answer.headers.get("ETag"), answer.headers.get("Last-Modified")
                cursor["calendar_at"] = now
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                failures.append(("经济日历", exc))
        if cursor.get("earnings_on") != today.isoformat():
            asked += 1
            try:
                agenda[EARNINGS] = self._earnings(today)
                cursor["earnings_on"] = today.isoformat()
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                failures.append(("财报日期", exc))
        if failures and len(failures) == asked:
            cause = failures[0][1]
            if isinstance(cause, FetchError):
                raise cause
            raise FetchError(f"agenda could not be read: {type(cause).__name__}") from cause
        return FeedFetchResult(
            (), etag, last_modified, not_modified=not agenda, cursor=json.dumps(cursor, sort_keys=True), agenda=agenda,
            warnings=tuple(f"{name}暂时读不到" for name, _ in failures))

    def _get(self, host: str, path: str, headers: Mapping[str, str]) -> Any:
        return fetch_url(
            f"https://{host}/{path}", (host,), limit=self.config.max_response_bytes, timeout=self.config.request_timeout_seconds,
            headers={"Accept": "application/json", **headers}, opener=self._opener, resolver=self._resolver)

    def _earnings(self, today: date) -> tuple[AgendaEntry, ...]:
        """All days or none: a week with a hole in it would hide a report."""
        entries: list[AgendaEntry] = []
        for day in (today + timedelta(days=offset) for offset in range(EARNINGS_DAYS)):
            if day.weekday() < 5:
                entries += read_earnings(self._get(EARNINGS_HOST, f"api/calendar/earnings?date={day}", {}).body, day)
        return tuple(entries)


# --- keeping ---------------------------------------------------------------------------

def save_agenda(database: Database, parts: Mapping[str, Sequence[AgendaEntry]], now: int) -> None:
    """Replace the parts that were read; a calendar that did not answer keeps its last entries."""
    entries = [entry for entry in _load(database) if entry.part not in parts]
    entries += [entry for part in parts.values() for entry in part]
    kept = sorted((entry for entry in entries if entry.at >= now - _KEEP_PAST), key=_order)[:MAX_ENTRIES]
    database.preferences.set(PREFERENCE, [asdict(entry) for entry in kept], "engine", now)


def _order(entry: AgendaEntry) -> tuple[int, str, int]:
    return entry.at, entry.part, entry.place


def _load(database: Database) -> list[AgendaEntry]:
    saved = database.preferences.get(PREFERENCE)
    names = {item.name for item in fields(AgendaEntry)}
    entries = []
    for row in saved if isinstance(saved, list) else ():
        try:
            entries.append(AgendaEntry(**{name: value for name, value in row.items() if name in names}))
        except (AttributeError, TypeError):
            continue  # written by another version; the next reading replaces it
    return entries


# --- telling ---------------------------------------------------------------------------

def upcoming(database: Database, now: int, hours: int) -> list[AgendaEntry]:
    """Single entries of the next hours in their order."""
    return [entry for entry in _load(database) if now <= entry.at < now + hours * 3600]


def _figures(entry: AgendaEntry, *, first: bool) -> str:
    known = [f"{word} {value}" for word, value in (("预期", entry.forecast), ("前值", entry.previous if first or not entry.forecast else "")) if value]
    return spaced(entry.measure, "，".join(known)) if known else ""


def releases(entries: Iterable[AgendaEntry]) -> list[Release]:
    """Lines of one release told as one, with the figures the market expects."""
    groups: dict[tuple[int, str, str], list[AgendaEntry]] = {}
    for entry in entries:
        groups.setdefault((entry.at, entry.part, entry.session if entry.part == EARNINGS else entry.subject), []).append(entry)
    found = []
    for (at, part, _), lines in groups.items():
        lines.sort(key=lambda entry: entry.place)
        if part == EARNINGS:
            names = [entry.subject for entry in lines]
            text = spaced("、".join(names[:5]), f"等 {len(names)} 家公布财报" if len(names) > 5 else "公布财报")
        else:
            figures: list[str] = []
            for entry in lines:
                if told := _figures(entry, first=not figures):
                    figures.append(told)
            text = lines[0].subject + (f"：{'；'.join(figures)}" if figures else "")
        found.append(Release(at, text, max(entry.weight for entry in lines), lines[0].session))
    return sorted(found, key=lambda release: release.at)


def when(release: Release, since: int, zone: ZoneInfo) -> str:
    """The time as it is said at ``since``: 21:30, 凌晨 03:00, 明天 09:30, 周四 21:30."""
    local, start = datetime.fromtimestamp(release.at, zone), datetime.fromtimestamp(since, zone)
    if release.session == "unknown":
        # Only the trading day is known. New York's day is an evening in Beijing.
        local = datetime.combine(datetime.fromtimestamp(release.at, _NEW_YORK).date(), time(21, 30), zone)
    days = (local.date() - start.date()).days
    weekday = f"周{'一二三四五六日'[local.weekday()]}"
    if release.session == "unknown":
        return "今晚" if days <= 0 else "明晚" if days == 1 else f"{weekday}晚"
    day = "" if days == 0 else "凌晨" if days == 1 and local.hour < 6 and start.hour >= 12 else "明天" if days == 1 else weekday
    if release.session:
        return (day or "今天") + ("美股开盘前" if release.session == "before" else "美股收盘后")
    return f"{day} {local:%H:%M}".strip()


def _leading(found: Sequence[Release], limit: int) -> list[Release]:
    chosen = sorted(found, key=lambda release: (-release.weight, release.at))[:max(0, limit)]
    return sorted(chosen, key=lambda release: release.at)


def agenda_items(database: Database, since: int, until: int, zone: ZoneInfo, limit: int) -> list[tuple[str, str]]:
    """Time and text of what comes; with more than fits the weightiest, still in their order."""
    found = releases(entry for entry in _load(database) if since <= entry.at < until)
    return [(when(release, since, zone), release.text) for release in _leading(found, limit)]


def agenda_lines(database: Database, since: int, until: int, zone: ZoneInfo, limit: int = 8) -> list[str]:
    """``20:30 美国 CPI：同比预期 3.4%，前值 3.6%；核心同比预期 3.1%`` and the like, for the evening digest."""
    return [f"{clock} {text}" for clock, text in agenda_items(database, since, until, zone, limit)]


_MARKET_LINE: tuple[str, ...] = ("r_hkHSI", "r_hkHSTECH", "sh000300", "US10Y", "whUSDCNY")


def market_line(database: Database, now: int) -> str:
    """How this day ended, in one line; empty on a day without trading here."""
    prices = {str(row["symbol"]): row for row in database.markets.latest()}
    today = [row for code in _MARKET_LINE if (row := prices.get(code)) is not None
             and now - int(row["fetched_at"]) < _READ_RECENTLY and now - int(row["quoted_at"]) < _TODAY_SECONDS]
    if not any(lookup(str(row["symbol"])).group == INDICES for row in today):
        return ""
    parts: list[str] = []
    for row in today:
        code, price = str(row["symbol"]), float(row["price"])
        change = f"（{signed_change(code, float(row['change_percent']))}）" if lookup(code).group == INDICES else ""
        parts.append(f"{row['name']} {price_text(code, price)}{change}")
    return " · ".join(parts).replace("） ·", "）·")  # the full-width bracket brings its own space


# --- configuration ---------------------------------------------------------------------

def agenda_source() -> dict[str, Any]:
    """The source as a rollout adds it. One attempt: the calendar refuses a second one."""
    return {
        "id": "market_agenda", "kind": "agenda", "publisher": "财经日历", "section": "数据、央行与财报", "dedupe_scope": "market_agenda",
        "enabled": True, "poll_interval_seconds": 7200, "request_timeout_seconds": 15, "request_attempts": 1, "retry_base_seconds": 30,
        "max_response_bytes": 1048576, "region": "GLOBAL", "source_tier": "secondary", "default_importance": 3, "settings": {},
    }


__all__ = [
    "AgendaCollector", "AgendaEntry", "Release", "agenda_items", "agenda_lines", "agenda_source", "market_line", "read_calendar", "read_earnings",
    "releases", "save_agenda", "upcoming", "when"]
