"""Model choice, failure handling, accounting and the AI page API."""

from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import tempfile
import unittest
import urllib.error
from collections import Counter
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from argus.ai_gateway import GATEWAY_SCOPE, ChatAnswer, ListedModel, ModelRouter, OpenAICompatibleGateway, ask_in_parts
from argus.ai_models import (
    AiSettings, AiUnavailable, ModelError, classify_http_failure, digest_chain, json_object, latest_in_family, model_family, model_kind,
    pause_seconds, resolve_chain,
)
from argus.ai_trial import _LINK, _REVIEW, run_trial
from argus.database import SCHEMA_VERSION, Database
from argus.digest import DigestDocument
from argus.digest_analysis import RoutedDigestSummarizer
from argus.model_analyzers import AnalyzerError, AnalyzerSettings
from argus.prompts import DIGEST_V3
from argus.rules import RuleSet
from argus.service import ArgusService
from argus.sqlite_ai import AiSettingsConflict
from argus.util import now_epoch

from helpers import production_config
from test_attention import cluster

NOW = 1_800_000_000
LISTED = ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.10-terra", "gpt-6.2-sol")


class ModelPolicyTests(unittest.TestCase):
    def test_names_tell_kind_and_family(self) -> None:
        for name, kind in (("gpt-image-2", "image"), ("gpt-4o-realtime-preview", "audio"), ("text-embedding-3", "other"),
                           ("codex-auto-review", "other"), ("gpt-6.1-terra", "text"), ("gpt-5.2-2025-12-11", "text")):
            self.assertEqual(kind, model_kind(name), name)
        self.assertEqual(("terra", (6, 1)), model_family("gpt-6.1-terra"))
        self.assertIsNone(model_family("gpt-5.2-2025-12-11"))
        self.assertEqual("gpt-6.10-terra", latest_in_family("terra", LISTED))

    def test_chain_follows_new_versions_and_puts_withdrawn_models_last(self) -> None:
        self.assertEqual(("gpt-6.10-terra", "gpt-6-luna", "gpt-5-old"),
                         resolve_chain(("latest:terra", "gpt-5-old", "gpt-6-luna", "latest:nova"), LISTED))
        self.assertEqual(("gpt-5-old", "gpt-6-luna"), resolve_chain(("gpt-5-old", "gpt-6-luna"), ()))

    def test_settings_reject_what_cannot_work(self) -> None:
        self.assertEqual(AiSettings(models={"link": ("a",)}), AiSettings.from_payload({"models": {"link": ["a"], "review": []}}))
        for payload in ({"daily_calls": True}, {"daily_calls": -1}, {"link_events": 1}, {"models": {"other": ["a"]}}, {"x": 1},
                        {"models": {"link": ["gpt-image-2"]}}, {"models": {"link": ["a", "a"]}}, {"models": {"link": "a"}},
                        {"models": {"link": ["bad name"]}}):
            with self.assertRaises(ValueError, msg=str(payload)):
                AiSettings.from_payload(payload)

    def test_failures_are_told_apart_by_what_the_gateway_says(self) -> None:
        for status, body, kind in (
                (429, '{"error":{"message":"All available accounts are currently rate-limited. Please retry later."}}', "rate"),
                (403, '{"error":{"message":"daily usage limit exceeded"}}', "quota"), (402, "", "quota"),
                (503, '{"error":{"message":"no available accounts"}}', "quota"), (400, "余额不足", "quota"),
                (429, "slow down", "rate"), (404, "", "missing"), (400, "The model gpt-9 does not exist", "missing"),
                (429, '{"error":{"code":"rate_limit_exceeded"}}', "rate"), (429, "Concurrency limit exceeded", "rate"),
                (429, '{"error":{"code":"insufficient_quota"}}', "quota"), (429, "weekly limit exceeded", "quota"),
                (401, "bad key", "auth"), (500, "oops", "server"), (400, "content policy violation", "refused")):
            self.assertEqual(kind, classify_http_failure(status, body), body or status)

    def test_pauses_grow_but_quota_is_probed_at_least_every_half_hour(self) -> None:
        self.assertEqual([300, 600, 1200, 1800, 1800], [pause_seconds("quota", count) for count in range(1, 6)])
        self.assertEqual([0, 0, 300], [pause_seconds("output", count) for count in range(1, 4)])
        self.assertEqual(240, pause_seconds("rate", 1, 240))
        self.assertEqual(900, pause_seconds("rate", 1, 86400))

    def test_json_is_found_inside_ordinary_wrapping(self) -> None:
        self.assertEqual({"a": 1}, json_object('好的：\n```json\n{"a": 1}\n```'))
        for text in ("", "[]", "{broken", '{"a":}'):
            with self.assertRaises(ModelError):
                json_object(text)


