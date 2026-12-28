"""Reads one line of plain Chinese as a reminder.

Fixed rules are enough: the line names a day, a time and a thing, in any order.
What the rules take is removed, and what is left is the title. The page shows
the next three times before anything is saved, so a misreading is seen at once.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .reminder_rules import (
    MAX_FUTURE_SECONDS, WORKDAY_NOTE, ReminderError, ReminderRule, describe_rule, next_times, resolve_local,
)

HELP = "没看出什么时候提醒。可以写成“明天下午三点 选课”“每周一 9 点 交周报”或“半小时后 关火”。"
HELP_REPEAT = "没看懂多久提醒一次。可以写每天、每周几、每月几号、每年几月几日、农历几月初几或每个工作日。"
DEFAULT_CLOCK = (9, 0)
TITLE_LENGTH = 64

_N = r"(?:\d+|[零〇一二两三四五六七八九十廿]+)"
_WEEK = r"(?:周|星期|礼拜)"
_NOT_CLOCK = r"(?!\s*[点时:])"
_WEEKDAY = rf"[一二三四五六日天]{_NOT_CLOCK}"
_WEEKDAYS = rf"(?:{_WEEKDAY}|[1-7](?!\d|\s*[点时:]))"
_PERIOD = r"(?:凌晨|清晨|清早|早晨|早上|上午|中午|正午|午后|下午|傍晚|晚上|晚间|夜里|夜晚|深夜|半夜)"
_CLOCK = (rf"(?:(?P<h>\d{{1,2}})\s*:\s*(?P<m>\d{{2}})(?!\d)|(?<![快慢多少有差])(?!(?<=[早晚])一点)(?P<hn>{_N})\s*(?:点钟?|时(?![间候刻代装尚]))"
          rf"(?:(?P<half>半)|(?P<quarter>[一三])刻钟?|整|(?P<mn>\d{{2}}(?!\d)|零[一二三四五六七八九]|[二三四五]?十[一二三四五六七八九]?)分?)?)")
_LUNAR_MONTH = r"(?:正|一|二|三|四|五|六|七|八|九|十一|十二|十|冬|腊|\d{1,2})月"
_LUNAR_DAY = r"(?:初[一二三四五六七八九十]|\d{1,2}|[二三]?十[一二三四五六七八九]?|廿[一二三四五六七八九]?|[一二三四五六七八九])"
_FESTIVALS = {"除夕": (12, 30), "春节": (1, 1), "元宵": (1, 15), "端午": (5, 5), "七夕": (7, 7), "中秋": (8, 15), "重阳": (9, 9),
              "腊八": (12, 8)}
_SOLAR_FESTIVALS = {"元旦": (1, 1), "劳动": (5, 1), "国庆": (10, 1), "圣诞": (12, 25)}
_FESTIVAL = rf"(?P<name>{'|'.join([*_FESTIVALS, *_SOLAR_FESTIVALS])})节?"
_DEFAULT_OF_PERIOD = {"凌晨": (5, 0), "清晨": (7, 0), "清早": (7, 0), "早晨": (8, 0), "早上": (8, 0), "上午": (9, 0), "中午": (12, 0),
                      "正午": (12, 0), "午后": (14, 0), "下午": (15, 0), "傍晚": (18, 0), "晚上": (20, 0), "晚间": (20, 0),
                      "夜里": (22, 0), "夜晚": (22, 0), "深夜": (23, 0), "半夜": (0, 0)}
_DIGITS = {char: value for value, char in enumerate("零一二三四五六七八九")} | {"〇": 0, "两": 2}
_UNITS = {"分钟": 60, "分": 60, "小时": 3600, "钟头": 3600}


@dataclass(frozen=True, slots=True)
class ParsedReminder:
    title: str
    rule: ReminderRule
    next_times: tuple[int, ...]
    schedule: str
    note: str = ""

    def payload(self) -> dict[str, Any]:
        """What the page shows before saving."""
        return {"title": self.title, "rule": self.rule.payload(), "next_times": list(self.next_times),
                "schedule": self.schedule, "note": self.note}


def _number(text: str) -> int:
    if text.isdecimal():
        return int(text)
    text = text.replace("廿", "二十")
    if "十" in text:
        tens, _, ones = text.partition("十")
        return (_DIGITS.get(tens, 1) if tens else 1) * 10 + (_DIGITS.get(ones, 0) if ones else 0)
    value = 0
    for char in text:
        value = value * 10 + _DIGITS[char]
    return value


class _Line:
    """The text with the parts that were understood cut out."""

    def __init__(self, text: str) -> None:
        self.shown = text
        # One character for one, so that a match cuts the same place in both.
        self.plain = text.translate({ord("："): ":", ord("　"): " ", ord("，"): ",", **{ord("０") + n: str(n) for n in range(10)}})

    def take(self, pattern: str) -> re.Match[str] | None:
        match = re.search(pattern, self.plain)
        if match is not None:
            for name in ("shown", "plain"):
                value = getattr(self, name)
                setattr(self, name, f"{value[:match.start()]} {value[match.end():]}")
        return match


@dataclass(slots=True)
class _Clock:
    hour: int
    minute: int
    exact: bool  # morning or evening was said or is plain from the hour
    given: bool = True


def _read_clock(line: _Line, implied: str) -> _Clock | None:
    other = rf"{_PERIOD}?\s*(?:\d{{1,2}}:\d{{2}}|{_N}点半?)"
    match = line.take(rf"(?P<period>{_PERIOD}|[早晚](?=\s*{_N}\s*[点:]))?\s*的?\s*{_CLOCK}(?:\s*(?:到|至|-|~|—)\s*{other})?(?P<second>\s*[、,和及]\s*{other})?")
    if match is None:
        period = line.take(_PERIOD)
        name = period.group() if period is not None else implied
        return _Clock(*_DEFAULT_OF_PERIOD[name], exact=True) if name else None
    if match["second"]:
        raise ReminderError("一条提醒只能有一个时间，请分成两条写")
    period_name = {"早": "早上", "晚": "晚上"}.get(match["period"], match["period"]) or implied
    if not period_name:  # "每天晚上早一点睡 11 点"
        period = line.take(rf"^\s*{_PERIOD}")
        period_name = period.group().strip() if period is not None else ""
    hour = int(match["h"]) if match["h"] else _number(match["hn"])
    minute = (int(match["m"]) if match["m"] else 30 if match["half"] else 15 * _number(match["quarter"]) if match["quarter"]
              else _number(match["mn"]) if match["mn"] else 0)
    if hour > 24 or minute > 59 or (hour == 24 and minute):
        raise ReminderError(f"没有 {hour}:{minute:02d} 这个时间")
    if hour <= 12:
        if period_name in ("午后", "下午", "傍晚") and hour < 12:
            hour += 12
        elif period_name in ("晚上", "晚间", "夜晚", "夜里", "深夜", "半夜"):
            # "晚上十二点" ends the day; "晚上一点" already belongs to the next one.
            hour = 24 if hour == 12 else hour + 12 if hour > 5 else hour + 24 if period_name in ("晚上", "晚间", "夜晚") else hour
        elif period_name in ("中午", "正午") and hour <= 3:
            hour += 12
        elif period_name == "凌晨" and hour == 12:
            hour = 0
    exact = bool(period_name) or hour >= 12 or hour == 0
    if not exact and 1 <= hour <= 5:
        hour, exact = hour + 12, True  # nobody means three in the morning without saying so
    return _Clock(hour, minute, exact)


def _day_of(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError as exc:
        raise ReminderError(f"没有 {month} 月 {day} 日这一天") from exc


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def _weekday_list(text: str) -> tuple[int, ...]:
    text = re.sub(rf"每|{_WEEK}|\s", "", text)
    found: list[int] = []
    span = False
    for char in text:
        if char in "到至-~":
            span = True
            continue
        if char in "、,，和及":
            continue
        value = int(char) if char.isdecimal() else "一二三四五六日".find(char.replace("天", "日")) + 1
        if span and found and value > found[-1]:
            found.extend(range(found[-1] + 1, value))
        found.append(value)
        span = False
    return tuple(sorted(set(found)))


@dataclass(slots=True)
class _Repeat:
    rule: ReminderRule
    implied: str = ""


def _read_repeat(line: _Line, today: date, now: int) -> _Repeat | None:
    """The part that says how often, without the time of day."""
    match = line.take(rf"每(?:隔)?\s*(?:(?P<n>{_N})\s*个?|个)?\s*(?P<half>半)?\s*个?\s*(?P<unit>小时|钟头|分钟)")
    if match is not None:
        seconds = _UNITS[match["unit"]] // 2 if match["half"] else _number(match["n"] or "1") * _UNITS[match["unit"]]
        if seconds < 60:
            raise ReminderError("提醒最密一分钟一次")
        return _Repeat(ReminderRule("every", at=now + seconds, seconds=seconds))
    match = line.take(rf"每(?P<gap>隔)?\s*(?P<n>{_N})\s*(?P<unit>天|日|个?(?:周|星期|礼拜))(?P<day>{_WEEKDAY})?|隔(?P<other>天|日|周)")
    if match is not None:
        count = 2 if match["other"] else _number(match["n"]) + bool(match["gap"])
        unit = match["other"] or match["unit"]
        weeks = unit not in ("天", "日")
        start = today
        if weeks:
            chosen = match["day"] or (following[1] if (following := line.take(rf"{_WEEK}({_WEEKDAY})")) else None)
            if chosen:
                start = today + timedelta(days=(_weekday_list(chosen)[0] - today.isoweekday()) % 7)
        return _Repeat(ReminderRule("daily", every=count * (7 if weeks else 1), start=start.isoformat()))
    if line.take(r"(?:每(?:个|天)?)?(?:工作日|上班日)|每天上班"):
        return _Repeat(ReminderRule("workdays"))
    if line.take(rf"每(?:个)?(?:{_WEEK})?周?末"):
        return _Repeat(ReminderRule("weekly", days=(6, 7)))
    match = line.take(rf"每(?:个)?\s*{_WEEK}\s*(?P<days>{_WEEKDAYS}(?:(?:\s*[、,和及到至~-]\s*(?:每?{_WEEK})?|{_WEEK})?{_WEEKDAYS})*)")
    if match is not None:
        return _Repeat(ReminderRule("weekly", days=_weekday_list(match["days"])))
    match = line.take(rf"(?<!每)(?P<days>{_WEEK}一\s*[到至~-]\s*{_WEEK}?[五六日天]{_NOT_CLOCK})")
    if match is not None:
        return _Repeat(ReminderRule("weekly", days=_weekday_list(match["days"])))
    if line.take(rf"每(?:个)?{_WEEK}(?![报刊])"):
        return _Repeat(ReminderRule("weekly", days=(today.isoweekday(),)))
    lunar = _read_lunar(line)
    if lunar is not None:
        return _Repeat(lunar)
    match = line.take(rf"每年(?:的)?\s*(?:公历|阳历)?\s*(?P<month>{_N})\s*月\s*(?P<day>{_N})\s*[号日]?")
    if match is not None:
        month, day = _number(match["month"]), _number(match["day"])
        _day_of(2024, month, day) if 1 <= month <= 12 else _day_of(2024, 13, day)
        return _Repeat(ReminderRule("yearly", month=month, day=day))
    match = line.take(rf"每(?:个)?月(?:的)?\s*(?:(?P<end>底|末|最后一天)|(?P<days>{_N}\s*[号日]?(?:\s*[、,和及]\s*{_N}\s*[号日])*)(?<=[号日]))")
    if match is not None:
        days = (31,) if match["end"] else tuple(sorted({_number(item) for item in re.findall(_N, match["days"])}))
        if not all(1 <= day <= 31 for day in days):
            raise ReminderError("每个月只有 1 到 31 号")
        return _Repeat(ReminderRule("monthly", days=days))
    if line.take(r"每(?:个)?月(?!初|经|报|刊)"):
        return _Repeat(ReminderRule("monthly", days=(today.day,)))
    match = line.take(r"每天|每日(?!新闻)|天天|每(?P<part>早|晚)(?:上)?")
    if match is not None:
        return _Repeat(ReminderRule("daily"), {"早": "早上", "晚": "晚上"}.get(match["part"] or "", ""))
    return None


def _read_lunar(line: _Line) -> ReminderRule | None:
    match = line.take(rf"(?:每年)?(?:的)?\s*(?:农历|阴历|旧历)的?\s*闰?(?P<month>{_LUNAR_MONTH})\s*(?P<day>{_LUNAR_DAY})[日号]?"
                      rf"|(?:每年)?(?:的)?\s*(?P<month2>{_LUNAR_MONTH})(?P<day2>初[一二三四五六七八九十]|廿[一二三四五六七八九]?)"
                      rf"|(?:每年)?(?:的)?\s*(?P<month3>[正腊冬]月)(?P<day3>{_LUNAR_DAY})[日号]?")
    if match is not None:
        name = (match["month"] or match["month2"] or match["month3"]).removesuffix("月")
        month = {"正": 1, "冬": 11, "腊": 12}.get(name) or _number(name)
        day = _number((match["day"] or match["day2"] or match["day3"]).removeprefix("初"))
        if not 1 <= month <= 12 or not 1 <= day <= 30:
            raise ReminderError("农历没有这一天")
        return ReminderRule("lunar", month=month, day=day)
    match = line.take(rf"(?:每年|农历|阴历)(?:的)?\s*{_FESTIVAL}")
    return _festival(match["name"]) if match is not None else None


def _festival(name: str, clock: str = "") -> ReminderRule:
    kind, (month, day) = ("lunar", _FESTIVALS[name]) if name in _FESTIVALS else ("yearly", _SOLAR_FESTIVALS[name])
    return ReminderRule(kind, time=clock, month=month, day=day)


@dataclass(slots=True)
class _Day:
    day: date
    implied: str = ""
    # A day that was not named exactly moves on when it is already over.
    later: date | None = None


def _read_day(line: _Line, today: date) -> _Day | None:
    match = line.take(r"(?:今天|今日|今(?=[早晚])|明天|明日|明(?=[早晚])|大后天|后天|昨天|前天)(?P<part>[早晚](?!饭|餐|班|会|点)上?)?")
    if match is not None:
        word = match.group()
        ahead = 3 if word.startswith("大") else 2 if word.startswith("后") else 1 if word.startswith("明") else 0 if word.startswith("今") else -1
        return _Day(today + timedelta(days=ahead), {"早": "早上", "晚": "晚上"}.get((match["part"] or "")[:1], ""))
    match = line.take(rf"(?P<n>{_N}|半)\s*个?\s*(?P<unit>天|日|周|星期|礼拜|月|年)(?:之|以)?后")
    if match is not None:
        count = 0 if match["n"] == "半" else _number(match["n"])
        unit = match["unit"]
        if match["n"] == "半" and unit != "年":
            raise ReminderError("请写清楚是几天后")
        months = (6 if match["n"] == "半" else count * 12) if unit == "年" else count
        if months > 240 or count > 7300:
            raise ReminderError("最多提前 20 年设置提醒")
        return _Day(_add_months(today, months) if unit in ("月", "年") else today + timedelta(days=count * (1 if unit in ("天", "日") else 7)))
    match = line.take(r"(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)")
    if match is not None:
        return _Day(_day_of(int(match["y"]), int(match["m"]), int(match["d"])))
    match = line.take(rf"(?:(?P<rel>今|明|后)年|(?P<y>\d{{4}})\s*年)?\s*(?P<m>{_N})\s*月\s*(?P<d>{_N})\s*[号日]?"
                      rf"(?:\s*(?:到|至|-|~)\s*(?:{_N}\s*月\s*)?{_N}\s*[号日])?") or line.take(
        r"(?<![\d/])(?P<rel>)(?P<y>)(?P<m>\d{1,2})/(?P<d>\d{1,2})(?=\s)")
    if match is not None:
        month, number = _number(match["m"]), _number(match["d"])
        named = {"今": today.year, "明": today.year + 1, "后": today.year + 2}.get(match["rel"] or "") or (int(match["y"]) if match["y"] else None)
        if named is not None:
            return _Day(_day_of(named, month, number))
        year = today.year
        while month == 2 and number == 29 and not calendar.isleap(year):
            year += 1
        day = _day_of(year, month, number)
        following = year + (4 if month == 2 and number == 29 else 1)
        return _Day(day, later=_day_of(following, month, number)) if day >= today else _Day(_day_of(following, month, number))
    match = line.take(rf"下个?(?P<unit>月|{_WEEK})(?=\s)")
    if match is not None:  # no day named: the first one of it
        return _Day(_add_months(today.replace(day=1), 1) if match["unit"] == "月" else today + timedelta(days=7 - today.weekday()))
    match = line.take(rf"(?P<rel>下下|下|这|本)?个?月(?:(?P<end>底|末|最后一天)|(?P<d>{_N})\s*[号日])")
    if match is not None:
        base = _add_months(today.replace(day=1), {"下": 1, "下下": 2}.get(match["rel"] or "", 0))
        last = calendar.monthrange(base.year, base.month)[1]
        return _Day(_day_of(base.year, base.month, last if match["end"] else _number(match["d"])))
    match = line.take(rf"(?P<d>{_N})\s*(?:号(?![楼线门店机码房院文桌])|日(?=\s|$|[早晚中上下凌,]))")
    if match is not None:
        number = _number(match["d"])
        if not 1 <= number <= 31:
            raise ReminderError(f"没有 {number} 号")
        options = [base.replace(day=number) for base in (_add_months(today.replace(day=1), step) for step in range(4))
                   if number <= calendar.monthrange(base.year, base.month)[1]]
        options = [day for day in options if day >= today]
        return _Day(options[0], later=options[1])
    match = line.take(rf"(?P<rel>下下|下|这|本)?个?(?:{_WEEK}(?P<d>{_WEEKDAY})|周末)")
    if match is not None:
        weekday = _weekday_list(match["d"])[0] if match["d"] else 6
        monday = today - timedelta(days=today.weekday())
        if match["rel"]:
            return _Day(monday + timedelta(days=weekday - 1 + {"下": 7, "下下": 14}.get(match["rel"], 0)))
        day = today + timedelta(days=(weekday - today.isoweekday()) % 7)
        return _Day(day, later=day + timedelta(days=7))
    return None


def _read_delay(line: _Line) -> int | None:
    """"半小时后", "一个半小时后", "1 小时 20 分钟后", "过十分钟"."""
    part = rf"(?:(?P<n{{0}}>\d+\.\d+|{_N})\s*个?\s*(?P<half{{0}}>半)?|(?P<only{{0}}>半)\s*个?)\s*(?P<unit{{0}}>小时|钟头|分钟)"
    both = f"{part.format(1)}(?P<tail>半)?(?:\\s*{part.format(2)})?"
    match = line.take(rf"(?:再)?过\s*{both}(?:(?:之|以)?后)?|一刻钟(?:之|以)?后".replace("一刻钟", "(?P<quarter>一刻钟)")) or line.take(
        rf"{both}(?:之|以)?后")
    if match is None:
        return None
    groups = match.groupdict()
    if groups.get("quarter"):
        return 900
    total = 0.0
    for index in ("1", "2"):
        unit = groups.get(f"unit{index}")
        if unit:
            amount = groups[f"n{index}"] or "0"
            count = 0.5 if groups[f"only{index}"] else (float(amount) if "." in amount else _number(amount)) + (
                0.5 if groups[f"half{index}"] else 0)
            total += count * _UNITS[unit]
    if groups.get("tail"):
        total += _UNITS[groups["unit1"] or "小时"] / 2
    return int(total)


def _title(text: str) -> str:
    text = " ".join(text.split())
    edges = " ,，。.;；:：、!！-—~"
    while True:
        text = text.strip(edges)
        shorter = re.sub(r"^(?:请|麻烦)?(?:你)?(?:记得|别忘了|别忘记|不要忘了|不要忘记)?(?:提醒|通知|喊|叫)我(?:一下|一声)?|^(?:记得|别忘了|别忘记|不要忘了|不要忘记)"
                         r"|^请?(?:在|于)?(?=\s)|^(?:的时候|时候|需要|要(?![点求闻事是素紧])|该|的)(?=.)|(?:的时候)?(?:提醒|通知|喊|叫)我(?:一下|一声)?$|\s提醒$", "", text)
        if shorter == text:
            return text if len(text) <= TITLE_LENGTH else text[:TITLE_LENGTH - 1] + "…"
        text = shorter


def _shift(rule: ReminderRule, minutes: int) -> ReminderRule:
    """The same rule some minutes earlier."""
    hour, minute = (int(part) for part in rule.time.split(":"))
    clock = hour * 60 + minute - minutes
    fields = {**rule.payload(), "time": f"{clock % 1440 // 60:02d}:{clock % 1440 % 60:02d}"}
    if clock < 0:
        if rule.kind == "weekly":
            fields["days"] = sorted((day - 2) % 7 + 1 for day in rule.days)
        elif "before" in fields:
            fields["before"] = rule.before + 1
        elif rule.kind != "daily":
            raise ReminderError("提前之后落到了前一天，请直接写提醒的时间")
    fields.pop("kind")
    return ReminderRule(rule.kind, **{**fields, **({"days": tuple(fields["days"])} if "days" in fields else {})})


def parse_reminder_text(text: str, now: int, zone: ZoneInfo) -> ParsedReminder:
    """Title, rule and the next three times, or a ``ReminderError`` in plain Chinese."""
    if not isinstance(text, str) or not text.strip():
        raise ReminderError("请写上要提醒的事和时间")
    if len(text) > 500:
        raise ReminderError("太长了，一条提醒请写在 500 个字以内")
    line = _Line(text.strip())
    today = datetime.fromtimestamp(now, zone).date()
    ahead = line.take(rf"提前\s*(?:(?P<n>{_N})\s*个?\s*(?P<unit>天|日|周|星期|礼拜|小时|钟头|分钟)|(?P<half>半)\s*个?小时)")
    ahead_days = ahead_minutes = 0
    if ahead is not None:
        unit = ahead["unit"] or "分钟"
        amount = 30 if ahead["half"] else _number(ahead["n"])
        if unit in _UNITS:
            ahead_minutes = amount * _UNITS[unit] // 60
        else:
            ahead_days = amount * (1 if unit in ("天", "日") else 7)

    repeat = _read_repeat(line, today, now)
    if repeat is not None:
        rule = _finish_repeat(repeat, line, ahead_days, ahead_minutes)
    else:
        rule = ReminderRule("once", at=_read_moment(line, today, now, zone) - ahead_days * 86400 - ahead_minutes * 60)
        if rule.at <= now:
            raise ReminderError("提前之后的时间已经过去了" if ahead is not None else "这个时间已经过去了")
        if rule.at > now + MAX_FUTURE_SECONDS:
            raise ReminderError("最多提前 20 年设置提醒")
    title = _title(line.shown)
    if re.match(r"每(?!日|个人|人)", title):
        raise ReminderError(HELP_REPEAT)
    if not title:
        raise ReminderError("还没写要提醒什么事")
    note = WORKDAY_NOTE if rule.kind == "workdays" else (
        "闰月不是每年都有，按普通的月份提醒。" if rule.kind == "lunar" and "闰" in text else "")
    return ParsedReminder(title, rule, tuple(next_times(rule, zone, now)), describe_rule(rule, zone, now), note)


def _finish_repeat(repeat: _Repeat, line: _Line, ahead_days: int, ahead_minutes: int) -> ReminderRule:
    rule = repeat.rule
    if rule.kind == "every":
        if ahead_days or ahead_minutes:
            raise ReminderError("隔一段时间重复的提醒不能再提前")
        return rule
    clock = _read_clock(line, repeat.implied) or _Clock(*DEFAULT_CLOCK, exact=False, given=False)
    # A repeated reminder stays on its day: midnight at the end of it is 23:59.
    hour, minute = (23, 59) if clock.hour == 24 else (clock.hour % 24, clock.minute)
    fields: dict[str, Any] = {name: getattr(rule, name) for name in ("every", "start", "days", "month", "day")}
    if ahead_days:
        if rule.kind not in ("monthly", "yearly", "lunar"):
            raise ReminderError("只有每月、每年和农历的提醒可以提前几天")
        if ahead_days > 60:
            raise ReminderError("最多提前 60 天")
    rule = ReminderRule(rule.kind, time=f"{hour:02d}:{minute:02d}", before=ahead_days, **fields)
    if ahead_minutes >= 1440:
        raise ReminderError("提前一天以上请写成“提前几天”")
    return _shift(rule, ahead_minutes) if ahead_minutes else rule


def _read_moment(line: _Line, today: date, now: int, zone: ZoneInfo) -> int:
    delay = _read_delay(line)
    if delay is not None:
        return now + delay
    named = _read_day(line, today)
    festival = None
    clock = _read_clock(line, named.implied if named is not None else "")
    if named is None and clock is None:
        # "中秋节 给妈妈打电话": a festival counts as the day only when no other was given.
        festival = line.take(rf"^\s*{_FESTIVAL}(?=\s)")
        if festival is None:
            raise ReminderError(HELP_REPEAT if "每" in line.plain else HELP)
        return next_times(_festival(festival["name"], "09:00"), zone, now, 1)[0]

    def moment(day: date, hour: int, minute: int) -> int:
        return int(resolve_local(day + timedelta(days=hour // 24), datetime_time(hour % 24, minute), zone).timestamp())

    day = named.day if named is not None else today
    if clock is None:
        at = moment(day, *DEFAULT_CLOCK)
        if at <= now and named is not None and named.later is not None:
            at = moment(named.later, *DEFAULT_CLOCK)
        if at <= now and day == today:
            raise ReminderError("请写上几点，例如“今天下午五点”")
        return at
    at = moment(day, clock.hour, clock.minute)
    if at <= now and not clock.exact:
        at = moment(day, clock.hour + 12, clock.minute)  # "8 点" said at noon means this evening
    if at <= now and (named is None or named.later is not None):
        at = moment(named.later if named is not None and named.later is not None else day + timedelta(days=1), clock.hour, clock.minute)
    return at
