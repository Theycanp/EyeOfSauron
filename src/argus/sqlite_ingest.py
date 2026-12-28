"""SQLite store for what the collectors bring in and for the state of each source."""

from __future__ import annotations

import json
from dataclasses import replace

from .analysis import analyze_observation
from .models import AlertCandidate, FeedFetchResult, IngestReport, SourceState
from .rules import RuleSet
from .sqlite_attention import SQLiteAttention, assessment_json
from .util import sanitize_error, to_epoch

# From this many failing at once the cause is not the sources.
WIDESPREAD_OUTAGE_SOURCES = 6
WIDESPREAD_OUTAGE_WINDOW = 1800


class IngestStore:
    """Part of ``Database``: items as they arrive, once each, and source health."""

    def get_source_state(self, source_id: str) -> SourceState:
        self.connection.execute(
            "INSERT OR IGNORE INTO collector_state(source_id) VALUES (?)", (source_id,)
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT * FROM collector_state WHERE source_id = ?", (source_id,)
        ).fetchone()
        assert row is not None
        return SourceState(
            source_id=source_id,
            initialized=bool(row["initialized"]),
            etag=row["etag"],
            last_modified=row["last_modified"],
            last_attempt_at=row["last_attempt_at"],
            last_success_at=row["last_success_at"],
            consecutive_failures=int(row["consecutive_failures"]),
            outage_alerted=bool(row["outage_alerted"]),
            outage_started_at=row["outage_started_at"],
            cursor=row["cursor"],
        )

    def record_source_success(
        self,
        source_id: str,
        result: FeedFetchResult,
        rules: RuleSet,
        now: int,
        default_topic: str,
        duration_ms: int | None = None,
    ) -> IngestReport:
        state = self.get_source_state(source_id)
        inserted = 0
        queued = 0
        recovery_queued = False
        with self.unit_of_work():
            for observation in result.observations:
                analysis = analyze_observation(observation, coverage=self.coverage_model)
                assessment = assessment_json(analysis)
                if not state.initialized and observation.attributes.get("live_state") is not True:
                    # The first poll returns what was already there. It may
                    # confirm an event, but it is never news to the reader, and
                    # an item without a date cannot be placed in time at all.
                    undated = observation.attributes.get("published_at_inferred") is True
                    if assessment is not None:
                        assessment = json.dumps({**json.loads(assessment), "baseline": True, **({"undated": True} if undated else {})},
                                                ensure_ascii=False, separators=(",", ":"))
                    if undated:
                        analysis = replace(analysis, handling="archive")
                cursor = self.connection.execute(
                    """
                    INSERT OR IGNORE INTO observations(
                        source_id, publisher, dedupe_scope, external_id,
                        published_at, fetched_at, title, summary, url, attributes_json,
                        importance, urgency, relevance, confidence, region, topic,
                        source_tier, information_type, handling, processing_state,
                        salience, assessment_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        observation.source_id,
                        observation.publisher,
                        observation.dedupe_scope,
                        observation.external_id,
                        to_epoch(observation.published_at),
                        now,
                        observation.title,
                        observation.summary,
                        observation.url,
                        json.dumps(observation.attributes, ensure_ascii=False, sort_keys=True),
                        analysis.importance,
                        analysis.urgency,
                        analysis.relevance,
                        analysis.confidence,
                        analysis.region,
                        analysis.topic,
                        analysis.source_tier,
                        analysis.information_type,
                        analysis.handling,
                        observation.processing_state,
                        analysis.salience,
                        assessment,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                inserted += 1
                observation_id = int(cursor.lastrowid)
                if observation.content_documents:
                    for document in observation.content_documents:
                        self._insert_content_document(observation_id, document, now)
                else:
                    self._insert_default_content_document(observation_id, observation, now)
                # A first successful poll establishes the deduplication baseline.
                # Persist feed-provided content, but do not unexpectedly crawl all
                # historical article URLs from that initial batch.
                if state.initialized and observation.content_fetch is not None:
                    self._enqueue_content_fetch(observation_id, observation.content_fetch, now)
                if state.initialized or observation.attributes.get("live_state") is True:
                    for candidate in rules.evaluate(observation, now):
                        if candidate.rule_id in self.gated_rules and candidate.category == "news":
                            SQLiteAttention(self).add_rule_hint(observation_id, candidate.rule_id)
                            continue
                        if self._insert_alert(candidate, observation_id, now):
                            queued += 1
                            self.connection.execute(
                                "UPDATE observations SET handling = 'immediate' WHERE id = ?",
                                (observation_id,),
                            )

            flag = self._outage_flag(source_id)
            if flag == 2:
                still_out = int(self.connection.execute(
                    "SELECT COUNT(*) FROM collector_state c JOIN source_runtime r ON r.source_id=c.source_id "
                    "WHERE r.configured_enabled=1 AND c.outage_alerted=2 AND c.source_id!=?", (source_id,)).fetchone()[0])
                if still_out < 3:
                    recovery_queued = self._insert_alert(AlertCandidate(
                        rule_id="system.source_recovery", category="system",
                        dedupe_key=f"source-recovery:widespread:{(state.outage_started_at or now) // (2 * WIDESPREAD_OUTAGE_WINDOW)}",
                        title="Argus 多个数据源已恢复", message="同时中断的数据源基本恢复正常采集。", priority=2, tags=("white_check_mark",),
                        click_url="", topic=default_topic, incident_key="system:source:widespread", incident_kind="event"), None, now)
                    queued += int(recovery_queued)
            elif state.outage_alerted:
                outage_identity = state.outage_started_at or now
                recovery = AlertCandidate(
                    rule_id="system.source_recovery", category="system",
                    dedupe_key=f"source-recovery:{source_id}:{outage_identity}",
                    title="Argus 数据源已恢复",
                    message=f"数据源 {source_id} 已恢复正常采集。",
                    priority=2,
                    tags=("white_check_mark",),
                    click_url="",
                    topic=default_topic,
                    incident_key=f"system:source:{source_id}",
                    incident_kind="stateful",
                    recovery=True,
                )
                recovery_queued = self._insert_alert(recovery, None, now)
                queued += int(recovery_queued)

            self.connection.execute(
                """
                UPDATE collector_state
                SET initialized = 1,
                    etag = ?,
                    last_modified = ?,
                    last_attempt_at = ?,
                    last_success_at = ?,
                    consecutive_failures = 0,
                    outage_alerted = 0,
                    outage_started_at = NULL,
                    last_error = NULL,
                    cursor = ?,
                    last_duration_ms = ?,
                    last_error_kind = NULL,
                    last_http_status = NULL,
                    poll_count = poll_count + 1,
                    success_count = success_count + 1,
                    last_observation_count = ?,
                    last_alert_count = ?,
                    last_warning = ?
                WHERE source_id = ?
                """,
                (
                    result.etag,
                    result.last_modified,
                    now,
                    now,
                    result.cursor,
                    duration_ms,
                    inserted,
                    queued,
                    "; ".join(result.warnings)[:1024] if result.warnings else None,
                    source_id,
                ),
            )
        return IngestReport(
            inserted_observations=inserted,
            queued_alerts=queued,
            baseline_created=not state.initialized,
            recovery_queued=recovery_queued,
        )

    def _outage_flag(self, source_id: str) -> int:
        row = self.connection.execute("SELECT outage_alerted FROM collector_state WHERE source_id=?", (source_id,)).fetchone()
        return int(row[0] or 0) if row is not None else 0

    def record_source_failure(
        self,
        source_id: str,
        error: BaseException | str,
        threshold: int,
        default_topic: str,
        now: int,
        duration_ms: int | None = None,
        error_kind: str | None = None,
        http_status: int | None = None,
        min_outage_seconds: int = 0,
    ) -> bool:
        """Count a failed poll and report an outage that lasts.

        With many sources a brief hiccup is routine, and one lost connection
        fails all of them: the owner gets one message about it, not ninety.
        """
        state = self.get_source_state(source_id)
        failures = state.consecutive_failures + 1
        outage_started = state.outage_started_at or now
        should_alert = (failures >= threshold and now - outage_started >= min_outage_seconds and not state.outage_alerted)
        # Only sources that broke at about the same time share a cause. Feeds that
        # have been gone for days, or were switched off, say nothing about today.
        together = self.connection.execute(
            "SELECT COUNT(*),MIN(c.outage_started_at) FROM collector_state c JOIN source_runtime r ON r.source_id=c.source_id "
            "WHERE r.configured_enabled=1 AND c.consecutive_failures>=? AND c.source_id!=? AND ABS(c.outage_started_at-?)<=?",
            (threshold, source_id, outage_started, WIDESPREAD_OUTAGE_WINDOW)).fetchone()
        widespread = should_alert and int(together[0]) >= WIDESPREAD_OUTAGE_SOURCES - 1
        error_text = sanitize_error(error)
        with self.unit_of_work():
            alert_inserted = False
            if widespread:
                alert_inserted = self._insert_alert(AlertCandidate(
                    rule_id="system.source_failure", category="system", dedupe_key=f"source-failure:widespread:{min(int(together[1] or outage_started), outage_started) // WIDESPREAD_OUTAGE_WINDOW}",
                    title="Argus 多个数据源同时异常",
                    message=f"有 {int(together[0]) + 1} 个数据源同时开始连续采集失败，多半是本机网络或代理的问题。服务会继续自动重试。",
                    priority=4, tags=("warning",), click_url="", topic=default_topic,
                    incident_key="system:source:widespread", incident_kind="event",
                ), None, now)
            elif should_alert:
                candidate = AlertCandidate(
                    rule_id="system.source_failure", category="system",
                    dedupe_key=f"source-failure:{source_id}:{outage_started}",
                    title="Argus 数据源异常",
                    message=(
                        f"数据源 {source_id} 已连续采集失败 {failures} 次。"
                        "服务会继续自动重试，详细原因请查看本机日志。"
                    ),
                    priority=3 if min_outage_seconds else 4,
                    tags=("warning",),
                    click_url="",
                    topic=default_topic,
                    incident_key=f"system:source:{source_id}",
                    incident_kind="stateful",
                )
                alert_inserted = self._insert_alert(candidate, None, now)
            self.connection.execute(
                """
                UPDATE collector_state
                SET last_attempt_at = ?,
                    consecutive_failures = ?,
                    outage_alerted = ?,
                    outage_started_at = ?,
                    last_error = ?,
                    last_duration_ms = ?,
                    last_error_kind = ?,
                    last_http_status = ?,
                    poll_count = poll_count + 1,
                    failure_count = failure_count + 1,
                    last_observation_count = NULL,
                    last_alert_count = NULL,
                    last_warning = NULL
                WHERE source_id = ?
                """,
                (
                    now,
                    failures,
                    # 2: covered by the message about a widespread outage.
                    2 if widespread else int(self._outage_flag(source_id) or should_alert),
                    outage_started,
                    error_text,
                    duration_ms,
                    error_kind,
                    http_status,
                    source_id,
                ),
            )
        return alert_inserted

    def sync_source_runtime(
        self,
        sources: list[tuple[str, str, bool, int]],
        active_source_ids: set[str],
        *,
        config_revision: int | None,
        now: int,
    ) -> None:
        identifiers = {source_id for source_id, _, _, _ in sources}
        explicitly_disabled = {source_id for source_id, _, enabled, _ in sources if not enabled}
        with self.unit_of_work():
            if identifiers:
                placeholders = ",".join("?" for _ in identifiers)
                self.connection.execute(
                    f"DELETE FROM source_runtime WHERE source_id NOT IN ({placeholders})",
                    tuple(sorted(identifiers)),
                )
            else:
                self.connection.execute("DELETE FROM source_runtime")
            for source_id, kind, enabled, interval in sources:
                self.connection.execute(
                    "INSERT OR IGNORE INTO collector_state(source_id) VALUES (?)",
                    (source_id,),
                )
                status = "active" if source_id in active_source_ids else "disabled" if not enabled else "invalid"
                self.connection.execute(
                    """
                    INSERT INTO source_runtime(
                        source_id, kind, configured_enabled, runtime_status,
                        expected_interval_seconds, config_revision, registered_at,
                        heartbeat_at, last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        kind = excluded.kind,
                        configured_enabled = excluded.configured_enabled,
                        runtime_status = excluded.runtime_status,
                        expected_interval_seconds = excluded.expected_interval_seconds,
                        config_revision = excluded.config_revision,
                        registered_at = excluded.registered_at,
                        heartbeat_at = excluded.heartbeat_at,
                        last_error = NULL,
                        updated_at = excluded.updated_at
                    """,
                    (
                        source_id,
                        kind,
                        int(enabled),
                        status,
                        interval,
                        config_revision,
                        now if source_id in active_source_ids else None,
                        now if source_id in active_source_ids else None,
                        now,
                    ),
                )
            for source_id in sorted(explicitly_disabled):
                self.connection.execute(
                    """
                    UPDATE collector_state
                    SET consecutive_failures = 0, outage_alerted = 0,
                        outage_started_at = NULL, last_error = NULL,
                        last_error_kind = NULL, last_http_status = NULL
                    WHERE source_id = ?
                    """,
                    (source_id,),
                )
            open_source_incidents = list(self.connection.execute(
                "SELECT id, incident_key, evidence_json FROM incidents "
                "WHERE kind = 'stateful' AND status = 'open' "
                "AND incident_key LIKE 'system:source:%'"
            ))
            for incident in open_source_incidents:
                source_id = str(incident["incident_key"]).removeprefix("system:source:")
                if source_id in identifiers and source_id not in explicitly_disabled:
                    continue
                try:
                    evidence = list(json.loads(incident["evidence_json"]))
                except (TypeError, ValueError):
                    evidence = []
                resolution = (
                    "source disabled by configuration"
                    if source_id in explicitly_disabled
                    else "source removed from configuration"
                )
                if resolution not in evidence:
                    evidence.append(resolution)
                self.connection.execute(
                    """
                    UPDATE incidents
                    SET status = 'recovered', recovered_at = ?, updated_at = ?, evidence_json = ?
                    WHERE id = ?
                    """,
                    (now, now, json.dumps(evidence, ensure_ascii=False), int(incident["id"])),
                )

    def mark_source_runtime(
        self,
        source_id: str,
        status: str,
        now: int,
        error: BaseException | str | None = None,
    ) -> None:
        with self.connection:
            self.connection.execute(
                """
                UPDATE source_runtime
                SET runtime_status = ?, heartbeat_at = ?, last_error = ?, updated_at = ?
                WHERE source_id = ?
                """,
                (
                    status,
                    now,
                    sanitize_error(error) if error is not None else None,
                    now,
                    source_id,
                ),
            )
