"""SQLite adapter for hot-list topics and the digest section made of them."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .models import HotEntry
from .news_assessment import extract_casualties
from .social_topics import (
    MIN_SIGHTINGS, PROMINENT_RANK, TOPIC_WINDOW, BoardSighting, SocialTopic, SocialVerdict, same_phrase, topic_key, topic_shape,
)

from .triage import REVIEWED_SALIENCE

if TYPE_CHECKING:
    from .database import Database

MAX_VERDICTS = 3
REJUDGE_AFTER = 2 * 3600


def migrate_social(database: Database) -> None:
    """Additive schema 32."""
    connection = database.connection
    with database.unit_of_work():
        if int(connection.execute("PRAGMA user_version").fetchone()[0]) >= 32:
            return
        for statement in (
            "CREATE TABLE IF NOT EXISTS hot_topics (id INTEGER PRIMARY KEY, title TEXT NOT NULL, region TEXT NOT NULL CHECK(region IN ('CN','INTL')), "
            "state TEXT NOT NULL CHECK(state IN ('new','accepted','rejected','merged')), first_seen_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, "
            "category TEXT, value INTEGER CHECK(value BETWEEN 1 AND 5), headline_zh TEXT NOT NULL DEFAULT '', reason_zh TEXT NOT NULL DEFAULT '', "
            "judged_by TEXT, judged_at INTEGER, merged_into INTEGER REFERENCES hot_topics(id) ON DELETE SET NULL)",
            "CREATE INDEX IF NOT EXISTS hot_topics_state_idx ON hot_topics(state,last_seen_at)",
            "CREATE INDEX IF NOT EXISTS hot_topics_merged_idx ON hot_topics(merged_into) WHERE merged_into IS NOT NULL",
            "CREATE TABLE IF NOT EXISTS hot_topic_boards (topic_id INTEGER NOT NULL REFERENCES hot_topics(id) ON DELETE CASCADE, "
            "board TEXT NOT NULL, title_key TEXT NOT NULL, weight REAL NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, url TEXT NOT NULL, "
            "best_rank INTEGER NOT NULL, last_rank INTEGER NOT NULL, first_seen_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL, "
            "sightings INTEGER NOT NULL, PRIMARY KEY(board,title_key,topic_id))",
            "CREATE INDEX IF NOT EXISTS hot_topic_boards_topic_idx ON hot_topic_boards(topic_id)",
            "CREATE INDEX IF NOT EXISTS hot_topic_boards_seen_idx ON hot_topic_boards(last_seen_at)",
            "CREATE TABLE IF NOT EXISTS digest_social (digest_id INTEGER PRIMARY KEY REFERENCES digests(id) ON DELETE CASCADE, payload_json TEXT NOT NULL)",
        ):
            connection.execute(statement)
        connection.execute("PRAGMA user_version=32")


def extend_social(connection: sqlite3.Connection) -> None:
    """Schema 34: what a verdict was based on, so that a topic that grows is judged again."""
    present = {str(row[1]) for row in connection.execute("PRAGMA table_info(hot_topics)")}
    for name, definition in (("judged_boards", "INTEGER NOT NULL DEFAULT 0"), ("judged_detail", "INTEGER NOT NULL DEFAULT 0"),
                             ("judged_rank", "INTEGER NOT NULL DEFAULT 0"), ("judged_times", "INTEGER NOT NULL DEFAULT 0")):
        if name not in present:
            connection.execute(f"ALTER TABLE hot_topics ADD COLUMN {name} {definition}")


def create_topic_links(connection: sqlite3.Connection) -> None:
    """The news event a topic is about; empty while none was found."""
    connection.execute(
        "CREATE TABLE IF NOT EXISTS hot_topic_events (topic_id INTEGER PRIMARY KEY REFERENCES hot_topics(id) ON DELETE CASCADE, "
        "event_key TEXT NOT NULL, looks INTEGER NOT NULL, looked_at INTEGER NOT NULL)")
    connection.execute("CREATE INDEX IF NOT EXISTS hot_topic_events_event_idx ON hot_topic_events(event_key) WHERE event_key!=''")


class SQLiteSocial:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.connection = database.connection

    def record_board(self, board: str, region: str, weight: float, entries: Sequence[HotEntry], now: int) -> int:
        """Store one reading of one list; returns how many topics are new."""
        since = now - TOPIC_WINDOW
        created = 0
        with self.database.unit_of_work():
            known = {str(row[0]): int(row[1]) for row in self.connection.execute(
                "SELECT title_key,topic_id FROM hot_topic_boards WHERE board=? AND last_seen_at>=?", (board, since))}
            shapes: list[tuple[int, frozenset[str]]] | None = None
            for entry in entries:
                key = topic_key(entry.title)
                topic = known.get(key)
                if topic is None:
                    if shapes is None:
                        shapes = [(int(row[0]), topic_shape(str(row[1]))) for row in self.connection.execute(
                            "SELECT b.topic_id,b.title FROM hot_topic_boards b JOIN hot_topics t ON t.id=b.topic_id "
                            "WHERE t.region=? AND b.last_seen_at>=?", (region, since))]
                    shape = topic_shape(entry.title)
                    topic = next((identifier for identifier, other in shapes if same_phrase(shape, other)), None)
                    if topic is None:
                        topic = int(self.connection.execute(
                            "INSERT INTO hot_topics(title,region,state,first_seen_at,last_seen_at) VALUES(?,?,'new',?,?)",
                            (entry.title, region, now, now)).lastrowid or 0)
                        created += 1
                    known[key] = topic
                    shapes.append((topic, shape))
                self.connection.execute(
                    "INSERT INTO hot_topic_boards(topic_id,board,title_key,weight,title,detail,url,best_rank,last_rank,first_seen_at,last_seen_at,"
                    "sightings) VALUES(?,?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(board,title_key,topic_id) DO UPDATE SET weight=excluded.weight,"
                    "detail=CASE WHEN LENGTH(excluded.detail)>LENGTH(detail) THEN excluded.detail ELSE detail END,"
                    "url=CASE WHEN excluded.url!='' THEN excluded.url ELSE url END,best_rank=MIN(best_rank,excluded.best_rank),"
                    "last_rank=excluded.last_rank,last_seen_at=excluded.last_seen_at,sightings=sightings+1",
                    (topic, board, key, weight, entry.title, entry.detail, entry.url, entry.rank, entry.rank, now, now))
                self.connection.execute("UPDATE hot_topics SET last_seen_at=? WHERE id=?", (now, topic))
        return created

    def _topics(self, rows: Sequence[Any]) -> list[SocialTopic]:
        boards: dict[int, dict[str, BoardSighting]] = defaultdict(dict)
        for row in self.connection.execute(
                "SELECT * FROM hot_topic_boards WHERE topic_id IN (SELECT value FROM json_each(?)) ORDER BY best_rank,first_seen_at",
                (json.dumps([int(row["id"]) for row in rows]),)):
            # A list may carry one topic under several phrases; it counts once.
            group = boards[int(row["topic_id"])]
            item = BoardSighting(str(row["board"]), float(row["weight"]), int(row["best_rank"]), int(row["last_rank"]), int(row["first_seen_at"]),
                                 int(row["last_seen_at"]), int(row["sightings"]), str(row["title"]), str(row["detail"]), str(row["url"]))
            other = group.get(item.board)
            group[item.board] = item if other is None else BoardSighting(
                other.board, other.weight, min(other.best_rank, item.best_rank), item.last_rank if item.last_seen_at > other.last_seen_at else other.last_rank,
                min(other.first_seen_at, item.first_seen_at), max(other.last_seen_at, item.last_seen_at), other.sightings + item.sightings,
                other.title, max(other.detail, item.detail, key=len), other.url or item.url)
        return [SocialTopic(
            int(row["id"]), str(row["title"]), str(row["region"]), str(row["state"]), int(row["first_seen_at"]), int(row["last_seen_at"]),
            tuple(boards[int(row["id"])].values()), row["category"], row["value"], str(row["headline_zh"]), str(row["reason_zh"]), row["judged_by"], row["judged_at"],
        ) for row in rows]

    def list_unjudged(self, *, since: int, limit: int) -> list[SocialTopic]:
        """New topics, and refused ones about which much more is known by now."""
        return self._topics(self.connection.execute(
            "SELECT t.* FROM hot_topics t WHERE t.last_seen_at>=? AND ((t.state='new' AND EXISTS (SELECT 1 FROM hot_topic_boards b "
            "WHERE b.topic_id=t.id AND (b.sightings>=? OR b.best_rank<=?))) OR (t.state='rejected' AND t.judged_times BETWEEN 1 AND ? "
            "AND t.judged_at<=t.last_seen_at-? AND EXISTS (SELECT 1 FROM (SELECT COUNT(DISTINCT board) AS boards,MAX(LENGTH(detail)) AS detail,"
            "MIN(best_rank) AS best FROM hot_topic_boards b WHERE b.topic_id=t.id) g WHERE g.boards>=t.judged_boards+2 "
            "OR g.detail>=2*t.judged_detail+40 OR (g.best<=5 AND t.judged_rank>5)))) ORDER BY t.state!='new',t.first_seen_at,t.id LIMIT ?",
            (since, MIN_SIGHTINGS, PROMINENT_RANK, MAX_VERDICTS - 1, REJUDGE_AFTER, limit)).fetchall())

    def list_provisional(self, *, since: int, limit: int) -> list[SocialTopic]:
        """Verdicts of the keyword rule, to be replaced once a model answers."""
        return self._topics(self.connection.execute(
            "SELECT * FROM hot_topics WHERE state IN ('accepted','rejected') AND judged_by IS NULL AND judged_at IS NOT NULL AND judged_times<? "
            "AND last_seen_at>=? ORDER BY last_seen_at DESC,id LIMIT ?", (MAX_VERDICTS, since, limit)).fetchall())

    def report_as_news(self, topic: SocialTopic, verdict: SocialVerdict, *, now: int) -> bool:
        """Hand a topic to the news side as one report of a kind it can weigh."""
        boards = "、".join(sorted({item.board for item in topic.boards})[:3])
        link = next((item.url for item in topic.boards if item.url), "")
        assessment = {"kind": "event", "realized": True, "casualties": extract_casualties(f"{topic.title} {topic.detail}"), "reasons": ["社会热点"]}
        with self.database.unit_of_work():
            return self.connection.execute(
                "INSERT OR IGNORE INTO observations(source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,"
                "attributes_json,importance,urgency,relevance,confidence,region,topic,source_tier,information_type,handling,processing_state,"
                "salience,assessment_json,triage) VALUES('hot_topics',?,'hot_topics',?,?,?,?,?,?,'{}',4,3,4,0.5,?,'society','social','report',"
                "'digest','new',?,?,?)",
                (f"热榜（{boards}）", str(topic.topic_id), topic.first_seen_at, now, verdict.headline_zh or topic.title, topic.detail[:600], link,
                 "CN" if topic.region == "CN" else "GLOBAL", REVIEWED_SALIENCE, json.dumps(assessment, ensure_ascii=False), verdict.value)).rowcount == 1

    def list_topics(self, *, since: int, state: str = "accepted", limit: int = 200, until: int | None = None) -> list[SocialTopic]:
        """Most valued and hottest first."""
        topics = self._topics(self.connection.execute(
            "SELECT * FROM hot_topics WHERE state=? AND last_seen_at>=? AND first_seen_at<? ORDER BY value DESC,last_seen_at DESC,id DESC LIMIT ?",
            (state, since, 2**62 if until is None else until, limit)).fetchall())
        return sorted(topics, key=lambda item: (-(14.0 * (item.value or 0) + 0.5 * item.heat), item.topic_id))

    def save_verdict(self, topic_id: int, verdict: SocialVerdict, *, model: str | None, now: int) -> None:
        with self.database.unit_of_work():
            self.connection.execute(
                "UPDATE hot_topics SET state=?,category=?,value=?,headline_zh=?,reason_zh=?,judged_by=?,judged_at=?,judged_times=judged_times+1,"
                "(judged_boards,judged_detail,judged_rank)=(SELECT COUNT(DISTINCT board),COALESCE(MAX(LENGTH(detail)),0),COALESCE(MIN(best_rank),0) "
                "FROM hot_topic_boards WHERE topic_id=hot_topics.id) WHERE id=? AND state!='merged'",
                ("accepted" if verdict.social else "rejected", verdict.category if verdict.social else None, verdict.value if verdict.social else None,
                 verdict.headline_zh, verdict.reason_zh, model, now, topic_id))

    def merge(self, topic_id: int, target_id: int) -> None:
        if topic_id == target_id:
            raise ValueError("a topic cannot be merged into itself")
        with self.database.unit_of_work():
            target = self.connection.execute("SELECT first_seen_at,last_seen_at,state FROM hot_topics WHERE id=?", (target_id,)).fetchone()
            source = self.connection.execute("SELECT first_seen_at,last_seen_at FROM hot_topics WHERE id=?", (topic_id,)).fetchone()
            if target is None or source is None or target["state"] == "merged":
                raise ValueError("topic no longer exists")
            self.connection.execute("UPDATE OR REPLACE hot_topic_boards SET topic_id=? WHERE topic_id=?", (target_id, topic_id))
            self.connection.execute("UPDATE hot_topics SET state='merged',merged_into=?1 WHERE id=?2 OR merged_into=?2", (target_id, topic_id))
            self.connection.execute("UPDATE hot_topics SET first_seen_at=?,last_seen_at=? WHERE id=?", (
                min(target["first_seen_at"], source["first_seen_at"]), max(target["last_seen_at"], source["last_seen_at"]), target_id))

    # The news about a topic
    def list_unlinked(self, *, since: int, looked_before: int, looks: int, limit: int) -> list[SocialTopic]:
        """Accepted topics without an event, those never looked at first."""
        return self._topics(self.connection.execute(
            "SELECT t.* FROM hot_topics t LEFT JOIN hot_topic_events l ON l.topic_id=t.id WHERE t.state='accepted' AND t.last_seen_at>=? "
            "AND (l.topic_id IS NULL OR (l.event_key='' AND l.looks<? AND l.looked_at<=?)) "
            "ORDER BY l.topic_id IS NOT NULL,t.value DESC,t.id DESC LIMIT ?", (since, looks, looked_before, limit)).fetchall())

    def reported_event(self, topic_id: int) -> str | None:
        """The event of a topic that was itself handed to the news side."""
        row = self.connection.execute(
            "SELECT e.event_key FROM observations o JOIN event_reports r ON r.observation_id=o.id JOIN events e ON e.id=r.event_id "
            "WHERE o.dedupe_scope='hot_topics' AND o.external_id=?", (str(topic_id),)).fetchone()
        return str(row[0]) if row is not None else None

    def save_links(self, links: Mapping[int, str], now: int) -> None:
        with self.database.unit_of_work():
            self.connection.executemany(
                "INSERT INTO hot_topic_events(topic_id,event_key,looks,looked_at) VALUES(?,?,1,?) ON CONFLICT(topic_id) DO UPDATE SET "
                "event_key=excluded.event_key,looks=looks+1,looked_at=excluded.looked_at", [(topic, key, now) for topic, key in links.items()])

    def linked_events(self, topic_ids: Sequence[int]) -> dict[int, str]:
        """By topic the event that stands for it today; events are merged, and their keys with them."""
        rows = self.connection.execute(
            "SELECT topic_id,event_key FROM hot_topic_events WHERE event_key!='' AND topic_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(topic_ids)),)).fetchall()
        return {int(row[0]): self.database.canonical_event_key(str(row[1])) for row in rows}

    def topics_of_events(self, since: int) -> dict[str, SocialTopic]:
        """What people say about the events of the last time: the leading topic of each."""
        topics = self.list_topics(since=since)
        links = self.linked_events([item.topic_id for item in topics])
        found: dict[str, SocialTopic] = {}
        for item in topics:
            if item.topic_id in links:
                found.setdefault(links[item.topic_id], item)
        return found

    def media_count(self, event_keys: Sequence[str]) -> dict[str, int]:
        """How many publishers report each event; the hot lists themselves are none."""
        return {str(row[0]): int(row[1]) for row in self.connection.execute(
            "SELECT e.event_key,COUNT(DISTINCT o.publisher) FROM events e JOIN event_reports r ON r.event_id=e.id JOIN observations o ON o.id=r.observation_id "
            "WHERE o.source_id!='hot_topics' AND e.event_key IN (SELECT value FROM json_each(?)) GROUP BY e.id", (json.dumps(list(event_keys)),))}

    def published_topic_ids(self, *, since: int) -> frozenset[int]:
        """Topics a digest already told the reader about."""
        return frozenset(int(row[0]) for row in self.connection.execute(
            "SELECT COALESCE(t.merged_into,json_extract(item.value,'$.topic_id')) FROM digest_social s JOIN digests d ON d.id=s.digest_id, "
            "json_each(s.payload_json) item LEFT JOIN hot_topics t ON t.id=json_extract(item.value,'$.topic_id') "
            "WHERE d.period_end>=? AND d.status='published'", (since,)) if row[0] is not None)

    def totals(self, *, since: int) -> dict[str, int]:
        return {str(row[0]): int(row[1]) for row in self.connection.execute(
            "SELECT state,COUNT(*) FROM hot_topics WHERE first_seen_at>=? GROUP BY state", (since,))}

    def cleanup(self, cutoff: int, now: int) -> None:
        """Chatter goes after a week; accepted topics follow the retention."""
        self.connection.execute(
            "DELETE FROM hot_topics WHERE last_seen_at<? OR (state!='accepted' AND last_seen_at<?)", (cutoff, now - 7 * 86400))
