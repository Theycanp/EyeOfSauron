"""What the owner's markets are, and how far each of them usually moves.

A list of instruments in the groups the console shows, the move that makes one
of them news, and the owner's words for a price and a change. No network, no
database: the collector reads (``quotes.py``), this decides what a number means.

Thresholds come from daily prices of five years, January 2022 to December 2026.
Each is set so that the instrument itself gives about four messages a year, a
single company about three. "By close" compares two closes; "within the day"
counts the furthest point, which is what somebody who looks every five minutes
sees. Percent for prices, basis points for yields.

                       typical  1 day   1 day   largest  4 (3) times a year       told
    by close              day   in 20  in 100            by close  within the day  from
    上证指数               0.5     2.0     3.1      8.1       2.7       3.5           3.5
    沪深300               0.6     2.2     3.6      8.5       3.2       3.7           3.7
    恒生指数               0.9     3.0     5.0     13.2       4.1       4.5           4.5
    恒生科技               1.4     4.6     7.7     22.2       6.7       7.6           7.5
    日经225               0.8     2.9     5.0     12.4       4.2         -           4.5
    标普500               0.6     2.2     3.5      9.5       3.1       3.6           3.5
    纳斯达克               0.8     2.9     4.4     12.2       4.1       4.6           4.5
    苹果                  0.9     3.6     5.6     15.3      (5.3)     (6.8)          6.5
    微软                  1.0     3.6     5.7     15.5      (5.4)     (6.6)          6.5
    谷歌                  1.1     4.2     7.4     12.6      (7.3)     (8.0)          8
    亚马逊                1.3     4.4     8.1     15.3      (7.8)     (9.2)          8.5
    Meta                 1.3     5.3    10.3     26.4      (9.0)    (11.0)         10
    英伟达                1.9     6.5     9.5     31.5      (9.5)    (12.0)         10
    特斯拉                2.1     7.6    12.1     22.7     (11.6)    (12.7)         12
    台积电                1.5     5.4     8.0     14.1      (7.9)    (10.7)          9
    腾讯                  1.3     4.7     8.6     26.3      (8.5)     (9.6)          9
    阿里巴巴               1.9     6.5    12.0     29.6     (12.0)    (13.2)         12
    美国 2 年期            4      14      25       57        21         -            22
    美国 10 年期           4      13      16       30        15         -            16
    美国 30 年期           4      11      15       28        14         -            15
    日本 10 年期           1.3     5.6     9.7     19.3       8.7       -             9
    日本 30 年期           1.7     6.4    10.3     20.3       9.1       -            10
    德国 10 年期           3      11      17       31        15         -            16
    英国 10 年期           4      13      20       41        18         -            18
    美元兑人民币           0.1     0.6     1.0      1.6       0.8       -             0.9
    美元兑日元             0.3     1.3     2.2      4.2       2.1       -             2.2
    美元指数               0.2     0.9     1.3      1.9       1.2       -             1.3
    布伦特原油             1.4     5.8     9.3     18.0       8.3       -             8.5
    黄金                  0.6     2.7     3.7     10.8        -        -             3.5
    比特币                1.3     5.5     9.6     16.0        -        -             9

Estimated, without a history to measure: 韩国KOSPI like 恒生指数 and 日经225;
中国 10 年期, whose yield rarely moves more than 2 or 3 basis points a day.
The dollar index is computed from the exchange rates of the Federal Reserve.
Fear (VIX) is a level, not a move: it closed at 30 or above after a day below
it 16 times in five years, at 40 twice and at 50 once.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

INDICES, GIANTS, YIELDS, RATES, MOOD, OWN = "indices", "giants", "yields", "rates", "mood", "own"
# As the console shows them, in its order.
GROUP_NAMES = {INDICES: "股指", GIANTS: "巨头", YIELDS: "国债收益率", RATES: "汇率与商品", MOOD: "情绪", OWN: "自选"}
# The order of a message: what moves everybody first.
GROUPS = (INDICES, YIELDS, GIANTS, MOOD, RATES, OWN)
VIX, DOLLAR, TEN_YEARS = ".VIX", ".DXY", "US10Y"
VIX_STEP = 10.0
VIX_LEVELS = 3

_YIELD = re.compile(r"[A-Z]{2}\d{1,2}Y")
_CODE = re.compile(r"(?:(?:sh|sz|bj|hk|r_hk|us|hf_|gz|wh)[A-Za-z0-9.]{1,12}|[A-Z]{2,8}-USD|[A-Z]{2}\d{1,2}Y|\.VIX|\.DXY)")


@dataclass(frozen=True, slots=True)
class Instrument:
    """``threshold`` is a percentage, for a yield basis points, for VIX a level.

    Instruments of one ``market`` tell the same story: a crash in New York is told
    by its index, one in Hong Kong is news of its own. ``words`` finds the
    instrument in a headline.
    """

    code: str
    name: str
    threshold: float
    group: str = OWN
    market: str = ""
    short: str = ""
    unit: str = ""
    words: str = ""

    @property
    def label(self) -> str:
        """The short name, where many stand side by side."""
        return self.short or self.name


_JAPAN = r"日本央行|日本国债|日元|\bBank of Japan\b|\bBOJ\b|\byen\b"
DEFAULT_WATCH = (
    Instrument("sh000001", "上证指数", 3.5, INDICES, "A股", "上证"),
    Instrument("sh000300", "沪深300", 3.7, INDICES, "A股"),
    Instrument("r_hkHSI", "恒生指数", 4.5, INDICES, "港股", "恒指"),
    Instrument("r_hkHSTECH", "恒生科技", 7.5, INDICES, "港股"),
    Instrument("gzN225", "日经225", 4.5, INDICES, "日本", "日经"),
    Instrument("gzKS11", "韩国KOSPI", 4.5, INDICES, "韩国"),
    Instrument("usINX", "标普500", 3.5, INDICES, "美股"),
    Instrument("usIXIC", "纳斯达克", 4.5, INDICES, "美股"),
    Instrument("usAAPL", "苹果", 6.5, GIANTS, "美股", unit="美元", words=r"苹果公司|苹果(?!树|汁|酱|园)|\bApple\b"),
    Instrument("usMSFT", "微软", 6.5, GIANTS, "美股", unit="美元", words=r"微软|\bMicrosoft\b"),
    Instrument("usGOOGL", "谷歌", 8, GIANTS, "美股", unit="美元", words=r"谷歌|\bGoogle\b|\bAlphabet\b"),
    Instrument("usAMZN", "亚马逊", 8.5, GIANTS, "美股", unit="美元", words=r"亚马逊(?!河|雨林|流域)|\bAmazon\b(?! (?:rainforest|river|basin|jungle))"),
    Instrument("usMETA", "Meta", 10, GIANTS, "美股", unit="美元", words=r"\bMeta\b|脸书|\bFacebook\b"),
    Instrument("usNVDA", "英伟达", 10, GIANTS, "美股", unit="美元", words=r"英伟达|\bNvidia\b"),
    Instrument("usTSLA", "特斯拉", 12, GIANTS, "美股", unit="美元", words=r"特斯拉|\bTesla\b"),
    Instrument("usTSM", "台积电", 9, GIANTS, "美股", unit="美元", words=r"台积电|\bTSMC\b"),
    Instrument("r_hk00700", "腾讯", 9, GIANTS, "港股", unit="港元", words=r"腾讯|\bTencent\b"),
    Instrument("r_hk09988", "阿里巴巴", 12, GIANTS, "港股", unit="港元", words=r"阿里巴巴|\bAlibaba\b"),
    Instrument("US2Y", "美国2年期国债收益率", 22, YIELDS, "美债", short="2年期美债"),
    Instrument("US10Y", "美国10年期国债收益率", 16, YIELDS, "美债", short="10年期美债"),
    Instrument("US30Y", "美国30年期国债收益率", 15, YIELDS, "美债", short="30年期美债"),
    Instrument("JP10Y", "日本10年期国债收益率", 9, YIELDS, "日债", short="10年期日债", words=_JAPAN),
    Instrument("JP30Y", "日本30年期国债收益率", 10, YIELDS, "日债", short="30年期日债", words=_JAPAN),
    Instrument("DE10Y", "德国10年期国债收益率", 16, YIELDS, "德债", short="10年期德债", words=r"德国国债|欧洲央行|\bBunds?\b|\bECB\b"),
    Instrument("UK10Y", "英国10年期国债收益率", 18, YIELDS, "英债", short="10年期英债", words=r"英国国债|英国央行|英镑|\bBank of England\b|\bgilts?\b"),
    Instrument("CN10Y", "中国10年期国债收益率", 5, YIELDS, "中债", short="10年期中债", words=r"人民银行|中国央行|中国国债|\bPBOC\b"),
    Instrument("whUSDCNY", "美元兑人民币", 0.9, RATES, words=r"人民币(?=汇率|中间价|兑|升|贬|走|盘中|跌|涨|对)|(?:离岸|在岸)人民币|(?<!billion )(?<!million )(?<!trillion )\byuan\b|\brenminbi\b"),
    Instrument("whUSDJPY", "美元兑日元", 2.2, RATES, words=_JAPAN),
    Instrument(DOLLAR, "美元指数", 1.3, RATES),
    Instrument("hf_OIL", "布伦特原油", 8.5, RATES, unit="美元", words=r"油价|原油|石油|欧佩克|\bcrude\b|\boil\b|\bOPEC\b"),
    Instrument("hf_XAU", "黄金", 3.5, RATES, unit="美元", words=r"金价|黄金|\bgold\b"),
    Instrument("BTC-USD", "比特币", 9, RATES, unit="美元", words=r"比特币|加密货币|\bbitcoin\b|\bcrypto"),
    Instrument(VIX, "恐慌指数", 30, MOOD, "美股"),
)
_KNOWN = {item.code: item for item in DEFAULT_WATCH}


def parse_watch(entries: Sequence[str]) -> tuple[Instrument, ...]:
    """The standard list, changed or extended by ``代码|名称|幅度`` entries."""
    chosen = dict(_KNOWN)
    for entry in entries:
        code, _, rest = str(entry).partition("|")
        name, _, limit = rest.partition("|")
        code, name = code.strip(), name.strip()
        try:
            threshold = float(limit.strip().rstrip("%％"))
        except ValueError:
            threshold = math.nan
        if not _CODE.fullmatch(code) or not 1 <= len(name) <= 30 or not 0.1 <= threshold <= 100:
            raise ValueError(f"关注品种“{str(entry)[:60]}”写法不对，应为 代码|名称|幅度，例如 usNVDA|英伟达|8")
        usual = lookup(code)
        chosen[code] = Instrument(code, name, threshold, usual.group, usual.market, "", usual.unit, usual.words or re.escape(name))
    if len(chosen) > 60:
        raise ValueError("关注品种最多 60 个")
    return tuple(chosen.values())


def lookup(code: str) -> Instrument:
    """What is known about a code; one of the owner's own stands in a group of its own."""
    known = _KNOWN.get(code)
    if known is not None:
        return known
    unit = "美元" if code.startswith("us") or code.endswith("-USD") else "港元" if code.startswith(("hk", "r_hk")) else ""
    return Instrument(code, code, 0.0, YIELDS if is_yield(code) else OWN, unit=unit)


