"""What ingest thinks about items and sources, without any SQL.

Three questions are answered here: is a listed item new, does a changed
headline say something new, and has a source fallen silent. The last part puts
the findings into the owner's words.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo


HOUR, DAY = 3600, 86400
READER_ZONE = ZoneInfo("Asia/Shanghai")

# --- items ---------------------------------------------------------------------
# Editions of one page: the time of the last edit, or a counter at the BBC.
_EDITION = re.compile(r"#(?:\d{4}-\d{2}-\d{2}T[\d:.+Z-]+|\d{9,13})$")
_BBC_EDITION = re.compile(r"^(https?://www\.bbc\.(?:co\.uk|com)/[^#]+)#\d+$")


def item_identity(external_id: str) -> str:
    """One item, however its address is written.

    The Bank of Japan lists a page first as http, later as https; gov.uk adds the
    time of the last edit to the address and the BBC counts its editions there.
    None of that makes a second item.
    """
    value = _BBC_EDITION.sub(r"\1", _EDITION.sub("", external_id.strip()))
    return f"https://{value[7:]}" if value.startswith("http://") else value


def address_and_title(address: str, title: str) -> str:
    """Identity of an entry whose feed names neither an identifier nor a page of its own."""
    return hashlib.sha256("\x1f".join((address.strip(), " ".join(title.casefold().split()))).encode("utf-8")).hexdigest()


_WORD = re.compile(r"[^\W\d_]+|\d+(?:[.,]\d+)*")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
# Marks a newsroom puts in front of a running story; they carry no news.
_RUNNING = re.compile(r"^(?:(?:live updates?|live|updated?(?: \d+)?|watch|breaking(?: news)?|快讯|更新|滚动)\s*[:：|·-]\s*)+", re.IGNORECASE)


def headline_words(title: str) -> tuple[str, ...]:
    """Comparable parts of a headline: words, numbers, and pairs of characters
    for scripts that are written without spaces."""
    text = _RUNNING.sub("", unicodedata.normalize("NFKC", title).casefold())
    words: list[str] = []
    for word in _WORD.findall(text):
        if _CJK.search(word) and len(word) > 1:
            words.extend(word[index:index + 2] for index in range(len(word) - 1))
        else:
            words.append(word)
    return tuple(words)


def _numbers(words: Iterable[str]) -> list[float]:
    found = []
    for word in words:
        if word[0].isdigit():
            try:
                found.append(float(word.replace(",", "")))
            except ValueError:
                continue
    return sorted(found)


def says_something_else(before: str, after: str) -> bool:
    """Whether a changed headline reports another fact.

    Newsrooms polish headlines all day; that is not news. Other figures are ("at
    least 5 dead" became "at least 120 dead", M 6.4 became M 7.7), and so is a
    headline that keeps less than half of its words.
    """
    old, new = headline_words(before), headline_words(after)
    if old == new:
        return False
    old_numbers, new_numbers = _numbers(old), _numbers(new)
    if old_numbers and new_numbers and old_numbers != new_numbers:
        magnitude = re.search(r"\bM ?\d", after) is not None
        close = len(old_numbers) == len(new_numbers) and all(
            min(left, right) >= 0.8 * max(left, right) for left, right in zip(old_numbers, new_numbers))
        if magnitude or not close:
            return True
    kept, longest = len(set(old) & set(new)), max(len(set(old)), len(set(new)))
    return longest >= 3 and kept * 2 < longest


# --- rhythm --------------------------------------------------------------------
QUIET_REVIEW_SECONDS = 6 * HOUR
_AWAY = 3 * HOUR


def away_periods(times: Sequence[int]) -> list[tuple[int, int]]:
    """Times without news from anybody: this server was off or had no network."""
    return [(left, right) for left, right in zip(times, times[1:]) if right - left > _AWAY]


def _attended(start: int, end: int, away: Sequence[tuple[int, int]]) -> int:
    return end - start - sum(max(0, min(end, right) - max(start, left)) for left, right in away)


@dataclass(frozen=True, slots=True)
class Silence:
    seconds: int
    usual: int
    limit: int

    @property
    def unusual(self) -> bool:
        return self.seconds > self.limit


def judge_silence(arrivals: Sequence[int], now: int, away: Sequence[tuple[int, int]]) -> Silence | None:
    """Compare the present silence with the longest one this source is known for.

    Three times its longest pause, at least a day: weekends, holidays and slow
    ministries are in the history and need no list of exceptions. A source with
    a short or thin history is not judged.
    """
    if len(arrivals) < 10:
        return None
    span = arrivals[-1] - arrivals[0]
    busy = len(arrivals) >= 40
    if span < (3 * DAY if busy else 14 * DAY):
        return None
    usual = max(_attended(left, right, away) for left, right in zip(arrivals, arrivals[1:]))
    # A young busy source may not have shown its weekend yet.
    limit = max(DAY if span >= 14 * DAY else 4 * DAY, 3 * usual)
    return Silence(_attended(arrivals[-1], now, away), usual, min(limit, 60 * DAY))


def judge_board(changed_at: int, longest: int, now: int) -> Silence:
    """A hot list is alive as long as its entries move."""
    return Silence(now - changed_at, longest, min(3 * DAY, max(12 * HOUR, 3 * longest)))


# --- the owner's words ------------------------------------------------------------
# How long a source may be away before it is worth a message. Others cover a
# news source meanwhile; nobody else watches this server.
REPORT_AFTER = {"host": 0, "imap": HOUR, "market": HOUR, "agenda": 2 * DAY}
REPORT_NEWS_AFTER = 6 * HOUR
# Nothing is missed while the calendar of coming releases stands still: the
# console says so after two days, the phone never does.
CONSOLE_ONLY = frozenset({"agenda"})


def report_after(kind: str) -> int:
    return REPORT_AFTER.get(kind, REPORT_NEWS_AFTER)


def clock(epoch: int) -> str:
    moment = datetime.fromtimestamp(epoch, READER_ZONE)
    return f"{moment.month}月{moment.day}日 {moment:%H:%M}"


def duration(seconds: int) -> str:
    minutes = max(1, seconds // 60)
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} 小时" + (f" {minutes} 分" if minutes and hours < 24 else "")
    return f"{hours // 24} 天"


def failure_reason(kind: str, error: str) -> str:
    status = re.search(r"(?:^http_|HTTP )(\d{3})", kind) or re.search(r"HTTP (\d{3})", error)
    if status:
        code = int(status[1])
        if code in {401, 403, 406, 451}:
            return f"网站拒绝访问（{code}）"
        if code in {404, 410}:
            return f"网址已失效（{code}）"
        if code == 429:
            return "网站嫌访问太频繁（429）"
        return f"对方服务器出错（{code}）" if code >= 500 else f"网站没有给出内容（{code}）"
    if kind == "dns" or "resolution" in error:
        return "查不到网站地址"
    if kind == "timed_out" or "timed out" in error or "TimeoutError" in error:
        return "网站没有回应"
    if kind == "offline":
        return "本机没有网络"
    if kind == "connection" or "request failed" in error:
        return "连不上网站"
    if kind == "stale" or "stale" in error:
        return "网站能打开，但内容早就不更新了"
    if kind == "size_limit":
        return "内容过大"
    return "网页格式变了，读不出内容"


def list_names(names: Sequence[str], *, limit: int = 8) -> str:
    return "、".join(names[:limit]) + (f" 等 {len(names)} 个" if len(names) > limit else "")
