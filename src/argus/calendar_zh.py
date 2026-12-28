"""The Chinese calendar: lunar dates, festivals, solar terms and working days."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from lunardate import LunarDate  # type: ignore[import-untyped]

from .solar import solar_longitude

_LUNAR_NAMES = {
    (1, 1): "春节", (1, 15): "元宵节", (5, 5): "端午节", (7, 7): "七夕",
    (7, 15): "中元节", (8, 15): "中秋节", (9, 9): "重阳节", (12, 8): "腊八节", (12, 23): "小年",
}
_SOLAR_NAMES = {(1, 1): "元旦", (5, 1): "劳动节", (10, 1): "国庆节", (12, 25): "圣诞节"}
_TERMS = {4: ("清明", 15.0), 12: ("冬至", 270.0)}
_DIGITS = "一二三四五六七八九十"
MONTH_NAMES = ("正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月")

# Days off and make-up working days as published by the State Council, whole
# years only. 2026: 国办发明电〔2025〕7号, 2027: 国办发明电〔2026〕10号, both on gov.cn.
# The notice for a year appears in the autumn before it; add it here.
_DAYS_OFF = {
    2026: (((1, 1), (1, 3)), ((2, 15), (2, 23)), ((4, 4), (4, 6)), ((5, 1), (5, 5)), ((6, 19), (6, 21)), ((9, 25), (9, 27)),
           ((10, 1), (10, 7))),
    2027: (((1, 1), (1, 3)), ((2, 5), (2, 13)), ((4, 3), (4, 5)), ((5, 1), (5, 5)), ((6, 9), (6, 9)), ((9, 15), (9, 15)),
           ((10, 1), (10, 7))),
}
_WORKING_WEEKENDS = {
    2026: {(1, 4), (2, 14), (2, 28), (5, 9), (9, 20), (10, 10)},
    2027: {(1, 31), (2, 14), (5, 8), (9, 26), (10, 9)},
}


def lunar_date(day: date) -> tuple[int, int, int, bool]:
    """Lunar year, month, day and whether the month is a leap month."""
    lunar = LunarDate.from_solar_date(day.year, day.month, day.day)
    return int(lunar.year), int(lunar.month), int(lunar.day), bool(lunar.isLeapMonth)


def lunar_day_name(day: int) -> str:
    if day <= 10:
        return f"初{_DIGITS[day - 1]}"
    if day in (20, 30):
        return "二十" if day == 20 else "三十"
    return f"{'十' if day < 20 else '廿'}{_DIGITS[day % 10 - 1]}"


def lunar_name(month: int, day: int, leap: bool = False) -> str:
    return f"{'闰' if leap else ''}{MONTH_NAMES[month - 1]}{lunar_day_name(day)}"


def ends_lunar_month(day: date) -> bool:
    return lunar_date(day + timedelta(days=1))[2] == 1


def _solar_term(day: date) -> str | None:
    """清明 and 冬至 fall on the day in Beijing on which the sun reaches their longitude."""
    if day.month not in _TERMS:
        return None
    name, longitude = _TERMS[day.month]
    start = datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() - 8 * 3600
    return name if solar_longitude(start) < longitude <= solar_longitude(start + 86400) else None


def festivals(day: date) -> list[str]:
    _, month, lunar_day, leap = lunar_date(day)
    names = [_SOLAR_NAMES.get((day.month, day.day)), None if leap else _LUNAR_NAMES.get((month, lunar_day)), _solar_term(day)]
    if month == 12 and ends_lunar_month(day):
        names.append("除夕")
    return [name for name in names if name]


def holidays_known(year: int) -> bool:
    return year in _DAYS_OFF


def is_workday(day: date) -> bool:
    """Follows the official holiday plan where it is known, otherwise Monday to Friday."""
    key = (day.month, day.day)
    if key in _WORKING_WEEKENDS.get(day.year, ()):
        return True
    if any(first <= key <= last for first, last in _DAYS_OFF.get(day.year, ())):
        return False
    return day.isoweekday() <= 5


def calendar_context(day: date) -> dict[str, str]:
    year, month, lunar_day, leap = lunar_date(day)
    names = festivals(day)
    return {
        "lunar": f"农历{year}年{lunar_name(month, lunar_day, leap)}",
        "festivals": f"节日：{'、'.join(names)}。" if names else "",
    }
