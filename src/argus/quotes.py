"""Unusual daily moves of a few prices everybody watches, without any key.

Tencent's quote service answers one plain request with all indices, exchange
rates and commodities at once and refuses no automated reader; Bitcoin comes
from the public statistics of the Coinbase exchange. (Sina answers 403 and
Stooq's robots.txt excludes readers, so neither is asked.)

A price is news only when it moves far more than it usually does. The latest
prices are kept for display whatever they do.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .http_fetch import FetchError, fetch_url
from .models import FeedFetchResult, Observation, Quote, SourceState

if TYPE_CHECKING:
    from .config import SourceConfig


@dataclass(frozen=True, slots=True)
class Instrument:
    code: str
    name: str
    threshold: float


# Thresholds in percent, from five years of daily closes up to December 2026.
# Each is the move that instrument exceeded on roughly one trading day in a
# hundred, rounded: two or three messages a year, not one a week.
#   index            typical day   1 day in 20   1 in 100   largest
#   上证指数              0.5           2.0          3.1        8.1
#   沪深300              0.6           2.2          3.6        8.5
#   恒生指数              0.9           2.9          4.5       13.2
#   日经225              0.8           2.9          4.9       12.4
#   标普500              0.6           2.1          3.4        9.5
#   纳斯达克              0.8           2.9          4.3       12.2
#   布伦特原油            1.3           5.1          8.5       14.5
#   黄金                 0.6           2.7          3.7       10.8
#   比特币               1.3           5.5          9.6       16.0
#   美元兑人民币          0.1           0.5          1.0        2.0
DEFAULT_WATCH = (
    Instrument("sh000001", "上证指数", 3.0), Instrument("sh000300", "沪深300", 3.5), Instrument("r_hkHSI", "恒生指数", 4.5),
    Instrument("gzN225", "日经225", 4.5), Instrument("usINX", "标普500", 3.0), Instrument("usIXIC", "纳斯达克", 4.0),
    Instrument("whUSDCNY", "美元兑人民币", 0.9), Instrument("hf_OIL", "布伦特原油", 7.5), Instrument("hf_XAU", "黄金", 3.5),
    Instrument("BTC-USD", "比特币", 9.0),
)
QUOTE_HOST, COIN_HOST = "qt.gtimg.cn", "api.exchange.coinbase.com"
# Without a session a coin has no daily close to compare with; the exchange
# reports the last 24 hours, and a told move is over once half of it is gone.
_ROLLING = -1.0

_CODE = re.compile(r"(?:(?:sh|sz|bj|hk|r_hk|us|hf_|gz|wh)[A-Za-z0-9.]{1,12}|[A-Z]{2,8}-USD)")
_ANSWER = re.compile(r'v_([A-Za-z0-9_.]+)="([^"]*)"')


class QuoteError(FetchError):
    pass


def parse_watch(entries: Sequence[str]) -> tuple[Instrument, ...]:
    """The standard list, changed or extended by ``代码|名称|幅度`` entries."""
    chosen = {item.code: item for item in DEFAULT_WATCH}
    for entry in entries:
        code, _, rest = str(entry).partition("|")
        name, _, limit = rest.partition("|")
        try:
            threshold = float(limit.strip().rstrip("%％"))
        except ValueError:
            threshold = math.nan
        if not _CODE.fullmatch(code.strip()) or not 1 <= len(name.strip()) <= 30 or not 0.1 <= threshold <= 100:
            raise ValueError(f"关注品种“{str(entry)[:60]}”写法不对，应为 代码|名称|幅度，例如 usNVDA|英伟达|8")
        chosen[code.strip()] = Instrument(code.strip(), name.strip(), threshold)
    if len(chosen) > 60:
        raise ValueError("关注品种最多 60 个")
    return tuple(chosen.values())


def _moment(value: str, zone: str) -> int:
    for pattern in ("%Y%m%d%H%M%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            return int(datetime.strptime(value.strip(), pattern).replace(tzinfo=ZoneInfo(zone)).timestamp())
        except ValueError:
            continue
    raise ValueError("quote carries no time")


def read_quote(code: str, body: str) -> tuple[float, float, int]:
    """Price, reference price and time from one answer; each market has its own layout."""
    if code.startswith("hf_"):
        field = body.split(",")
        price, reference, at = float(field[0]), float(field[7]), _moment(f"{field[12]} {field[6]}", "Asia/Shanghai")
    else:
        field = body.split("~")
        price = float(field[3])
        if code.startswith("gz"):
            reference, at = price - float(field[4]), _moment(field[2], "Asia/Shanghai")
        elif code.startswith("wh"):
            reference, at = float(field[6]), _moment(field[5], "Asia/Shanghai")
        else:
            reference, at = float(field[4]), _moment(field[30], "America/New_York" if code.startswith("us") else "Asia/Shanghai")
    if not (math.isfinite(price) and math.isfinite(reference) and price > 0 and reference > 0):
        raise ValueError("quote has no usable price")
    return price, reference, at


def _signed(value: float) -> str:
    return f"{'涨' if value > 0 else '跌'} {abs(value):.1f}%"


class QuoteCollector:
    def __init__(self, config: SourceConfig, opener: Any = None, resolver: Any = None) -> None:
        self.config = config
        self.watch = parse_watch(config.settings.get("watch", []))
        self._opener = opener
        self._resolver = resolver

    def _get(self, host: str, path: str) -> bytes:
        try:
            return fetch_url(
                f"https://{host}/{path}", (host,), limit=self.config.max_response_bytes, timeout=self.config.request_timeout_seconds,
                opener=self._opener, resolver=self._resolver).body
        except FetchError as exc:
            raise QuoteError(f"quotes: {exc}", kind=exc.kind, status=exc.status, retryable=exc.retryable) from exc

    def _read(self, now: int) -> tuple[dict[str, tuple[float, float, int]], list[str]]:
        found: dict[str, tuple[float, float, int]] = {}
        missing: list[str] = []
        listed = [item.code for item in self.watch if not item.code.endswith("-USD")]
        answers = dict(_ANSWER.findall(self._get(QUOTE_HOST, "q=" + ",".join(listed)).decode("gb18030", errors="replace"))) if listed else {}
        for item in self.watch:
            try:
                if item.code in listed:
                    found[item.code] = read_quote(item.code, answers.get(item.code, ""))
                else:
                    day = json.loads(self._get(COIN_HOST, f"products/{item.code}/stats"))
                    price, before = float(day["last"]), float(day["open"])
                    if not price > 0 or not before > 0:
                        raise ValueError("quote has no usable price")
                    found[item.code] = (price, before, now)
            except (FetchError, ValueError, IndexError, KeyError, TypeError):
                missing.append(item.name)
        if not found:
            raise QuoteError("no quote could be read")
        return found, missing

    def fetch(self, state: SourceState) -> FeedFetchResult:
        moment = datetime.now(UTC)
        now = int(moment.timestamp())
        found, missing = self._read(now)
        try:
            told = json.loads(state.cursor or "{}")
        except ValueError:
            told = {}
        told = told if isinstance(told, dict) else {}
        quotes: list[Quote] = []
        moves: list[tuple[Instrument, Quote, int]] = []
        remembered: dict[str, list[float]] = {}
        for item in self.watch:
            if item.code not in found:
                if item.code in told:
                    remembered[item.code] = told[item.code]
                continue
            price, reference, at = found[item.code]
            percent = (price / reference - 1) * 100
            quotes.append(Quote(item.code, item.name, price, round(percent, 3), at, item.threshold))
            session = _ROLLING if item.code.endswith("-USD") else reference
            before = told.get(item.code)
            level = 0.0
            # Told as long as it is the same session and the same direction.
            if isinstance(before, list) and len(before) == 2 and math.isclose(float(before[0]), session, rel_tol=1e-6) and (
                    float(before[1]) * percent > 0 and abs(percent) >= item.threshold / 2):
                level = abs(float(before[1]))
            reached = int(abs(percent) / item.threshold)
            if reached > level:
                level = float(reached)
                if now - at < 86400:
                    moves.append((item, quotes[-1], reached))
            if level:
                remembered[item.code] = [session, math.copysign(level, percent)]
        # Prices found on the very first look moved before anybody watched.
        observations = (self._observation(moves, quotes, moment),) if moves and state.initialized else ()
        return FeedFetchResult(
            observations, None, None, cursor=json.dumps(remembered, sort_keys=True), quotes=tuple(quotes),
            warnings=(f"暂时读不到：{'、'.join(missing)}",) if missing else ())

    def _observation(self, moves: list[tuple[Instrument, Quote, int]], quotes: list[Quote], moment: datetime) -> Observation:
        """One report for everything that moved together."""
        moves = sorted(moves, key=lambda move: -abs(move[1].change_percent) / move[0].threshold)
        lines = [f"{item.name}现报 {quote.price:,.6g}，比{'24 小时前' if item.code.endswith('-USD') else '上一交易日收盘'}{_signed(quote.change_percent)}"
                 for item, quote, _ in moves]
        moved = {item.code for item, _, _ in moves}
        others = "，".join(f"{quote.name} {quote.change_percent:+.1f}%" for quote in quotes if quote.symbol not in moved)
        largest = max(reached for _, _, reached in moves)
        rare = "这样的单日波动，这几个品种平均一年只有两三次。" if largest == 1 else "波动达到平时警戒线的两倍以上，几年才会有一次。"
        return Observation(
            source_id=self.config.id, publisher=self.config.publisher, dedupe_scope=self.config.dedupe_scope,
            external_id="move:" + ",".join(f"{item.code}*{reached}" for item, _, reached in moves) + f":{int(moment.timestamp())}",
            published_at=moment,
            title="、".join(f"{item.name}{_signed(quote.change_percent)}" for item, quote, _ in moves[:4]) + (f" 等 {len(moves)} 项" if len(moves) > 4 else ""),
            summary="；".join(lines) + f"。{rare}" + (f"同一时间：{others}。" if others else ""),
            url="", importance=5 if largest > 1 or len(moves) >= 3 else 4, urgency=5, confidence=0.9, topic="markets",
            attributes={"section": self.config.section, "importance": 5 if largest > 1 or len(moves) >= 3 else 4,
                        "incident_key": "market-move:" + ",".join(f"{item.code}*{reached}" for item, _, reached in moves) + f":{moment:%Y%m%d%H}",
                        "symbols": [item.code for item, _, _ in moves]})
