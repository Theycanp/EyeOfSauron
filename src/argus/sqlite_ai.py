"""SQLite adapter for model choice, model health, call accounting and link verdicts."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from .ai_gateway import ListedModel, ModelHealth
from .ai_models import AiSettings, model_kind

if TYPE_CHECKING:
    from .database import Database


PURPOSES = ("triage", "push", "digest", "link", "social", "summary", "trial")


class AiSettingsConflict(ValueError):
    """Settings changed after the editor loaded them."""


def migrate_ai(database: Database) -> None:
    """Schema 31: one place for model settings, health and call accounting."""
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 31:
            return
        for statement in (
            "CREATE TABLE IF NOT EXISTS ai_settings (id INTEGER PRIMARY KEY CHECK(id=1), payload_json TEXT NOT NULL, "
            "revision INTEGER NOT NULL, updated_by TEXT NOT NULL, updated_at INTEGER NOT NULL)",
            "CREATE TABLE IF NOT EXISTS ai_models (model_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, kind TEXT NOT NULL, "
            "available INTEGER NOT NULL CHECK(available IN (0,1)), first_seen_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, "
            "trial_json TEXT)",
            "CREATE TABLE IF NOT EXISTS ai_health (scope TEXT PRIMARY KEY, failures INTEGER NOT NULL, blocked_until INTEGER NOT NULL, "
            "kind TEXT, error TEXT, last_ok_at INTEGER, last_failed_at INTEGER)",
            "CREATE TABLE IF NOT EXISTS ai_calls (id INTEGER PRIMARY KEY, purpose TEXT NOT NULL "
            "CHECK(purpose IN ('push','digest','link','social','summary','trial')), budget_day TEXT NOT NULL, "
            "status TEXT NOT NULL CHECK(status IN ('running','succeeded','failed')), items INTEGER NOT NULL, model TEXT, "
            "input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER, error_kind TEXT, error TEXT, created_at INTEGER NOT NULL)",
            "CREATE INDEX IF NOT EXISTS ai_calls_day_idx ON ai_calls(budget_day,purpose)",
            "CREATE INDEX IF NOT EXISTS ai_calls_created_idx ON ai_calls(created_at)",
            # A verdict is kept so that an unchanged pair is never asked twice.
            "CREATE TABLE IF NOT EXISTS event_link_checks (left_key TEXT NOT NULL, right_key TEXT NOT NULL, "
            "same INTEGER NOT NULL CHECK(same IN (0,1)), reports INTEGER NOT NULL, model TEXT NOT NULL, checked_at INTEGER NOT NULL, "
            "PRIMARY KEY(left_key,right_key))",
            "CREATE INDEX IF NOT EXISTS event_link_checks_time_idx ON event_link_checks(checked_at)",
        ):
            connection.execute(statement)
        if "needs_review" not in {str(row[1]) for row in connection.execute("PRAGMA table_info(event_attention)")}:
            connection.execute("ALTER TABLE event_attention ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0")
        connection.execute("CREATE INDEX IF NOT EXISTS event_attention_review_idx ON event_attention(decided_at) WHERE needs_review=1")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_judge_calls'").fetchone():
            connection.execute(
                "INSERT INTO ai_calls(purpose,budget_day,status,items,model,input_tokens,output_tokens,duration_ms,error,created_at) "
                "SELECT purpose,budget_day,status,events,model,input_tokens,output_tokens,duration_ms,error,created_at "
                "FROM event_judge_calls ORDER BY id")
            connection.execute("DROP TABLE event_judge_calls")
        # The three switches move from the attention policy to the AI settings.
        row = connection.execute("SELECT payload_json,updated_by,updated_at FROM attention_settings WHERE id=1").fetchone()
        if row is not None:
            payload = json.loads(row[0])
            moved = {name: payload.pop(name, None) for name in ("ai_push_enabled", "ai_digest_enabled", "ai_daily_calls")}
            connection.execute("UPDATE attention_settings SET payload_json=? WHERE id=1",
                               (json.dumps(payload, ensure_ascii=False, sort_keys=True),))
            settings = AiSettings(review_pushes=moved["ai_push_enabled"] is True, review_digest=moved["ai_digest_enabled"] is True)
            connection.execute(
                "INSERT OR IGNORE INTO ai_settings(id,payload_json,revision,updated_by,updated_at) VALUES(1,?,1,?,?)",
                (json.dumps(settings.to_payload(), ensure_ascii=False, sort_keys=True), row[1], row[2]))
        connection.execute("PRAGMA user_version=31")


def extend_ai(connection: sqlite3.Connection) -> None:
    """Schema 34: grading headlines is a purpose of its own in the call journal."""
    present = {str(row[1]) for row in connection.execute("PRAGMA table_info(observations)")}
    if "triage" not in present:
        connection.execute("ALTER TABLE observations ADD COLUMN triage INTEGER")
    definition = str(connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='ai_calls'").fetchone()[0])
    if "'triage'" in definition:
        return
    connection.execute(definition.replace("ai_calls", "ai_calls_next", 1).replace("IN ('push'", "IN ('triage','push'", 1))
    connection.execute("INSERT INTO ai_calls_next SELECT * FROM ai_calls")
    connection.execute("DROP TABLE ai_calls")
    connection.execute("ALTER TABLE ai_calls_next RENAME TO ai_calls")
    connection.execute("CREATE INDEX IF NOT EXISTS ai_calls_day_idx ON ai_calls(budget_day,purpose)")
    connection.execute("CREATE INDEX IF NOT EXISTS ai_calls_created_idx ON ai_calls(created_at)")


class SQLiteAi:
    """Feature repository; policy lives in ai_models and ai_gateway."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    # --- settings -----------------------------------------------------------
    def load_settings(self) -> tuple[AiSettings, int]:
        row = self.connection.execute("SELECT payload_json,revision FROM ai_settings WHERE id=1").fetchone()
        return (AiSettings(), 0) if row is None else (AiSettings.from_json(str(row[0])), int(row[1]))

    def save_settings(self, settings: AiSettings, *, expected_revision: int, actor: str, now: int) -> int:
        if not actor.strip() or len(actor) > 128:
            raise ValueError("AI settings actor is invalid")
        with self.database.unit_of_work():
            row = self.connection.execute("SELECT revision FROM ai_settings WHERE id=1").fetchone()
            current = int(row[0]) if row is not None else 0
            if current != expected_revision:
                raise AiSettingsConflict("AI 设置已被其他人修改，请刷新后重试")
            payload = json.dumps(settings.to_payload(), ensure_ascii=False, sort_keys=True)
            self.connection.execute(
                "INSERT INTO ai_settings(id,payload_json,revision,updated_by,updated_at) VALUES(1,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET payload_json=excluded.payload_json,revision=excluded.revision,"
                "updated_by=excluded.updated_by,updated_at=excluded.updated_at", (payload, current + 1, actor, now))
            self.connection.execute(
                "INSERT INTO config_audit(revision_id,actor,action,details_json,created_at) VALUES(NULL,?,?,?,?)",
                (actor, "ai.settings", payload, now))
        return current + 1

    # --- catalogue -----------------------------------------------------------
    def save_catalogue(self, models: Iterable[ListedModel], now: int) -> list[str]:
        """Remember what the gateway offers; returns models never seen before."""
        rows = list(models)
        with self.database.unit_of_work():
            known = {str(row[0]) for row in self.connection.execute("SELECT model_id FROM ai_models")}
            self.connection.execute("UPDATE ai_models SET available=0")
            self.connection.executemany(
                "INSERT INTO ai_models(model_id,display_name,kind,available,first_seen_at,last_seen_at) VALUES(?,?,?,1,?,?) "
                "ON CONFLICT(model_id) DO UPDATE SET display_name=excluded.display_name,kind=excluded.kind,available=1,"
                "last_seen_at=excluded.last_seen_at",
                [(item.model_id, item.display_name, model_kind(item.model_id), now, now) for item in rows])
        return sorted(item.model_id for item in rows if item.model_id not in known) if known else []

    def available_models(self) -> tuple[str, ...]:
        return tuple(str(row[0]) for row in self.connection.execute(
            "SELECT model_id FROM ai_models WHERE available=1 AND kind='text' ORDER BY model_id"))

    def catalogue_time(self) -> int | None:
        row = self.connection.execute("SELECT MAX(last_seen_at) FROM ai_models").fetchone()
        return int(row[0]) if row[0] is not None else None

    def save_trial(self, model: str, result: Mapping[str, Any]) -> None:
        with self.database.unit_of_work():
            self.connection.execute("UPDATE ai_models SET trial_json=? WHERE model_id=?",
                                    (json.dumps(dict(result), ensure_ascii=False, sort_keys=True), model))

    def list_catalogue(self) -> list[dict[str, Any]]:
        result = []
        for row in self.connection.execute(
                "SELECT m.*,h.failures,h.blocked_until,h.kind AS error_kind,h.error,h.last_ok_at,h.last_failed_at "
                "FROM ai_models m LEFT JOIN ai_health h ON h.scope=m.model_id ORDER BY m.available DESC,m.kind='text' DESC,m.model_id DESC"):
            item = dict(row)
            trial = item.pop("trial_json")
            item["trial"] = json.loads(trial) if trial else None
            item["available"] = bool(item["available"])
            item["failures"] = item["failures"] or 0
            item["blocked_until"] = item["blocked_until"] or 0
            result.append(item)
        return result

    # --- health -------------------------------------------------------------
    def health(self, scope: str) -> ModelHealth:
        row = self.connection.execute(
            "SELECT failures,blocked_until,kind,error FROM ai_health WHERE scope=?", (scope,)).fetchone()
        return ModelHealth() if row is None else ModelHealth(int(row[0]), int(row[1]), row[2], row[3])

    def health_details(self, scope: str) -> dict[str, Any]:
        row = self.connection.execute("SELECT * FROM ai_health WHERE scope=?", (scope,)).fetchone()
        return dict(row) if row is not None else {
            "scope": scope, "failures": 0, "blocked_until": 0, "kind": None, "error": None, "last_ok_at": None, "last_failed_at": None}

    def record_success(self, scope: str, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO ai_health(scope,failures,blocked_until,last_ok_at) VALUES(?,0,0,?) ON CONFLICT(scope) DO UPDATE SET "
                "failures=0,blocked_until=0,kind=NULL,error=NULL,last_ok_at=excluded.last_ok_at", (scope, now))

    def record_failure(self, scope: str, *, kind: str, error: str, blocked_until: int, now: int) -> None:
        """Count one failure. Two jobs that ran into the same outage together
        met it once: while a pause is on, a second report does not lengthen it."""
        with self.database.unit_of_work():
            row = self.connection.execute("SELECT kind,blocked_until FROM ai_health WHERE scope=?", (scope,)).fetchone()
            if row is not None and row["kind"] == kind and int(row["blocked_until"] or 0) > now:
                return
            self.connection.execute(
                "INSERT INTO ai_health(scope,failures,blocked_until,kind,error,last_failed_at) VALUES(?,1,?,?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET failures=ai_health.failures+1,blocked_until=excluded.blocked_until,"
                "kind=excluded.kind,error=excluded.error,last_failed_at=excluded.last_failed_at",
                (scope, blocked_until, kind, error[:300], now))

    def clear_pauses(self) -> None:
        """The owner refilled the account or chose other models: ask again now."""
        with self.database.unit_of_work():
            self.connection.execute("UPDATE ai_health SET blocked_until=0,failures=0")

    # --- accounting -----------------------------------------------------------
    def calls_on_day(self, now: int) -> int:
        return int(self.connection.execute(
            "SELECT COUNT(*) FROM ai_calls WHERE budget_day=?", (datetime.fromtimestamp(now, UTC).date().isoformat(),)).fetchone()[0])

    def begin_call(self, purpose: str, items: int, *, model: str, daily_limit: int, now: int) -> int | None:
        if purpose not in PURPOSES:
            raise ValueError("AI call purpose is invalid")
        day = datetime.fromtimestamp(now, UTC).date().isoformat()
        with self.database.unit_of_work():
            if self.calls_on_day(now) >= daily_limit:
                return None
            return int(self.connection.execute(
                "INSERT INTO ai_calls(purpose,budget_day,status,items,model,created_at) VALUES(?,?,'running',?,?,?)",
                (purpose, day, items, model, now)).lastrowid or 0)

    def finish_call(self, call_id: int, *, input_tokens: int | None, output_tokens: int | None, duration_ms: int,
                    error_kind: str | None = None, error: str | None = None) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "UPDATE ai_calls SET status=?,input_tokens=?,output_tokens=?,duration_ms=?,error_kind=?,error=? WHERE id=?",
                ("failed" if error_kind else "succeeded", input_tokens, output_tokens, max(0, duration_ms), error_kind, error, call_id))

    def usage(self, *, since: int) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(
            "SELECT budget_day,purpose,COALESCE(model,'') AS model,COUNT(*) AS calls,SUM(items) AS items,SUM(status='failed') AS failed,"
            "COALESCE(SUM(input_tokens),0) AS input_tokens,COALESCE(SUM(output_tokens),0) AS output_tokens,"
            "CAST(AVG(CASE WHEN status='succeeded' THEN duration_ms END) AS INTEGER) AS average_ms "
            "FROM ai_calls WHERE created_at>=? GROUP BY budget_day,purpose,COALESCE(model,'') ORDER BY budget_day DESC,purpose,calls DESC",
            (since,))]

    # --- same-event verdicts -----------------------------------------------------
    def link_verdicts(self, pairs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], tuple[bool, int]]:
        """Known verdicts with the number of reports both events had then."""
        if not pairs:
            return {}
        rows = self.connection.execute(
            "SELECT c.left_key,c.right_key,c.same,c.reports FROM json_each(?) p JOIN event_link_checks c "
            "ON c.left_key=json_extract(p.value,'$[0]') AND c.right_key=json_extract(p.value,'$[1]')",
            (json.dumps([sorted(pair) for pair in pairs]),))
        return {(str(row[0]), str(row[1])): (bool(row[2]), int(row[3])) for row in rows}

    def save_link_verdicts(self, verdicts: Sequence[tuple[str, str, bool, int]], *, model: str, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.executemany(
                "INSERT INTO event_link_checks(left_key,right_key,same,reports,model,checked_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(left_key,right_key) DO UPDATE SET same=excluded.same,reports=excluded.reports,model=excluded.model,"
                "checked_at=excluded.checked_at",
                [(*sorted((left, right)), int(same), reports, model, now) for left, right, same, reports in verdicts])

    def link_totals(self, *, since: int) -> dict[str, int]:
        row = self.connection.execute(
            "SELECT COUNT(*),COALESCE(SUM(same),0) FROM event_link_checks WHERE checked_at>=?", (since,)).fetchone()
        return {"checked": int(row[0]), "same": int(row[1])}

    def cleanup(self, cutoff: int, now: int) -> None:
        self.connection.execute("DELETE FROM ai_calls WHERE created_at<?", (cutoff,))
        self.connection.execute("DELETE FROM event_link_checks WHERE checked_at<?", (now - 10 * 86400,))