class _Transport:
    """Answers per model: text, or the error to raise."""

    def __init__(self, **answers: object) -> None:
        self.answers = {name.replace("_", "-"): value for name, value in answers.items()}
        self.asked: list[str] = []

    def chat(self, model, system, user, *, max_tokens, timeout):  # type: ignore[no-untyped-def]
        self.asked.append(model)
        answer = self.answers[model]
        if isinstance(answer, Exception):
            raise answer
        return ChatAnswer(str(answer), 100, 20)

    def list_models(self, *, timeout):  # type: ignore[no-untyped-def]
        return tuple(ListedModel(name, name) for name in (*self.answers, "gpt-image-2"))

    def model_costs(self, *, timeout):  # type: ignore[no-untyped-def]
        return {}


class RouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "state.db")
        self.now = NOW

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def router(self, transport: _Transport, chain: tuple[str, ...] = ("first", "second")) -> ModelRouter:
        return ModelRouter(transport, self.database.ai, defaults={"review": chain, "link": ("other",)}, clock=lambda: self.now)

    def ask(self, router: ModelRouter, task: str = "review"):  # type: ignore[no-untyped-def]
        return asyncio.run(router.complete(
            task, purpose="push", items=1, system="s", user="u", max_tokens=100, parse=lambda text: json_object(text)["v"]))

    def test_next_model_answers_and_the_failed_one_rests(self) -> None:
        transport = _Transport(first=ModelError("rate", "All available accounts are rate-limited"), second='{"v": 7}')
        router = self.router(transport)
        self.assertEqual((7, "second"), (self.ask(router).value, "second"))
        self.assertEqual(("second",), router.ready("review"))
        self.ask(router)
        self.assertEqual(["first", "second", "second"], transport.asked)
        self.now += 31
        self.assertEqual(("first", "second"), router.ready("review"))
        usage = {(row["model"], row["calls"], row["failed"]) for row in self.database.ai.usage(since=0)}
        self.assertEqual({("first", 1, 1), ("second", 2, 0)}, usage)

    def test_unusable_answer_tries_the_next_model_without_a_pause(self) -> None:
        transport = _Transport(first="sorry", second='{"v": 1}')
        router = self.router(transport)
        self.assertEqual("second", self.ask(router).model)
        self.assertEqual(("first", "second"), router.ready("review"))

    def test_empty_account_rests_every_task_and_recovers_by_itself(self) -> None:
        empty = ModelError("quota", "usage limit exceeded")
        transport = _Transport(first=empty, second=empty, other='{"v": 1}')
        router = self.router(transport)
        with self.assertRaises(AiUnavailable) as failure:
            self.ask(router)
        self.assertEqual("quota", failure.exception.kind)
        self.assertEqual((), router.ready("link"))
        with self.assertRaises(AiUnavailable):
            self.ask(router, "link")
        self.assertEqual(["first", "second"], transport.asked)
        self.now += 301
        transport.answers["first"] = '{"v": 3}'
        self.assertEqual(3, self.ask(router).value)
        self.assertEqual(0, self.database.ai.health(GATEWAY_SCOPE).failures)

    def test_mixed_reasons_do_not_blame_the_account(self) -> None:
        router = self.router(_Transport(first=ModelError("missing", "gone"), second=ModelError("server", "oops")))
        with self.assertRaises(AiUnavailable):
            self.ask(router)
        self.assertEqual(0, self.database.ai.health(GATEWAY_SCOPE).blocked_until)

    def test_a_refused_question_does_not_rest_the_model(self) -> None:
        router = self.router(_Transport(first=ModelError("refused", "policy"), second=ModelError("refused", "policy")))
        for _ in range(5):
            with self.assertRaises(AiUnavailable) as failure:
                self.ask(router)
        self.assertEqual("refused", failure.exception.kind)
        self.assertEqual(("first", "second"), router.ready("review"))

    def test_two_jobs_in_one_outage_count_it_once(self) -> None:
        router = self.router(_Transport(first=ModelError("quota", "empty"), second=ModelError("quota", "empty"), other=ModelError("quota", "empty")))

        async def both() -> None:
            ask = [router.complete("review", purpose=purpose, items=1, system="", user="", max_tokens=9, parse=json_object) for purpose in ("push", "digest")]
            self.assertEqual([AiUnavailable] * 2, [type(item) for item in await asyncio.gather(*ask, return_exceptions=True)])

        asyncio.run(both())
        self.assertEqual([1, 1, 1], [self.database.ai.health(scope).failures for scope in ("first", "second", GATEWAY_SCOPE)])

    def test_one_slow_answer_does_not_rest_everything(self) -> None:
        self.database.ai.record_failure("second", kind="missing", error="x", blocked_until=NOW + 9999, now=NOW)
        router = self.router(_Transport(first=ModelError("network", "timeout"), other='{"v": 1}'))
        with self.assertRaises(AiUnavailable):
            self.ask(router)
        self.assertEqual(("other",), router.ready("link"))

    def test_a_trickling_answer_is_cut_off(self) -> None:
        import time as clock

        class Slow(_Transport):
            def chat(self, model, system, user, *, max_tokens, timeout):  # type: ignore[no-untyped-def]
                if model == "first":
                    clock.sleep(1.5)
                return ChatAnswer('{"v": 1}')

        started = clock.monotonic()
        answer = asyncio.run(self.router(Slow()).complete(
            "review", purpose="push", items=1, system="", user="", max_tokens=9, parse=json_object, timeout=0.2, deadline=20))
        self.assertEqual("second", answer.model)
        self.assertLess(clock.monotonic() - started, 1.2)
        self.assertEqual("network", self.database.ai.health("first").kind)

    def test_parts_isolate_the_item_nobody_can_answer(self) -> None:
        asked: list[list[str]] = []

        async def ask(items):  # type: ignore[no-untyped-def]
            asked.append(list(items))
            if "bad" in items:
                raise AiUnavailable("output", "nonsense")
            return [item for item in items if item != "shy"]

        refused: Counter[str] = Counter()
        items = ["a", "b", "bad", "c", "shy", "d"]
        for _ in range(3):
            asyncio.run(ask_in_parts(ask, items, str, refused))
        self.assertEqual({"bad": 2, "shy": 2}, dict(refused))
        self.assertEqual(["a", "b", "c", "d"], asked[-1])

        async def empty(items):  # type: ignore[no-untyped-def]
            raise AiUnavailable("quota", "empty")

        with self.assertRaises(AiUnavailable):
            asyncio.run(ask_in_parts(empty, ["a", "b"], str, refused))

    def test_daily_guard_and_owner_choice(self) -> None:
        self.database.ai.save_settings(AiSettings(daily_calls=1, models={"review": ("second",)}), expected_revision=0, actor="a", now=NOW)
        transport = _Transport(first='{"v": 1}', second='{"v": 2}')
        router = self.router(transport)
        self.assertEqual(2, self.ask(router).value)
        with self.assertRaises(AiUnavailable) as failure:
            self.ask(router)
        self.assertIn(failure.exception.kind, {"daily_limit", "resting"})
        self.assertEqual((), router.ready("review"))
        self.now += 86400
        self.assertEqual(2, self.ask(router).value)

    def test_a_family_the_gateway_dropped_does_not_switch_the_task_off(self) -> None:
        self.database.ai.save_catalogue([ListedModel("first", "F")], NOW)
        self.database.ai.save_settings(AiSettings(models={"review": ("latest:nova",)}), expected_revision=0, actor="a", now=NOW)
        self.assertEqual(("first", "second"), self.router(_Transport()).ready("review"))
        self.assertEqual(5, len(digest_chain("abcdefgh")))
        self.assertEqual(("a", "gpt-5.6-luna"), digest_chain(("a", "", "gpt-5.6-luna")))

    def test_owner_can_end_every_pause(self) -> None:
        router = self.router(_Transport(first=ModelError("quota", "x"), second=ModelError("quota", "x")))
        with self.assertRaises(AiUnavailable):
            self.ask(router)
        self.database.ai.clear_pauses()
        self.assertEqual(("first", "second"), router.ready("review"))


