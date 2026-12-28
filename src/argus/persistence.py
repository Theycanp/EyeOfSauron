from __future__ import annotations

import sqlite3
from types import TracebackType
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .analysis_orchestrator import AnalysisRepository
from .content import ContentAdministrationRepository, ContentDocumentDraft, ContentFetchWorkItem
from .events import EventEvidenceRepository, EventFactCorrectionRepository, EventPageRepository, EventPoolRepository, EventRepository, EventWorkspaceRepository
from .event_fact_projection import EventFactAdministrationRepository, EventFactWorkRepository
from .event_review import EventQualityRepository
from .digest_operations import DigestRunRepository
from .digest import (
    DigestInputRepository,
    DigestNotificationRepository,
    DigestReaderRepository,
    DigestRepository,
    DigestRetryRepository,
)
from .models import FeedFetchResult, IngestReport, OutboxMessage, SourceState
from .notifications import NotificationAdministrationRepository
from .manual_events import ManualEventSpec
from .reminders import ReminderSpec
from .rules import RuleSet
from .source_health import SourceHealthRepository
from .weather_engine import WeatherStore


class RevisionConflictError(RuntimeError):
    """The managed configuration changed after a client read it."""


class SQLiteUnitOfWork:
    """Transaction boundary shared by SQLite repositories."""

    def __init__(self, connection: sqlite3.Connection, *, immediate: bool = True) -> None:
        self.connection = connection
        self.immediate = immediate
        self._finished = False

    def __enter__(self) -> "SQLiteUnitOfWork":
        self.connection.execute("BEGIN IMMEDIATE" if self.immediate else "BEGIN")
        return self

    def commit(self) -> None:
        if not self._finished:
            self.connection.commit()
            self._finished = True

    def rollback(self) -> None:
        if not self._finished:
            self.connection.rollback()
            self._finished = True

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


