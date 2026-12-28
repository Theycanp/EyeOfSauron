from __future__ import annotations

import asyncio
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from argus.database import Database
from argus.delivery import absence_message, channel_gap_message, clock, night_priority, useful_until
from argus.models import AlertCandidate
from argus.notifier import NotifyError
from argus.service import ArgusService

ZONE = ZoneInfo("Asia/Shanghai")


def at(day: int, hour: float) -> int:
    return int(datetime(2026, 11, day, tzinfo=ZONE).timestamp() + hour * 3600)


def alert(key: str, *, rule: str = "attention.event", category: str = "news", priority: int = 4, **extra: object) -> AlertCandidate:
    return AlertCandidate(rule_id=rule, dedupe_key=key, title=key, message=f"{key} 的内容", priority=priority, tags=(),
                          click_url="", topic="eos", category=category, **extra)  # type: ignore[arg-type]


class PhraseTests(unittest.TestCase):
    def test_times_are_said_as_people_say_them(self) -> None:
        self.assertEqual("10:15", clock(at(3, 10.25), at(3, 20), ZONE))
        self.assertEqual("昨天 23:30", clock(at(3, 23.5), at(4, 0.5), ZONE))
        self.assertEqual("11月3日 10:15", clock(at(3, 10.25), at(6, 8), ZONE))

    def test_absence_and_gap(self) -> None:
        title, message = absence_message(at(3, 17), at(4, 12), ZONE)
        self.assertEqual("EOS 停了 19 小时，刚恢复", title)
        self.assertIn("昨天 17:00 到 12:00", message)
        title, message = channel_gap_message(at(3, 10), at(4, 15), [f"消息{i}" for i in range(10)], ZONE)
        self.assertEqual("通知中断了 29 小时，有 10 条已过时", title)
        self.assertIn("另有 2 条", message)

    def test_usefulness_and_night(self) -> None:
        self.assertLess(useful_until("weather.nowcast", 0), useful_until("weather.daily", 0))
        self.assertLess(useful_until("attention.event", 0), useful_until("reminder.manual", 0))
        self.assertEqual([2, 5, 2, 4, 4], [night_priority("news", 5), night_priority("news", 5, wakes=True), night_priority("system", 4),
                                           night_priority("weather", 4), night_priority("reminders", 4)])


class Phone:
    """A push server that can be switched off."""

    def __init__(self) -> None:
        self.up = True
        self.kind = "transport"
        self.sent: list[tuple[str, str, int]] = []

    def publish(self, message) -> None:  # type: ignore[no-untyped-def]
        if not self.up:
            raise NotifyError("down", retryable=True, failure_kind=self.kind)
        self.sent.append((message.title, message.message, message.priority))


class QueueTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(Path(directory.name) / "state.db")
        self.addCleanup(self.database.close)
        self.phone = Phone()
        self.now = at(3, 10)

    def put(self, candidate: AlertCandidate) -> bool:
        with self.database.unit_of_work():
            return self.database._insert_alert(candidate, None, self.now)

    def deliver(self, until: int, step: int = 60) -> None:
        """Run the real delivery step on a clock of our own."""
        import argus.service as module
        service = SimpleNamespace(
            notifier=self.phone, database=self.database,
            config=SimpleNamespace(service=SimpleNamespace(delivery_lease_seconds=60, max_delivery_retry_seconds=3600),
                                   ntfy=SimpleNamespace(default_topic="eos")))
        original = module.now_epoch
        module.now_epoch = lambda: self.now  # type: ignore[assignment]
        try:
            while self.now <= until:
                for _ in range(20):
                    if not asyncio.run(ArgusService.deliver_one(service)):  # type: ignore[arg-type]
                        break
                self.now += step
        finally:
            module.now_epoch = original

    def test_an_outage_of_a_day_loses_only_what_became_useless(self) -> None:
        """3 November 2026: ten messages died in 29 hours without the push server."""
        self.phone.up = False
        self.put(alert("马上下雨", rule="weather.nowcast", category="weather"))
        self.put(alert("日报", rule="digest.daily", priority=3))
        self.put(alert("地震", priority=5))
        self.deliver(at(4, 9), step=300)
        self.phone.up = True
        self.deliver(at(4, 9.2))
        titles = [title for title, _, _ in self.phone.sent]
        self.assertEqual({"日报", "地震"}, set(titles[:-1]))
        self.assertTrue(titles[-1].startswith("通知中断了 23 小时，有 1 条已过时"), titles[-1])
        self.assertIn("· 马上下雨", self.phone.sent[-1][1])
        self.assertTrue(self.phone.sent[0][1].startswith("（昨天 10:00 的消息，通知中断后补发）"))
        self.now += 3600
        self.deliver(self.now + 60)
        self.assertEqual(len(titles), len(self.phone.sent), "the gap is told once")

    def test_a_short_hiccup_is_not_worth_a_message(self) -> None:
        self.phone.up = False
        self.put(alert("地震"))
        self.deliver(self.now + 120)
        self.phone.up = True
        self.deliver(self.now + 600)
        self.assertEqual([("地震", "地震 的内容", 4)], self.phone.sent)

    def test_a_refused_token_keeps_the_messages(self) -> None:
        self.phone.up, self.phone.kind = False, "channel_rejected"
        self.put(alert("地震"))
        self.deliver(self.now + 5 * 3600, step=300)
        self.assertEqual(1, self.database.status()["outbox"].get("pending"))

    def test_news_is_silent_at_night_unless_extreme(self) -> None:
        self.now = at(3, 23.5)
        self.put(alert("默认照响"))
        self.assertEqual(4, self.database.list_alerts()[0]["priority"])
        self.database.preferences.set_quiet_hours("23:00", "07:00", "owner", self.now)
        for key, priority in (("普通", 4), ("极重大", 5)):
            self.put(alert(key, priority=priority, wakes=priority == 5))
        self.put(alert("服药", rule="reminder.manual", category="reminders"))
        self.assertEqual({"默认照响": 4, "普通": 2, "极重大": 5, "服药": 4},
                         {str(row["title"]): row["priority"] for row in self.database.list_alerts()})
        self.database.preferences.set_quiet_hours("23:00", "07:00", "owner", self.now, enabled=False)
        self.put(alert("不设静音"))
        self.assertEqual(4, self.database.list_alerts()[0]["priority"])

    def test_the_night_is_told_once_in_the_morning(self) -> None:
        self.now = at(4, 2)
        self.database.preferences.set_quiet_hours("23:00", "07:00", "owner", self.now)
        for key in ("美联储加息", "日本强震"):
            self.put(alert(key, event_key=key))
        self.put(alert("战争爆发", event_key="war", priority=5, wakes=True))
        self.assertFalse(self.database.queue_morning_news("eos", at(4, 6.5)), "still night")
        self.assertTrue(self.database.queue_morning_news("eos", at(4, 7.1)))
        self.assertFalse(self.database.queue_morning_news("eos", at(4, 7.2)))
        row = self.database.list_alerts()[0]
        self.assertEqual(("昨夜要闻：美联储加息 等 2 条", "· 美联储加息\n· 日本强震", 3), (row["title"], row["message"], row["priority"]))
        self.assertFalse(self.database.queue_morning_news("eos", at(5, 7.1)), "a quiet night")

    def test_a_relapse_is_told_and_a_needless_recovery_is_not(self) -> None:
        def host(key: str, *, recovery: bool = False, title: str = "") -> bool:
            item = alert(key, rule="host", category="system", incident_key="host:ssh", incident_kind="stateful", recovery=recovery)
            return self.put(replace(item, title=title or key[:3]))
        self.assertFalse(host("恢复0", recovery=True), "nothing was wrong")
        self.assertTrue(host("故障1"))
        self.assertFalse(host("故障1b"), "still the same failure")
        self.assertTrue(host("故障1c", title="故障更严重"), "the disk went from 91 to 96 percent")
        self.now += 300
        self.assertTrue(host("恢复1", recovery=True))
        self.assertFalse(host("恢复1b", recovery=True))
        self.now += 300
        self.assertTrue(host("故障2"), "broken again ten minutes later")

    def test_a_follow_up_is_not_taken_for_a_repetition(self) -> None:
        """The policy waits ten minutes before a turn is told; the queue used to swallow it for thirty."""
        self.assertTrue(self.put(alert("戒严", event_key="e", incident_key="attention:e")))
        self.now += 900
        self.assertTrue(self.put(alert("续报：戒严解除", event_key="e", incident_key="attention:e")))

    def test_an_invalid_message_is_an_error_not_a_duplicate(self) -> None:
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.put(alert("坏", priority=9))
        self.assertTrue(self.put(alert("好")))
        self.assertFalse(self.put(alert("好")))

    def test_absence_is_told_once(self) -> None:
        self.assertTrue(self.database.report_absence(at(2, 17), at(3, 10), self.now, topic="eos"))
        self.assertFalse(self.database.report_absence(at(2, 17), at(3, 10), self.now, topic="eos"))


if __name__ == "__main__":
    unittest.main()
