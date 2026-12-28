"""One line of plain Chinese becomes a title, a rule and the next three times."""
from __future__ import annotations

import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from argus.reminder_rules import ReminderError, ReminderRule, advance_note, next_time, next_times, parse_rule
from argus.reminder_text import parse_reminder_text

ZONE = ZoneInfo("Asia/Shanghai")
NOW = int(datetime(2026, 12, 28, 14, 20, tzinfo=ZONE).timestamp())  # a Monday afternoon


def shown(at: int) -> str:
    return f"{datetime.fromtimestamp(at, ZONE):%Y-%m-%d %H:%M}"


class ReminderTextTests(unittest.TestCase):
    def check(self, cases: tuple[tuple[str, str, str, str], ...]) -> None:
        for text, title, schedule, first in cases:
            with self.subTest(text=text):
                parsed = parse_reminder_text(text, NOW, ZONE)
                self.assertEqual((title, schedule, first), (parsed.title, parsed.schedule, shown(parsed.next_times[0])))
                self.assertEqual(parsed.rule, parse_rule(parsed.payload()["rule"]))

    def test_one_time(self) -> None:
        self.check((
            ("明天下午三点 选课", "选课", "12月29日 周二 15:00", "2026-12-29 15:00"),
            ("半小时后 关火", "关火", "12月28日 周一 14:50", "2026-12-28 14:50"),
            ("一个半小时后叫我收衣服", "收衣服", "12月28日 周一 15:50", "2026-12-28 15:50"),
            ("2.5小时后 看看", "看看", "12月28日 周一 16:50", "2026-12-28 16:50"),
            ("过十分钟 翻面", "翻面", "12月28日 周一 14:30", "2026-12-28 14:30"),
            ("今晚8点半看球", "看球", "12月28日 周一 20:30", "2026-12-28 20:30"),
            ("今晚十二点 抢票", "抢票", "12月29日 周二 00:00", "2026-12-29 00:00"),
            ("8点 看球", "看球", "12月28日 周一 20:00", "2026-12-28 20:00"),
            ("上午10点 会议", "会议", "12月29日 周二 10:00", "2026-12-29 10:00"),
            ("十二点半 吃饭", "吃饭", "12月29日 周二 12:30", "2026-12-29 12:30"),
            ("周五 交报告", "交报告", "2027年1月1日 周五 09:00", "2027-01-01 09:00"),
            ("下周五下午2点 看牙医", "看牙医", "2027年1月8日 周五 14:00", "2027-01-08 14:00"),
            ("三天后下午两点 面试", "面试", "12月31日 周四 14:00", "2026-12-31 14:00"),
            ("月底 交房租", "交房租", "12月31日 周四 09:00", "2026-12-31 09:00"),
            ("15号 还款", "还款", "2027年1月15日 周五 09:00", "2027-01-15 09:00"),
            ("30号 坐10号线去办事", "坐10号线去办事", "12月30日 周三 09:00", "2026-12-30 09:00"),
            ("1月5日下午2点开会 提前半小时", "开会", "2027年1月5日 周二 13:30", "2027-01-05 13:30"),
            ("明天下午３：３０　开会", "开会", "12月29日 周二 15:30", "2026-12-29 15:30"),
            ("请在明天下午两点提醒我打电话给银行", "打电话给银行", "12月29日 周二 14:00", "2026-12-29 14:00"),
            ("明天 提交每周报告", "提交每周报告", "12月29日 周二 09:00", "2026-12-29 09:00"),
            ("明天 发通知", "发通知", "12月29日 周二 09:00", "2026-12-29 09:00"),
            ("明天 要点整理", "要点整理", "12月29日 周二 09:00", "2026-12-29 09:00"),
            ("中秋节 寄月饼", "寄月饼", "2027年9月15日 周三 09:00", "2027-09-15 09:00"),
        ))

    def test_repeated(self) -> None:
        self.check((
            ("每周一 9 点 交周报", "交周报", "每周一 09:00", "2027-01-04 09:00"),
            ("每周一三五 7点 跑步", "跑步", "每周一、周三、周五 07:00", "2026-12-30 07:00"),
            ("每周一到周五 9:00 站会", "站会", "周一到周五 09:00", "2026-12-29 09:00"),
            ("每周一三点开会", "开会", "每周一 15:00", "2026-12-28 15:00"),
            ("每周末上午十点 打扫", "打扫", "每周末 10:00", "2027-01-02 10:00"),
            ("每两周周五下午5点 大扫除", "大扫除", "每 2 周的周五 17:00", "2027-01-01 17:00"),
            ("每月 25 号还信用卡", "还信用卡", "每月 25 号 09:00", "2027-01-25 09:00"),
            ("每月1号和15号 上午10点 盘点", "盘点", "每月 1 号、15 号 10:00", "2027-01-01 10:00"),
            ("每月最后一天 对账", "对账", "每月最后一天 09:00", "2026-12-31 09:00"),
            ("每天早8点 吃药", "吃药", "每天 08:00", "2026-12-29 08:00"),
            ("每天晚上早一点睡 11点", "早一点睡", "每天 23:00", "2026-12-28 23:00"),
            ("每隔一天 浇花", "浇花", "每 2 天 09:00", "2026-12-30 09:00"),
            ("每两小时 喝水", "喝水", "每 2 小时", "2026-12-28 16:20"),
            ("每个工作日 8:30 打卡", "打卡", "每个工作日 08:30", "2026-12-29 08:30"),
            ("每年3月5日 结婚纪念日 提前一周", "结婚纪念日", "每年 3月5日，提前 7 天 09:00", "2027-02-26 09:00"),
            ("农历八月十五 妈妈生日 提前三天", "妈妈生日", "每年农历八月十五，提前 3 天 09:00", "2027-09-12 09:00"),
            ("腊月二十三 祭灶", "祭灶", "每年农历腊月廿三 09:00", "2027-01-30 09:00"),
            ("每年除夕 下午6点 给爸妈打电话", "给爸妈打电话", "每年除夕 18:00", "2027-02-05 18:00"),
            ("每周一 0:10 检查 提前半小时", "检查", "每周日 23:40", "2027-01-03 23:40"),
        ))

    def test_three_times_are_previewed(self) -> None:
        parsed = parse_reminder_text("每个工作日 8:30 打卡", int(datetime(2027, 2, 3, 12, tzinfo=ZONE).timestamp()), ZONE)
        # New Year 2027: off from the 5th to the 13th, the 14th is a working Sunday.
        self.assertEqual(["2027-02-04 08:30", "2027-02-14 08:30", "2027-02-15 08:30"], [shown(at) for at in parsed.next_times])
        self.assertIn("国务院", parsed.payload()["note"])
        self.assertEqual(1, len(parse_reminder_text("明天 选课", NOW, ZONE).next_times))

    def test_what_is_not_understood_is_said_plainly(self) -> None:
        for text, words in (
            ("买牛奶", "什么时候"), ("明天", "什么事"), ("今天 交报告", "几点"), ("昨天 开会", "过去"), ("每季度 总结", "多久"),
            ("2月30日 某事", "没有 2 月 30 日"), ("25:00 某事", "没有 25:00"), ("每天 8:00、20:00 吃药", "一个时间"), ("", "请写"),
            ("30年后 打开信", "20 年"), ("每天提前两天 某事", "提前"), ("x" * 501, "太长"),
        ):
            with self.subTest(text=text[:20]):
                with self.assertRaisesRegex(ReminderError, words):
                    parse_reminder_text(text, NOW, ZONE)


