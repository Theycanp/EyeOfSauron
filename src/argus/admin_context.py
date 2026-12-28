"""What every handler of the console works with."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .admin_http import DatabaseGate, RateLimit, RouteTable
from .admin_queries import ConsoleQueries
from .auth import AdminAuth
from .managed_config import ManagedConfigStore
from .notifications import NotificationRoutingService
from .open_meteo import OpenMeteoProvider
from .places import PlaceLookupError, PlaceProvider, PlaceResolutionService
from .qweather import QWeatherError, QWeatherProvider

# All routes of the console. A module adds its own when it is imported.
route = RouteTable()


def place_provider() -> PlaceProvider | None:
    try:
        return QWeatherProvider.from_environment()
    except (QWeatherError, OSError, ValueError, TypeError) as exc:
        raise PlaceLookupError("place provider is unavailable") from exc


def _place_service() -> PlaceResolutionService:
    weather = OpenMeteoProvider()
    return PlaceResolutionService(place_provider, weather.resolve_timezone, search=weather.search_places)


@dataclass(slots=True)
class Console:
    store: ManagedConfigStore
    database: Any
    queries: ConsoleQueries
    auth: AdminAuth
    gate: DatabaseGate
    heartbeat_timeout: int
    topic: str
    routing: NotificationRoutingService | None
    subscription_url: str
    places: PlaceResolutionService = field(default_factory=_place_service)
    # Reminder buttons on the phone need no sign-in, so they are counted per caller.
    phone_limit: RateLimit = field(default_factory=lambda: RateLimit(30, 60))
