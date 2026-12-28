"""Weekly and monthly reviews: material, the three questions, publication and the ledger."""
from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from argus.ai_models import KIND_NETWORK, KIND_OUTPUT, AiUnavailable, ModelError
from argus.event_pool import EventPoolProjector
from argus.models import Quote
from argus.review_material import Happening, join_stories, rate_decisions, sample, week_of, week_start
from argus.review_schedule import KEPT, ReviewDesk, latest_periods, period_name, phone_message, review_settings
from argus.review_writer import Material, corrected, parse_checks, parse_draft, parse_leads, with_evidence

from test_attention import EngineFixture

ZONE = ZoneInfo("Asia/Shanghai")


def at(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=ZONE).timestamp())


def happening(key: str, title: str, moment: int, *, score: float = 60.0, headline: str = "", publishers: int = 1, reports: int = 1) -> Happening:
    return Happening(key, title, headline, "summary", moment, moment, score, 0, publishers, False,
                     tuple((moment + step * 3600, f"媒体{step}", f"{title} {step}" if step else title) for step in range(reports)))


class PeriodTests(unittest.TestCase):
    def test_a_week_ends_on_sunday_and_a_month_on_its_last_day(self) -> None:
        week, month = latest_periods(at("2027-01-04 08:30"), ZONE)
        self.assertEqual(("weekly:2027-01-03", at("2026-12-28 00:00"), at("2027-01-04 00:00"), at("2027-01-04 08:30")), (week.key, week.start, week.end, week.at))
        self.assertEqual(("monthly:2026-12-31", at("2026-12-01 00:00"), at("2027-01-01 08:30")), (month.key, month.start, month.at))
        self.assertEqual("weekly:2026-12-27", latest_periods(at("2027-01-03 23:59"), ZONE)[0].key)
        self.assertEqual(("12月28日–1月3日", "12月"), (period_name("weekly", week.start, week.end, ZONE), period_name("monthly", month.start, month.end, ZONE)))

    def test_weeks_are_counted_from_monday_in_shanghai(self) -> None:
        self.assertEqual(at("2026-12-28 00:00"), week_start(week_of(at("2026-12-28 00:00"))))
        self.assertEqual(week_of(at("2026-12-21 00:00")), week_of(at("2026-12-27 23:59")))


class MaterialTests(unittest.TestCase):
    def test_what_was_split_on_its_way_in_is_one_story(self) -> None:
        start = at("2026-12-21 08:00")
        stories = join_stories([
            happening("a", "US and China extend Busan trade truce for six months", start, score=80, reports=2),
            happening("b", "US and China extend Busan trade truce for six months", start + 3600, score=70, headline="中美休战延长"),
            happening("c", "Bank of Japan raises rates to highest in decades", start + 7200)])
        self.assertEqual(["a", "c"], [story.event_key for story in stories])
        self.assertEqual(("中美休战延长", 3), (stories[0].headline, len(stories[0].reports)))

    def test_a_rate_decision_is_told_from_talk_about_rates(self) -> None:
        start = at("2026-12-10 03:00")
        story = Happening("fed", "Stocks wait for the Fed", "", "", start - 86400, start, 90, 5, 3, True, (
            (start - 86400, "CNA", "Dollar steady with Fed in focus"), (start, "FT", "Federal Reserve raises interest rates by a quarter point"),
            (start + 60, "Bloomberg", "Fed raises interest rates to 4.25%"), (start + 90000, "CNA", "Stocks fall after Fed decision")))
        alone = happening("boe", "Bank of England holds interest rates at 4%", start)
        self.assertEqual(["12-10 Federal Reserve raises interest rates by a quarter point；Fed raises interest rates to 4.25%"], rate_decisions([story, alone], ZONE))

    def test_a_long_story_is_told_by_its_beginning_its_end_and_some_between(self) -> None:
        reports = [(day, "p", str(day)) for day in range(20)]
        kept = [day for day, _, _ in sample(reports, 5)]
        self.assertEqual((0, 19, 5), (kept[0], kept[-1], len(kept)))