class GatewayTests(unittest.TestCase):
    class _Opener:
        def __init__(self, *answers: object) -> None:
            self.answers, self.requests = list(answers), []

        def open(self, request, timeout):  # type: ignore[no-untyped-def]
            self.requests.append(request)
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())

    @staticmethod
    def failure(status: int, message: str, **headers: str) -> urllib.error.HTTPError:
        details = Message()
        for name, value in headers.items():
            details[name.replace("_", "-")] = value
        return urllib.error.HTTPError("https://x.test", status, "", details, io.BytesIO(json.dumps({"error": {"message": message}}).encode()))

    def gateway(self, *answers: object) -> tuple[OpenAICompatibleGateway, _Opener]:
        opener = self._Opener(*answers)
        return OpenAICompatibleGateway("https://x.test/v1/", api_key_env="TEST_AI_KEY", opener=opener), opener

    @patch.dict(os.environ, {"TEST_AI_KEY": "secret-value"})
    def test_answers_errors_and_model_list(self) -> None:
        good = {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        gateway, opener = self.gateway(good, self.failure(429, "quota exceeded", Retry_After="90"), {"choices": []}, OSError("down"),
                                       {"data": [{"id": "gpt-7", "display_name": "GPT 7"}, {"id": 3}]}, {"data": []})
        self.assertEqual(ChatAnswer("hi", 5, 2), gateway.chat("m", "s", "u", max_tokens=5, timeout=1))
        self.assertEqual("https://x.test/v1/chat/completions", opener.requests[0].full_url)
        for kind in ("quota", "server", "network"):
            with self.assertRaises(ModelError) as failure:
                gateway.chat("m", "s", "u", max_tokens=5, timeout=1)
            self.assertEqual(kind, failure.exception.kind)
            self.assertNotIn("secret-value", str(failure.exception))
        self.assertEqual((ListedModel("gpt-7", "GPT 7"),), gateway.list_models())
        with self.assertRaises(ModelError):
            gateway.list_models()

    @patch.dict(os.environ, {"TEST_AI_KEY": "secret-value"})
    def test_models_with_a_fixed_temperature_are_asked_again(self) -> None:
        gateway, opener = self.gateway(self.failure(400, "Unsupported value: temperature"), {"choices": [{"message": {"content": "hi"}}]})
        self.assertEqual("hi", gateway.chat("m", "s", "u", max_tokens=5, timeout=1).text)
        self.assertNotIn("temperature", json.loads(opener.requests[1].data))

    def test_missing_key_and_unsafe_addresses(self) -> None:
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ModelError) as failure:
            self.gateway()[0].chat("m", "s", "u", max_tokens=5, timeout=1)
        self.assertEqual("auth", failure.exception.kind)
        for address in ("http://x.test/v1", "https://user:pw@x.test", "ftp://x.test", "https://x.test/?a=1"):
            with self.assertRaises(ValueError):
                OpenAICompatibleGateway(address, api_key_env=None)


