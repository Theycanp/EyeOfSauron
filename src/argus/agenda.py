"""What comes next: releases, central banks, auctions and the reports of the giants.

The public calendar of wallstreetcn.com, in the owner's language and by his
clock. Its editors grade every line; what counts for the markets is kept. The
economic calendar is asked every two hours, the dates of company reports once a
day.

This is no news source. It brings no reports and nothing here becomes an event;
the good reading replaces the one before in ``preferences``, and while a
calendar cannot be read the last one stays.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .http_fetch import FetchError, fetch_url
from .market_watch import INDICES, lookup, price_text, signed_change
from .models import AgendaEntry, FeedFetchResult, SourceState

if TYPE_CHECKING:
    from .config import SourceConfig
    from .database import Database

PREFERENCE = "agenda"
CALENDAR, EARNINGS = "calendar", "earnings"
CALENDAR_HOST, EARNINGS_HOST = "api-one-wscn.awtmt.com", "api-ddc-wscn.awtmt.com"
# A restart asks every source again; this one has been asked recently enough.
CALENDAR_SECONDS = 3600
AHEAD_SECONDS = 8 * 86400
MAX_ENTRIES = 200
_KEEP_PAST = 86400
_DAY_ENTRY_SECONDS = 6 * 3600  # it stands at noon
JUST_BEGUN_SECONDS = 15 * 60  # the digest of eight o'clock must not miss a decision at eight
# The calendar speaks of days in Beijing.
_BEIJING = ZoneInfo("Asia/Shanghai")
# Prices of a day that is over say nothing about this evening.
_TODAY_SECONDS = 16 * 3600
_READ_RECENTLY = 6 * 3600
_FIGURES = 4

_ECONOMIES = frozenset({"美国", "中国", "中国香港", "欧元区", "日本", "英国", "德国"})
# Events are of every kind, from trade fairs to visits; these move prices.
_MARKET_EVENT = re.compile(
    r"拍卖.{0,40}国债|休市|提前收[市盘]|交易时[间代]|央行|美联储|FOMC|议息|货币政策|OPEC|欧佩克|财报|业绩|关税|出口管制|芯片法案|中央经济工作会议|政治局会议|"
    r"拨款|债务上限|国民经济运行|指数.{0,20}(?:生效|调整)|印花税|互联互通|港股通|MSCI", re.IGNORECASE)
_GIANT_EVENT = re.compile(r"英伟达|苹果(?!树|汁)|微软|谷歌|亚马逊|\bMeta\b|特斯拉|台积电|博通|腾讯|阿里巴巴", re.ASCII)
_NO_EVENT = re.compile(r"[静禁]默期|报道[：:]|有望|或首次")
_DECISION = re.compile(r"利率决[策议定]|政策利率|存款便利利率|议息会议|联邦基金|贷款市场报价利率")
_LEADING = re.compile(r"(?:CPI|PCE|非农)")
_PLACEHOLDERS = frozenset({"00:00", "12:02"})  # the day is known, the hour is not

# Companies whose reports move whole markets, and a few that speak for their industry.
_REPORTS = {
    **dict.fromkeys(("AAPL.US", "MSFT.US", "GOOGL.US", "GOOG.US", "AMZN.US", "META.US", "NVDA.US", "TSLA.US", "TSM.US", "AVGO.US", "00700.HK", "09988.HK"), 4),
    **dict.fromkeys(("JPM.US", "ASML.US", "AMD.US", "MU.US", "NFLX.US", "ORCL.US", "03690.HK", "01810.HK", "00005.HK", "00388.HK"), 3),
}


@dataclass(frozen=True, slots=True)
class Release:
    """What the reader sees as one thing: the lines of one minute, the companies of one evening."""

    at: int
    text: str
    weight: int
    session: str = ""


# --- reading ---------------------------------------------------------------------------

def _amount(row: Mapping[str, Any], name: str) -> str:
    value, unit = str(row.get(name) or "").strip(), str(row.get("unit") or "").strip()
    return "" if not value else f"{value}%" if unit == "%" else f"{value} {unit}".strip()


def _moment(at: int) -> tuple[int, str]:
    """When it happens, and ``day`` where only the date is known: such a line stands at noon."""
    local = datetime.fromtimestamp(at, _BEIJING)
    return (int(local.replace(hour=12, minute=0).timestamp()), "day") if f"{local:%H:%M}" in _PLACEHOLDERS else (at, "")


def _day_start(now: int) -> int:
    """The answer replaces the whole part, so it must hold all of today: holidays stand at midnight."""
    return int(datetime.fromtimestamp(now, _BEIJING).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def read_calendar(body: bytes) -> tuple[AgendaEntry, ...]:
    """Figures and events that count for the markets, by the grade the editors gave them."""
    rows = json.loads(body)["data"]["items"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("the economic calendar is empty")
    entries = []
    for place, row in enumerate(rows):
        grade, country, title = int(row["importance"]), str(row["country"]), " ".join(str(row["title"]).split()).rstrip("。")
        at, session = _moment(int(row["public_date"]))
        if row["calendar_type"] == "FD":
            if grade < 3 or (grade == 3 and country not in _ECONOMIES):
                continue
            weight = 5 if _DECISION.search(title) or (country == "美国" and _LEADING.search(title)) else grade
            measure = re.sub(r"\((?:亿|万)[^)]*\)$", "", title)  # the unit stands beside the figure
            entries.append(AgendaEntry(at, CALENDAR, f"{country}{measure}", country, measure, _amount(row, "forecast"), _amount(row, "previous"),
                                       weight, place - 1000 * weight, session))
        elif grade >= 3 and not _NO_EVENT.search(title) and (_MARKET_EVENT.search(title) or (grade >= 4 and _GIANT_EVENT.search(title))):
            text = title if len(title) <= 60 else f"{title[:59]}…"
            entries.append(AgendaEntry(at, CALENDAR, text, text, weight=5 if _DECISION.search(title) else grade, place=place, session=session))
    return tuple(entries)


# Before the market opens, after it closes, at the stated time, or on that day.
_SESSIONS = {"BMO": ("before", 21), "AMC": ("after", 5)}


def read_earnings(body: bytes) -> tuple[AgendaEntry, ...]:
    data = json.loads(body)["data"]
    entries: dict[tuple[str, str], AgendaEntry] = {}
    for row in (dict(zip(data["fields"], item, strict=True)) for item in data["items"]):
        weight = _REPORTS.get(str(row["code"]))
        if weight is None:
            continue
        name = " ".join(str(row["company_name"]).split())
        at, session = _moment(int(row["public_date"]))
        if session and row["earnings_call_time"] in _SESSIONS:
            session, hour = _SESSIONS[row["earnings_call_time"]]
            at = int(datetime.fromtimestamp(at, _BEIJING).replace(hour=hour).timestamp())
        entries.setdefault((name, f"{at // 86400}"), AgendaEntry(  # Alphabet has two shares and one report
            at, EARNINGS, f"{name}财报", name, weight=weight, place=len(entries) - 1000 * weight, session=session))
    return tuple(entries.values())


class AgendaCollector:
    def __init__(self, config: SourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self._opener = opener
        self._resolver = resolver

    def fetch(self, state: SourceState) -> FeedFetchResult:
        moment = datetime.now(UTC)
        now, today = int(moment.timestamp()), moment.astimezone(_BEIJING).date().isoformat()
        try:
            saved = json.loads(state.cursor or "{}")
        except ValueError:
            saved = {}
        cursor: dict[str, Any] = saved if isinstance(saved, dict) else {}
        agenda: dict[str, tuple[AgendaEntry, ...]] = {}
        failures: list[tuple[str, Exception]] = []
        asked = 0
        last_read = cursor.get("calendar_at")
        if not isinstance(last_read, int) or now - last_read >= CALENDAR_SECONDS:
            asked += 1
            try:
                agenda[CALENDAR] = read_calendar(self._get(
                    CALENDAR_HOST, f"apiv1/finance/macrodatas?start={_day_start(now)}&end={now + AHEAD_SECONDS}"))
                cursor["calendar_at"] = now
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                failures.append(("经济日历", exc))
        if cursor.get("earnings_on") != today:
            asked += 1
            try:
                agenda[EARNINGS] = tuple(entry for country in ("US", "HK") for entry in read_earnings(self._get(
                    EARNINGS_HOST, f"finance/report/list?country={country}&start={_day_start(now)}&end={now + AHEAD_SECONDS}&limit=300")))
                cursor["earnings_on"] = today
            except (FetchError, ValueError, KeyError, TypeError) as exc:
                failures.append(("财报日期", exc))
        if failures and len(failures) == asked:
            cause = failures[0][1]
            if isinstance(cause, FetchError):
                raise cause
            raise FetchError(f"agenda could not be read: {type(cause).__name__}") from cause
        return FeedFetchResult(
            (), None, None, not_modified=not agenda, cursor=json.dumps(cursor, sort_keys=True), agenda=agenda,
            warnings=tuple(f"{name}暂时读不到" for name, _ in failures))

    def _get(self, host: str, path: str) -> bytes:
        return fetch_url(
            f"https://{host}/{path}", (host,), limit=self.config.max_response_bytes, timeout=self.config.request_timeout_seconds,
            headers={"Accept": "application/json"}, opener=self._opener, resolver=self._resolver).body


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
    return [entry for entry in _load(database) if _ahead(entry, now) and entry.at < now + hours * 3600]


def _ahead(entry: AgendaEntry, since: int) -> bool:
    """Something of a whole day is told until its evening; what begins this very minute still counts."""
    return entry.at + (_DAY_ENTRY_SECONDS if entry.session == "day" else JUST_BEGUN_SECONDS) > since


def _figures(entry: AgendaEntry, *, first: bool) -> str:
    known = [f"{word} {value}" for word, value in (("预期", entry.forecast), ("前值", entry.previous if first or not entry.forecast else "")) if value]
    return " ".join(part for part in (entry.measure, "，".join(known)) if part)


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
            text = "、".join(names[:5]) + (f"等 {len(names)} 家公布财报" if len(names) > 5 else "公布财报")
        else:
            figures: list[str] = []
            for entry in lines:
                if told := _figures(entry, first=not figures):
                    figures.append(told)
            more = f" 等 {len(figures)} 项" if len(figures) > _FIGURES else ""
            text = lines[0].subject + (f"：{'；'.join(figures[:_FIGURES])}{more}" if figures else "")
        found.append(Release(at, text, max(entry.weight for entry in lines), lines[0].session))
    return sorted(found, key=lambda release: release.at)


def when(release: Release, since: int, zone: ZoneInfo) -> str:
    """The time as it is said at ``since``: 21:30, 凌晨 03:00, 明天 09:30, 周四 21:30."""
    local, start = datetime.fromtimestamp(release.at, zone), datetime.fromtimestamp(since, zone)
    days = (local.date() - start.date()).days
    weekday = f"周{'一二三四五六日'[local.weekday()]}"
    if release.session == "day":
        return "今天" if days <= 0 else "明天" if days == 1 else weekday
    day = "" if days == 0 else "凌晨" if days == 1 and local.hour < 6 and start.hour >= 12 else "明天" if days == 1 else weekday
    if release.session:
        return (day or "今天") + ("美股开盘前" if release.session == "before" else "美股收盘后")
    return f"{day} {local:%H:%M}".strip()


def _leading(found: Sequence[Release], limit: int) -> list[Release]:
    chosen = sorted(found, key=lambda release: (-release.weight, release.at))[:max(0, limit)]
    return sorted(chosen, key=lambda release: release.at)


def agenda_items(database: Database, since: int, until: int, zone: ZoneInfo, limit: int) -> list[tuple[str, str]]:
    """Time and text of what comes; with more than fits the weightiest, still in their order."""
    found = releases(entry for entry in _load(database) if _ahead(entry, since) and entry.at < until)
    return [(when(release, since, zone), release.text) for release in _leading(found, limit)]


def agenda_dates(database: Database, since: int, until: int, zone: ZoneInfo, limit: int) -> list[str]:
    """The same with dates, ``12-31 03:00 美联储公布会议纪要``, for a text that is read on another day."""
    found = releases(entry for entry in _load(database) if _ahead(entry, since) and entry.at < until)
    return [f"{datetime.fromtimestamp(release.at, zone):{'%m-%d %H:%M' if not release.session else '%m-%d'}} {release.text}" for release in _leading(found, limit)]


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
        "id": "market_agenda", "kind": "agenda", "publisher": "财经日历", "section": "数据、央行、拍卖与财报", "dedupe_scope": "market_agenda",
        "enabled": True, "poll_interval_seconds": 7200, "request_timeout_seconds": 15, "request_attempts": 1, "retry_base_seconds": 30,
        "max_response_bytes": 1048576, "region": "GLOBAL", "source_tier": "secondary", "default_importance": 3, "settings": {},
    }


__all__ = [
    "AgendaCollector", "AgendaEntry", "Release", "agenda_items", "agenda_lines", "agenda_source", "market_line", "read_calendar", "read_earnings",
    "releases", "save_agenda", "upcoming", "when"]