def quote_group(symbol: str) -> str:
    """The group a price belongs to, one of the keys of ``GROUP_NAMES``."""
    return lookup(symbol).group


_REGIONS = (("us", "us"), ("US", "us"), (VIX, "us"), ("hk", "hk"), ("r_hk", "hk"), ("sh", "cn"), ("sz", "cn"), ("bj", "cn"), ("CN", "cn"),
            ("gzN", "jp"), ("JP", "jp"), ("DE", "eu"), ("UK", "eu"), ("FR", "eu"), ("IT", "eu"))


def market_of(symbol: str) -> str:
    """Whose trading day a price follows: us, hk, cn, jp, eu, or global for what
    trades around the clock and for places without a name of their own here (Seoul)."""
    if is_coin(symbol):
        return "global"
    return next((region for start, region in _REGIONS if symbol.startswith(start)), "global")


def is_yield(code: str) -> bool:
    return _YIELD.fullmatch(code) is not None


def is_coin(code: str) -> bool:
    return code.endswith("-USD")


@dataclass(frozen=True, slots=True)
class Reading:
    """One instrument as it stands: its price, the last close and the time of the price."""

    item: Instrument
    price: float
    reference: float
    at: int

    @property
    def change(self) -> float:
        """Percent, for a yield basis points."""
        return (self.price - self.reference) * 100 if is_yield(self.item.code) else (self.price / self.reference - 1) * 100

    @property
    def level(self) -> int:
        """How many times the threshold is reached; 0 is an ordinary day.

        VIX counts its marks, 30, 40 and 50, and only one it had not passed at the last close.
        """
        if self.item.code == VIX:
            marks = [self.item.threshold + step * VIX_STEP for step in range(VIX_LEVELS)]
            return max((number for number, mark in enumerate(marks, 1) if self.reference < mark <= self.price), default=0)
        # 3.5 % must be 3.5 %, whatever binary fractions make of it.
        return int(abs(self.change) / self.item.threshold + 1e-9)