@runtime_checkable
class RuntimeRepository(
    AnalysisRepository, DigestInputRepository, DigestRepository, DigestNotificationRepository,
    DigestRetryRepository, DigestRunRepository, EventRepository, EventPoolRepository,
    EventWorkspaceRepository, EventFactWorkRepository, WeatherStore, Protocol
):
    """Persistence port used by the always-on application service."""

    coverage_model: Any = None
    gated_rules: frozenset[str] = frozenset()

    @property
    def attention(self) -> Any: ...
    @property
    def ai(self) -> Any: ...
    @property
    def social(self) -> Any: ...

    def list_recent_event_reports(
        self, since: int, *, after_id: int = 0, limit: int = 20000
    ) -> list[dict[str, Any]]: ...

    def list_recent_titles(self, since: int, *, limit: int = 12000) -> list[str]: ...

    def event_adjustment_marker(self) -> int: ...

    def event_report_high_water(self) -> int: ...

    def get_source_state(self, source_id: str) -> SourceState: ...

    def mark_source_runtime(
        self,
        source_id: str,
        status: str,
        now: int,
        error: BaseException | str | None = None,
    ) -> None: ...

    def sync_source_runtime(
        self,
        sources: list[tuple[str, str, bool, int]],
        active_source_ids: set[str],
        *,
        config_revision: int | None,
        now: int,
    ) -> None: ...

    def register_engine(
        self,
        instance_id: str,
        *,
        started_at: int,
        applied_revision: int | None,
        code_version: str,
        configured_sources: int,
        active_sources: int,
    ) -> None: ...

    def heartbeat_engine(self, instance_id: str, now: int, *, state: str = "running") -> bool: ...
    def stop_engine(self, instance_id: str, now: int, *, error: str | None = None) -> None: ...
    def last_heartbeat(self) -> int | None: ...
    def report_gap(self, last_heartbeat: int | None, now: int, topic: str) -> bool: ...
    def record_loops(
        self, instance_id: str, loops: Sequence[Mapping[str, Any]], polls: Mapping[str, int], now: int
    ) -> None: ...

    def list_source_quality(
        self, *, source_ids: Sequence[str] | None = None, now: int | None = None
    ) -> list[dict[str, Any]]: ...

    def record_source_success(
        self,
        source_id: str,
        result: FeedFetchResult,
        rules: RuleSet,
        now: int,
        default_topic: str,
        duration_ms: int | None = None,
    ) -> IngestReport: ...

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
    ) -> bool: ...

    def claim_content_fetch(
        self, now: int, lease_seconds: int = 60
    ) -> ContentFetchWorkItem | None: ...

    def complete_content_fetch(
        self, item: ContentFetchWorkItem, document: ContentDocumentDraft, now: int
    ) -> bool: ...

    def fail_content_fetch(
        self,
        item: ContentFetchWorkItem,
        error: BaseException | str,
        now: int,
        next_attempt_at: int,
        *,
        retryable: bool,
        failure_kind: str,
        max_attempts: int = 5,
    ) -> str | None: ...

    def enqueue_due_reminders(
        self, now: int, topic: str, limit: int = 100, click_base_url: str = ""
    ) -> int: ...
    def claim_due_alert(self, now: int, lease_seconds: int) -> OutboxMessage | None: ...
    def mark_delivered(self, alert_id: int, now: int) -> None: ...
    def cleanup(
        self,
        cutoff: int,
        *,
        incident_cutoff: int | None = None,
        audit_cutoff: int | None = None,
        dead_cutoff: int | None = None,
    ) -> tuple[int, int]: ...
    def mark_delivery_failure(
        self,
        alert_id: int,
        now: int,
        next_attempt_at: int,
        error: BaseException | str,
        *,
        retryable: bool,
        failure_kind: str,
        max_attempts: int,
        max_age_seconds: int,
    ) -> str: ...

    def get_active_config_revision(self) -> dict[str, Any] | None: ...
    def claim_admin_job(self, kind: str, now: int) -> dict[str, Any] | None: ...
    def finish_admin_job(
        self,
        job_id: str,
        now: int,
        *,
        result: Mapping[str, Any] | None = None,
        error: BaseException | str | None = None,
    ) -> bool: ...


@runtime_checkable
class ManagedConfigRepository(Protocol):
    """Persistence port for immutable desired-configuration revisions."""

    def get_active_config_revision(self) -> dict[str, Any] | None: ...
    def get_config_revision(self, revision: int) -> dict[str, Any] | None: ...
    def record_config_revision(
        self,
        revision: int,
        payload: Mapping[str, Any],
        actor: str = "admin",
        reason: str = "configuration update",
        active: bool = True,
        *,
        only_if_empty: bool = False,
    ) -> int: ...
    def save_managed_config(
        self,
        payload: Mapping[str, Any],
        actor: str,
        reason: str,
        *,
        expected_revision: int | None = None,
    ) -> int: ...


@runtime_checkable
class PromptRepository(Protocol):
    """Versioned prompt storage kept behind the persistence boundary."""

    def get_prompt(self, prompt_id: str, version: int | None = None) -> dict[str, Any] | None: ...

    def list_prompts(self, prompt_id: str | None = None) -> list[dict[str, Any]]: ...

    def save_prompt(
        self,
        prompt_id: str,
        version: int,
        system_text: str,
        actor: str,
        now: int,
        *,
        active: bool = True,
    ) -> None: ...


