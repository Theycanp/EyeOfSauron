"""SQLite adapter for weather: place, settings, readings, forecasts on record and messages."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from .models import AlertCandidate
from .util import sanitize_error
from .weather import (
    CurrentWeather, WeatherAlertSettings, WeatherError, WeatherNotice, WeatherSubscription,
    parse_alert_settings, parse_weather_subscription,
)
from .weather_blend import DayOutlook, daily_extremes, day_start, weather_date
from .weather_rules import WeatherMemory, warning_stands

if TYPE_CHECKING:
    from .database import Database

OBSERVATION_DAYS = 400
LOG_DAYS = 400
# (provider, kind): enabled, seconds between requests, requests per UTC day.
CHANNEL_DEFAULTS: dict[tuple[str, str], tuple[int, int, int]] = {
    ("open_meteo", "forecast"): (1, 1800, 96),
    ("open_meteo", "air_quality"): (1, 3600, 48),
    ("qweather", "current"): (1, 600, 200),
    ("qweather", "minutely"): (1, 300, 400),
    ("qweather", "alerts"): (1, 300, 400),
    ("qweather", "hourly"): (1, 3600, 48),
    ("qweather", "daily"): (1, 10800, 24),
    ("qweather", "air_quality"): (1, 3600, 60),
    ("qweather", "history"): (1, 43200, 40),
}
_POLICY = (
    "CREATE TABLE {name} (subscription_id TEXT NOT NULL REFERENCES weather_subscriptions(id) ON DELETE CASCADE, "
    "provider TEXT NOT NULL CHECK(provider IN ('open_meteo','qweather')), kind TEXT NOT NULL CHECK(kind IN ({kinds})), "
    "enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 60 AND 86400), "
    "daily_budget INTEGER NOT NULL CHECK(daily_budget BETWEEN 1 AND 10000), configured INTEGER CHECK(configured IN (0,1)), "
    "configuration_checked_at INTEGER, updated_at INTEGER NOT NULL, updated_by TEXT NOT NULL, PRIMARY KEY(subscription_id,provider,kind))")


def migrate_weather(database: Database) -> None:
    """Schema 33: readings, forecasts on record and messages with their outcome.

    The dropped tables only cached the latest provider reply. Warnings already
    announced are carried over so that the upgrade does not repeat them.
    """
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 33:
            return
        for statement in (
            "CREATE TABLE IF NOT EXISTS weather_alert_settings (subscription_id TEXT PRIMARY KEY REFERENCES weather_subscriptions(id) "
            "ON DELETE CASCADE, settings_json TEXT NOT NULL, updated_at INTEGER NOT NULL, updated_by TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS weather_channels (subscription_id TEXT NOT NULL REFERENCES weather_subscriptions(id) ON DELETE CASCADE, "
            "provider TEXT NOT NULL, kind TEXT NOT NULL, last_success_at INTEGER, last_failure_at INTEGER, last_error TEXT, "
            "consecutive_failures INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(subscription_id,provider,kind))",
            "CREATE TABLE IF NOT EXISTS weather_observations (subscription_id TEXT NOT NULL REFERENCES weather_subscriptions(id) ON DELETE CASCADE, "
            "at INTEGER NOT NULL, observed_at INTEGER NOT NULL, temperature REAL NOT NULL, precipitation REAL, humidity REAL, wind_speed REAL, "
            "text TEXT NOT NULL DEFAULT '', PRIMARY KEY(subscription_id,at))",
            "CREATE TABLE IF NOT EXISTS weather_forecast_log (subscription_id TEXT NOT NULL REFERENCES weather_subscriptions(id) ON DELETE CASCADE, "
            "target_date TEXT NOT NULL, lead_days INTEGER NOT NULL, provider TEXT NOT NULL, low REAL NOT NULL, high REAL NOT NULL, "
            "wet_probability REAL, precipitation REAL, issued_at INTEGER NOT NULL, PRIMARY KEY(subscription_id,target_date,lead_days,provider))",
            "CREATE TABLE IF NOT EXISTS weather_notices (id INTEGER PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES weather_subscriptions(id) "
            "ON DELETE CASCADE, kind TEXT NOT NULL, notice_key TEXT NOT NULL, level INTEGER NOT NULL, title TEXT NOT NULL, claims_json TEXT NOT NULL, "
            "starts_at INTEGER, ends_at INTEGER, created_at INTEGER NOT NULL)",
            "CREATE INDEX IF NOT EXISTS weather_notices_created_idx ON weather_notices(created_at)",
        ):
            connection.execute(statement)
        memory = WeatherMemory(alerts_ready=True)
        now = int(time.time())
        tables = {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for row in (connection.execute("SELECT * FROM weather_warning_messages WHERE expires_at>=?", (now - 86400,)).fetchall()
                    if "weather_warning_messages" in tables else ()):
            memory.alerts[str(row["warning_id"])] = {
                "kind": "earlier", "level": int(row["level"]), "active": False,  # until the provider lists it again
                "announced": bool(row["announced"]), "expires": int(row["expires_at"]), "title": "天气预警"}
        connection.execute("UPDATE weather_state SET hazard_state_json=?,latest_json=NULL,last_error=NULL,consecutive_failures=0,"
                           "outage_alerted=0,rain_state_date=NULL,rain_expected=NULL", (memory.dump(),))
        kinds = ",".join(sorted({f"'{kind}'" for _, kind in CHANNEL_DEFAULTS}))
        connection.execute(_POLICY.format(name="weather_provider_policy_v33", kinds=kinds))
        # Intervals and budgets are re-based on the new channels; an operator's "off" is kept.
        connection.executemany(
            "INSERT INTO weather_provider_policy_v33 SELECT s.id,?,?,COALESCE((SELECT p.enabled FROM weather_provider_policy p "
            "WHERE p.subscription_id=s.id AND p.provider=? AND p.kind=?),?),?,?,"
            "(SELECT MAX(p.configured) FROM weather_provider_policy p WHERE p.provider=?),NULL,?,'migration' FROM weather_subscriptions s",
            [(provider, kind, provider, kind, enabled, interval, budget, provider, now)
             for (provider, kind), (enabled, interval, budget) in CHANNEL_DEFAULTS.items()])
        for statement in (
            "DROP TABLE weather_provider_policy",
            "ALTER TABLE weather_provider_policy_v33 RENAME TO weather_provider_policy",
            "DROP TABLE IF EXISTS weather_provider_state", "DROP TABLE IF EXISTS weather_warning_messages",
            "DROP TABLE IF EXISTS weather_air_quality", "DROP TABLE IF EXISTS weather_astronomy",
        ):
            connection.execute(statement)
        connection.execute("PRAGMA user_version=33")


class SQLiteWeather:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    # Place and settings

    def subscription(self) -> WeatherSubscription:
        row = self.connection.execute("SELECT * FROM weather_subscriptions WHERE id='home'").fetchone()
        if row is None:
            raise WeatherError("weather subscription is missing")
        return WeatherSubscription(
            id=str(row["id"]), label=str(row["label"]), latitude=float(row["latitude"]),
            longitude=float(row["longitude"]), timezone=str(row["timezone"]),
            daily_time=str(row["daily_time"]), daily_enabled=bool(row["daily_enabled"]),
            alerts_enabled=bool(row["alerts_enabled"]), revision=int(row["revision"]))

    def update_subscription(self, data: Mapping[str, Any], *, actor: str, now: int) -> WeatherSubscription:
        if not actor or len(actor) > 128 or now < 0:
            raise WeatherError("weather audit metadata is invalid")
        with self.database.unit_of_work():
            previous = self.subscription()
            updated = parse_weather_subscription(data, previous)
            changed = self.connection.execute(
                "UPDATE weather_subscriptions SET label=?,latitude=?,longitude=?,timezone=?,daily_time=?,"
                "daily_enabled=?,alerts_enabled=?,revision=?,updated_at=?,updated_by=? WHERE id=? AND revision=?",
                (updated.label, updated.latitude, updated.longitude, updated.timezone, updated.daily_time,
                 int(updated.daily_enabled), int(updated.alerts_enabled), updated.revision, now, actor,
                 updated.id, previous.revision))
            if changed.rowcount != 1:
                raise WeatherError("weather settings changed; reload before saving")
            if (previous.latitude, previous.longitude, previous.timezone) != (
                    updated.latitude, updated.longitude, updated.timezone):
                # Readings and promises belong to a place.
                self.connection.execute(
                    "UPDATE weather_state SET last_daily_date=NULL,hazard_state_json='{}',latest_json=NULL,last_success_at=NULL "
                    "WHERE subscription_id=?", (updated.id,))
                for table in ("weather_observations", "weather_forecast_log", "weather_notices", "weather_channels"):
                    self.connection.execute(f"DELETE FROM {table} WHERE subscription_id=?", (updated.id,))
            self.connection.execute(
                "INSERT INTO weather_subscription_audit(revision,actor,settings_json,created_at) VALUES(?,?,?,?)",
                (updated.revision, actor, json.dumps(asdict(updated), ensure_ascii=False), now))
        return updated

    def settings(self, subscription_id: str = "home") -> WeatherAlertSettings:
        row = self.connection.execute(
            "SELECT settings_json FROM weather_alert_settings WHERE subscription_id=?", (subscription_id,)).fetchone()
        saved = WeatherAlertSettings(**json.loads(row[0])) if row else WeatherAlertSettings()
        # The quiet hours are one setting for every kind of message.
        enabled, start, end = self.database.preferences.quiet_setting()
        return replace(saved, quiet_enabled=enabled, quiet_start=start, quiet_end=end)

    def update_settings(self, data: Mapping[str, Any], *, actor: str, now: int) -> WeatherAlertSettings:
        if not actor or len(actor) > 128 or now < 0:
            raise WeatherError("weather audit metadata is invalid")
        with self.database.unit_of_work():
            subscription = self.subscription()
            updated = parse_alert_settings(data, self.settings(subscription.id))
            self.database.preferences.set_quiet_hours(updated.quiet_start, updated.quiet_end, actor, now, enabled=updated.quiet_enabled)
            payload = json.dumps(asdict(updated), ensure_ascii=False)
            self.connection.execute(
                "INSERT INTO weather_alert_settings(subscription_id,settings_json,updated_at,updated_by) VALUES(?,?,?,?) "
                "ON CONFLICT(subscription_id) DO UPDATE SET settings_json=excluded.settings_json,updated_at=excluded.updated_at,"
                "updated_by=excluded.updated_by", (subscription.id, payload, now, actor))
            self.connection.execute(
                "INSERT INTO weather_subscription_audit(revision,actor,settings_json,created_at) VALUES(?,?,?,?)",
                (subscription.revision, actor, payload, now))
        return updated

    # Provider health

    def channel_succeeded(self, subscription: WeatherSubscription, provider: str, kind: str, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO weather_channels(subscription_id,provider,kind,last_success_at) VALUES(?,?,?,?) "
                "ON CONFLICT(subscription_id,provider,kind) DO UPDATE SET last_success_at=excluded.last_success_at,last_error=NULL,"
                "consecutive_failures=0", (subscription.id, provider, kind, now))

    def channel_failed(self, subscription: WeatherSubscription, provider: str, kind: str,
                       error: BaseException | str, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO weather_channels(subscription_id,provider,kind,last_failure_at,last_error,consecutive_failures) VALUES(?,?,?,?,?,1) "
                "ON CONFLICT(subscription_id,provider,kind) DO UPDATE SET last_failure_at=excluded.last_failure_at,"
                "last_error=excluded.last_error,consecutive_failures=consecutive_failures+1",
                (subscription.id, provider, kind, now, sanitize_error(error)[:300]))

    def channels(self, subscription_id: str = "home") -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(
            "SELECT provider,kind,last_success_at,last_failure_at,last_error,consecutive_failures FROM weather_channels "
            "WHERE subscription_id=? ORDER BY provider,kind", (subscription_id,))]

    # Readings

    def record_observations(self, subscription: WeatherSubscription, readings: Iterable[CurrentWeather]) -> None:
        """Keep one reading an hour: the one closest to the hour, with the most rain reported around it."""
        with self.database.unit_of_work():
            if self.subscription().revision != subscription.revision:
                return
            for item in readings:
                hour = (item.observed_at + 1800) // 3600 * 3600
                self.connection.execute(
                    "INSERT INTO weather_observations(subscription_id,at,observed_at,temperature,precipitation,humidity,wind_speed,text) "
                    "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(subscription_id,at) DO UPDATE SET "
                    "temperature=CASE WHEN ABS(excluded.observed_at-at)<=ABS(observed_at-at) THEN excluded.temperature ELSE temperature END,"
                    "humidity=CASE WHEN ABS(excluded.observed_at-at)<=ABS(observed_at-at) THEN excluded.humidity ELSE humidity END,"
                    "wind_speed=MAX(COALESCE(wind_speed,0),COALESCE(excluded.wind_speed,0)),"
                    "text=CASE WHEN ABS(excluded.observed_at-at)<=ABS(observed_at-at) THEN excluded.text ELSE text END,"
                    "precipitation=CASE WHEN precipitation IS NULL THEN excluded.precipitation WHEN excluded.precipitation IS NULL "
                    "THEN precipitation ELSE MAX(precipitation,excluded.precipitation) END,"
                    "observed_at=CASE WHEN ABS(excluded.observed_at-at)<=ABS(observed_at-at) THEN excluded.observed_at ELSE observed_at END",
                    (subscription.id, hour, item.observed_at, item.temperature, item.precipitation, item.humidity,
                     item.wind_speed, item.text))

    def temperatures(self, subscription_id: str, since: int) -> dict[int, float]:
        return {int(row[0]): float(row[1]) for row in self.connection.execute(
            "SELECT at,temperature FROM weather_observations WHERE subscription_id=? AND at>=?", (subscription_id, since))}

    def days_missing_readings(self, subscription: WeatherSubscription, now: int, days: int = 10) -> list[date]:
        zone = subscription.zone
        today = datetime.fromtimestamp(now, zone).date()
        since = int(datetime.combine(today - timedelta(days), datetime.min.time(), zone).timestamp())
        counts: dict[date, int] = {}
        for at in self.temperatures(subscription.id, since):
            day = datetime.fromtimestamp(at, zone).date()
            counts[day] = counts.get(day, 0) + 1
        return [day for offset in range(1, days + 1) if counts.get(day := today - timedelta(offset), 0) < 22]

    # Decisions

    def memory(self, subscription_id: str = "home") -> WeatherMemory:
        row = self.connection.execute(
            "SELECT hazard_state_json FROM weather_state WHERE subscription_id=?", (subscription_id,)).fetchone()
        return WeatherMemory.load(row[0] if row else None)

    def last_daily_date(self, subscription_id: str = "home") -> str:
        row = self.connection.execute(
            "SELECT last_daily_date FROM weather_state WHERE subscription_id=?", (subscription_id,)).fetchone()
        return str(row[0] or "") if row else ""

    def commit(self, subscription: WeatherSubscription, notices: Sequence[WeatherNotice], memory: WeatherMemory, *,
               now: int, topic: str, click_url: str, credit: str, snapshot: Mapping[str, Any] | None = None,
               daily_date: str | None = None) -> int:
        """Queue messages and what they imply in one transaction; a stale place writes nothing."""
        queued = 0
        # Another place on the same day gets its own messages.
        place = f"{subscription.id}@{subscription.latitude:.3f},{subscription.longitude:.3f}"
        with self.database.unit_of_work():
            if self.subscription().revision != subscription.revision:
                return 0
            for notice in notices:
                message = notice.message if notice.category == "system" else f"{notice.message}\n{credit}"
                sent = self.database._insert_alert(AlertCandidate(
                    rule_id=f"weather.{notice.kind}", category=notice.category,
                    dedupe_key=f"weather:{place}:{notice.key}", title=notice.title[:200], message=message,
                    priority=notice.priority, tags=notice.tags, click_url=click_url, topic=topic,
                    confidence=1.0 if notice.kind == "official" else 0.7), None, now)
                queued += int(sent)
                if sent and notice.category == "weather":
                    self.connection.execute(
                        "INSERT INTO weather_notices(subscription_id,kind,notice_key,level,title,claims_json,starts_at,ends_at,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (subscription.id, notice.kind, notice.key, notice.level, notice.title,
                         json.dumps(notice.claims, ensure_ascii=False), notice.starts_at, notice.ends_at, now))
            self.connection.execute(
                "UPDATE weather_state SET hazard_state_json=?,last_daily_date=COALESCE(?,last_daily_date),"
                "latest_json=COALESCE(?,latest_json),last_success_at=CASE WHEN ? IS NULL THEN last_success_at ELSE ? END "
                "WHERE subscription_id=?",
                (memory.dump(), daily_date, None if snapshot is None else json.dumps(snapshot, ensure_ascii=False),
                 None if snapshot is None else now, now, subscription.id))
        return queued

    def log_forecast(self, subscription: WeatherSubscription, provider: str, days: Sequence[DayOutlook],
                     today: date, now: int) -> None:
        """Put tomorrow and the two days after on record, to be judged against the readings."""
        rows = []
        for day in days:
            lead = (date.fromisoformat(day.date) - today).days
            if 1 <= lead <= 3:
                rows.append((subscription.id, day.date, lead, provider, day.low, day.high, day.wet_probability,
                             day.precipitation, now))
        with self.database.unit_of_work():
            if self.subscription().revision != subscription.revision:
                return
            self.connection.executemany(
                "INSERT OR IGNORE INTO weather_forecast_log(subscription_id,target_date,lead_days,provider,low,high,wet_probability,"
                "precipitation,issued_at) VALUES(?,?,?,?,?,?,?,?,?)", rows)

    def logged_ranges(self, subscription_id: str, provider: str, since: date, lead: int = 1) -> dict[date, tuple[float, float]]:
        return {date.fromisoformat(str(row[0])): (float(row[1]), float(row[2])) for row in self.connection.execute(
            "SELECT target_date,low,high FROM weather_forecast_log WHERE subscription_id=? AND provider=? AND lead_days=? AND target_date>=?",
            (subscription_id, provider, lead, since.isoformat()))}

    def accuracy(self, subscription: WeatherSubscription, now: int, days: int = 30) -> dict[str, Any]:
        """How yesterday's promises turned out, for the last ``days`` complete days."""
        zone = subscription.zone
        today = weather_date(now, zone)
        start = today - timedelta(days)
        since = day_start(start, zone)
        rows = self.connection.execute(
            "SELECT at,temperature,precipitation FROM weather_observations WHERE subscription_id=? AND at>=?",
            (subscription.id, since)).fetchall()
        measured = daily_extremes(((int(row["at"]), float(row["temperature"])) for row in rows), zone)
        rain: dict[date, float] = {}
        for row in rows:
            if row["precipitation"] is not None:
                day = weather_date(int(row["at"]) - 1, zone)  # a reading reports the hour before it
                rain[day] = rain.get(day, 0.0) + float(row["precipitation"])
        table: dict[tuple[str, int], dict[str, Any]] = {}
        for row in self.connection.execute(
                "SELECT * FROM weather_forecast_log WHERE subscription_id=? AND target_date>=? AND target_date<?",
                (subscription.id, start.isoformat(), today.isoformat())):
            day = date.fromisoformat(str(row["target_date"]))
            if day not in measured:
                continue
            entry = table.setdefault((str(row["provider"]), int(row["lead_days"])), {
                "days": 0, "low": 0.0, "high": 0.0, "rain_hit": 0, "rain_missed": 0, "rain_false": 0})
            entry["days"] += 1
            entry["low"] += abs(float(row["low"]) - measured[day][0])
            entry["high"] += abs(float(row["high"]) - measured[day][1])
            if row["wet_probability"] is not None and day in rain:
                expected, wet = float(row["wet_probability"]) >= 50, rain[day] >= 0.1
                name = "rain_hit" if expected and wet else "rain_missed" if wet else "rain_false" if expected else ""
                if name:
                    entry[name] += 1
        return {"since": start.isoformat(), "measured_days": sum(day >= start for day in measured),
                "providers": [{"provider": provider, "lead_days": lead, **entry,
                               "low": round(entry["low"] / entry["days"], 1), "high": round(entry["high"] / entry["days"], 1)}
                              for (provider, lead), entry in sorted(table.items())]}

    def recent_notices(self, subscription: WeatherSubscription, now: int, limit: int = 40) -> list[dict[str, Any]]:
        """Recent messages; rain and cold ones say whether they came true once that is known."""
        zone = subscription.zone
        rows = self.connection.execute(
            "SELECT * FROM weather_notices WHERE subscription_id=? AND kind!='daily' ORDER BY id DESC LIMIT ?",
            (subscription.id, limit)).fetchall()
        if not rows:
            return []
        since = min(int(row["created_at"]) for row in rows) - 3 * 86400
        readings = self.connection.execute(
            "SELECT at,temperature,precipitation FROM weather_observations WHERE subscription_id=? AND at>=?",
            (subscription.id, since)).fetchall()
        measured = daily_extremes(((int(row["at"]), float(row["temperature"])) for row in readings), zone)
        result = []
        for row in rows:
            claims = json.loads(row["claims_json"])
            outcome = None
            if row["kind"] in ("nowcast", "evening", "today", "early") and claims:
                verdicts = [verdict for claim in claims
                            if (verdict := _verdict(claim, row, readings, measured, zone, now)) is not None]
                outcome = None if not verdicts else "true" if all(verdicts) else "partly" if any(verdicts) else "false"
            result.append({key: row[key] for key in ("id", "kind", "level", "title", "created_at", "starts_at", "ends_at")}
                          | {"outcome": outcome})
        return result

    def status(self, now: int | None = None) -> dict[str, Any]:
        now = int(time.time()) if now is None else now
        subscription = self.subscription()
        row = self.connection.execute(
            "SELECT latest_json,last_success_at,last_daily_date FROM weather_state WHERE subscription_id=?",
            (subscription.id,)).fetchone()
        memory = self.memory(subscription.id)
        return {
            "subscription": asdict(subscription), "settings": asdict(self.settings(subscription.id)),
            "latest": json.loads(row["latest_json"]) if row and row["latest_json"] else None,
            "last_success_at": row["last_success_at"] if row else None,
            "last_daily_date": row["last_daily_date"] if row else None,
            "channels": self.channels(subscription.id),
            "accuracy": self.accuracy(subscription, now),
            "notices": self.recent_notices(subscription, now),
            "warnings": [{"title": entry.get("title", "天气预警"), "level": entry["level"], "expires_at": entry["expires"]}
                         for entry in memory.alerts.values() if warning_stands(entry, now)],
        }

    def enqueue_test(self, *, topic: str, click_url: str, now: int) -> bool:
        """Send the current morning message as a labelled test, without touching any state."""
        if not topic or now < 0:
            raise WeatherError("weather test metadata is invalid")
        with self.database.unit_of_work():
            subscription = self.subscription()
            row = self.connection.execute(
                "SELECT latest_json,last_success_at FROM weather_state WHERE subscription_id=?", (subscription.id,)).fetchone()
            preview = json.loads(row["latest_json"]).get("preview") if row and row["latest_json"] else None
            if not isinstance(preview, dict) or now - int(row["last_success_at"] or 0) > 3 * 3600:
                raise WeatherError("no fresh weather snapshot is available for today")
            return bool(self.database._insert_alert(AlertCandidate(
                rule_id="weather.test", category="weather", dedupe_key=f"weather:{subscription.id}:test:{now}",
                title=f"[测试] {preview['title']}", message=f"{preview['message']}\n这是测试通知。", priority=3,
                tags=("test_tube",), click_url=click_url, topic=topic, confidence=1.0), None, now))

    def cleanup(self, now: int) -> None:
        self.connection.execute("DELETE FROM weather_observations WHERE at<?", (now - OBSERVATION_DAYS * 86400,))
        self.connection.execute("DELETE FROM weather_notices WHERE created_at<?", (now - LOG_DAYS * 86400,))
        self.connection.execute("DELETE FROM weather_forecast_log WHERE issued_at<?", (now - LOG_DAYS * 86400,))


def _verdict(claim: str, row: Any, readings: Sequence[Any], measured: Mapping[date, tuple[float, float]],
             zone: Any, now: int) -> bool | None:
    """Whether a rain, snow or cold claim came true; other kinds have no local instrument."""
    kind, _, day_text = claim.partition(":")
    day = date.fromisoformat(day_text)
    if kind in ("rain", "snow"):
        if row["kind"] == "nowcast":
            start, end = int(row["starts_at"]) - 1800, int(row["starts_at"]) + 3 * 3600
        else:
            begins = day_start(day, zone)
            start, end = max(begins, int(row["created_at"])), begins + 86400
        if now < end + 3600:
            return None
        # A reading reports the rain of the hour before it.
        amounts = [float(item["precipitation"]) for item in readings
                   if start < int(item["at"]) <= end and item["precipitation"] is not None]
        return any(amount > 0 for amount in amounts) if amounts else None
    if kind == "cold" and day in measured and day < weather_date(now, zone):
        drops = [max(measured[earlier][0] - measured[day][0], measured[earlier][1] - measured[day][1])
                 for back in (1, 2) if (earlier := day - timedelta(back)) in measured]
        return max(drops) >= 4 if drops else None
    return None
