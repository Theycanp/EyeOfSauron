from __future__ import annotations

import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from argus.database import Database
from argus.reminders import ReminderError, next_daily_occurrence, parse_reminder


NOW = int(datetime(2026, 9, 5, 0, 0, tzinfo=UTC).timestamp())


def reminder_payload(**overrides):  # type: ignore[no-untyped-def]
    payload = {
        "title": "喝水",
        "message": "起来活动一下并喝杯水。",
        "schedule_kind": "once",
        "run_at": NOW + 60,
        "timezone": "Asia/Shanghai",
        "enabled": True,
        "priority": 3,
        "tags": ["alarm_clock"],
    }
    payload.update(overrides)
    return payload


class ReminderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "state.db")

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def test_after_is_stored_as_an_absolute_one_time_schedule(self) -> None:
        spec = parse_reminder(
            reminder_payload(schedule_kind="after", delay_seconds=900, run_at=None),
            NOW,
        )
        self.assertEqual("once", spec.schedule_kind)
        self.assertEqual(NOW + 900, spec.run_at)

    def test_invalid_or_past_schedule_is_rejected(self) -> None:
        with self.assertRaises(ReminderError):
            parse_reminder(reminder_payload(run_at=NOW), NOW)
        with self.assertRaises(ReminderError):
            parse_reminder(reminder_payload(timezone="Not/AZone"), NOW)

    def test_daily_schedule_uses_named_timezone(self) -> None:
        occurrence = next_daily_occurrence("09:00", "Asia/Shanghai", NOW)
        local = datetime.fromtimestamp(occurrence, ZoneInfo("Asia/Shanghai"))
        self.assertEqual((2026, 9, 5, 9, 0), (local.year, local.month, local.day, local.hour, local.minute))

    def test_nonexistent_dst_time_moves_to_first_valid_minute(self) -> None:
        before = int(datetime(2026, 3, 8, 5, 0, tzinfo=UTC).timestamp())
        occurrence = next_daily_occurrence("02:30", "America/New_York", before)
        local = datetime.fromtimestamp(occurrence, ZoneInfo("America/New_York"))
        self.assertEqual((3, 0), (local.hour, local.minute))

    def test_one_time_reminder_enters_outbox_exactly_once(self) -> None:
        spec = parse_reminder(reminder_payload(), NOW)
        saved = self.database.upsert_reminder(spec, "tester", NOW)
        self.assertTrue(saved["enabled"])
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 59, "eos"))
        self.assertEqual(1, self.database.enqueue_due_reminders(NOW + 60, "eos"))
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 61, "eos"))
        completed = self.database.get_reminder(spec.id)
        assert completed is not None
        self.assertFalse(completed["enabled"])
        self.assertIsNotNone(completed["completed_at"])
        alert = self.database.claim_due_alert(NOW + 60, 30)
        self.assertIsNotNone(alert)
        assert alert is not None
        self.assertEqual("喝水", alert.title)
        self.database.mark_delivered(alert.id, NOW + 61)
        self.assertEqual(NOW + 61, self.database.get_reminder(spec.id)["last_delivered_at"])

    def test_daily_downtime_coalesces_missed_occurrences(self) -> None:
        spec = parse_reminder(
            reminder_payload(
                schedule_kind="daily",
                daily_time="09:00",
                run_at=None,
            ),
            NOW,
        )
        saved = self.database.upsert_reminder(spec, "tester", NOW)
        first_due = saved["next_run_at"]
        resumed_at = first_due + 3 * 86400
        self.assertEqual(1, self.database.enqueue_due_reminders(resumed_at, "eos"))
        self.assertEqual(0, self.database.enqueue_due_reminders(resumed_at, "eos"))
        current = self.database.get_reminder(spec.id)
        assert current is not None
        self.assertTrue(current["enabled"])
        self.assertGreater(current["next_run_at"], resumed_at)
        self.assertEqual(1, self.database.status()["outbox"]["pending"])

    def test_update_and_delete_cancel_pending_delivery(self) -> None:
        original = parse_reminder(reminder_payload(), NOW)
        self.database.upsert_reminder(original, "tester", NOW)
        self.database.enqueue_due_reminders(NOW + 60, "eos")
        replacement = parse_reminder(
            reminder_payload(id=original.id, run_at=NOW + 3600, message="新的内容"),
            NOW + 61,
        )
        saved = self.database.upsert_reminder(replacement, "tester", NOW + 61)
        self.assertEqual("新的内容", saved["message"])
        self.assertNotIn("pending", self.database.status()["outbox"])
        self.assertTrue(self.database.delete_reminder(original.id, "tester", NOW + 62))
        self.assertIsNone(self.database.get_reminder(original.id))

    def test_disabled_daily_reminder_can_be_enabled_without_editing(self) -> None:
        spec = parse_reminder(
            reminder_payload(
                schedule_kind="daily",
                daily_time="20:30",
                run_at=None,
                enabled=False,
            ),
            NOW,
        )
        saved = self.database.upsert_reminder(spec, "tester", NOW)
        self.assertFalse(saved["enabled"])
        self.assertIsNone(saved["next_run_at"])
        enabled = self.database.set_reminder_enabled(spec.id, True, "tester", NOW + 10)
        self.assertTrue(enabled["enabled"])
        self.assertGreater(enabled["next_run_at"], NOW + 10)
        disabled = self.database.set_reminder_enabled(spec.id, False, "tester", NOW + 20)
        self.assertFalse(disabled["enabled"])
        self.assertIsNone(disabled["next_run_at"])

    def test_reminder_survives_database_reopen(self) -> None:
        spec = parse_reminder(reminder_payload(), NOW)
        self.database.upsert_reminder(spec, "tester", NOW)
        path = self.database.path
        self.database.close()
        self.database = Database(path)
        restored = self.database.get_reminder(spec.id)
        self.assertIsNotNone(restored)
        self.assertEqual(NOW + 60, restored["next_run_at"])

    def test_acknowledged_reminder_repeats_only_after_delivery_and_stops(self) -> None:
        spec = parse_reminder(reminder_payload(
            ack_enabled=True, repeat_interval_seconds=120, repeat_max_attempts=2,
        ), NOW)
        self.database.upsert_reminder(spec, "tester", NOW)
        self.assertEqual(1, self.database.enqueue_due_reminders(
            NOW + 60, "eos", click_base_url="https://eos.example.test"
        ))
        first = self.database.claim_due_alert(NOW + 60, 30)
        assert first is not None
        self.assertIn("/#/reminders?occurrence=", first.click_url)
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 500, "eos"))
        self.database.mark_delivered(first.id, NOW + 500)
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 619, "eos"))
        self.assertEqual(1, self.database.enqueue_due_reminders(NOW + 620, "eos"))
        repeated = self.database.claim_due_alert(NOW + 620, 30)
        assert repeated is not None
        self.database.mark_delivered(repeated.id, NOW + 621)
        occurrence = self.database.connection.execute(
            "SELECT id FROM reminder_occurrences WHERE reminder_id = ?", (spec.id,)
        ).fetchone()
        assert occurrence is not None
        self.assertIsNotNone(self.database.acknowledge_reminder_occurrence(
            int(occurrence["id"]), "tester", NOW + 622
        ))
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 10000, "eos"))
        self.assertEqual(2, self.database.connection.execute(
            "SELECT COUNT(*) FROM alerts WHERE reminder_id = ?", (spec.id,)
        ).fetchone()[0])

    def test_repeat_state_survives_restart_and_maximum_counts_repeats(self) -> None:
        spec = parse_reminder(reminder_payload(
            ack_enabled=True, repeat_interval_seconds=60, repeat_max_attempts=1,
        ), NOW)
        self.database.upsert_reminder(spec, "tester", NOW)
        self.database.enqueue_due_reminders(NOW + 60, "eos")
        first = self.database.claim_due_alert(NOW + 60, 30)
        assert first is not None
        self.database.mark_delivered(first.id, NOW + 61)
        path = self.database.path
        self.database.close()
        self.database = Database(path)
        self.assertEqual(1, self.database.enqueue_due_reminders(NOW + 121, "eos"))
        repeated = self.database.claim_due_alert(NOW + 121, 30)
        assert repeated is not None
        self.database.mark_delivered(repeated.id, NOW + 122)
        self.assertEqual(0, self.database.enqueue_due_reminders(NOW + 10000, "eos"))

    def test_reminder_repeat_configuration_validation(self) -> None:
        with self.assertRaises(ReminderError):
            parse_reminder(reminder_payload(ack_enabled=True), NOW)
        with self.assertRaises(ReminderError):
            parse_reminder(reminder_payload(ack_enabled=True, repeat_interval_seconds=59), NOW)
        with self.assertRaises(ReminderError):
            parse_reminder(reminder_payload(ack_enabled=True, repeat_interval_seconds=60, repeat_max_attempts=-1), NOW)

    def test_daily_acknowledgement_is_scoped_to_one_occurrence(self) -> None:
        spec = parse_reminder(reminder_payload(
            schedule_kind="daily", daily_time="09:00", run_at=None,
            ack_enabled=True, repeat_interval_seconds=3600, repeat_max_attempts=1,
        ), NOW)
        saved = self.database.upsert_reminder(spec, "tester", NOW)
        first_due = int(saved["next_run_at"])
        self.database.enqueue_due_reminders(first_due, "eos")
        first_alert = self.database.claim_due_alert(first_due, 30)
        assert first_alert is not None
        self.database.mark_delivered(first_alert.id, first_due + 1)
        first_occurrence = self.database.connection.execute(
            "SELECT id FROM reminder_occurrences WHERE reminder_id = ?", (spec.id,)
        ).fetchone()
        assert first_occurrence is not None
        self.database.acknowledge_reminder_occurrence(int(first_occurrence["id"]), "tester", first_due + 2)
        next_due = int(self.database.get_reminder(spec.id)["next_run_at"])
        self.assertEqual(1, self.database.enqueue_due_reminders(next_due, "eos"))
        occurrences = list(self.database.connection.execute(
            "SELECT acknowledged_at, scheduled_for FROM reminder_occurrences WHERE reminder_id = ? ORDER BY scheduled_for",
            (spec.id,),
        ))
        self.assertEqual(2, len(occurrences))
        self.assertIsNotNone(occurrences[0]["acknowledged_at"])
        self.assertIsNone(occurrences[1]["acknowledged_at"])

    def test_occurrence_detail_preserves_delivered_message_after_edit(self) -> None:
        spec = parse_reminder(reminder_payload(
            ack_enabled=True, repeat_interval_seconds=60,
        ), NOW)
        self.database.upsert_reminder(spec, "tester", NOW)
        self.database.enqueue_due_reminders(NOW + 60, "eos")
        alert = self.database.claim_due_alert(NOW + 60, 30)
        assert alert is not None
        self.database.mark_delivered(alert.id, NOW + 61)
        occurrence_id = int(self.database.connection.execute(
            "SELECT id FROM reminder_occurrences WHERE reminder_id = ?", (spec.id,),
        ).fetchone()[0])
        replacement = parse_reminder(reminder_payload(
            id=spec.id, run_at=NOW + 3600, title="新标题", message="新正文",
            ack_enabled=True, repeat_interval_seconds=60,
        ), NOW + 62)
        self.database.upsert_reminder(replacement, "tester", NOW + 62)
        detail = self.database.get_reminder_occurrence(occurrence_id)
        assert detail is not None
        self.assertEqual("喝水", detail["title"])
        self.assertEqual("起来活动一下并喝杯水。", detail["message"])
        self.assertIsNotNone(detail["acknowledged_at"])

    def test_deleting_reminder_preserves_delivered_occurrence_link(self) -> None:
        spec = parse_reminder(reminder_payload(
            ack_enabled=True, repeat_interval_seconds=60,
        ), NOW)
        self.database.upsert_reminder(spec, "tester", NOW)
        self.database.enqueue_due_reminders(NOW + 60, "eos")
        alert = self.database.claim_due_alert(NOW + 60, 30)
        assert alert is not None
        self.database.mark_delivered(alert.id, NOW + 61)
        occurrence_id = int(self.database.connection.execute(
            "SELECT id FROM reminder_occurrences WHERE reminder_id = ?", (spec.id,),
        ).fetchone()[0])
        self.assertTrue(self.database.delete_reminder(spec.id, "tester", NOW + 62))
        detail = self.database.get_reminder_occurrence(occurrence_id)
        assert detail is not None
        self.assertEqual("喝水", detail["title"])
        self.assertEqual("起来活动一下并喝杯水。", detail["message"])
        self.assertIsNotNone(detail["acknowledged_at"])
        self.assertIsNotNone(self.database.get_alert_detail(alert.id))

    # Audit D8 and the buttons under a reminder.

    def save(self, now: int = NOW, **data):  # type: ignore[no-untyped-def]
        return self.database.upsert_reminder(parse_reminder(data, now), "tester", now)

    def deliver(self, at: int):  # type: ignore[no-untyped-def]
        """Queue and send what is due; returns the messages."""
        self.database.enqueue_due_reminders(at, "eos", click_base_url="https://eos.example.test")
        sent = []
        while (alert := self.database.claim_due_alert(at, 30)) is not None:
            self.database.mark_delivered(alert.id, at)
            sent.append(alert)
        return sent

    def test_unconfirmed_daily_reminder_does_not_ring_more_every_day(self) -> None:
        saved = self.save(text="每天 9:00 量血压", ack_enabled=True, repeat_interval_seconds=3600)
        due = int(saved["next_run_at"])
        per_day = [sum(len(self.deliver(due + day * 86400 + hour * 3600)) for hour in range(24)) for day in range(4)]
        self.assertEqual([24, 24, 24, 24], per_day)
        self.assertEqual(1, len(self.database.list_open_occurrences(due + 4 * 86400)))
        reasons = [row[0] for row in self.database.connection.execute("SELECT closed_reason FROM reminder_occurrences ORDER BY id")]
        self.assertEqual(["newer", "newer", "newer", None], reasons)

    def test_late_reminder_says_so(self) -> None:
        saved = self.save(text="明天早上7点 赶火车", timezone="Asia/Shanghai")
        due = int(saved["next_run_at"])
        message = self.deliver(due + 3 * 86400)[0].message
        self.assertIn("原定 9月6日 周日 07:00，当时系统离线", message)
        self.save(text="明天早上7点 赶火车", timezone="Asia/Shanghai")
        self.assertEqual("明天早上7点 赶火车", self.deliver(due + 200)[0].message)

    def test_reminder_every_two_hours_skips_the_gap(self) -> None:
        saved = self.save(text="每两小时 喝水")
        due = int(saved["next_run_at"])
        self.assertEqual([], self.deliver(due + 3 * 3600))
        self.assertEqual(1, len(self.deliver(due + 4 * 3600)))

    def test_editing_a_daily_reminder_keeps_the_message_already_due(self) -> None:
        saved = self.save(text="每天 9:00 量血压")
        due = int(saved["next_run_at"])
        self.assertEqual(1, self.database.enqueue_due_reminders(due, "eos"))
        self.save(due + 5, id=saved["id"], text="每天 21:00 量血压")
        self.assertEqual("量血压", self.database.claim_due_alert(due + 6, 30).title)
        self.assertEqual(due + 12 * 3600, self.database.get_reminder(saved["id"])["next_run_at"])

    def test_single_reminder_that_still_repeats_is_listed_as_open(self) -> None:
        saved = self.save(text="一小时后 关火", ack_enabled=True, repeat_interval_seconds=60)
        due = int(saved["next_run_at"])
        self.deliver(due)
        self.assertFalse(self.database.get_reminder(saved["id"])["enabled"])
        waiting = self.database.list_open_occurrences(due + 1)
        self.assertEqual([("关火", due)], [(item["title"], item["scheduled_for"]) for item in waiting])
        self.database.acknowledge_reminder_occurrence(waiting[0]["id"], "tester", due + 2)
        self.assertEqual([], self.database.list_open_occurrences(due + 3))
        self.assertEqual("confirmed", self.database.get_reminder_occurrence(waiting[0]["id"])["closed_reason"])

    def test_directory_of_time_zones_is_no_time_zone(self) -> None:
        for name in ("Asia", "../etc/passwd", "Not/AZone", "", None):
            with self.subTest(name=name), self.assertRaises(ReminderError):
                parse_reminder(reminder_payload(timezone=name), NOW)

    def test_title_comes_from_the_text(self) -> None:
        for title in (None, "", "定时提醒"):
            spec = parse_reminder(reminder_payload(title=title, message="杀虫剂，喷完开窗。十分钟后回来"), NOW)
            self.assertEqual("杀虫剂，喷完开窗", spec.title)
        # Saved by an older version with the title nobody changed.
        self.save(**{**reminder_payload(), "message": "选课"})
        self.database.connection.execute("UPDATE reminders SET title='定时提醒'")
        self.database.connection.commit()
        self.assertEqual("选课", self.deliver(NOW + 60)[0].title)

    def test_advance_reminder_names_the_day(self) -> None:
        saved = self.save(text="农历八月十五 妈妈生日 提前三天")
        message = self.deliver(int(saved["next_run_at"]))[0].message
        self.assertIn("还有 3 天：9月25日 周五（农历八月十五）", message)

    def test_list_shows_rule_words_and_next_times(self) -> None:
        saved = self.save(rule={"kind": "weekly", "time": "19:30", "days": [3, 5]}, title="瑜伽")
        self.assertEqual({"kind": "weekly", "time": "19:30", "days": [3, 5]}, saved["rule"])
        self.assertEqual(("weekly", "每周三、周五 19:30", 3), (saved["schedule_kind"], saved["schedule"], len(saved["next_times"])))
        self.assertEqual(saved["next_run_at"], saved["next_times"][0])
        self.assertIsNone(saved["run_at"])

    def token(self, alert, label: str) -> str:  # type: ignore[no-untyped-def]
        button = next(item for item in alert.actions if item["label"] == label)
        self.assertEqual("POST", button["method"])
        address = {"已收到": r"ack/([\w-]+)", "10 分钟后": r"snooze/([\w-]+)\?minutes=10", "1 小时后": r"snooze/([\w-]+)\?minutes=60"}[label]
        found = re.fullmatch(rf"https://eos\.example\.test/api/reminders/{address}", button["url"])
        assert found is not None, button["url"]
        return found.group(1)

    def test_button_confirms_once_and_only_its_hash_is_stored(self) -> None:
        saved = self.save(text="一小时后 关火", ack_enabled=True, repeat_interval_seconds=60)
        due = int(saved["next_run_at"])
        alert = self.deliver(due)[0]
        self.assertEqual(["已收到", "10 分钟后", "1 小时后"], [item["label"] for item in alert.actions])
        token = self.token(alert, "已收到")
        self.assertNotIn(token, "\n".join(self.database.connection.iterdump()))
        self.assertFalse(self.database.acknowledge_by_token("x" * 32, due + 1))
        self.assertTrue(self.database.acknowledge_by_token(token, due + 10))
        self.assertFalse(self.database.acknowledge_by_token(token, due + 11))
        self.assertFalse(self.database.snooze_by_token(token, 10, due + 11))
        self.assertEqual([], self.deliver(due + 3600))

    def test_button_puts_off_and_the_next_message_has_its_own(self) -> None:
        for confirmed in (False, True):
            with self.subTest(needs_confirmation=confirmed):
                extra = {"ack_enabled": True, "repeat_interval_seconds": 120} if confirmed else {}
                due = int(self.save(text="一小时后 关火", **extra)["next_run_at"])
                first = self.deliver(due)[0]
                token = self.token(first, "10 分钟后")
                for minutes in (0, -5, 1441, True):
                    self.assertFalse(self.database.snooze_by_token(token, minutes, due + 5))
                self.assertTrue(self.database.snooze_by_token(token, 10, due + 5))
                self.assertFalse(self.database.snooze_by_token(token, 10, due + 6))
                self.assertEqual(1, len(self.database.list_open_occurrences(due + 6)))
                self.assertEqual([], self.deliver(due + 604))
                again = self.deliver(due + 605)
                self.assertEqual(["关火"], [alert.title for alert in again])
                self.assertTrue(self.database.acknowledge_by_token(self.token(again[0], "已收到"), due + 610))
                self.assertEqual([], self.deliver(due + 7200))

    def test_button_expires_and_works_for_nothing_but_its_occurrence(self) -> None:
        due = int(self.save(text="每天 9:00 量血压")["next_run_at"])
        old = self.token(self.deliver(due)[0], "已收到")
        new = self.token(self.deliver(due + 86400)[0], "1 小时后")
        self.assertFalse(self.database.snooze_by_token(old, 60, due + 86401))  # settled by the newer one
        self.assertFalse(self.database.acknowledge_by_token(new, due + 9 * 86400))
        self.assertTrue(self.database.snooze_by_token(new, 60, due + 86401))

    def test_message_without_a_public_address_has_no_buttons(self) -> None:
        due = int(self.save(text="一小时后 关火")["next_run_at"])
        self.database.enqueue_due_reminders(due, "eos")
        self.assertEqual((), self.database.claim_due_alert(due, 30).actions)
        self.database.enqueue_test_alert("eos", due)
        self.assertEqual((), self.database.claim_due_alert(due, 30).actions)


if __name__ == "__main__":
    unittest.main()