class TrialTests(unittest.TestCase):
    def test_exam_scores_a_perfect_and_a_careless_model(self) -> None:
        review = json.dumps({"events": [{"id": index, "importance": low, "interrupt": bool(interrupt), "headline_zh": "标题", "reason_zh": ""}
                                        for index, (_, _, _, low, _, interrupt) in enumerate(_REVIEW, 1)]})
        links = json.dumps({"items": [{"id": index, "same": [number for number, (_, same) in enumerate(options, 1) if same]}
                                      for index, (_, options) in enumerate(_LINK, 1)]})

        class Perfect(_Transport):
            def chat(self, model, system, user, *, max_tokens, timeout):  # type: ignore[no-untyped-def]
                return ChatAnswer(review if '"events"' in user else links, 10, 5)

        result = run_trial(Perfect(), "m")
        self.assertEqual((result["review_total"], result["link_total"]), (result["review_right"], result["link_right"]))
        self.assertNotIn("error_kind", result)
        failed = run_trial(_Transport(m="nonsense"), "m")
        self.assertEqual("output", failed["error_kind"])


class ServiceTests(unittest.TestCase):
    """The daemon side: model list, trials and the digest writer."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.config = production_config(Path(self.temp.name))
        self.database = Database(self.config.service.database_path)
        self.transport = _Transport(first='{"v": 1}', second='{"v": 1}')
        self.router = ModelRouter(self.transport, self.database.ai, defaults={"review": ("first",), "digest": ("first", "second")})
        self.service = ArgusService(self.config, self.database, {}, RuleSet(()), None, model_router=self.router)

    def tearDown(self) -> None:
        self.database.close()
        self.temp.cleanup()

    def run_job(self, kind: str, request: dict[str, object]) -> dict[str, object]:
        job = self.database.create_admin_job(kind, request, "joker", now_epoch())
        self.assertTrue(asyncio.run(self.service.process_model_job_once()))
        stored = self.database.get_admin_job(str(job["id"]))
        assert stored is not None
        return stored

    def test_model_list_and_trial_jobs(self) -> None:
        self.assertFalse(asyncio.run(self.service.process_model_job_once()))
        self.assertEqual("succeeded", self.run_job("ai_refresh", {})["status"])
        self.assertEqual(("first", "second"), self.database.ai.available_models())
        job = self.run_job("ai_trial", {"model": "first"})
        self.assertEqual(("succeeded", "output"), (job["status"], job["result"]["error_kind"]))  # type: ignore[index]
        first = next(item for item in self.database.ai.list_catalogue() if item["model_id"] == "first")
        self.assertEqual("output", first["trial"]["error_kind"])
        self.assertEqual(("trial", 1), tuple(self.database.ai.usage(since=0)[0][name] for name in ("purpose", "failed")))

    def test_an_unreachable_gateway_fails_the_job_and_keeps_the_list(self) -> None:
        self.run_job("ai_refresh", {})
        with patch.object(self.transport, "list_models", side_effect=ModelError("network", "down")):
            job = self.run_job("ai_refresh", {})
        self.assertEqual("failed", job["status"])
        self.assertEqual(("first", "second"), self.database.ai.available_models())

    def test_digest_writer_uses_the_chain_and_reports_health(self) -> None:
        summary = "停火协议今日生效，双方开始撤军，边境口岸恢复通行，后续谈判将在下月举行，油价随之回落。 [1]"
        self.transport.answers = {"first": ModelError("quota", "usage limit"),
                                  "second": "```json\n" + json.dumps({"summary": summary, "citations": [1]}, ensure_ascii=False) + "\n```"}
        writer = RoutedDigestSummarizer(self.router, AnalyzerSettings("https://x.test/v1", "unused", max_tokens=900), DIGEST_V3)
        document = DigestDocument("daily:x", 1, NOW - 86400, NOW, "Asia/Shanghai", "t", "s", "algorithm",
                                  (cluster("k", "Truce signed", 4.0),), (), NOW)
        writer.prepare()
        text = writer.summarize(document)
        writer.settle()
        self.assertIn("模型：second", text)
        self.assertEqual("quota", self.database.ai.health("first").kind)
        self.assertEqual({("first", 1), ("second", 0)}, {(row["model"], row["failed"]) for row in self.database.ai.usage(since=0)})
        self.assertEqual(("second",), self.router.ready("digest"))
        self.transport.answers["second"] = ModelError("quota", "usage limit")
        writer.prepare()
        with self.assertRaises(AnalyzerError):
            writer.summarize(document)
        writer.settle()
        with self.assertRaises(AiUnavailable):
            writer.prepare()


class StoreTests(unittest.TestCase):
    def test_catalogue_reports_only_later_arrivals_as_new(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.db")
            store = database.ai
            self.assertEqual([], store.save_catalogue([ListedModel("gpt-6-luna", "L"), ListedModel("gpt-5-old", "O")], NOW))
            self.assertEqual(["gpt-7-luna"], store.save_catalogue([ListedModel("gpt-6-luna", "L"), ListedModel("gpt-7-luna", "N")], NOW + 9))
            self.assertEqual(("gpt-6-luna", "gpt-7-luna"), store.available_models())
            self.assertEqual({"gpt-5-old"}, {row["model_id"] for row in store.list_catalogue() if not row["available"]})
            self.assertEqual(1, store.save_settings(AiSettings(link_events=True), expected_revision=0, actor="a", now=NOW))
            with self.assertRaises(AiSettingsConflict):
                store.save_settings(AiSettings(), expected_revision=0, actor="a", now=NOW)
            database.close()

    def test_upgrade_keeps_switches_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            Database(path).close()
            connection = sqlite3.connect(path)
            for table in ("ai_settings", "ai_models", "ai_health", "ai_calls", "event_link_checks"):
                connection.execute(f"DROP TABLE {table}")
            connection.execute("DROP INDEX event_attention_review_idx")
            connection.execute("ALTER TABLE event_attention DROP COLUMN needs_review")
            connection.execute(
                "CREATE TABLE event_judge_calls (id INTEGER PRIMARY KEY, purpose TEXT, budget_day TEXT, status TEXT, events INTEGER, model TEXT, "
                "input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER, error TEXT, created_at INTEGER)")
            connection.execute("INSERT INTO event_judge_calls VALUES(1,'push','2026-12-27','succeeded',1,'m',5,6,7,NULL,100)")
            connection.execute("INSERT INTO attention_settings VALUES(1,?,3,'joker',50)", (json.dumps(
                {"enabled": True, "daily_limit": 5, "ai_push_enabled": True, "ai_digest_enabled": False, "ai_daily_calls": 40}),))
            connection.execute("PRAGMA user_version=30")
            connection.commit()
            connection.close()
            upgraded = Database(path)
            self.assertEqual(SCHEMA_VERSION, upgraded.connection.execute("PRAGMA user_version").fetchone()[0])
            settings, revision = upgraded.ai.load_settings()
            self.assertEqual((True, False, False, 1), (settings.review_pushes, settings.review_digest, settings.link_events, revision))
            attention, attention_revision = upgraded.attention.load_settings()
            self.assertEqual((5, 3), (attention.daily_limit, attention_revision))
            self.assertEqual((1, "m", 5), tuple(upgraded.ai.usage(since=0)[0][name] for name in ("calls", "model", "input_tokens")))
            self.assertEqual("ok", upgraded.connection.execute("PRAGMA integrity_check").fetchone()[0])
            upgraded.close()

    def test_jobs_of_different_kinds_do_not_interrupt_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.db")
            for kind in ("ai_trial", "test_source"):
                database.create_admin_job(kind, {}, "a", NOW)
            trial = database.claim_admin_job("ai_trial", NOW)
            assert trial is not None
            self.assertIsNotNone(database.claim_admin_job("test_source", NOW))
            self.assertTrue(database.finish_admin_job(str(trial["id"]), NOW, result={}))
            database.close()


if __name__ == "__main__":
    unittest.main()
