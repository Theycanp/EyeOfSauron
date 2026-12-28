"""SQLite store for page texts and the queue that fetches them.

A text is read by the digest and by the page behind a notification, both within
days. It is therefore kept for three weeks, longer only when a digest or a
notification cites its item, and there is one text for each address.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from .content import (
    ContentDocumentDraft,
    ContentFetchRequest,
    ContentFetchWorkItem,
    article_text,
    content_fetch_host,
    content_host_backoff_seconds,
    lead_text,
    summary_says_nothing,
)
from .util import sanitize_error


TEXT_RETENTION_SECONDS = 21 * 86400
TEXT_LEVELS = "('full_text','document')"
MAX_FETCH_ATTEMPTS = 5
# A site that refused this many pages in a row and gave none is asked for one
# page a week, in case it changes its mind.
REFUSALS_BEFORE_REST = 5
REFUSED_REST_SECONDS = 7 * 86400
HOUSEKEEPING_BATCH = 400
HOUSEKEEPING_PAUSE = 86400.0


def create_content_url_index(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE INDEX IF NOT EXISTS content_fetch_jobs_url_idx ON content_fetch_jobs(url)")


class ContentStore:
    """Part of ``Database``: texts belong to observations and vanish with them."""

    # Housekeeping walks the table in small steps while the queue is idle.
    _trim_position = 0
    _trim_due = 0.0
    _trim_cited: frozenset[int] | None = None

    def _insert_content_document(self, observation_id: int, document: ContentDocumentDraft, now: int) -> bool:
        cursor = self.connection.execute(
            """
            INSERT OR IGNORE INTO content_documents(
                observation_id, level, source_method, body, media_type, canonical_url,
                content_hash, rights_policy, language, metadata_json, fetched_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                observation_id,
                document.level.value,
                document.source_method,
                document.body,
                document.media_type,
                document.canonical_url,
                document.sha256,
                document.rights_policy,
                document.language,
                json.dumps(dict(document.metadata), ensure_ascii=False, sort_keys=True),
                now,
                now,
            ),
        )
        return cursor.rowcount == 1

    def _enqueue_content_fetch(self, observation_id: int, request: ContentFetchRequest, now: int, *, again: bool = False) -> None:
        """Queue a page unless its text is already here or its site gives none.
        ``again`` marks a revised item, whose page has changed with it."""
        if not again and self.connection.execute(
                f"SELECT 1 FROM content_fetch_jobs j JOIN content_documents d ON d.observation_id=j.observation_id AND d.level IN {TEXT_LEVELS} "
                "WHERE j.url=? AND j.status='completed' LIMIT 1", (request.url,)).fetchone() is not None:
            self._adopt_lead(observation_id)
            return
        if self._site_refuses(content_fetch_host(request.url), now):
            return
        self.connection.execute(
            """
            INSERT OR IGNORE INTO content_fetch_jobs(
                observation_id, url, allowed_hosts_json, max_response_bytes,
                timeout_seconds, status, attempts, next_attempt_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
            """,
            (
                observation_id,
                request.url,
                json.dumps(list(request.allowed_hosts), ensure_ascii=False),
                request.max_response_bytes,
                request.timeout_seconds,
                now,
                now,
                now,
            ),
        )

    def _site_refuses(self, host: str, now: int) -> bool:
        recent = self.connection.execute(
            "SELECT status,failure_kind,updated_at FROM content_fetch_jobs WHERE url>=? AND url<? AND status IN ('completed','dead') "
            "ORDER BY updated_at DESC LIMIT ?", (f"https://{host}/", f"https://{host}0", REFUSALS_BEFORE_REST)).fetchall()
        return (len(recent) == REFUSALS_BEFORE_REST
                and all(row["status"] == "dead" and row["failure_kind"] in {"http_401", "http_403", "http_406"} for row in recent)
                and now - int(recent[0]["updated_at"]) < REFUSED_REST_SECONDS)

    def claim_content_fetch(self, now: int, lease_seconds: int = 60) -> ContentFetchWorkItem | None:
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("content fetch lease is out of range")
        lease_token = uuid.uuid4().hex
        with self.unit_of_work():
            # A page whose processing never came back may have taken the process
            # with it; it gets as many chances as one that failed properly.
            self.connection.execute(
                """
                UPDATE content_fetch_jobs
                SET status = CASE WHEN attempts >= ? THEN 'dead' ELSE 'retry' END,
                    dead_at = CASE WHEN attempts >= ? THEN ? ELSE NULL END,
                    lease_token = NULL, lease_until = NULL,
                    next_attempt_at = ?, updated_at = ?,
                    last_error = COALESCE(last_error, 'worker lease expired'),
                    failure_kind = COALESCE(failure_kind, 'lease_expired')
                WHERE status = 'leased' AND lease_until <= ?
                """,
                (MAX_FETCH_ATTEMPTS, MAX_FETCH_ATTEMPTS, now, now, now, now),
            )
            row = self._next_job(now)
            if row is not None:
                self.connection.execute(
                    """
                    UPDATE content_fetch_jobs
                    SET status = 'leased', attempts = attempts + 1, lease_token = ?,
                        lease_until = ?, updated_at = ?
                    WHERE id = ? AND status IN ('pending', 'retry')
                    """,
                    (lease_token, now + lease_seconds, now, int(row["id"])),
                )
                row = self.connection.execute(
                    "SELECT * FROM content_fetch_jobs WHERE id = ? AND lease_token = ?", (int(row["id"]), lease_token)).fetchone()
        if row is None:
            self.trim_texts(now)
            return None
        try:
            allowed_hosts = tuple(str(item) for item in json.loads(row["allowed_hosts_json"]))
            request = ContentFetchRequest(
                str(row["url"]),
                allowed_hosts,
                max_response_bytes=int(row["max_response_bytes"]),
                timeout_seconds=int(row["timeout_seconds"]),
            )
        except (TypeError, ValueError) as exc:
            with self.connection:
                self.connection.execute(
                    """
                    UPDATE content_fetch_jobs
                    SET status = 'dead', lease_token = NULL, lease_until = NULL,
                        last_error = ?, failure_kind = 'invalid_job', updated_at = ?, dead_at = ?
                    WHERE id = ? AND lease_token = ?
                    """,
                    (sanitize_error(exc), now, now, int(row["id"]), lease_token),
                )
            return None
        return ContentFetchWorkItem(int(row["id"]), int(row["observation_id"]), request, lease_token, int(row["attempts"]))

    def _next_job(self, now: int) -> sqlite3.Row | None:
        candidates = self.connection.execute(
            """
            SELECT id, url, status FROM content_fetch_jobs
            WHERE status IN ('pending', 'retry') AND next_attempt_at <= ?
            ORDER BY next_attempt_at, id LIMIT 50
            """,
            (now,),
        ).fetchall()
        if not candidates:
            return None
        # Failure rows are the durable source of short host pauses. This uses
        # existing task state, including after a restart, without a second queue.
        host_pauses: dict[str, int] = {}
        for failure in self.connection.execute(
            "SELECT url, failure_kind, updated_at FROM content_fetch_jobs "
            "WHERE updated_at > ? AND status IN ('dead', 'retry') "
            "AND failure_kind IS NOT NULL",
            (now - 3600,),
        ):
            seconds = content_host_backoff_seconds(str(failure["failure_kind"]))
            until = int(failure["updated_at"]) + seconds
            host = content_fetch_host(str(failure["url"]))
            if seconds and until > now:
                host_pauses[host] = max(host_pauses.get(host, 0), until)
        for candidate in candidates:
            until = host_pauses.get(content_fetch_host(str(candidate["url"])), 0)
            if until <= now:
                return candidate
            # Do not alter retry.updated_at: that is the failure timestamp,
            # and changing it would keep extending the pause indefinitely.
            self.connection.execute(
                "UPDATE content_fetch_jobs SET next_attempt_at = MAX(next_attempt_at, ?), "
                "failure_kind = CASE WHEN status = 'pending' THEN 'host_backoff' ELSE failure_kind END "
                "WHERE id = ? AND status IN ('pending', 'retry')",
                (until, int(candidate["id"])),
            )
        return None

    def complete_content_fetch(self, item: ContentFetchWorkItem, document: ContentDocumentDraft, now: int) -> bool:
        with self.unit_of_work():
            active = self.connection.execute(
                "SELECT 1 FROM content_fetch_jobs WHERE id = ? AND status = 'leased' "
                "AND lease_token = ? AND observation_id = ?",
                (item.id, item.lease_token, item.observation_id),
            ).fetchone()
            if active is None:
                return False
            placeholder = self._is_placeholder(item, document)
            if not placeholder:
                self.connection.execute(
                    f"DELETE FROM content_documents WHERE level IN {TEXT_LEVELS} AND observation_id IN "
                    "(SELECT observation_id FROM content_fetch_jobs WHERE url=? AND id!=?)", (item.request.url, item.id))
                self._insert_content_document(item.observation_id, document, now)
                self._adopt_lead(item.observation_id)
            self.connection.execute(
                "UPDATE content_fetch_jobs SET status=?, lease_token=NULL, lease_until=NULL, last_error=NULL, failure_kind=?, "
                "updated_at=?, completed_at=?, dead_at=? WHERE id=?",
                ("dead", "placeholder", now, None, now, item.id) if placeholder else ("completed", None, now, now, None, item.id))
        return True

    def _is_placeholder(self, item: ContentFetchWorkItem, document: ContentDocumentDraft) -> bool:
        """The same short text behind several addresses is a notice of the site."""
        if len(document.body) >= 3000:
            return False
        return int(self.connection.execute(
            "SELECT COUNT(DISTINCT j.url) FROM content_documents d JOIN content_fetch_jobs j ON j.observation_id=d.observation_id "
            "WHERE d.content_hash=? AND j.url!=?", (document.sha256, item.request.url)).fetchone()[0]) >= 2

    def _adopt_lead(self, observation_id: int) -> None:
        """Official lists bring bare titles. Once the page is here its first real
        paragraph becomes the summary that the judge, the digest and the page read."""
        row = self.connection.execute(
            "SELECT source_id,title,summary,url FROM observations WHERE id=?", (observation_id,)).fetchone()
        if row is None or not summary_says_nothing(str(row["title"]), str(row["summary"])):
            return
        text = self._text_of(observation_id)
        if text is None:
            return
        others = [str(page[0]) for page in self.connection.execute(
            f"SELECT substr(d.body,1,8000) FROM content_documents d JOIN observations o ON o.id=d.observation_id WHERE o.source_id=? "
            f"AND o.url!=? AND d.level IN {TEXT_LEVELS} ORDER BY d.id DESC LIMIT 2", (row["source_id"], row["url"]))]
        lead = lead_text(str(text["body"]), str(row["title"]), other_pages=others)
        if lead:
            self.connection.execute("UPDATE observations SET summary=? WHERE id=?", (lead, observation_id))
            self.connection.execute("UPDATE event_reports SET summary=? WHERE observation_id=?", (lead, observation_id))

    def fail_content_fetch(
        self,
        item: ContentFetchWorkItem,
        error: BaseException | str,
        now: int,
        next_attempt_at: int,
        *,
        retryable: bool,
        failure_kind: str,
        max_attempts: int = MAX_FETCH_ATTEMPTS,
    ) -> str | None:
        if max_attempts < 1:
            raise ValueError("content fetch attempt limit must be positive")
        terminal = not retryable or item.attempts >= max_attempts
        status = "dead" if terminal else "retry"
        with self.connection:
            updated = self.connection.execute(
                """
                UPDATE content_fetch_jobs
                SET status = ?, lease_token = NULL, lease_until = NULL,
                    next_attempt_at = ?, last_error = ?, failure_kind = ?, updated_at = ?,
                    dead_at = CASE WHEN ? = 'dead' THEN ? ELSE NULL END
                WHERE id = ? AND status = 'leased' AND lease_token = ?
                """,
                (
                    status,
                    next_attempt_at if not terminal else now,
                    sanitize_error(error),
                    failure_kind[:128],
                    now,
                    status,
                    now,
                    item.id,
                    item.lease_token,
                ),
            )
        return status if updated.rowcount == 1 else None

    # --- readers -------------------------------------------------------------
    def _text_of(self, observation_id: int) -> sqlite3.Row | None:
        """The item's own text, or the one another item brought from the same address."""
        own = self.connection.execute(
            f"SELECT * FROM content_documents WHERE observation_id=? AND level IN {TEXT_LEVELS} ORDER BY id DESC LIMIT 1",
            (observation_id,)).fetchone()
        return own if own is not None else self.connection.execute(
            "SELECT d.* FROM observations o JOIN content_fetch_jobs j ON j.url=o.url JOIN content_documents d "
            f"ON d.observation_id=j.observation_id AND d.level IN {TEXT_LEVELS} WHERE o.id=? AND o.url!='' ORDER BY d.id DESC LIMIT 1",
            (observation_id,)).fetchone()

    def get_analysis_text(self, observation_id: int, *, max_chars: int) -> str:
        """Read bounded, already acquired content; never fetch on model demand."""
        row = self._text_of(observation_id)
        if row is None:
            return ""
        item = self.connection.execute("SELECT title,summary FROM observations WHERE id=?", (observation_id,)).fetchone()
        return article_text(str(row["body"]), str(item["title"]), str(item["summary"]))[:max_chars]

    def _documents_of(self, observation_id: int, observation: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Saved texts, best first. The feed's own words are not stored a second
        time; they stand in where there is nothing else."""
        rows = list(self.connection.execute(
            """
            SELECT id, observation_id, level, source_method, body, media_type,
                   canonical_url, content_hash, rights_policy, language,
                   metadata_json, fetched_at, created_at
            FROM content_documents
            WHERE observation_id = ?
            ORDER BY CASE level
                WHEN 'document' THEN 1
                WHEN 'full_text' THEN 2
                WHEN 'analysis' THEN 3
                WHEN 'excerpt' THEN 4
                ELSE 5 END, id DESC
            """,
            (observation_id,),
        ))
        shared = self._text_of(observation_id)
        if shared is not None and not any(row["level"] in {"full_text", "document"} for row in rows):
            rows.insert(0, shared)
        documents: list[dict[str, Any]] = []
        for row in rows:
            document = dict(row)
            try:
                document["metadata"] = json.loads(document.pop("metadata_json"))
            except (TypeError, ValueError):
                document["metadata"] = {}
            documents.append(document)
        if not any(document["level"] != "analysis" for document in documents):
            summary = str(observation["summary"]).strip()
            documents.append({
                "id": 0, "observation_id": observation_id, "level": "excerpt" if summary else "metadata",
                "source_method": "normalized_observation", "body": summary or str(observation["title"]), "media_type": "text/plain",
                "canonical_url": observation["url"], "content_hash": "", "rights_policy": "source_terms_apply", "language": "",
                "fetched_at": observation["fetched_at"], "created_at": observation["fetched_at"], "metadata": {}})
        return documents

    # --- upkeep ----------------------------------------------------------------
    def trim_texts(self, now: int) -> int:
        """Look at one small batch of texts and drop those past their use.

        Called whenever the queue has nothing to do. A single statement for all
        of them would hold the write lock for seconds while news waits.
        """
        if time.monotonic() < self._trim_due:
            return 0
        if self._trim_cited is None:
            self._trim_cited = frozenset(int(row[0]) for row in self.connection.execute(
                "SELECT observation_id FROM alerts WHERE observation_id IS NOT NULL UNION "
                "SELECT value FROM digest_items, json_each(observation_ids_json)"))
        rows = self.connection.execute(
            "SELECT d.id,d.observation_id,d.level,o.fetched_at FROM content_documents d JOIN observations o ON o.id=d.observation_id "
            "WHERE d.id>? ORDER BY d.id LIMIT ?", (self._trim_position, HOUSEKEEPING_BATCH)).fetchall()
        if not rows:
            self._trim_position, self._trim_cited, self._trim_due = 0, None, time.monotonic() + HOUSEKEEPING_PAUSE
            return 0
        useless = [(int(row["id"]),) for row in rows if row["level"] in {"excerpt", "metadata"} or (
            row["level"] in {"full_text", "document"} and int(row["fetched_at"]) < now - TEXT_RETENTION_SECONDS
            and int(row["observation_id"]) not in self._trim_cited)]
        if useless:
            with self.unit_of_work():
                self.connection.executemany("DELETE FROM content_documents WHERE id=?", useless)
        self._trim_position = int(rows[-1]["id"])
        return len(useless)

    # --- administration ----------------------------------------------------------
    def list_content_fetch_jobs(self, source_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        if not source_id or len(source_id) > 128 or not 1 <= limit <= 100:
            raise ValueError("content diagnostic arguments are invalid")
        return [dict(row) for row in self.connection.execute(
            "SELECT j.id,j.observation_id,j.url,j.status,j.failure_kind,j.attempts,j.updated_at,"
            "j.next_attempt_at FROM content_fetch_jobs j JOIN observations o ON o.id=j.observation_id "
            "WHERE o.source_id=? ORDER BY j.updated_at DESC,j.id DESC LIMIT ?", (source_id, limit),
        )]

    def retry_content_parser_jobs(self, ids: Sequence[int], *, reason: str, actor: str, now: int) -> int:
        if not 1 <= len(ids) <= 50 or len(set(ids)) != len(ids) or any(type(i) is not int or i < 1 for i in ids):
            raise ValueError("choose 1 to 50 distinct content job IDs")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000 or not actor or now < 0:
            raise ValueError("content retry requires audit metadata and a reason")
        with self.unit_of_work():
            placeholders = ",".join("?" for _ in ids)
            rows = self.connection.execute(
                f"SELECT id,status,failure_kind FROM content_fetch_jobs WHERE id IN ({placeholders})", tuple(ids),
            ).fetchall()
            if len(rows) != len(ids) or any(
                row["status"] != "dead" or row["failure_kind"] not in {"empty_content", "invalid_pdf"}
                for row in rows
            ):
                raise ValueError("only terminal parser failures can be retried; access denial and dead links are excluded")
            changed = self.connection.execute(
                f"UPDATE content_fetch_jobs SET status='pending',attempts=0,next_attempt_at=?,"
                f"lease_token=NULL,lease_until=NULL,last_error=NULL,failure_kind=NULL,dead_at=NULL,"
                f"updated_at=? WHERE id IN ({placeholders})", (now, now, *ids),
            )
            self.connection.execute(
                "INSERT INTO admin_auth_audit(user_id,action,actor,details_json,created_at) VALUES(NULL,?,?,?,?)",
                ("content_parser_retry", actor, json.dumps({"jobs": [dict(row) for row in rows],
                    "reason": reason.strip()}, ensure_ascii=False, sort_keys=True), now),
            )
            return changed.rowcount
