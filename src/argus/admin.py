"""The console's server: one process beside the engine, reached through nginx.

``admin_pages`` answers what is read, ``admin_actions`` what is changed; each
route names its permission there. ``admin_http`` carries both.
"""

from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler
from typing import Any, Mapping

from . import admin_actions, admin_pages  # noqa: F401  (importing them fills the route table)
from .admin_context import Console, route
from .admin_http import ConsoleServer, DatabaseGate, Router, build_handler
from .admin_queries import ConsoleQueries
from .auth import AdminAuth
from .config import AdminConfig
from .managed_config import AdminError, ManagedConfigStore
from .notifications import NotificationRoutingService

__all__ = ["AdminError", "ManagedConfigStore", "make_handler", "serve"]


def make_handler(
    store: ManagedConfigStore,
    database: Any,
    auth_token: str | None,
    *,
    heartbeat_timeout_seconds: int = 90,
    notification_topic: str = "eos-news",
    notification_routing: NotificationRoutingService | None = None,
    notification_base_url: str = "",
) -> type[BaseHTTPRequestHandler]:
    gate = DatabaseGate(database)
    console = Console(
        store=store, database=database, queries=ConsoleQueries(database),
        auth=AdminAuth(database, auth_token, without_database=gate.released), gate=gate,
        heartbeat_timeout=heartbeat_timeout_seconds, topic=notification_topic,
        routing=notification_routing, subscription_url=notification_base_url,
    )
    return build_handler(console, Router(route.routes))


def serve(
    config: AdminConfig,
    store: ManagedConfigStore,
    database: Any,
    environment: Mapping[str, str] | None = None,
    *,
    heartbeat_timeout_seconds: int = 90,
    notification_topic: str = "eos-news",
    notification_routing: NotificationRoutingService | None = None,
    notification_base_url: str = "",
) -> None:
    env = os.environ if environment is None else environment
    token = env.get(config.auth_token_env, "") if config.auth_token_env else None
    if config.auth_token_env and not token:
        raise AdminError(f"required environment variable {config.auth_token_env} is missing")
    database.share_between_threads()
    server = ConsoleServer(
        (config.bind, config.port),
        make_handler(
            store,
            database,
            token,
            heartbeat_timeout_seconds=heartbeat_timeout_seconds,
            notification_topic=notification_topic,
            notification_routing=notification_routing,
            notification_base_url=notification_base_url,
        ),
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
