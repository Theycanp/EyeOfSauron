"""Transport to an OpenAI-compatible gateway and the router in front of it.

Every model call of the service goes through ``ModelRouter``: it picks the
first healthy model of a task's chain, records what the call cost, rests models
that fail and tells callers at once when nothing can answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from os import environ
from typing import Any, Awaitable, Callable, Collection, Mapping, Protocol, Sequence, TypeVar
from urllib.parse import urlsplit

from .ai_models import (
    KIND_AUTH, KIND_NETWORK, KIND_OUTPUT, KIND_QUOTA, KIND_REFUSED, KIND_SERVER, QUESTION_KINDS, TASKS, AiSettings, AiUnavailable, ModelError,
    classify_http_failure, pause_seconds, resolve_chain,
)
from .runtime_io import run_network_call
from .util import now_epoch, sanitize_error


LOGGER = logging.getLogger("argus.ai")
GATEWAY_SCOPE = "gateway"
MAX_RESPONSE_BYTES = 1024 * 1024
Result = TypeVar("Result")


@dataclass(frozen=True, slots=True)
class ChatAnswer:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ListedModel:
    model_id: str
    display_name: str


class ChatTransport(Protocol):
    def chat(self, model: str, system: str, user: str, *, max_tokens: int, timeout: float) -> ChatAnswer: ...
    def list_models(self, *, timeout: float) -> tuple[ListedModel, ...]: ...
    def model_costs(self, *, timeout: float) -> dict[str, tuple[int, float]]: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class OpenAICompatibleGateway:
    """Blocking client; runs on worker threads and never touches the database."""

    def __init__(self, base_url: str, *, api_key_env: str | None, opener: Any = None) -> None:
        parsed = urlsplit(base_url)
        loopback = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback))):
            raise ValueError("AI gateway must be a plain HTTPS address")
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self._opener = opener or urllib.request.build_opener(
            _NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def _request(self, path: str, body: Mapping[str, Any] | None, timeout: float) -> Any:
        headers = {"Accept": "application/json", "User-Agent": "argus/1.0"}
        if self.api_key_env:
            token = environ.get(self.api_key_env, "")
            if not token:
                raise ModelError(KIND_AUTH, "AI credential is not configured")
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method="POST" if data else "GET")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read(2000).decode("utf-8", "replace")
            except OSError:
                detail = ""
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            raise ModelError(
                classify_http_failure(exc.code, detail), f"HTTP {exc.code}: {_error_text(detail)}",
                retry_after=int(retry_after) if retry_after and retry_after.isdigit() else None) from exc
        except (OSError, TimeoutError) as exc:
            raise ModelError(KIND_NETWORK, f"AI request failed: {type(exc).__name__}") from exc
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ModelError(KIND_OUTPUT, "AI response is too large")
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as exc:
            raise ModelError(KIND_SERVER, "AI gateway did not return JSON") from exc

    def chat(self, model: str, system: str, user: str, *, max_tokens: int, timeout: float) -> ChatAnswer:
        body: dict[str, Any] = {
            "model": model, "temperature": 0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        try:
            envelope = self._request("/chat/completions", body, timeout)
        except ModelError as exc:
            # Some models accept only their default temperature.
            if "temperature" not in str(exc).lower():
                raise
            body.pop("temperature")
            envelope = self._request("/chat/completions", body, timeout)
        if isinstance(envelope, dict) and isinstance(envelope.get("error"), dict):
            detail = json.dumps(envelope["error"], ensure_ascii=False)
            raise ModelError(classify_http_failure(500, detail), _error_text(detail))
        try:
            text = envelope["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            # The gateway gave up on its upstream; the question is not to blame.
            raise ModelError(KIND_SERVER, "AI response has no message") from exc
        if not isinstance(text, str) or not text.strip():
            raise ModelError(KIND_OUTPUT, "AI response is empty")
        usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}

        def tokens(name: str) -> int | None:
            value = usage.get(name)
            return value if type(value) is int and value >= 0 else None

        return ChatAnswer(text, tokens("prompt_tokens"), tokens("completion_tokens"))

    def list_models(self, *, timeout: float = 20) -> tuple[ListedModel, ...]:
        envelope = self._request("/models", None, timeout)
        rows = envelope.get("data") if isinstance(envelope, dict) else None
        if not isinstance(rows, list) or not rows:
            raise ModelError(KIND_SERVER, "AI gateway lists no models")
        result = {}
        for row in rows[:500]:
            identifier = row.get("id") if isinstance(row, dict) else None
            if isinstance(identifier, str) and 0 < len(identifier) <= 128:
                name = row.get("display_name")
                result[identifier] = ListedModel(identifier, name[:128] if isinstance(name, str) and name else identifier)
        return tuple(result.values())


    def model_costs(self, *, timeout: float = 15) -> dict[str, tuple[int, float]]:
        """Requests and cost per model on this key, for gateways that report it."""
        try:
            envelope = self._request("/usage", None, timeout)
        except ModelError:
            return {}
        rows = envelope.get("model_stats") if isinstance(envelope, dict) else None
        result = {}
        for row in rows if isinstance(rows, list) else []:
            if (isinstance(row, dict) and isinstance(row.get("model"), str) and type(row.get("requests")) is int
                    and isinstance(row.get("actual_cost"), (int, float))):
                result[row["model"]] = (row["requests"], float(row["actual_cost"]))
        return result


def _error_text(detail: str) -> str:
    """The gateway's own words, shortened; it never contains our request."""
    try:
        data = json.loads(detail)
        inner = data.get("error", data) if isinstance(data, dict) else {}
        message = inner.get("message") if isinstance(inner, dict) else inner
        detail = str(message or detail)
    except ValueError:
        pass
    return sanitize_error(ValueError(" ".join(detail.split())[:240]))