class WriterTests(unittest.TestCase):
    def setUp(self) -> None:
        start = at("2026-12-21 08:00")
        self.material = Material(
            "weekly", [happening("truce", "Trade truce extended", start), happening("chips", "Chip curbs pass Congress", start + 3600)],
            [happening("old", "Nvidia chip probe begins", start - 30 * 86400, score=50), happening("other", "Harvest festival", start - 9 * 86400)],
            [], [], [], [], ["恒指 22,697，这段时间 +3.1%"], [], ZONE)

    def test_leads_bring_older_reports_with_their_own_dates(self) -> None:
        leads = parse_leads(json.dumps({"leads": [
            {"kind": "牵连", "claim": "休战没有覆盖芯片", "refs": [1, 2, 99], "search": ["Chip", "x"]}, {"kind": "编造", "claim": "二", "refs": [], "search": []},
            {"claim": "三"}, {"claim": ""}]}), self.material.numbered)
        self.assertEqual(([1, 2], ["chip"], "", 3), (leads[0]["refs"], leads[0]["search"], leads[1]["kind"], len(leads)))
        evidence = with_evidence(self.material, leads)[0]["evidence"]
        self.assertEqual([1, 2, 3], [item["id"] for item in evidence])
        self.assertEqual(["11-21 媒体0：Nvidia chip probe begins"], evidence[2]["reports"])
        with self.assertRaises(ModelError):
            parse_leads('{"leads":[]}', self.material.numbered)

    def test_a_draft_keeps_only_what_names_its_evidence(self) -> None:
        point = {"kind": "牵连", "title": "标题", "text": "正文", "refs": [1, 2]}
        draft = parse_draft(json.dumps({"lead": "主线", "points": [point, {**point, "refs": [77]}, {**point, "title": "另一段"}, point], "market": None,
                                        "watch": [{"when": "12-31", "text": "纪要"}, {"when": "", "text": "无日期"}]}), self.material.numbered, 2)
        self.assertEqual(["标题", "另一段"], [item["title"] for item in draft["points"]])
        self.assertEqual(("", [{"when": "12-31", "text": "纪要"}]), (draft["market"], draft["watch"]))
        with self.assertRaises(ModelError):
            parse_draft(json.dumps({"lead": "主线", "points": [point]}), self.material.numbered, 4)

    def test_what_the_check_objects_to_is_corrected_or_dropped(self) -> None:
        draft = {"lead": "主线", "market": "涨 9%", "watch": [{"when": "12-31", "text": "看降不降息"}, {"when": "01-01", "text": "看签不签"}], "points": [{"kind": "", "title": title, "text": "原文", "refs": [1]} for title in ("甲", "乙", "丙")]}
        checks = parse_checks(json.dumps({"r": [{"n": 1, "ok": True}, {"n": 2, "ok": False, "problem": "日期错", "fixed": "乙。改好的正文"},
                                                {"n": 3, "ok": False, "problem": "站不住", "fixed": ""}, {"n": 0, "ok": False, "problem": "数字错", "fixed": "涨 3%"},
                                                {"n": 100, "ok": False, "problem": "方向反", "fixed": "12-31：看还加不加息"}, {"n": 101, "ok": True}]}), [1, 2, 3, 0, 100, 101])
        final = corrected(draft, checks)
        self.assertEqual([("甲", "原文"), ("乙", "改好的正文")], [(item["title"], item["text"]) for item in final["points"]])
        self.assertEqual("涨 3%", final["market"])
        self.assertEqual(["看还加不加息", "看签不签"], [row["text"] for row in final["watch"]])
        with self.assertRaises(ModelError):
            parse_checks('{"r":[{"n":1,"ok":true}]}', [1, 2])


class Writer:
    def __init__(self, *answers: Any) -> None:
        self.answers, self.seen = list(answers), []  # type: ignore[var-annotated]

    async def write(self, material: Material) -> dict[str, Any]:
        self.seen.append(material)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