class ReminderRuleTests(unittest.TestCase):
    def dates(self, rule: ReminderRule, start: datetime, count: int = 3) -> list[str]:
        return [shown(at)[:10] for at in next_times(rule, ZONE, int(start.timestamp()), count)]

    def test_short_months_and_leap_years_use_the_last_day(self) -> None:
        start = datetime(2027, 1, 1, tzinfo=ZONE)
        self.assertEqual(["2027-01-30", "2027-02-28", "2027-03-30"], self.dates(ReminderRule("monthly", time="09:00", days=(30,)), start))
        self.assertEqual(["2027-02-28", "2028-02-29", "2029-02-28"],
                         self.dates(ReminderRule("yearly", time="09:00", month=2, day=29), start))

    def test_lunar_birthdays(self) -> None:
        # The sixth month of 2025 comes twice; the birthday is kept once.
        self.assertEqual(["2025-06-30", "2026-07-19"],
                         self.dates(ReminderRule("lunar", time="09:00", month=6, day=6), datetime(2025, 1, 1, tzinfo=ZONE), 2))
        # The twelfth month had 29 days in the year before 2026 and 30 in the one before 2028.
        self.assertEqual(["2026-02-16", "2027-02-05", "2028-01-25"],
                         self.dates(ReminderRule("lunar", time="09:00", month=12, day=30), datetime(2026, 1, 1, tzinfo=ZONE)))

    def test_advance_names_the_day_itself(self) -> None:
        rule = ReminderRule("lunar", time="09:00", month=8, day=15, before=3)
        at = next_time(rule, ZONE, NOW)
        assert at is not None
        self.assertEqual("还有 3 天：9月15日 周三（农历八月十五）", advance_note(rule, at, ZONE))
        self.assertEqual("", advance_note(ReminderRule("daily", time="09:00"), at, ZONE))

    def test_interval_goes_on_from_its_beginning(self) -> None:
        rule = ReminderRule("every", at=1000, seconds=600)
        self.assertEqual([1000, 1600, 2200], next_times(rule, ZONE, 0))
        self.assertEqual(2200, next_time(rule, ZONE, 1600))
        self.assertIsNone(next_time(ReminderRule("once", at=1000), ZONE, 1000))

    def test_rules_from_a_page_are_checked(self) -> None:
        for bad in ({"kind": "sometimes"}, {"kind": "weekly", "time": "09:00", "days": []}, {"kind": "weekly", "time": "9", "days": [1]},
                    {"kind": "weekly", "time": "09:00", "days": [8]}, {"kind": "yearly", "time": "09:00", "month": 2, "day": 30},
                    {"kind": "every", "at": 1, "seconds": 5}, {"kind": "daily", "time": "09:00", "every": 3},
                    {"kind": "once", "at": 5, "days": [1]}, {"kind": "lunar", "time": "09:00", "month": 1, "day": 1, "before": 99}):
            with self.subTest(bad=bad), self.assertRaises(ReminderError):
                parse_rule(bad)


if __name__ == "__main__":
    unittest.main()