# No market moved like this in a day; a price beyond it lacks a digit or belongs to something else.
_IMPOSSIBLE = {INDICES: 25.0, YIELDS: 150.0, RATES: 45.0, GIANTS: 60.0}


def is_plausible(reading: Reading) -> bool:
    return abs(reading.change) <= _IMPOSSIBLE.get(reading.item.group, 95.0) or reading.item.code == VIX


def is_unusual(code: str, price: float, change: float, threshold: float) -> bool:
    """Whether the console marks a price: beyond its threshold, or fear above its first mark."""
    return price >= threshold if code == VIX else abs(change) >= threshold - 1e-9


# --- the owner's words ------------------------------------------------------------------

def price_text(code: str, price: float) -> str:
    if is_yield(code):
        return f"{price:.2f}%"
    if code == VIX:
        return f"{price:.1f}"
    return f"{price:,.{0 if price >= 1000 else 1 if price >= 100 else 2}f}"


def with_unit(item: Instrument, price: float) -> str:
    return f"{price_text(item.code, price)}{f' {item.unit}' if item.unit else ''}"


def signed_change(code: str, change: float) -> str:
    """``-1.0%`` or ``+2 基点``; a rounded nothing has no sign."""
    digits, unit = (0, " 基点") if is_yield(code) else (1, "%")
    value = round(change, digits)
    return f"{value:+.{digits}f}{unit}" if value else f"{0:.{digits}f}{unit}"


def spoken_change(code: str, change: float) -> str:
    if is_yield(code):
        return f"{'升' if change > 0 else '降'} {abs(change):.0f} 个基点"
    return f"{'涨' if change > 0 else '跌'} {abs(change):.1f}%"


def quote_text(row: Mapping[str, Any]) -> str:
    """One row of ``SQLiteMarkets.latest()``: ``纳斯达克 23,456（-1.3%）``,
    ``10年期美债 5.02%（+16 基点）``, and ``恐慌指数 14.8``, where only the level counts."""
    code = str(row["symbol"])
    text = f"{row['name']} {price_text(code, float(row['price']))}"
    return text if code == VIX else f"{text}（{signed_change(code, float(row['change_percent']))}）"
