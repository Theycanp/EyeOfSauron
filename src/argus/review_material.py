"""What a week or a month brought, as material for a look back.

Reads with a connection of its own, so that it can run beside the service: a
month is thousands of events and tens of thousands of headlines. Nothing here
asks a model or writes.
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .event_identity import identify_semantic_event
from .event_similarity import CorpusWeights, ReportVector, report_similarity, vectorize
from .news_text import extract_features
from .sqlite_reviews import LedgerEntry

DAY, WEEK = 86400, 7 * 86400
# Events below this never mattered to a look back; the ledger keeps the same ones.
FLOOR = 40.0
SAME_STORY = 0.55
KEPT_HEADLINES = 6
TERM_REPORTS = 5
TREND_WEEKS = 13
# Which weeks a week number means: from Monday in Shanghai, wherever the server stands.
_MONDAY = int(datetime(2026, 1, 5, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp())


@dataclass(frozen=True, slots=True)
class Happening:
    """One event with everything a writer may cite of it."""

    event_key: str
    title: str
    headline: str
    summary: str
    first_at: int
    last_at: int
    score: float
    importance: int
    publishers: int
    printed: bool
    # (when, publisher, headline), oldest first
    reports: tuple[tuple[int, str, str], ...]

    @property
    def text(self) -> str:
        return " ".join((self.title, self.headline, *(title for _, _, title in self.reports[:3]))).casefold()


@dataclass(frozen=True, slots=True)
class Trend:
    """How often a subject was written about, in reports per thousand and week, oldest first."""

    term: str
    weekly: tuple[float, ...]
    headlines: tuple[str, ...]


def week_of(moment: int) -> int:
    return (moment - _MONDAY) // WEEK


def week_start(week: int) -> int:
    return _MONDAY + week * WEEK


def _open(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
    connection.row_factory = sqlite3.Row
    return connection


def read_events(path: Path, start: int, end: int, *, floor: float = FLOOR, until: int | None = None) -> list[Happening]:
    """Events that began in this time and weighed something, the oldest first. The weight is what
    the push policy gave, or else that of the strongest report. An event without reports was joined with another.
    Reports after ``until`` are left out: a week is not told with what came on Monday."""
    with closing(_open(path)) as connection:
        rows = connection.execute(
            "SELECT e.id,e.event_key,e.title,e.summary,e.first_seen_at,e.last_seen_at,e.independent_source_count AS publishers,"
            "COALESCE(j.headline_zh,'') AS headline,COALESCE(j.importance,0) AS importance,"
            "COALESCE(a.score,(SELECT MAX(o.salience) FROM event_reports r JOIN observations o ON o.id=r.observation_id WHERE r.event_id=e.id),0) AS weight,"
            "EXISTS(SELECT 1 FROM digest_items i JOIN digests d ON d.id=i.digest_id WHERE d.status='published' AND i.cluster_key=e.event_key) AS printed "
            "FROM events e LEFT JOIN event_attention a ON a.event_id=e.id LEFT JOIN event_judgements j ON j.event_id=e.id "
            "WHERE e.first_seen_at>=? AND e.first_seen_at<?", (start, end)).fetchall()
        weighty = [row for row in rows if float(row["weight"]) >= floor]
        reports: dict[int, list[tuple[int, str, str]]] = defaultdict(list)
        for first in range(0, len(weighty), 500):
            ids = [int(row["id"]) for row in weighty[first:first + 500]]
            for row in connection.execute(
                    "SELECT r.event_id,o.published_at,o.publisher,r.title FROM event_reports r JOIN observations o ON o.id=r.observation_id "
                    f"WHERE r.event_id IN ({','.join('?' * len(ids))}) AND o.published_at<? ORDER BY o.published_at,o.id", (*ids, until or 2**62)):
                reports[int(row["event_id"])].append((int(row["published_at"]), str(row["publisher"]), str(row["title"])))
    return sorted((Happening(
        str(row["event_key"]), str(row["title"]), str(row["headline"]), str(row["summary"])[:300], int(row["first_seen_at"]), int(row["last_seen_at"]),
        float(row["weight"]), int(row["importance"]), int(row["publishers"]), bool(row["printed"]), tuple(reports[int(row["id"])]))
        for row in weighty if int(row["id"]) in reports),
        key=lambda item: (item.first_at, item.event_key))


def join_stories(events: Sequence[Happening]) -> list[Happening]:
    """One entry for each story: what was split into several events on its way in is read together."""
    weights = CorpusWeights.from_titles([item.title for item in events])
    kept: list[tuple[Happening, ReportVector]] = []
    joined: dict[str, list[Happening]] = defaultdict(list)
    for item in sorted(events, key=lambda event: (-event.score, event.first_at, event.event_key)):
        vector = vectorize(item.title, item.summary, weights)
        same = next((other for other, known in kept if abs(other.first_at - item.first_at) <= 3 * DAY
                     and (other.title.casefold() == item.title.casefold() or report_similarity(known, vector) >= SAME_STORY)), None)
        if same is None:
            kept.append((item, vector))
        else:
            joined[same.event_key].append(item)
    stories = []
    for item, _ in kept:
        parts = [item, *joined[item.event_key]]
        reports = tuple(sorted(dict.fromkeys(report for part in parts for report in part.reports)))
        stories.append(replace(
            item, reports=reports, printed=any(part.printed for part in parts), headline=next((part.headline for part in parts if part.headline), ""),
            first_at=min(part.first_at for part in parts), last_at=max(part.last_at for part in parts),
            publishers=max(item.publishers, len({publisher for _, publisher, _ in reports}))))
    return sorted(stories, key=lambda event: (event.first_at, event.event_key))


def spread(events: Sequence[Happening], limit: int, zone: ZoneInfo) -> list[Happening]:
    """The weightiest of every day, so that a loud week does not hide a quiet one."""
    days: dict[object, list[Happening]] = defaultdict(list)
    for item in events:
        days[datetime.fromtimestamp(item.first_at, zone).date()].append(item)
    share = max(4, limit // max(1, len(days)))
    chosen = [item for day in days.values() for item in sorted(day, key=lambda event: -event.score)[:share]]
    return sorted(chosen, key=lambda event: (event.first_at, event.event_key))[:max(limit, share)]


def rate_decisions(events: Sequence[Happening], zone: ZoneInfo, limit: int = 16) -> list[str]:
    """What the central banks really did, in the headlines that say so: ``12-10 …；…``.

    A story holds many headlines that only mention a bank, so each headline is asked for itself;
    one bank's headlines of three days are one decision, and one newsroom alone is none.
    """
    named: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for at, publisher, title in sorted({report for item in events for report in item.reports}):
        identity = identify_semantic_event(title)
        if identity is not None and identity.relation_hint == "corroborates" and identity.action != "announcement":
            named[identity.entity].append((at, publisher, title))
    decisions = []
    for reports in named.values():
        groups: list[list[tuple[int, str, str]]] = []
        for report in reports:
            if groups and report[0] - groups[-1][0][0] <= 3 * DAY:
                groups[-1].append(report)
            else:
                groups.append([report])
        decisions += [group for group in groups if len({publisher for _, publisher, _ in group}) >= 2]
    return [f"{datetime.fromtimestamp(group[0][0], zone):%m-%d} " + "；".join(dict.fromkeys(title[:130] for _, _, title in sample(group, 3)))
            for group in sorted(decisions)[-limit:]]


def latest_news(path: Path, start: int, end: int, zone: ZoneInfo, limit: int = 20) -> list[str]:
    """The weightiest reports of this time, by their Chinese headline where there is one, also about events that began earlier."""
    with closing(_open(path)) as connection:
        rows = connection.execute(
            "SELECT MAX(o.published_at) AS at,COALESCE(NULLIF(j.headline_zh,''),(SELECT r2.title FROM event_reports r2 WHERE r2.event_id=e.id ORDER BY r2.published_at DESC LIMIT 1)) "
            "AS headline FROM event_reports r JOIN observations o ON o.id=r.observation_id JOIN events e ON e.id=r.event_id "
            "LEFT JOIN event_judgements j ON j.event_id=e.id LEFT JOIN event_attention a ON a.event_id=e.id "
            "WHERE o.published_at>=? AND o.published_at<=? GROUP BY e.id ORDER BY COALESCE(j.importance,0) DESC,COALESCE(a.score,MAX(o.salience),0) DESC,e.id LIMIT ?",
            (start, end, limit)).fetchall()
    return [f"{datetime.fromtimestamp(int(row['at']), zone):%m-%d} {row['headline'][:130]}" for row in sorted(rows, key=lambda row: int(row["at"]))]


def sample(reports: Sequence[tuple[int, str, str]], count: int) -> tuple[tuple[int, str, str], ...]:
    """The first, the last and some between."""
    if len(reports) <= count:
        return tuple(reports)
    places = sorted({round(step * (len(reports) - 1) / (count - 1)) for step in range(count)}) if count > 1 else [len(reports) - 1]
    return tuple(reports[place] for place in places)


def ledger_entries(events: Iterable[Happening]) -> list[LedgerEntry]:
    return [LedgerEntry(item.event_key, item.title[:300], item.headline, item.summary[:200], item.importance, item.score, item.publishers, item.first_at, item.last_at,
                        tuple((at, publisher, title[:160]) for at, publisher, title in sample(item.reports, KEPT_HEADLINES if item.score >= 60 else 2)))
            for item in events]


# --- how much is written about what ------------------------------------------------------

def _headlines(path: Path, start: int, end: int) -> list[tuple[int, str]]:
    with closing(_open(path)) as connection:
        return [(int(row[0]), str(row[1])) for row in connection.execute(
            "SELECT published_at,title FROM observations WHERE published_at>=? AND published_at<? AND source_tier='secondary' ORDER BY published_at", (start, end))]


def _terms(title: str) -> set[str]:
    return {term for term in extract_features(title).tokens if len(term) > 2 and not term.isdigit()}


def count_week(path: Path, week: int) -> tuple[int, dict[str, int]]:
    """Reports of one week, and in how many of them each term stands."""
    rows = _headlines(path, week_start(week), week_start(week + 1))
    counted: Counter[str] = Counter()
    for _, title in rows:
        counted.update(_terms(title))
    return len(rows), {term: count for term, count in counted.items() if count >= TERM_REPORTS}


def find_trends(path: Path, weeks: Mapping[int, Mapping[str, int]], start: int, end: int, zone: ZoneInfo, *, rising: int = 22, falling: int = 12,
                ) -> tuple[list[Trend], list[Trend]]:
    """Subjects written about clearly more, and clearly less, than in the weeks before."""
    order = sorted(week for week, terms in weeks.items() if terms.get("", 0) >= 200)
    recent = [week for week in order if week_start(week) < end and week_start(week + 1) > start]
    before = [week for week in order if week not in recent]
    if not recent or len(before) < 3:
        return [], []
    rates = {term: tuple(round(1000 * weeks[week].get(term, 0) / weeks[week][""], 1) for week in order)
             for term in {term for week in order for term in weeks[week] if term}}
    split = len(before)
    scored = []
    for term, rate in rates.items():
        old, new = sum(rate[:split]) / split, sum(rate[split:]) / len(recent)
        scored.append(((new - old) / math.sqrt(old + 0.5), term))
    scored.sort()
    up, down = [term for value, term in scored[::-1][:rising] if value > 0.8], [term for value, term in scored[:falling] if value < -0.8]
    examples: dict[str, list[str]] = defaultdict(list)
    wanted = {*up, *down}
    for at, title in _headlines(path, start, end):
        for term in _terms(title) & wanted:
            examples[term].append(f"{datetime.fromtimestamp(at, zone):%m-%d} {title[:110]}")

    def trend(term: str) -> Trend:
        lines = examples[term]
        return Trend(term, rates[term], tuple(lines[::max(1, len(lines) // 4)][:4]))

    return [trend(term) for term in up if examples[term]], [trend(term) for term in down]
