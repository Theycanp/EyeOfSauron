"""Coordinate naming port and bounded, user-initiated lookup service."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, Hashable, Protocol


class PlaceLookupError(RuntimeError):
    pass


class PlaceLookupLimited(PlaceLookupError):
    pass


@dataclass(frozen=True, slots=True)
class PlaceResolution:
    label: str | None
    timezone: str
    provider: str | None
    precision: str | None


class PlaceProvider(Protocol):
    def resolve_place(self, latitude: float, longitude: float) -> PlaceResolution: ...


class PlaceResolutionService:
    """Both lookups of the weather map, behind one hourly limit and one cache."""

    def __init__(self, provider: Callable[[], PlaceProvider | None],
                 timezone: Callable[[float, float], str],
                 clock: Callable[[], float] = time.monotonic,
                 search: Callable[[str], list[dict[str, Any]]] = lambda name: []) -> None:
        self.provider = provider
        self.timezone = timezone
        self.clock = clock
        self.find = search
        self.cache: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self.requests: deque[float] = deque()
        # Guards the cache and the counter only; never held during a lookup.
        self._lock = threading.Lock()

    def _recall(self, key: Hashable) -> Any:
        """A cached answer, or None after counting one request against the limit."""
        now = self.clock()
        with self._lock:
            cached = self.cache.get(key)
            if cached and now < cached[0]:
                self.cache.move_to_end(key)
                return cached[1]
            while self.requests and self.requests[0] <= now - 3600:
                self.requests.popleft()
            if len(self.requests) >= 60:
                raise PlaceLookupLimited("place lookup hourly limit reached")
            self.requests.append(now)
        return None

    def _remember(self, key: Hashable, value: Any, seconds: int) -> None:
        with self._lock:
            self.cache[key] = (self.clock() + seconds, value)
            self.cache.move_to_end(key)
            while len(self.cache) > 128:
                self.cache.popitem(last=False)

    def search(self, name: str) -> list[dict[str, Any]]:
        name = " ".join(name.split())
        if not 2 <= len(name) <= 80:
            raise ValueError("地点名称要有 2 到 80 个字。")
        key = ("name", name.casefold())
        places: list[dict[str, Any]] | None = self._recall(key)
        if places is None:
            places = self.find(name)
            self._remember(key, places, 86400 if places else 60)
        return places

    def resolve(self, latitude: float, longitude: float) -> PlaceResolution:
        if (not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            raise ValueError("经纬度不正确。")
        key = (round(latitude, 6), round(longitude, 6))
        result: PlaceResolution | None = self._recall(key)
        if result is not None:
            return result
        try:
            provider = self.provider()
            if provider is not None:
                result = provider.resolve_place(latitude, longitude)
        except PlaceLookupError:
            pass
        if result is None:
            result = PlaceResolution(None, self.timezone(latitude, longitude), None, None)
        self._remember(key, result, 86400 if result.label else 60)
        return result
