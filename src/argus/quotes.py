"""Reads the prices everybody watches, without any key.

Three public services, each able to fail alone:

- Tencent's quote service answers one plain request with all indices, shares,
  exchange rates and commodities. (Its VIX and dollar index stand still, so
  neither is asked for there.)
- The quote service behind CNBC's own pages has the yields of government bonds,
  VIX and the dollar index.
- Bitcoin comes from the public statistics of the Coinbase exchange.

Sina answers 403 and Stooq's robots.txt excludes readers, so neither is asked.

The latest prices are kept for display whatever they do. Which move is news is
decided in ``market_moves.py`` with the thresholds of ``market_watch.py``.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .http_fetch import FetchError, fetch_url
from .market_moves import attributes, gather, load_memory, priority, summary, title
from .market_watch import DEFAULT_WATCH, Instrument, Reading, is_coin, is_plausible, is_yield, market_of, parse_watch, quote_group, quote_text
from .models import FeedFetchResult, Observation, Quote, SourceState

if TYPE_CHECKING:
    from .config import SourceConfig

__all__ = ["DEFAULT_WATCH", "QuoteCollector", "QuoteError", "market_of", "parse_watch", "quote_group", "quote_text", "read_bond", "read_quote"]

QUOTE_HOST, BOND_HOST, COIN_HOST = "qt.gtimg.cn", "quote.cnbc.com", "api.exchange.coinbase.com"
_BOND_PATH = "quote-html-webservice/restQuote/symbolType/symbol?symbols={}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
_NEW_YORK = ZoneInfo("America/New_York")
_ANSWER = re.compile(r'v_([A-Za-z0-9_.]+)="([^"]*)"')
_Prices = dict[str, tuple[float, float, int]]
# What a malformed or missing answer raises while it is taken apart.
_UNREADABLE = (ValueError, IndexError, KeyError, TypeError, AttributeError)


class QuoteError(FetchError):
    pass


def _moment(value: str, zone: str) -> int:
    for pattern in ("%Y%m%d%H%M%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return int(datetime.strptime(value.strip(), pattern).replace(tzinfo=ZoneInfo(zone)).timestamp())
        except ValueError:
            continue
    raise ValueError("quote carries no time")


def _usable(price: float, reference: float, at: int) -> tuple[float, float, int]:
    if not (math.isfinite(price) and math.isfinite(reference) and price > 0 and reference > 0):
        raise ValueError("quote has no usable price")
    return price, reference, at


def read_quote(code: str, body: str) -> tuple[float, float, int]:
    """Price, reference price and time from one answer of Tencent; each market has its own layout."""
    if code.startswith("hf_"):
        field = body.split(",")
        return _usable(float(field[0]), float(field[7]), _moment(f"{field[12]} {field[6]}", "Asia/Shanghai"))
    field = body.split("~")
    price = float(field[3])
    if code.startswith("gz"):
        return _usable(price, price - float(field[4]), _moment(field[2], "Asia/Shanghai"))
    if code.startswith("wh"):
        return _usable(price, float(field[6]), _moment(field[5], "Asia/Shanghai"))
    return _usable(price, float(field[4]), _moment(field[30], "America/New_York" if code.startswith("us") else "Asia/Shanghai"))


def read_bond(row: Any) -> tuple[float, float, int]:
    """The same from one entry of CNBC. A yield of 5.02 % stays 5.02.

    When a market is closed some entries carry a bare date, which means the end of that day.
    """
    price, before = (float(str(row[name]).rstrip("%").replace(",", "")) for name in ("last", "previous_day_closing"))
    at = datetime.fromisoformat(str(row["last_time"]))
    if at.tzinfo is None:
        at = (at + timedelta(hours=16, minutes=15) if len(str(row["last_time"])) == 10 else at).replace(tzinfo=_NEW_YORK)
    return _usable(price, before, int(at.timestamp()))


class QuoteCollector:
    def __init__(self, config: SourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self.watch = parse_watch(config.settings.get("watch", []))
        self._opener = opener
        self._resolver = resolver

    def _get(self, host: str, path: str) -> bytes:
        return fetch_url(
            f"https://{host}/{path}", (host,), limit=self.config.max_response_bytes, timeout=self.config.request_timeout_seconds,
            opener=self._opener, resolver=self._resolver).body

    def _tencent(self, codes: Sequence[str], _: int) -> _Prices:
        answers = dict(_ANSWER.findall(self._get(QUOTE_HOST, "q=" + ",".join(codes)).decode("gb18030", errors="replace")))
        return _each(codes, lambda code: read_quote(code, answers.get(code, "")))

    def _bonds(self, codes: Sequence[str], _: int) -> _Prices:
        answer = json.loads(self._get(BOND_HOST, _BOND_PATH.format(quote("|".join(codes), safe=""))))
        rows = answer["FormattedQuoteResult"]["FormattedQuote"]
        entries = {str(row.get("symbol")): row for row in (rows if isinstance(rows, list) else [rows])}
        return _each(codes, lambda code: read_bond(entries[code]))

    def _coins(self, codes: Sequence[str], now: int) -> _Prices:
        found: _Prices = {}
        for code in codes:
            day = json.loads(self._get(COIN_HOST, f"products/{code}/stats"))
            found |= _each((code,), lambda _: _usable(float(day["last"]), float(day["open"]), now))
        return found

    def _read(self, now: int) -> _Prices:
        """Every service is asked, whatever became of the others."""
        coins = [item.code for item in self.watch if is_coin(item.code)]
        bonds = [item.code for item in self.watch if is_yield(item.code) or item.code.startswith(".")]
        listed = [item.code for item in self.watch if item.code not in {*coins, *bonds}]
        found: _Prices = {}
        failure: FetchError | None = None
        for service, codes in ((self._tencent, listed), (self._bonds, bonds), (self._coins, coins)):
            try:
                found |= service(codes, now) if codes else {}
            except FetchError as exc:
                failure = failure or exc
            except _UNREADABLE:
                continue
        if not found:
            if failure is None:
                raise QuoteError("no quote could be read")
            raise QuoteError(f"quotes: {failure}", kind=failure.kind, status=failure.status, retryable=failure.retryable)
        return found

    def fetch(self, state: SourceState) -> FeedFetchResult:
        moment = datetime.now(UTC)
        now = int(moment.timestamp())
        found = self._read(now)
        readings = [reading for item in self.watch if item.code in found and is_plausible(reading := Reading(item, *found[item.code]))]
        missing = [item for item in self.watch if item.code not in {reading.item.code for reading in readings}]
        moves, memory = gather(readings, load_memory(state.cursor), now, watching=state.initialized)
        return FeedFetchResult(
            (self._observation(moves, readings, moment),) if moves else (), None, None, cursor=memory.dump(),
            quotes=tuple(Quote(reading.item.code, reading.item.label, reading.price, round(reading.change, 3), reading.at, reading.item.threshold)
                         for reading in readings),
            warnings=(_missing_text(missing),) if missing else ())

    def _observation(self, moves: list[Reading], readings: list[Reading], moment: datetime) -> Observation:
        """One report for everything that moved together."""
        return Observation(
            source_id=self.config.id, publisher=self.config.publisher, dedupe_scope=self.config.dedupe_scope,
            external_id="move:" + ",".join(f"{reading.item.code}*{reading.level}" for reading in moves) + f":{int(moment.timestamp())}",
            published_at=moment, title=title(moves), summary=summary(moves, readings, int(moment.timestamp())),
            url="", importance=priority(moves), urgency=5, confidence=0.9, topic="markets",
            attributes={"section": self.config.section, **attributes(moves, moment)})


def _each(codes: Sequence[str], read: Callable[[str], tuple[float, float, int]]) -> _Prices:
    """One unreadable instrument does not cost the others."""
    found: _Prices = {}
    for code in codes:
        try:
            found[code] = read(code)
        except _UNREADABLE:
            continue
    return found


def _missing_text(missing: Sequence[Instrument]) -> str:
    names = [item.label for item in missing]
    return f"暂时读不到：{'、'.join(names[:10])}" + (f" 等 {len(names)} 项" if len(names) > 10 else "")