TEXT = {"lead": "这一周的主线", "points": [{"kind": "牵连", "title": "两件事连在一起", "text": "说明。", "refs": [1, 2]}], "market": "恒指涨。",
        "watch": [{"when": "12-31", "text": "看纪要"}], "model": "m"}
MONDAY = at("2026-12-28 08:31")


class ReviewDeskTests(EngineFixture):
    def setUp(self) -> None:
        super().setUp()
        self.pool = EventPoolProjector(self.database)
        for number, title in enumerate(("Bank of Japan raises rates to highest in three decades", "Senate passes sweeping chip export controls on China",
                                        "Ceasefire ends as missiles hit Kyiv power grid")):
            self.arrive(title, f"Media {number}", at=at("2026-12-22 10:00") + number * 86400)
        self.pool.project_pending(now=MONDAY, since=0, until=MONDAY, limit=100)
        self.database.connection.execute("UPDATE observations SET salience=70")
        self.database.connection.commit()
        self.change = self.database.preferences.set
        self.change(KEPT, MONDAY, "test", MONDAY)
        self.change("reviews", {"weekly": True, "monthly": False}, "test", MONDAY)
        with self.database.unit_of_work():
            for week in range(week_of(MONDAY) - 13, week_of(MONDAY)):
                self.database.reviews.keep_week(week, 300, {"k:rate": 5})

    def desk(self, *answers: Any) -> ReviewDesk:
        self.writer = Writer(*answers)
        return ReviewDesk(self.database, topic="eos-news", base_url="https://eos.example", writer=self.writer)

    def run_desk(self, desk: ReviewDesk, now: int = MONDAY) -> str | None:
        return asyncio.run(desk.process_once(now))

    def messages(self) -> list[tuple[str, str, str]]:
        return [tuple(row) for row in self.database.connection.execute("SELECT title,message,click_url FROM alerts WHERE rule_id LIKE 'review.%' ORDER BY id")]

    def test_a_week_is_written_once_and_told_once(self) -> None:
        self.database.sync_source_runtime([("quotes", "quotes", True, 300)], {"quotes"}, config_revision=1, now=0)
        with self.database.unit_of_work():
            for moment, price in ((at("2026-12-18 16:00"), 22_000.0), (at("2026-12-25 16:00"), 22_660.0)):
                self.database.markets.record("quotes", [Quote("r_hkHSI", "恒指", price, 0.1, moment, 4.5)], MONDAY)
        desk = self.desk(TEXT)
        self.assertEqual("weekly:2026-12-27", self.run_desk(desk))
        self.assertIsNone(self.run_desk(desk, MONDAY + 3600))
        (title, message, link), = self.messages()
        self.assertEqual(("周报 · 12月21日–12月27日", "https://eos.example/digests/weekly%3A2026-12-27"), (title, link))
        self.assertEqual("这一周的主线\n\n【两件事连在一起】说明。\n\n【行情】恒指涨。\n\n接下来\n· 12-31：看纪要", message)
        saved = self.database.reviews.get("weekly:2026-12-27")
        assert saved is not None
        self.assertEqual((True, 3, {"1", "2"}), (saved["written"], saved["event_count"], set(saved["evidence"])))
        self.assertEqual("Bank of Japan raises rates to highest in three decades", saved["evidence"]["1"]["reports"][0][2])
        self.assertEqual(("+3.0%", 1), (saved["prices"][0]["items"][0]["day"]["change"], saved["prices"][0]["items"][0]["day"]["direction"]))
        self.assertEqual({"weekly": ["2026-12-27"]}, self.database.reviews.dates())
        rows, total = self.database.reviews.page("weekly", limit=5, before=None)
        self.assertEqual((1, ["两件事连在一起"]), (total, rows[0]["headlines"]))

    def test_the_writer_hears_what_came_after_the_week(self) -> None:
        self.arrive("Trump says he will not sign the chip bill", "Bloomberg", at=MONDAY - 3600)
        self.pool.project_pending(now=MONDAY, since=0, until=MONDAY, limit=100)
        self.run_desk(self.desk(TEXT))
        material, = self.writer.seen
        self.assertEqual(["12-28 Trump says he will not sign the chip bill"], list(material.since))
        self.assertNotIn("Trump says he will not sign the chip bill", [event.title for event in material.events])

    def test_it_waits_for_half_past_eight_and_does_not_tell_old_weeks(self) -> None:
        for moment in (at("2026-12-28 08:29"), at("2026-12-31 08:31")):
            self.assertIsNone(self.run_desk(self.desk(TEXT), moment))
        self.assertEqual([], self.writer.seen)
        self.change("reviews", {"weekly": False, "monthly": False}, "test", MONDAY)
        self.assertIsNone(self.run_desk(self.desk(TEXT)))
        self.assertEqual({"weekly": False, "monthly": False}, review_settings(self.database))

    def test_without_a_model_the_plain_list_goes_out_after_some_hours_and_the_text_later(self) -> None:
        down = AiUnavailable(KIND_NETWORK, "down")
        desk = self.desk(down, down, TEXT)
        self.assertIsNone(self.run_desk(desk))
        self.assertIsNone(self.run_desk(desk, MONDAY + 60), "the pause after a failure")
        self.assertEqual(1, len(self.writer.seen))
        self.assertEqual("weekly:2026-12-27", self.run_desk(desk, MONDAY + 5 * 3600))
        self.assertIn("· Bank of Japan raises rates", self.messages()[0][1])
        self.assertEqual(False, self.database.reviews.get("weekly:2026-12-27")["written"])  # type: ignore[index]
        self.assertEqual("weekly:2026-12-27", self.run_desk(desk, MONDAY + 6 * 3600))
        self.assertEqual(2, len(self.messages()))
        self.assertTrue(self.database.reviews.get("weekly:2026-12-27")["written"])  # type: ignore[index]

    def test_answers_nobody_can_use_are_not_bought_for_ever(self) -> None:
        bad = AiUnavailable(KIND_OUTPUT, "no points")
        desk = self.desk(*[bad] * 20)
        for step in range(20):
            self.run_desk(desk, MONDAY + step * 1000)
        self.assertEqual(6, len(self.writer.seen))
        self.assertEqual(1, len(self.messages()), "the plain list stands for it")

    def test_the_ledger_outlives_the_reports(self) -> None:
        self.change(KEPT, MONDAY - 6 * 86400, "test", MONDAY)
        self.change("reviews", {"weekly": False, "monthly": False}, "test", MONDAY)
        self.run_desk(self.desk())
        rows = self.database.connection.execute("SELECT title,score,reports_json FROM event_ledger ORDER BY first_at").fetchall()
        self.assertEqual(3, len(rows))
        self.assertEqual([[at("2026-12-22 10:00") - 120, "Media 0", rows[0]["title"]]], json.loads(rows[0]["reports_json"]))
        self.assertEqual(MONDAY, self.database.preferences.get(KEPT))
        self.database.connection.execute("DELETE FROM topic_weeks")
        self.database.connection.commit()
        self.change("reviews", {"weekly": True, "monthly": False}, "test", MONDAY)
        desk = self.desk(TEXT)
        self.assertEqual([None] * 13, [self.run_desk(desk) for _ in range(13)], "the review waits for the counts it reads")
        self.assertEqual("weekly:2026-12-27", self.run_desk(desk))
        week = week_of(at("2026-12-22 10:00"))
        self.assertIn(week, self.database.reviews.counted_weeks())
        self.assertEqual(3, self.database.reviews.weeks([week])[week][""])
        self.assertNotIn(week + 1, self.database.reviews.counted_weeks(), "a week is counted once it is over")

    def test_a_long_review_says_what_the_phone_leaves_out(self) -> None:
        points = [{"title": f"第 {number} 段", "text": "很长的正文" * 60} for number in range(8)]
        _, message = phone_message("月报 · 12月", {"lead": "主线", "points": points, "events": [], "market": "行情。", "watch": []})
        self.assertLessEqual(len(message.encode()), 3700)
        self.assertRegex(message, r"还有 \d 段，点开看全文$")


if __name__ == "__main__":
    unittest.main()
