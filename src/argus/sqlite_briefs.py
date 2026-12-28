"""SQLite store for how an event developed and what the owner was told about it.

A development is one dated answer to "what is new", written by the review that
reads every important event anyway. Together they are the event's timeline.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .attention import EventJudgement

if TYPE_CHECKING:
    from .database import Database

MAX_DEVELOPMENTS = 30


def create_brief_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS event_developments (id INTEGER PRIMARY KEY, event_key TEXT NOT NULL, at INTEGER NOT NULL, "
        "headline TEXT NOT NULL, text TEXT NOT NULL, change INTEGER NOT NULL CHECK(change BETWEEN 0 AND 3), "
        "certainty TEXT NOT NULL CHECK(certainty IN ('confirmed','claimed','disputed')), publishers INTEGER NOT NULL DEFAULT 1)")
    connection.execute("CREATE INDEX IF NOT EXISTS event_developments_idx ON event_developments(event_key,at)")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS event_continuations (event_key TEXT PRIMARY KEY, earlier_key TEXT NOT NULL, created_at INTEGER NOT NULL)")
    present = {str(row[1]) for row in connection.execute("PRAGMA table_info(event_judgements)")}
    for name, definition in (("news_zh", "TEXT NOT NULL DEFAULT ''"), ("change", "INTEGER NOT NULL DEFAULT 0"),
                             ("certainty", "TEXT NOT NULL DEFAULT 'confirmed'"), ("same_as", "TEXT"),
                             ("wake", "INTEGER NOT NULL DEFAULT 0")):
        if name not in present:
            connection.execute(f"ALTER TABLE event_judgements ADD COLUMN {name} {definition}")
    if "note_json" not in {str(row[1]) for row in connection.execute("PRAGMA table_info(digest_items)")}:
        connection.execute("ALTER TABLE digest_items ADD COLUMN note_json TEXT")


# A digest names the event it printed; that event may since have joined another.
_PRINTED_EVENT = "LEFT JOIN event_aliases x ON x.event_id=i.event_id JOIN events e ON e.id=COALESCE(x.target_id,i.event_id)"

class EventBriefs:
    def __init__(self, database: Database) -> None:
        self.database = database

    @property
    def connection(self) -> sqlite3.Connection:
        return self.database.connection

    def told(self, event_keys: Sequence[str], *, before: int | None = None) -> dict[str, tuple[str, int]]:
        """The headline the owner last saw for each event, pushed or printed, and
        when. A later chapter of a story starts from what was said about the earlier one."""
        chain = self._story_so_far(event_keys)
        keys = json.dumps(sorted({key for members in chain.values() for key in members}))
        seen: dict[str, tuple[str, int]] = {}
        for row in self.connection.execute(
                "SELECT event_key,title,created_at AS at FROM alerts WHERE event_key IN (SELECT value FROM json_each(?)) "
                "AND status IN ('pending','sending','delivered') UNION ALL "
                f"SELECT e.event_key,i.title,d.published_at FROM digest_items i {_PRINTED_EVENT} "
                "JOIN digests d ON d.id=i.digest_id WHERE e.event_key IN (SELECT value FROM json_each(?)) "
                "AND d.status='published' ORDER BY at", (keys, keys)):
            if before is None or int(row["at"]) < before:
                seen[str(row["event_key"])] = (str(row["title"]).removeprefix("续报："), int(row["at"]))
        return {key: max((seen[member] for member in members if member in seen), key=lambda item: item[1])
                for key, members in chain.items() if any(member in seen for member in members)}

    def printed(self, event_keys: Sequence[str], *, since: int, except_digest: str = "") -> dict[str, int]:
        """When a recent digest last printed each event, or an earlier chapter of it."""
        chain = self._story_so_far(event_keys)
        keys = json.dumps(sorted({key for members in chain.values() for key in members}))
        seen = {str(row[0]): int(row[1]) for row in self.connection.execute(
            f"SELECT e.event_key,MAX(d.published_at) FROM digest_items i {_PRINTED_EVENT} JOIN digests d ON d.id=i.digest_id "
            "WHERE e.event_key IN (SELECT value FROM json_each(?)) AND d.status='published' AND d.published_at>=? AND d.digest_key!=? "
            "GROUP BY e.event_key", (keys, since, except_digest))}
        return {key: max(seen[member] for member in members if member in seen)
                for key, members in chain.items() if any(member in seen for member in members)}

    def _story_so_far(self, event_keys: Sequence[str], *, chapters: int = 8) -> dict[str, list[str]]:
        earlier = {str(row[0]): str(row[1]) for row in self.connection.execute("SELECT event_key,earlier_key FROM event_continuations")}
        result = {}
        for key in event_keys:
            members = [key]
            while len(members) < chapters and (before := earlier.get(members[-1])) is not None and before not in members:
                members.append(before)
            result[key] = members
        return result

    def record(self, judgements: Mapping[str, EventJudgement], *, at: Mapping[str, int], publishers: Mapping[str, int], now: int) -> None:
        """Part of the caller's transaction: the first reading of an event, then only what is new."""
        for key, item in judgements.items():
            last = self.connection.execute(
                "SELECT headline,at FROM event_developments WHERE event_key=? ORDER BY at DESC,id DESC LIMIT 1", (key,)).fetchone()
            if last is not None and (item.change == 0 or item.headline_zh == last["headline"]):
                continue
            moment = min(now, max(at.get(key, now), int(last["at"]) + 1 if last is not None else 0))
            self.connection.execute(
                "INSERT INTO event_developments(event_key,at,headline,text,change,certainty,publishers) VALUES(?,?,?,?,?,?,?)",
                (key, moment, item.headline_zh, item.news_zh if last is not None else "", item.change, item.certainty,
                 max(1, publishers.get(key, 1))))

    def continue_story(self, event_key: str, earlier_key: str, now: int) -> bool:
        """``event_key`` is a later chapter of ``earlier_key``; circles are refused."""
        seen = {event_key}
        cursor: str | None = earlier_key
        while cursor is not None:
            if cursor in seen:
                return False
            seen.add(cursor)
            row = self.connection.execute("SELECT earlier_key FROM event_continuations WHERE event_key=?", (cursor,)).fetchone()
            cursor = str(row[0]) if row is not None else None
        with self.database.unit_of_work():
            self.connection.execute(
                "INSERT INTO event_continuations(event_key,earlier_key,created_at) VALUES(?,?,?) ON CONFLICT(event_key) DO UPDATE SET "
                "earlier_key=excluded.earlier_key,created_at=excluded.created_at", (event_key, earlier_key, now))
        return True

    def merge(self, sources: Sequence[str], target: str) -> None:
        """After a merge the surviving event keeps the history of both. Part of the caller's transaction."""
        keys = json.dumps([key for key in sources if key != target])
        self.connection.execute("UPDATE event_developments SET event_key=? WHERE event_key IN (SELECT value FROM json_each(?))", (target, keys))
        self.connection.execute(
            "UPDATE OR IGNORE event_continuations SET event_key=? WHERE event_key IN (SELECT value FROM json_each(?))", (target, keys))
        self.connection.execute("UPDATE event_continuations SET earlier_key=? WHERE earlier_key IN (SELECT value FROM json_each(?))", (target, keys))
        self.connection.execute("DELETE FROM event_continuations WHERE event_key=earlier_key OR event_key IN (SELECT value FROM json_each(?))", (keys,))
        self.connection.execute("UPDATE event_judgements SET same_as=? WHERE same_as IN (SELECT value FROM json_each(?))", (target, keys))
        self.connection.execute("UPDATE alerts SET event_key=? WHERE event_key IN (SELECT value FROM json_each(?))", (target, keys))

    def get(self, event_key: str) -> dict[str, Any] | None:
        """What the console shows about one event; None while nobody reviewed it."""
        row = self.connection.execute(
            "SELECT j.* FROM event_judgements j JOIN events e ON e.id=j.event_id WHERE e.event_key=?", (event_key,)).fetchone()
        if row is None:
            return None
        developments = [
            {"at": int(item["at"]), "headline": str(item["headline"]), "text": str(item["text"]), "change": int(item["change"])}
            for item in self.connection.execute(
                "SELECT at,headline,text,change FROM event_developments WHERE event_key=? ORDER BY at DESC,id DESC LIMIT ?",
                (event_key, MAX_DEVELOPMENTS))]
        earlier = self.connection.execute(
            "SELECT c.earlier_key,j.headline_zh,e.title,e.last_seen_at FROM event_continuations c JOIN events e ON e.event_key=c.earlier_key "
            "LEFT JOIN event_judgements j ON j.event_id=e.id WHERE c.event_key=?", (event_key,)).fetchone()
        return {
            "headline": str(row["headline_zh"]), "reason": str(row["reason_zh"]), "certainty": str(row["certainty"]),
            "importance": int(row["importance"]), "judged_at": int(row["judged_at"]), "developments": developments,
            "earlier": None if earlier is None else {
                "event_key": str(earlier[0]), "headline": str(earlier[1] or earlier[2]), "at": int(earlier[3])},
        }

    def cleanup(self, cutoff: int) -> None:
        for table, column in (("event_developments", "event_key"), ("event_continuations", "event_key")):
            self.connection.execute(
                f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM events e WHERE e.event_key={table}.{column} AND e.last_seen_at>=?)",
                (cutoff,))