@dataclass(frozen=True, slots=True)
class ModelHealth:
    failures: int = 0
    blocked_until: int = 0
    kind: str | None = None
    error: str | None = None


class AiStore(Protocol):
    """What the router needs from persistence; owned by the event loop."""

    def load_settings(self) -> tuple[AiSettings, int]: ...
    def available_models(self) -> tuple[str, ...]: ...
    def health(self, scope: str) -> ModelHealth: ...
    def record_success(self, scope: str, now: int) -> None: ...
    def record_failure(self, scope: str, *, kind: str, error: str, blocked_until: int, now: int) -> None: ...
    def calls_on_day(self, now: int) -> int: ...
    def begin_call(self, purpose: str, items: int, *, model: str, daily_limit: int, now: int) -> int | None: ...
    def finish_call(self, call_id: int, *, input_tokens: int | None, output_tokens: int | None, duration_ms: int,
                    error_kind: str | None = None, error: str | None = None) -> None: ...


@dataclass(frozen=True, slots=True)
class Completion[Result]:
    value: Result
    model: str


class ModelRouter:
    def __init__(self, transport: ChatTransport, store: AiStore, *, defaults: Mapping[str, Sequence[str]],
                 clock: Callable[[], int] = now_epoch) -> None:
        self.transport = transport
        self.store = store
        self.defaults = {task: tuple(defaults.get(task, ())) for task in TASKS}
        self.clock = clock

    def chain(self, task: str) -> tuple[str, ...]:
        settings, _ = self.store.load_settings()
        available = self.store.available_models()
        # "Newest of a family" names nothing once the gateway drops the family;
        # that must not switch the task off.
        return resolve_chain(settings.models.get(task) or self.defaults[task], available) or resolve_chain(self.defaults[task], available)

    def ready(self, task: str) -> tuple[str, ...]:
        """Models that may be asked now, best first; empty while everything rests."""
        now = self.clock()
        if self.store.health(GATEWAY_SCOPE).blocked_until > now:
            return ()
        settings, _ = self.store.load_settings()
        if self.store.calls_on_day(now) >= settings.daily_calls:
            return ()
        return tuple(model for model in self.chain(task) if self.store.health(model).blocked_until <= now)

    async def complete(self, task: str, *, purpose: str, items: int, system: str, user: str, max_tokens: int,
                       parse: Callable[[str], Result], timeout: float = 45, deadline: float = 100) -> Completion[Result]:
        """Ask the chain until one answer passes ``parse``."""
        settings, _ = self.store.load_settings()
        candidates = self.ready(task)
        if not candidates:
            raise AiUnavailable("resting", "所有已配置的模型都在暂停中")
        started = time.monotonic()
        failures: list[ModelError] = []
        for model in candidates:
            left = deadline - (time.monotonic() - started)
            if left < 5:
                break
            now = self.clock()
            call = self.store.begin_call(purpose, items, model=model, daily_limit=settings.daily_calls, now=now)
            if call is None:
                raise AiUnavailable("daily_limit", "已达到每日调用上限")
            attempt = time.monotonic()
            answer: ChatAnswer | None = None
            try:
                # The socket timeout only bounds silence; a trickling answer must
                # not hold a push either.
                async with asyncio.timeout(min(timeout, left)):
                    answer = await run_network_call(
                        self.transport.chat, model, system, user, max_tokens=max_tokens, timeout=min(timeout, left))
                value = parse(answer.text)
            except asyncio.CancelledError:
                self.store.finish_call(call, input_tokens=None, output_tokens=None, duration_ms=int((time.monotonic() - attempt) * 1000),
                                       error_kind="cancelled", error="service stopped")
                raise
            except TimeoutError:
                error = ModelError(KIND_NETWORK, "AI answer took too long")
                self._failed(call, model, purpose, error, None, attempt)
                failures.append(error)
                continue
            except Exception as exc:
                error = exc if isinstance(exc, ModelError) else ModelError(KIND_OUTPUT, sanitize_error(exc))
                self._failed(call, model, purpose, error, answer, attempt)
                failures.append(error)
                continue
            self.store.finish_call(call, input_tokens=answer.input_tokens, output_tokens=answer.output_tokens,
                                   duration_ms=int((time.monotonic() - attempt) * 1000))
            self.report_success(model)
            return Completion(value, model)
        if len(failures) >= len(candidates):
            self._rest_gateway(task, failures)
        last = failures[-1] if failures else ModelError(KIND_NETWORK, "AI deadline reached")
        raise AiUnavailable(last.kind, str(last))

    def _failed(self, call: int, model: str, purpose: str, error: ModelError, answer: ChatAnswer | None, started: float) -> None:
        self.store.finish_call(
            call, input_tokens=answer.input_tokens if answer else None, output_tokens=answer.output_tokens if answer else None,
            duration_ms=int((time.monotonic() - started) * 1000), error_kind=error.kind, error=str(error)[:300])
        if error.kind != KIND_REFUSED:
            self.report_failure(model, error)
        LOGGER.warning("ai_call_failed purpose=%s model=%s kind=%s error=%s", purpose, model, error.kind, str(error)[:200])

    def report_success(self, model: str) -> None:
        now = self.clock()
        self.store.record_success(model, now)
        self.store.record_success(GATEWAY_SCOPE, now)

    def report_failure(self, model: str, error: ModelError) -> None:
        now = self.clock()
        failures = self.store.health(model).failures + 1
        self.store.record_failure(model, kind=error.kind, error=str(error)[:300], now=now,
                                  blocked_until=now + pause_seconds(error.kind, failures, error.retry_after))

    def _rest_gateway(self, task: str, failures: Sequence[ModelError]) -> None:
        """When the whole chain fails for one account-wide reason, the reason is
        the account. Asking other tasks' models would only repeat it. One slow
        answer while the other models rest for reasons of their own is not that."""
        chain = self.chain(task)
        kinds = {self.store.health(model).kind for model in chain}
        if len(chain) > 1 and len(failures) == 1 and failures[0].kind == KIND_NETWORK:
            return
        shared = next((kind for kind in (KIND_QUOTA, KIND_AUTH, KIND_NETWORK) if kinds == {kind}), None)
        if shared is None:
            return
        now = self.clock()
        count = self.store.health(GATEWAY_SCOPE).failures + 1
        pause = pause_seconds(shared, count, max((item.retry_after or 0 for item in failures), default=0) or None)
        self.store.record_failure(GATEWAY_SCOPE, kind=shared, error=str(failures[-1])[:300], blocked_until=now + pause, now=now)
        LOGGER.warning("ai_gateway_resting kind=%s seconds=%d", shared, pause)


Item = TypeVar("Item")
MAX_REFUSALS = 2


async def ask_in_parts(ask: Callable[[Sequence[Item]], Awaitable[Collection[str]]], items: Sequence[Item],
                       key: Callable[[Item], str], refused: Counter[str]) -> None:
    """Ask about ``items`` so that one bad item cannot spoil the others.

    ``ask`` stores its own results and returns the keys it answered. When a
    question is refused or answered unusably, it is halved until the culprit is
    alone; an item that failed alone twice is not asked about again. Anything
    wrong with the gateway itself is raised to the caller at once.
    """
    items = [item for item in items if refused[key(item)] < MAX_REFUSALS]
    if not items:
        return
    try:
        answered = await ask(items)
    except AiUnavailable as exc:
        if exc.kind not in QUESTION_KINDS:
            raise
        answered = ()
    left = [item for item in items if key(item) not in answered]
    if not left:
        return
    if len(left) == 1:
        refused[key(left[0])] += 1
        return
    if len(left) < len(items):
        await ask_in_parts(ask, left, key, refused)
        return
    middle = len(left) // 2
    await ask_in_parts(ask, left[:middle], key, refused)
    await ask_in_parts(ask, left[middle:], key, refused)
