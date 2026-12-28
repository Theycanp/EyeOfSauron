"""Chinese names for what the economic calendar and the earnings calendar list.

A release is taken apart into its subject and what is measured, because the
figures of one minute are told as one line: "Core CPI m/m" is the 环比 of 核心 of
the subject CPI. A title that is not here stays in English behind its country.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

COUNTRIES = {"USD": "美国", "EUR": "欧元区", "GBP": "英国", "JPY": "日本", "CNY": "中国", "AUD": "澳大利亚", "CAD": "加拿大", "CHF": "瑞士", "NZD": "新西兰"}
_REGIONS = {"German": "德国", "French": "法国", "Italian": "意大利", "Spanish": "西班牙"}
_RATES = {"同比": "年率", "环比": "月率", "季环比": "季率"}


@dataclass(frozen=True, slots=True)
class Named:
    """``subject`` joins the lines of one release, ``title`` names this line alone."""

    subject: str
    measure: str
    title: str
    place: int


def _bank(subject: str, measure: str = "") -> tuple[str, str, bool]:
    return subject, measure, True


# title: subject, measure, and whether the subject names its country itself.
_TITLES: dict[str, tuple[str, str, bool]] = {
    # central banks
    "Federal Funds Rate": _bank("美联储利率决议"), "FOMC Statement": _bank("美联储利率决议"), "FOMC Economic Projections": _bank("美联储利率决议"),
    "FOMC Press Conference": _bank("美联储主席记者会"), "FOMC Meeting Minutes": _bank("美联储会议纪要"),
    "Fed Monetary Policy Report": _bank("美联储货币政策报告"), "Main Refinancing Rate": _bank("欧洲央行利率决议"),
    "ECB Press Conference": _bank("欧洲央行记者会"), "ECB Monetary Policy Meeting Accounts": _bank("欧洲央行会议纪要"),
    "Official Bank Rate": _bank("英国央行利率决议"), "MPC Official Bank Rate Votes": _bank("英国央行利率决议", "投票"),
    "Monetary Policy Summary": _bank("英国央行利率决议"), "BOE Monetary Policy Report": _bank("英国央行货币政策报告"),
    "BOJ Policy Rate": _bank("日本央行利率决议"), "BOJ Outlook Report": _bank("日本央行展望报告"), "BOJ Press Conference": _bank("日本央行记者会"),
    "1-y Loan Prime Rate": _bank("中国贷款市场报价利率", "1 年期"), "5-y Loan Prime Rate": _bank("中国贷款市场报价利率", "5 年期"),
    "Cash Rate": _bank("澳大利亚央行利率决议"), "RBA Rate Statement": _bank("澳大利亚央行利率决议"), "Overnight Rate": _bank("加拿大央行利率决议"),
    "BOC Rate Statement": _bank("加拿大央行利率决议"), "SNB Policy Rate": _bank("瑞士央行利率决议"),
    "SNB Monetary Policy Assessment": _bank("瑞士央行利率决议"), "Official Cash Rate": _bank("新西兰央行利率决议"),
    "RBNZ Rate Statement": _bank("新西兰央行利率决议"), "Jackson Hole Symposium": _bank("杰克逊霍尔央行年会"),
    # prices
    "CPI y/y": ("CPI", "同比", False), "CPI m/m": ("CPI", "环比", False), "Core CPI y/y": ("CPI", "核心同比", False), "Core CPI m/m": ("CPI", "核心环比", False),
    "CPI Flash Estimate y/y": ("CPI 初值", "同比", False), "Core CPI Flash Estimate y/y": ("CPI 初值", "核心同比", False),
    "Prelim CPI m/m": ("CPI 初值", "环比", False), "Prelim CPI y/y": ("CPI 初值", "同比", False), "Flash CPI y/y": ("CPI 初值", "同比", False),
    "National Core CPI y/y": ("全国 CPI", "核心同比", False), "Tokyo Core CPI y/y": ("东京 CPI", "核心同比", False),
    "PCE Price Index m/m": ("PCE 物价", "环比", False), "PCE Price Index y/y": ("PCE 物价", "同比", False),
    "Core PCE Price Index m/m": ("PCE 物价", "核心环比", False), "Core PCE Price Index y/y": ("PCE 物价", "核心同比", False),
    "PPI m/m": ("PPI", "环比", False), "PPI y/y": ("PPI", "同比", False), "Core PPI m/m": ("PPI", "核心环比", False),
    # work
    "Non-Farm Employment Change": ("非农就业", "新增", False), "Unemployment Rate": ("失业率", "", False),
    "Average Hourly Earnings m/m": ("非农就业", "时薪环比", False), "ADP Non-Farm Employment Change": ("ADP 就业", "新增", False),
    "JOLTS Job Openings": ("职位空缺", "", False), "Unemployment Claims": ("初请失业金人数", "", False), "Employment Cost Index q/q": ("雇佣成本", "季环比", False),
    "Claimant Count Change": ("申领失业金人数变化", "", False), "Average Earnings Index 3m/y": ("平均薪资", "同比", False),
    # growth
    "Advance GDP q/q": ("GDP 初值", "季环比", False), "Prelim GDP q/q": ("GDP 修正值", "季环比", False), "Final GDP q/q": ("GDP 终值", "季环比", False),
    "Flash GDP q/q": ("GDP 初值", "季环比", False), "Prelim Flash GDP q/q": ("GDP 初值", "季环比", False), "GDP m/m": ("GDP", "环比", False),
    "GDP q/q": ("GDP", "季环比", False), "GDP q/y": ("GDP", "同比", False), "GDP y/y": ("GDP", "同比", False),
    "Retail Sales m/m": ("零售销售", "环比", False), "Core Retail Sales m/m": ("零售销售", "核心环比", False), "Retail Sales y/y": ("零售销售", "同比", False),
    "Industrial Production y/y": ("工业增加值", "同比", False), "Fixed Asset Investment ytd/y": ("固定资产投资", "累计同比", False),
    "Durable Goods Orders m/m": ("耐用品订单", "环比", False), "Core Durable Goods Orders m/m": ("耐用品订单", "核心环比", False),
    "Trade Balance": ("贸易差额", "", False), "USD-Denominated Trade Balance": ("贸易差额（美元）", "", False), "New Loans": ("新增贷款", "", False),
    # surveys
    "ISM Manufacturing PMI": ("ISM 制造业 PMI", "", False), "ISM Services PMI": ("ISM 服务业 PMI", "", False),
    "Manufacturing PMI": ("官方 PMI", "制造业", False), "Non-Manufacturing PMI": ("官方 PMI", "非制造业", False),
    "Caixin Manufacturing PMI": ("财新制造业 PMI", "", False), "RatingDog Manufacturing PMI": ("RatingDog 制造业 PMI", "", False),
    "Flash Manufacturing PMI": ("PMI 初值", "制造业", False), "Flash Services PMI": ("PMI 初值", "服务业", False),
    "CB Consumer Confidence": ("谘商会消费者信心", "", False), "Prelim UoM Consumer Sentiment": ("密歇根大学消费者信心初值", "", False),
    "Prelim UoM Inflation Expectations": ("密歇根大学通胀预期初值", "", False), "Tankan Manufacturing Index": ("短观制造业指数", "", False),
    # policy
    "Treasury Currency Report": _bank("美国财政部汇率报告"), "Annual Budget Release": ("年度预算", "", False),
    "Autumn Forecast Statement": ("秋季财政报告", "", False), "OPEC-JMMC Meetings": _bank("欧佩克产量会议"), "OPEC Meetings": _bank("欧佩克会议"),
}
_PLACES = {title: number for number, title in enumerate(_TITLES)}
# One title, but not the same thing everywhere.
_BY_COUNTRY = {
    ("EUR", "Monetary Policy Statement"): _bank("欧洲央行利率决议"), ("JPY", "Monetary Policy Statement"): _bank("日本央行利率决议"),
    ("USD", "Unemployment Rate"): ("非农就业", "失业率", False)}
# Whoever holds the office; the calendar writes the name into the title.
_SPEAKERS = (
    (re.compile(r"Fed Chair\b.* (?:Speaks|Testifies)"), "美联储主席讲话"), (re.compile(r"ECB President\b.* Speaks"), "欧洲央行行长讲话"),
    (re.compile(r"BOJ Gov\b.* Speaks"), "日本央行行长讲话"), (re.compile(r"BOE Gov\b.* Speaks"), "英国央行行长讲话"),
    (re.compile(r"Treasury Sec\b.* Speaks"), "美国财政部长讲话"), (re.compile(r"President\b.* Speaks"), "美国总统讲话"),
)


def spaced(*parts: str) -> str:
    """Joined as Chinese is set: a space only between Chinese and Latin letters or figures."""
    text = ""
    for part in filter(None, parts):
        text += (" " if text and part[0].isascii() != text[-1].isascii() and part[0] not in "（(" else "") + part
    return text


def name_release(currency: str, title: str) -> Named:
    country, name = COUNTRIES.get(currency, currency), title.strip()
    for pattern, speech in _SPEAKERS:
        if pattern.fullmatch(name):
            return Named(speech, "", speech, 0)
    region, _, rest = name.partition(" ")
    if region in _REGIONS:
        country, name = _REGIONS[region], rest
    known = _BY_COUNTRY.get((currency, name)) or _TITLES.get(name)
    if known is None:
        unknown = spaced(country, name)
        return Named(unknown, "", unknown, len(_TITLES))
    subject, measure, complete = known
    formal = measure.removeprefix("核心")
    alone = subject
    if formal != measure:  # 东京 CPI becomes 东京核心 CPI, 零售销售 becomes 核心零售销售
        before, prices, after = subject.partition("CPI")
        alone = spaced(before.strip(), "核心", prices + after) if prices else spaced("核心", subject)
    place = "" if complete else country
    return Named(spaced(place, subject), measure, spaced(place, alone, _RATES.get(formal, formal)), _PLACES.get(name, 0))


# Companies above 300 billion dollars, with some room for those on their way there.
COMPANIES = {
    "AAPL": "苹果", "MSFT": "微软", "GOOGL": "谷歌", "GOOG": "谷歌", "AMZN": "亚马逊", "META": "Meta", "NVDA": "英伟达", "TSLA": "特斯拉", "TSM": "台积电",
    "AVGO": "博通", "BRK.A": "伯克希尔", "BRK.B": "伯克希尔", "BRK/A": "伯克希尔", "BRK/B": "伯克希尔", "LLY": "礼来", "JPM": "摩根大通", "WMT": "沃尔玛",
    "V": "维萨", "MA": "万事达", "ORCL": "甲骨文", "XOM": "埃克森美孚", "CVX": "雪佛龙", "UNH": "联合健康", "COST": "好市多", "NFLX": "奈飞", "PG": "宝洁",
    "JNJ": "强生", "HD": "家得宝", "ABBV": "艾伯维", "BAC": "美国银行", "KO": "可口可乐", "PEP": "百事", "PLTR": "Palantir", "ASML": "阿斯麦", "SAP": "SAP",
    "BABA": "阿里巴巴", "PDD": "拼多多", "AMD": "AMD", "CSCO": "思科", "WFC": "富国银行", "GS": "高盛", "MS": "摩根士丹利", "C": "花旗", "AXP": "美国运通",
    "PM": "菲利普莫里斯", "CRM": "赛富时", "IBM": "IBM", "MCD": "麦当劳", "DIS": "迪士尼", "MRK": "默沙东", "LIN": "林德", "ABT": "雅培", "NVO": "诺和诺德",
    "TM": "丰田", "HSBC": "汇丰", "AZN": "阿斯利康", "NVS": "诺华", "SHEL": "壳牌", "GE": "GE 航空航天", "GEV": "GE Vernova", "CAT": "卡特彼勒", "MU": "美光",
    "INTC": "英特尔", "QCOM": "高通", "TXN": "德州仪器", "LRCX": "泛林", "AMAT": "应用材料", "KLAC": "科磊", "ARM": "Arm", "SKHY": "SK 海力士",
    "TMUS": "T-Mobile", "RTX": "RTX", "BHP": "必和必拓", "SONY": "索尼", "TMO": "赛默飞", "ISRG": "直觉外科", "NOW": "ServiceNow", "APP": "AppLovin",
}
_FORM = re.compile(r"(?:,? (?:Inc|Incorporated|Corporation|Corp|Company|Co|Ltd|Limited|plc|N\.V|S\.A|AG|SE|Holdings?|\(The\))\.?)+$", re.IGNORECASE)


def name_company(symbol: str, name: str) -> str:
    return COMPANIES.get(symbol.strip().upper()) or _FORM.sub("", " ".join(name.split())) or symbol


_AMOUNT = re.compile(r"([<>]?)(-?\d+(?:\.\d+)?)([KMBT])")


def figure(text: str) -> str:
    """``189K`` is 18.9 万 and ``-145.7B`` is -1457 亿; percentages and index values stay."""
    found = _AMOUNT.fullmatch(text.strip())
    if found is None:
        return text.strip()
    value = float(found[2]) * {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[found[3]]
    for size, unit in ((1e12, "万亿"), (1e8, "亿"), (1e4, "万")):
        if abs(value) >= size:
            return f"{found[1]}{value / size:.10g} {unit}"
    return f"{found[1]}{value:.10g}"