@runtime_checkable
class ControlPlaneRepository(
    NotificationAdministrationRepository,
    ManagedConfigRepository, PromptRepository, DigestReaderRepository,
    EventPageRepository, DigestRunRepository,
    EventRepository, EventEvidenceRepository, EventWorkspaceRepository, SourceHealthRepository,
    WeatherStore, ContentAdministrationRepository,
    EventFactAdministrationRepository, EventFactCorrectionRepository, EventQualityRepository, Protocol
):
    """Narrow persistence port used by the local administration API."""

    @property
    def attention(self) -> Any: ...
    @property
    def ai(self) -> Any: ...
    @property
    def social(self) -> Any: ...

    def status(self) -> dict[str, Any]: ...
    def metrics_prometheus(self) -> str: ...
    def list_config_revisions(self, limit: int = 50) -> list[dict[str, Any]]: ...
    def list_incidents(
        self, limit: int = 100, status: str | None = None
    ) -> list[dict[str, Any]]: ...
    def get_alert_detail(self, alert_id: int) -> dict[str, Any] | None: ...
    def create_manual_event(
        self,
        event: ManualEventSpec,
        actor: str,
        now: int,
        topic: str,
    ) -> dict[str, Any]: ...
    def get_reminder(self, reminder_id: str) -> dict[str, Any] | None: ...
    def list_reminders(self, limit: int = 500) -> list[dict[str, Any]]: ...
    def upsert_reminder(
        self, reminder: ReminderSpec, actor: str, now: int
    ) -> dict[str, Any]: ...
    def set_reminder_enabled(
        self, reminder_id: str, enabled: bool, actor: str, now: int
    ) -> dict[str, Any]: ...
    def delete_reminder(self, reminder_id: str, actor: str, now: int) -> bool: ...
    def create_admin_job(
        self,
        kind: str,
        request: Mapping[str, Any],
        actor: str,
        now: int,
        *,
        ttl_seconds: int = 900,
    ) -> dict[str, Any]: ...
    def get_admin_job(self, job_id: str) -> dict[str, Any] | None: ...
    def cancel_admin_job(self, job_id: str, now: int) -> bool: ...
    def list_alerts(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]: ...
    def get_alert(self, alert_id: int) -> dict[str, Any] | None: ...
    def retry_alert(self, alert_id: int, now: int) -> bool: ...
    def cancel_alert(self, alert_id: int, now: int) -> bool: ...
    def discard_alert(self, alert_id: int) -> bool: ...
    def list_source_quality(
        self, *, source_ids: Sequence[str] | None = None, now: int | None = None
    ) -> list[dict[str, Any]]: ...
    def record_source_quality_feedback(
        self,
        source_id: str,
        signal: int,
        reason: str,
        actor: str,
        now: int,
        observation_id: int | None = None,
    ) -> int: ...
    def set_source_quality_override(
        self, source_id: str, weight: float, reason: str, actor: str, now: int
    ) -> None: ...
    def clear_source_quality_override(self, source_id: str, actor: str, now: int) -> bool: ...
    def list_source_quality_audit(self, source_id: str, limit: int = 100) -> list[dict[str, Any]]: ...
    def get_admin_user_for_auth(self, username: str) -> dict[str, Any] | None: ...
    def list_admin_users(self) -> list[dict[str, Any]]: ...
    def create_admin_user(
        self, username: str, display_name: str, password_hash: str, role: str,
        actor: str, now: int,
    ) -> dict[str, Any]: ...
    def update_admin_user(
        self, user_id: int, display_name: str, role: str, enabled: bool,
        actor: str, now: int,
    ) -> dict[str, Any]: ...
    def set_admin_user_password(
        self, user_id: int, password_hash: str, actor: str, now: int
    ) -> bool: ...
    def revoke_admin_user_sessions(self, user_id: int, actor: str, now: int) -> int: ...
    def admin_login_blocked_until(self, subject_hash: str, now: int) -> int: ...
    def record_admin_login_attempt(self, subject_hash: str, success: bool, now: int) -> int: ...
    def create_admin_session(
        self, session_hash: str, csrf_hash: str, user_id: int, now: int, expires_at: int
    ) -> None: ...
    def resolve_admin_session(self, session_hash: str, now: int) -> dict[str, Any] | None: ...
    def revoke_admin_session(self, session_hash: str, now: int) -> bool: ...
    def list_admin_auth_audit(self, limit: int = 100) -> list[dict[str, Any]]: ...
