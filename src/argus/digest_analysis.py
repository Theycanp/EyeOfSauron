"""Model-assisted digest synthesis over bounded, already selected evidence."""
from __future__ import annotations

import json
import hashlib
import re
import time
from dataclasses import replace
from typing import Protocol, Sequence

from .ai_gateway import ChatTransport, ModelRouter
from .ai_models import KIND_OUTPUT, TASK_DIGEST, AiUnavailable, ModelError, json_object
from .digest import DigestDocument
from .model_analyzers import AnalyzerError, AnalyzerSettings, OpenAICompatibleAnalyzer
from .prompts import PromptTemplate, get_prompt
from .util import sanitize_error
from urllib.parse import urlsplit


class DigestContentRepository(Protocol):
    def get_analysis_text(self, observation_id: int, *, max_chars: int) -> str: ...


class ApiDigestSummarizer:
    """Transport adapter; neither model output nor input can change routing."""

    def __init__(self, clients: OpenAICompatibleAnalyzer | Sequence[OpenAICompatibleAnalyzer]) -> None:
        if hasattr(clients, "analyzers"):
            self.clients = tuple(clients.analyzers)  # type: ignore[attr-defined]
        elif hasattr(clients, "complete") and hasattr(clients, "settings"):
            self.clients = (clients,)  # type: ignore[assignment]
        else:
            self.clients = tuple(clients)
        if not self.clients:
            raise ValueError("at least one digest analyzer is required")
        self.last_attempts: list[dict[str, object]] = []

    def prepare(self) -> None:
        """Hook for the event loop before inference; see RoutedDigestSummarizer."""

    def settle(self) -> None:
        """Hook for the event loop after inference."""

    def summarize(self, digest: DigestDocument) -> str:
        self.last_attempts = []
        failures: list[str] = []
        for client in self.clients:
            record: dict[str, object] = {
                "provider": urlsplit(client.settings.base_url).hostname or "unknown",
                "model": client.settings.model,
                "status": "running",
            }
            started = time.monotonic()
            self.last_attempts.append(record)
            try:
                prompt = client.prompt or get_prompt(client.settings.prompt_id, client.settings.prompt_version)
                record.update(
                    prompt_id=prompt.prompt_id,
                    prompt_version=prompt.version,
                    prompt_hash=hashlib.sha256(prompt.system_text.encode()).hexdigest(),
                )
                result = self._summarize_with(client, digest)
                record["status"] = "succeeded"
                return result
            except Exception as exc:
                record.update(status="failed", error=sanitize_error(exc))
                if len(self.clients) == 1:
                    raise
                failures.append(f"{client.settings.model}:{type(exc).__name__}")
            finally:
                record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        raise AnalyzerError("all configured digest analyzers failed: " + ", ".join(failures))

    @staticmethod
    def _summarize_with(client: OpenAICompatibleAnalyzer, digest: DigestDocument) -> str:
        if len(digest.items) > 12:
            return ApiDigestSummarizer._summarize_large_digest(client, digest)
        return ApiDigestSummarizer._synthesize(client, digest, digest.items)

    @staticmethod
    def _summarize_large_digest(client: OpenAICompatibleAnalyzer, digest: DigestDocument) -> str:
        """Use a map/select pass before spending context on the final synthesis."""
        limit = client.settings.max_input_chars
        index_budget = max(12000, min(40000, limit // 2))
        per_item = max(80, (index_budget - 1000) // max(1, len(digest.items)) - 80)
        items = [{"id": index, "title": item.title[:min(300, per_item // 2)],
                  "summary": item.summary[:per_item // 2], "regions": item.regions}
                 for index, item in enumerate(digest.items, 1)]
        index_payload = json.dumps({
            "stage": "index",
            "instruction": "浏览全部主题，自主选择真正需要深入阅读的主题编号。只输出 JSON：{\"expand_topics\":[整数]}。优先选择重大变化、跨来源关联、官方公告、信源分歧和可能影响用户关注地区或市场的主题，不要为了凑数量而全选。",
            "items": items,
        }, ensure_ascii=False)
        if len(index_payload) > limit:
            raise AnalyzerError("digest index input budget is too small for all selected topics")
        selected_ids: list[int] = []
        try:
            raw_ids = json_object(client.complete(index_payload)).get("expand_topics")
            if isinstance(raw_ids, list):
                selected_ids = list(dict.fromkeys(
                    number for number in raw_ids
                    if type(number) is int and 1 <= number <= len(items)
                ))
        except (AnalyzerError, ModelError):
            selected_ids = []
        if not selected_ids:
            selected_ids = list(range(1, len(items) + 1))
        selected = tuple(
            item if not item.observation_ids else item
            for item in (digest.items[number - 1] for number in selected_ids)
        )
        return ApiDigestSummarizer._synthesize(client, digest, selected, index_ids=selected_ids)

    @staticmethod
    def _synthesize(
        client: OpenAICompatibleAnalyzer,
        digest: DigestDocument,
        evidence_items: Sequence,
        *,
        index_ids: Sequence[int] | None = None,
    ) -> str:
        limit = client.settings.max_input_chars
        per_item = max(80, (limit - 1200) // max(1, len(evidence_items)) - 120)
        evidence_ids = tuple(index_ids or range(1, len(evidence_items) + 1))
        if len(evidence_ids) != len(evidence_items):
            raise AnalyzerError("digest evidence identifiers are inconsistent")
        items = [ApiDigestSummarizer._item_evidence(item, evidence_id, per_item)
                 for evidence_id, item in zip(evidence_ids, evidence_items, strict=True)]
        payload = json.dumps({
            "stage": "synthesis",
            "instruction": "基于证据完成最终日报。输出 JSON：{\"summary\":\"中文摘要\",\"citations\":[1,2]}。摘要必须覆盖最重要变化、主题关联、影响、不确定性和后续观察；每个事实段落使用 [编号] 引用。",
            "selected_topic_ids": list(evidence_ids),
            "items": items,
        }, ensure_ascii=False)
        if len(payload) > limit:
            raise AnalyzerError("digest evidence input budget is too small")
        raw = client.complete(payload)
        try:
            result = json_object(raw)
        except ModelError as exc:
            raise AnalyzerError("digest response is not JSON") from exc
        summary, citations = result.get("summary"), result.get("citations")
        if not isinstance(summary, str) or not 40 <= len(summary.strip()) <= 16000:
            raise AnalyzerError("digest summary length is invalid")
        if not isinstance(citations, list) or not citations or any(
            type(number) is not int or number not in evidence_ids for number in citations
        ):
            raise AnalyzerError("digest citations are invalid")
        references = {int(number) for number in re.findall(r"\[(\d+)\]", summary)}
        if references != set(citations):
            raise AnalyzerError("digest text references do not match its evidence")
        return (summary.strip() + "\n\nAI 辅助整理，请结合下方编号条目核对。"
                + f"模型：{client.settings.model}；Prompt：{client.settings.prompt_id}@{client.settings.prompt_version}。")

    @staticmethod
    def _item_evidence(item, evidence_id: int, budget: int) -> dict[str, object]:
        result: dict[str, object] = {
            "id": evidence_id, "title": item.title[:min(300, budget // 2)],
            "summary": item.summary[:budget], "regions": item.regions,
        }
        if item.facts is None or (not item.facts.claims and not item.facts.truncated):
            return result
        reports = {report.report_id: report for report in item.reports}
        facts_budget = max(0, budget // 2)
        claims = []
        used = 0
        for claim in item.facts.claims:
            proofs = [{"stance": evidence.stance, "tier": reports[evidence.report_id].source_tier}
                      for evidence in item.facts.evidence
                      if evidence.claim_key == claim.claim_key and evidence.report_id in reports]
            candidate = {"key": claim.claim_key, "text": claim.text, "status": claim.status,
                         "supersedes": claim.supersedes_claim_key, "proofs": proofs}
            size = len(json.dumps(candidate, ensure_ascii=False))
            if used + size > facts_budget:
                break
            claims.append(candidate)
            used += size
        result["summary"] = item.summary[:max(80, budget - used)]
        result["frozen_facts"] = {
            "as_of": item.facts.as_of, "claims": claims,
            "truncated": item.facts.truncated or len(claims) < len(item.facts.claims),
        }
        return result


class _GatewayClient:
    """One model behind the shared gateway, shaped like a digest client."""

    def __init__(self, transport: ChatTransport, settings: AnalyzerSettings, prompt: PromptTemplate) -> None:
        self.transport = transport
        self.settings = settings
        self.prompt = prompt
        self.failure: ModelError | None = None
        self.input_tokens = self.output_tokens = 0

    def complete(self, user_text: str) -> str:
        try:
            answer = self.transport.chat(self.settings.model, self.prompt.system_text, user_text,
                                         max_tokens=self.settings.max_tokens, timeout=self.settings.timeout_seconds)
        except ModelError as exc:
            self.failure = exc
            raise AnalyzerError(f"digest model failed: {exc}") from exc
        self.input_tokens += answer.input_tokens or 0
        self.output_tokens += answer.output_tokens or 0
        return answer.text


class RoutedDigestSummarizer(ApiDigestSummarizer):
    """Digest prose by the models chosen on the AI page, with the shared health
    record. Database work happens only in ``prepare`` and ``settle``."""

    def __init__(self, router: ModelRouter, settings: AnalyzerSettings, prompt: PromptTemplate) -> None:
        self.router = router
        self.template = settings
        self.prompt = prompt
        self.clients = ()
        self.last_attempts = []

    def prepare(self) -> None:
        self.last_attempts = []
        self.clients = tuple(
            _GatewayClient(self.router.transport, replace(self.template, model=model), self.prompt)  # type: ignore[misc]
            for model in self.router.ready(TASK_DIGEST))
        if not self.clients:
            raise AiUnavailable("resting", "所有已配置的模型都在暂停中")

    def settle(self) -> None:
        clients = {client.settings.model: client for client in self.clients}
        settings, _ = self.router.store.load_settings()
        for record in self.last_attempts:
            model, status = str(record["model"]), record.get("status")
            client = clients.get(model)
            if client is None or status not in {"succeeded", "failed"}:
                continue
            failure = getattr(client, "failure", None) or ModelError(KIND_OUTPUT, str(record.get("error", "")))
            call = self.router.store.begin_call("summary", 1, model=model, daily_limit=max(1, settings.daily_calls), now=self.router.clock())
            if call is not None:
                self.router.store.finish_call(
                    call, input_tokens=getattr(client, "input_tokens", None), output_tokens=getattr(client, "output_tokens", None),
                    duration_ms=int(str(record.get("elapsed_ms") or 0)), error_kind=None if status == "succeeded" else failure.kind,
                    error=None if status == "succeeded" else str(failure)[:300])
            if status == "succeeded":
                self.router.report_success(model)
            else:
                self.router.report_failure(model, failure)
