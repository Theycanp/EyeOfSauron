"""What the service knows about its own health, kept where other processes can read it."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

RESTART_RECORD = "watchdog-restarts.jsonl"
# A shorter gap is an ordinary restart; a longer one the owner has to hear about.
ABSENCE_SECONDS = 1800
_LABELS = {
    "sources": "采集来源", "host-check": "检查本机", "delivery": "发送通知", "reminders": "提醒", "content-fetch": "下载正文", "digest": "日报",
    "maintenance": "清理旧数据", "event-pool": "归并同一事件的报道", "attention": "判断重要新闻", "news-quality": "评估新闻",
    "social-topics": "社会热点", "rolling-review": "提前审阅要闻", "ai-models": "AI 模型列表", "weather": "天气",
    "triage": "判断新标题", "admin-jobs": "后台测试", "config-revision": "让新设置生效",
}


def create_operations_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS loop_health (name TEXT PRIMARY KEY, instance_id TEXT NOT NULL, last_success_at INTEGER, "
        "failures INTEGER NOT NULL DEFAULT 0, failing_since INTEGER, busy_since INTEGER, last_error TEXT, updated_at INTEGER NOT NULL)")
    # Kept apart from the result of a poll: during an outage polls start all the
    # time and take minutes to end, and only the start proves that a worker lives.
    connection.execute("CREATE TABLE IF NOT EXISTS source_polls (source_id TEXT PRIMARY KEY, started_at INTEGER NOT NULL)")


class OperationsStore:
    """Part of ``Database``: loops, polls and restarts of the engine."""

    connection: sqlite3.Connection
    path: Path

    if TYPE_CHECKING:
        def report_absence(self, start: int, end: int, now: int, *, topic: str, detail: str = "") -> bool: ...

    def record_loops(self, instance_id: str, loops: Sequence[Mapping[str, Any]], polls: Mapping[str, int], now: int) -> None:
        """Save the state of every loop and the polls started since the last call."""
        with self.connection:
            self.connection.execute("DELETE FROM loop_health WHERE instance_id!=?", (instance_id,))
            self.connection.executemany(
                "INSERT INTO loop_health(name,instance_id,last_success_at,failures,failing_since,busy_since,last_error,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET last_success_at=excluded.last_success_at,"
                "failures=excluded.failures,failing_since=excluded.failing_since,busy_since=excluded.busy_since,"
                "last_error=excluded.last_error,updated_at=excluded.updated_at",
                [(loop["name"], instance_id, loop["last_success_at"], loop["failures"], loop["failing_since"], loop["busy_since"],
                  loop["last_error"], now) for loop in loops])
            self.connection.executemany(
                "INSERT INTO source_polls(source_id,started_at) VALUES(?,?) "
                "ON CONFLICT(source_id) DO UPDATE SET started_at=excluded.started_at", list(polls.items()))

    def loop_health(self) -> list[dict[str, Any]]:
        """Every loop of the running engine: ``name``, ``label`` (what the owner calls it),
        ``last_success_at``, ``failures`` in a row, ``failing_since``, ``busy_since``, ``last_error``."""
        rows = self.connection.execute(
            "SELECT l.name,l.last_success_at,l.failures,l.failing_since,l.busy_since,l.last_error,l.updated_at FROM loop_health l "
            "JOIN engine_runtime e ON e.id=1 AND e.instance_id=l.instance_id ORDER BY l.name")
        return [{**dict(row), "label": _LABELS.get(str(row["name"]), str(row["name"]))} for row in rows]

    def last_heartbeat(self) -> int | None:
        """The last sign of life of any engine; read it before a new one registers."""
        row = self.connection.execute("SELECT heartbeat_at FROM engine_runtime WHERE id=1 AND instance_id IS NOT NULL").fetchone()
        return int(row[0]) if row is not None and row[0] is not None else None

    def watchdog_restarts(self, since: int) -> list[dict[str, Any]]:
        """Restarts the watchdog left on record beside the database, oldest first."""
        try:
            lines = (self.path.parent / RESTART_RECORD).read_text(encoding="utf-8").splitlines()[-100:]
        except OSError:
            return []
        found = []
        for line in lines:
            try:
                item = json.loads(line)
                if int(item["at"]) >= since:
                    found.append({"at": int(item["at"]), "reason": str(item["reason"])})
            except (ValueError, KeyError, TypeError):
                continue
        return found

    def report_gap(self, last_heartbeat: int | None, now: int, topic: str) -> bool:
        """Tell the owner that EOS was off; a silent gap looks like a quiet day."""
        if last_heartbeat is None or now - last_heartbeat < ABSENCE_SECONDS:
            return False
        restarts = len(self.watchdog_restarts(last_heartbeat))
        return self.report_absence(last_heartbeat, now, now, topic=topic, detail=f"这期间自动重启了 {restarts} 次。" if restarts else "")
