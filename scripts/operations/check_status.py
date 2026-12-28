from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping

from argus.config import AppConfig, SourceConfig, load_config
from argus.database import SCHEMA_VERSION

# No single pass of any part takes this long, however slow the models are.
STUCK_SECONDS = 3600


def _poll_seconds(source: SourceConfig) -> int:
    """The longest one poll can take once it holds a connection slot."""
    return (source.request_timeout_seconds * source.request_attempts
            + source.retry_base_seconds * ((1 << max(0, source.request_attempts - 1)) - 1))


def _queue_seconds(config: AppConfig) -> int:
    """How long a poll waits for a slot when every other source runs into its timeout."""
    return sum(_poll_seconds(source) for source in config.sources
               if source.enabled and source.kind != "host") // max(1, config.service.max_source_concurrency)


def evaluate_status(
    status: Mapping[str, Any],
    config_path: Path,
    *,
    now: int,
    source_age_multiplier: float,
    minimum_source_age: int,
    max_pending: int,
) -> dict[str, Any]:
    config = load_config(config_path, include_managed=False)
    with closing(sqlite3.connect(
        config.service.database_path.resolve().as_uri() + "?mode=ro", uri=True,
    )) as connection:
        active = connection.execute(
            "SELECT revision, payload_json FROM config_revisions "
            "WHERE active = 1 ORDER BY revision DESC LIMIT 1"
        ).fetchone()
    if active is not None:
        if active[0] != status.get("desired_revision"):
            raise ValueError("configuration changed during the health check; retry")
        config = load_config(config_path, managed_override=json.loads(active[1]))
    errors: list[str] = []
    warnings: list[str] = []
    # The part of the errors that a restart can put right. Everything else is
    # for a person or for the next release: restarting only hides it, and during
    # an outage it costs the very messages that would report the outage.
    restart: list[str] = []
    schema = int(status.get("database_schema", -1))
    if schema != SCHEMA_VERSION:
        errors.append(f"database schema is {schema}; running code expects {SCHEMA_VERSION}")

    engine = status.get("engine")
    if not isinstance(engine, Mapping):
        restart.append("engine runtime registration is missing")
        engine_state = None
        heartbeat_age = None
        applied_revision = None
    else:
        engine_state = str(engine.get("state") or "")
        heartbeat_age_value = engine.get("heartbeat_age_seconds")
        heartbeat_age = (
            int(heartbeat_age_value) if heartbeat_age_value is not None else None
        )
        applied_revision = engine.get("applied_revision")
        if engine_state not in {"running", "degraded"}:
            errors.append(f"engine runtime state is {engine_state or 'unknown'}")
        heartbeat_limit = max(60, config.service.heartbeat_interval_seconds * 4)
        if heartbeat_age is None:
            restart.append("engine heartbeat is missing")
        elif heartbeat_age > heartbeat_limit:
            restart.append(
                f"engine heartbeat is stale: age {heartbeat_age}s, limit {heartbeat_limit}s"
            )

    desired_revision = status.get("desired_revision")
    if desired_revision != applied_revision:
        errors.append(
            "engine has not applied the desired configuration revision: "
            f"desired {desired_revision!r}, applied {applied_revision!r}"
        )

    states = {
        str(item.get("source_id")): item
        for item in status.get("sources", [])
        if isinstance(item, Mapping) and item.get("source_id")
    }
    loops = [item for item in status.get("loops", []) if isinstance(item, Mapping)]
    failing = []
    for loop in loops:
        name = str(loop.get("name"))
        if int(loop.get("failures") or 0):
            failing.append(name)
            errors.append(f"part {name} fails on every pass: {loop.get('last_error') or 'unknown error'}")
        elif name not in {"sources", "host-check"} and loop.get("busy_since") and now - int(loop["busy_since"]) > STUCK_SECONDS:
            errors.append(f"part {name} has been busy with one pass for more than an hour")

    source_results: list[dict[str, Any]] = []
    queue_seconds = _queue_seconds(config)
    outages: list[str] = []
    stale: list[str] = []
    activity: list[int] = [int(loop.get("last_success_at") or 0) for loop in loops if loop.get("name") == "sources"]
    enabled = [source for source in config.sources if source.enabled]
    # The local host check goes on when every connection hangs, so it proves nothing.
    remote = [source for source in enabled if source.kind != "host"] or enabled
    for source in enabled:
        state = states.get(source.id)
        allowed_age = max(
            minimum_source_age,
            int(source.poll_interval_seconds * source_age_multiplier) + _poll_seconds(source),
        )
        if state is None:
            errors.append(f"enabled source {source.id} has no persisted runtime state")
            source_results.append({"source_id": source.id, "ok": False, "reason": "missing state"})
            continue
        last_success = int(state.get("last_success_at") or 0)
        age = now - last_success if last_success else None
        failures = int(state.get("consecutive_failures") or 0)
        if state.get("outage_alerted"):
            outages.append(source.id)
        elif age is None or age > allowed_age:
            stale.append(source.id)
        runtime_status = str(state.get("runtime_status") or "")
        last_activity = max(
            int(state.get(field) or 0) for field in ("last_poll_started_at", "last_attempt_at", "registered_at"))
        if source in remote:
            activity.append(last_activity)
        poll_age = max(0, now - last_activity)
        # The next poll starts after the interval, but only when this one has
        # ended, and in an outage it waits behind the timeouts of all the others.
        poll_limit = max(90, source.poll_interval_seconds * 3) + _poll_seconds(source) + (
            queue_seconds if source.kind != "host" else 0)
        polling = bool(last_activity) and poll_age <= poll_limit
        if not polling:
            errors.append(
                f"enabled source {source.id} worker has not started a poll within {poll_limit}s"
            )
        if runtime_status not in {"active", "degraded"}:
            errors.append(
                f"enabled source {source.id} runtime state is {runtime_status or 'unknown'}"
            )
        source_results.append(
            {
                "source_id": source.id,
                "ok": runtime_status in {"active", "degraded"} and polling,
                "last_poll_age_seconds": poll_age,
                "last_success_age_seconds": age,
                "allowed_age_seconds": allowed_age,
                "consecutive_failures": failures,
            }
        )
    if remote and activity:
        # Each finished request counts, also a failed one.
        limit = 300 + min(source.poll_interval_seconds * 3 + _poll_seconds(source) for source in remote)
        if now - max(activity) > limit:
            restart.append(f"no source has been asked for anything within {limit}s")
    # Without ages or counts, so that the same situation is the same text.
    if outages:
        warnings.append(f"sources with an open outage: {', '.join(sorted(outages))}")
    if stale:
        warnings.append(f"sources without a recent success: {', '.join(sorted(stale))}")

    outbox = status.get("outbox", {})
    if not isinstance(outbox, Mapping):
        errors.append("outbox status is missing")
        pending = 0
    else:
        pending = int(outbox.get("pending", 0)) + int(outbox.get("sending", 0))
        metrics = status.get("outbox_metrics")
        dead = int(metrics.get("dead_last_day") or 0) if isinstance(metrics, Mapping) else 0
        if pending > max_pending:
            errors.append(f"outbox has {pending} in-flight messages; limit is {max_pending}")
        if dead:
            warnings.append(f"outbox has {dead} dead-letter message(s) of the last day")

    return {
        "ok": not errors and not restart,
        "errors": [*restart, *errors],
        "restart": restart,
        "warnings": warnings,
        "database_schema": schema,
        "instance_id": engine.get("instance_id") if isinstance(engine, Mapping) else None,
        "failing_parts": failing,
        "engine_state": engine_state,
        "engine_heartbeat_age_seconds": heartbeat_age,
        "desired_revision": desired_revision,
        "applied_revision": applied_revision,
        "pending_or_sending": pending,
        "sources": source_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Argus persisted status for a release gate.")
    parser.add_argument("--status-file", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--now", type=int, default=int(time.time()))
    parser.add_argument("--source-age-multiplier", type=float, default=4.0)
    parser.add_argument("--minimum-source-age", type=int, default=300)
    parser.add_argument("--max-pending", type=int, default=1000)
    parser.add_argument("--quiet-success", action="store_true")
    parser.add_argument("--watchdog", action="store_true",
                        help="fail only for what a restart can repair and report the rest as warnings")
    args = parser.parse_args(argv)
    try:
        status = (json.load(sys.stdin) if str(args.status_file) == "-" else
                  json.loads(args.status_file.read_text(encoding="utf-8")))
        if not isinstance(status, Mapping):
            raise ValueError("status payload is not an object")
        result = evaluate_status(
            status,
            args.config,
            now=args.now,
            source_age_multiplier=args.source_age_multiplier,
            minimum_source_age=args.minimum_source_age,
            max_pending=args.max_pending,
        )
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        result = {"ok": False, "errors": [f"cannot evaluate status: {exc}"], "warnings": [], "unknown": True}
    if args.watchdog and "restart" in result:
        others = [error for error in result["errors"] if error not in result["restart"]]
        result = {**result, "ok": not result["restart"], "errors": result["restart"], "warnings": [*others, *result["warnings"]]}
    if args.quiet_success and result["ok"] and result.get("warnings"):
        # A source outage should retain its evidence without logging every
        # healthy source on every timer tick. Full failures remain diagnostic.
        result = {key: result[key] for key in ("ok", "errors", "warnings") if key in result}
    if not args.quiet_success or not result["ok"] or result.get("warnings"):
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    # 3: nothing is known, which is no reason to restart anything.
    return 0 if result["ok"] else 3 if result.get("unknown") else 1


if __name__ == "__main__":
    raise SystemExit(main())
