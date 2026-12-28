#!/usr/bin/env python3
"""Return a stopped schema 33 database to schema 32 (v0.31.1).

The place, its schedule and every sent notification are kept. Station readings,
forecasts on record, alert settings and message outcomes exist only since
schema 33 and are removed. Both services must be stopped, and a verified backup
must exist, before this is run with ``--apply``. For anything older, run
``downgrade_attention_schema.py`` afterwards.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sqlite3
import time
from pathlib import Path

NEW_TABLES = ("weather_alert_settings", "weather_channels", "weather_observations", "weather_forecast_log", "weather_notices")
HOME = "TEXT NOT NULL REFERENCES weather_subscriptions(id) ON DELETE CASCADE"
KEY = "TEXT PRIMARY KEY REFERENCES weather_subscriptions(id) ON DELETE CASCADE"
RESTORED = (
    f"CREATE TABLE weather_provider_state (subscription_id {HOME}, kind TEXT NOT NULL CHECK(kind IN ('minutely','alerts','astronomy')), "
    "state_json TEXT NOT NULL DEFAULT '{}', last_success_at INTEGER, last_error TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0, "
    "outage_alerted INTEGER NOT NULL DEFAULT 0 CHECK(outage_alerted IN (0,1)), PRIMARY KEY(subscription_id,kind))",
    f"CREATE TABLE weather_warning_messages (subscription_id {HOME}, warning_id TEXT NOT NULL, root_id TEXT NOT NULL, "
    "priority INTEGER NOT NULL, level INTEGER NOT NULL, announced INTEGER NOT NULL CHECK(announced IN (0,1)), message_type TEXT NOT NULL, "
    "seen_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, PRIMARY KEY(subscription_id,warning_id))",
    f"CREATE TABLE weather_air_quality (subscription_id {KEY}, observed_at INTEGER NOT NULL, pm2_5 REAL, pm10 REAL, european_aqi REAL, us_aqi REAL)",
    f"CREATE TABLE weather_astronomy (subscription_id {KEY}, local_date TEXT NOT NULL, sunrise INTEGER, sunset INTEGER, moonrise INTEGER, "
    "moonset INTEGER, moon_phase TEXT, moon_illumination REAL, solar_elevation REAL, solar_azimuth REAL, updated_at INTEGER NOT NULL, "
    "solar_noon_elevation REAL, solar_noon_at INTEGER)",
    f"CREATE TABLE weather_provider_policy_v32 (subscription_id {HOME}, provider TEXT NOT NULL CHECK(provider IN ('open_meteo','qweather')), "
    "kind TEXT NOT NULL CHECK(kind IN ('forecast','air_quality','minutely','alerts','astronomy','hourly')), "
    "enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 60 AND 86400), "
    "daily_budget INTEGER NOT NULL CHECK(daily_budget BETWEEN 1 AND 10000), configured INTEGER CHECK(configured IN (0,1)), "
    "configuration_checked_at INTEGER, updated_at INTEGER NOT NULL, updated_by TEXT NOT NULL, PRIMARY KEY(subscription_id,provider,kind))",
)
POLICIES = (("open_meteo", "forecast", 3600, 48), ("open_meteo", "air_quality", 3600, 48), ("qweather", "minutely", 600, 288),
            ("qweather", "alerts", 600, 288), ("qweather", "astronomy", 21600, 24), ("qweather", "hourly", 3600, 24))


def downgrade(path: Path, *, apply: bool) -> dict[str, object]:
    connection = sqlite3.connect(path, timeout=5.0, isolation_level=None)
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != 33:
            raise RuntimeError(f"expected schema 33, found {version}")
        plan: dict[str, object] = {
            "schema": version, "readings": connection.execute("SELECT COUNT(*) FROM weather_observations").fetchone()[0],
            "observations": connection.execute("SELECT COUNT(*) FROM observations").fetchone()[0]}
        if not apply:
            return {**plan, "applied": False}
        now = int(time.time())
        connection.execute("BEGIN IMMEDIATE")
        try:
            for table in NEW_TABLES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in RESTORED:
                connection.execute(statement)
            for provider, kind, interval, budget in POLICIES:
                connection.execute(
                    "INSERT INTO weather_provider_policy_v32 SELECT s.id,?,?,COALESCE((SELECT p.enabled FROM weather_provider_policy p "
                    "WHERE p.subscription_id=s.id AND p.provider=? AND p.kind=?),1),?,?,NULL,NULL,?,'downgrade' FROM weather_subscriptions s",
                    (provider, kind, provider, kind, interval, budget, now))
            connection.execute("DROP TABLE weather_provider_policy")
            connection.execute("ALTER TABLE weather_provider_policy_v32 RENAME TO weather_provider_policy")
            for kind in ("minutely", "alerts", "astronomy"):
                connection.execute("INSERT INTO weather_provider_state(subscription_id,kind) SELECT id,? FROM weather_subscriptions", (kind,))
            connection.execute("UPDATE weather_state SET hazard_state_json='{}',latest_json=NULL,rain_state_date=NULL,rain_expected=NULL")
            connection.execute("PRAGMA user_version=32")
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        check = connection.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"database check failed after downgrade: {check}")
        return {**plan, "schema": 32, "applied": True}
    finally:
        connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--lock", type=Path, help="service lock file; refuses to run while the engine holds it")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    descriptor = None
    if args.lock is not None:
        descriptor = os.open(args.lock, os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("argus is still running; stop argus and argus-admin first") from exc
    try:
        print(downgrade(args.database, apply=args.apply))
    finally:
        if descriptor is not None:
            os.close(descriptor)


if __name__ == "__main__":
    main()
