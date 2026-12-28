"""Runs the recurring parts of the service, so that one failing part never takes the others down.

A part is a coroutine that does one pass and may say how long to rest before
the next. A pass that fails is logged, counted and repeated after a growing
pause. The counts are what the health check and the status page look at: a part
that fails on every pass must not hide behind a process that is still alive.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass
from typing import Any, Awaitable, Callable

from .util import now_epoch, sanitize_error

LOGGER = logging.getLogger("argus")
FIRST_RETRY_SECONDS = 5.0
LONGEST_RETRY_SECONDS = 60.0
# When no part has managed a single pass for this long, only a new process can help.
HOPELESS_SECONDS = 600

Step = Callable[[], Awaitable[Any]]


@dataclass(slots=True)
class LoopState:
    name: str
    last_success_at: int | None = None
    failures: int = 0
    failing_since: int | None = None
    busy_since: int | None = None
    last_error: str | None = None


class LoopRunner:
    def __init__(self, stop: asyncio.Event, clock: Callable[[], int] = now_epoch) -> None:
        self.stop = stop
        self.clock = clock
        self.states: dict[str, LoopState] = {}

    def state(self, name: str) -> LoopState:
        return self.states.setdefault(name, LoopState(name))

    async def rest(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)
        except TimeoutError:
            pass

    def succeeded(self, name: str) -> None:
        state = self.state(name)
        state.last_success_at = self.clock()
        state.failures = 0
        state.failing_since = state.last_error = None

    def failed(self, name: str, error: BaseException) -> None:
        state = self.state(name)
        state.failures += 1
        if state.failing_since is None:
            state.failing_since = self.clock()
        state.last_error = sanitize_error(error, 300)

    def watched(self, name: str, step: Step) -> Step:
        """The same step with its outcome on record."""
        async def pass_once() -> Any:
            self.state(name).busy_since = self.clock()
            try:
                result = await step()
            except Exception as exc:
                self.failed(name, exc)
                raise
            finally:
                self.state(name).busy_since = None
            self.succeeded(name)
            return result
        return pass_once

    async def run(self, name: str, step: Step, *, pause: float, first: float = 0.0,
                  retry: float = FIRST_RETRY_SECONDS) -> None:
        """Repeat ``step`` until the service stops; a number it returns replaces the usual pause.

        ``retry`` is the first pause after a failure; it doubles up to a minute.
        Several tasks may share a name, as the sources do: one of them failing
        alone then says nothing about the part as a whole.
        """
        attempt = self.watched(name, step)
        failures = 0
        self.state(name)
        if first > 0:
            await self.rest(first)
        while not self.stop.is_set():
            try:
                wanted = await attempt()
                failures = 0
                delay = pause if wanted is None else float(wanted)
            except Exception as exc:
                failures += 1
                delay = min(max(retry, LONGEST_RETRY_SECONDS), retry * 2 ** min(failures - 1, 10))
                LOGGER.error("loop_failed part=%s failures=%d retry_seconds=%d error=%s",
                             name, failures, delay, sanitize_error(exc))
            await self.rest(delay)

    def hopeless(self) -> bool:
        """True when nothing has worked for so long that waiting is pointless."""
        now = self.clock()
        states = self.states.values()
        return (any(state.failing_since is not None and now - state.failing_since >= HOPELESS_SECONDS for state in states)
                and not any(state.last_success_at is not None and now - state.last_success_at < HOPELESS_SECONDS for state in states))

    def snapshot(self) -> list[dict[str, Any]]:
        return [asdict(state) for state in self.states.values()]
