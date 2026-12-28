from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import secrets
import time
import urllib.parse
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import __version__
from .ai_gateway import GATEWAY_SCOPE
from .ai_models import (
    DEFAULT_CHAINS, LATEST_PREFIX, TASK_DIGEST, TASKS, AiSettings, digest_chain, latest_in_family, model_family, resolve_chain,
)
from .attention import AttentionSettings
from .auth import AdminAuth, AuthContext, AuthError, LoginBlockedError
from .config import AdminConfig, ConfigError, _parse_analysis, _parse_digest, _parse_rule, _parse_source
from .coverage_model import MODEL_KIND, CoverageModel
from .digest import DigestDocument
from .digest_selection import is_technology
from .events import EventListItem, EventWorkspaceConflict, event_lifecycle
from .event_review import event_match_evidence, event_quality
from .manual_events import ManualEventError, parse_manual_event
from .news_catalog import NEWS_SOURCE_CATALOG
from .notifications import (
    NotificationRoutingService, parse_notification_policy, validate_notification_topics,
)
from .open_meteo import OpenMeteoProvider, WeatherProviderError
from .persistence import ControlPlaneRepository, ManagedConfigRepository, RevisionConflictError
from .places import PlaceLookupError, PlaceLookupLimited, PlaceProvider, PlaceResolutionService
from .providers import DEFAULT_PROVIDER_REGISTRY, ProviderRegistry
from .qweather import QWeatherError, QWeatherProvider
from .reminders import ReminderError, parse_reminder
from .social_topics import DIGEST_MIN_VALUE, present_topic
from .sqlite_ai import AiSettingsConflict
from .sqlite_attention import AttentionConflict
from .util import sanitize_error


LOGGER = logging.getLogger("argus.admin")


class AdminError(ValueError):
    pass


def _place_provider() -> PlaceProvider | None:
    try:
        return QWeatherProvider.from_environment()
    except (QWeatherError, OSError, ValueError, TypeError) as exc:
        raise PlaceLookupError("place provider is unavailable") from exc


_SENSITIVE_KEY = re.compile(r"(?:^|_)(?:token|password|secret|key|api_?key|apikey)(?:$|_)")


def _is_sensitive_key(value: object) -> bool:
    name = str(value).lower()
    return not name.endswith("_env") and _SENSITIVE_KEY.search(name) is not None


def _reject_secret_values(value: Any, location: str = "config") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _is_sensitive_key(key):
                raise AdminError(f"{location}.{key} must reference an *_env variable, not a secret")
            _reject_secret_values(item, f"{location}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_secret_values(item, f"{location}[{index}]")


def _public(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _public(item)
            for key, item in value.items()
            if not _is_sensitive_key(key)
        }
    if isinstance(value, (list, tuple)):
        return [_public(item) for item in value]
    return value


class ManagedConfigStore:
    def __init__(
        self,
        path: Path,
        base_source_ids: set[str] | None = None,
        base_rule_ids: set[str] | None = None,
        database: ManagedConfigRepository | None = None,
        provider_registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
        notification_topics: tuple[str, ...] | None = None,
    ) -> None:
        self.path = path
        self.base_source_ids = base_source_ids or set()
        self.base_rule_ids = base_rule_ids or set()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.database = database
        self.provider_registry = provider_registry
        self.notification_topics = notification_topics
        self.history_path = self.path.with_name(self.path.name + ".revisions")
        self.history_path.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.history_path, 0o700)
        except OSError:
            pass

        self._bootstrap_database()

    def _read_file_envelope(self) -> Mapping[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AdminError(f"cannot read managed configuration: {exc}") from exc
        if not isinstance(data, Mapping):
            raise AdminError("managed configuration must be an object")
        return data

    def _bootstrap_database(self) -> None:
        if self.database is None or self.database.get_active_config_revision() is not None:
            return
        envelope = self._read_file_envelope()
        if envelope is None:
            return
        payload = {
            "sources": list(envelope.get("sources", [])),
            "rules": list(envelope.get("rules", [])),
        }
        if isinstance(envelope.get("analysis"), Mapping):
            payload["analysis"] = dict(envelope["analysis"])
        if isinstance(envelope.get("digest"), Mapping):
            payload["digest"] = dict(envelope["digest"])
        if "notifications" in envelope:
            payload["notifications"] = envelope["notifications"]
        self.validate(payload)
        revision = max(1, int(envelope.get("revision", 1)))
        self.database.record_config_revision(
            revision,
            payload,
            str(envelope.get("updated_by", "migration")),
            "import legacy managed configuration",
            only_if_empty=True,
        )

    def _materialize(
        self,
        data: Mapping[str, Any],
        revision: int,
        actor: str,
        reason: str,
    ) -> None:
        if self.database is not None:
            return
        envelope = {
            "format_version": 2,
            "revision": revision,
            "updated_at": int(time.time()),
            "updated_by": actor[:128],
            "reason": reason[:512],
            "sources": list(data["sources"]),
            "rules": list(data["rules"]),
        }
        if isinstance(data.get("analysis"), Mapping):
            envelope["analysis"] = dict(data["analysis"])
        if isinstance(data.get("digest"), Mapping):
            envelope["digest"] = dict(data["digest"])
        if "notifications" in data:
            envelope["notifications"] = data["notifications"]
        payload = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(payload, encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)
        snapshot = self.history_path / f"{revision:08d}.json"
        snapshot.write_text(payload, encoding="utf-8")
        os.chmod(snapshot, 0o600)
    def read(self) -> dict[str, Any]:
        if self.database is not None:
            active = self.database.get_active_config_revision()
            data = active.get("payload", {}) if active is not None else {}
        else:
            data = self._read_file_envelope() or {}
        result: dict[str, Any] = {
            "sources": list(data.get("sources", [])) if isinstance(data.get("sources", []), list) else [],
            "rules": list(data.get("rules", [])) if isinstance(data.get("rules", []), list) else [],
        }
        if isinstance(data.get("analysis"), Mapping):
            result["analysis"] = _public(dict(data["analysis"]))
        if isinstance(data.get("digest"), Mapping):
            result["digest"] = _public(dict(data["digest"]))
        if "notifications" in data:
            result["notifications"] = _public(data["notifications"])
        return result

    def metadata(self) -> dict[str, Any]:
        if self.database is not None:
            active = self.database.get_active_config_revision()
            if active is None:
                return {"revision": 0, "updated_at": None, "updated_by": None, "reason": None}
            return {
                "revision": int(active["revision"]),
                "updated_at": active.get("created_at"),
                "updated_by": active.get("actor"),
                "reason": active.get("reason"),
            }
        data = self._read_file_envelope()
        if data is None:
            return {"revision": 0, "updated_at": None, "updated_by": None, "reason": None}
        return {
            "revision": int(data.get("revision", 0)),
            "updated_at": data.get("updated_at"),
            "updated_by": data.get("updated_by"),
            "reason": data.get("reason"),
        }

    @property
    def revision(self) -> int:
        return int(self.metadata()["revision"])

    def validate(self, data: Mapping[str, Any]) -> dict[str, Any]:
        _reject_secret_values(data)
        sources = data.get("sources", [])
        rules = data.get("rules", [])
        if not isinstance(sources, list) or not isinstance(rules, list):
            raise AdminError("managed configuration sources and rules must be arrays")
        if "analysis" in data:
            try:
                _parse_analysis(data["analysis"])
            except (ConfigError, TypeError) as exc:
                raise AdminError(str(exc)) from exc
        if "digest" in data:
            try:
                _parse_digest(data["digest"])
            except (ConfigError, TypeError) as exc:
                raise AdminError(str(exc)) from exc
        parsed_sources = tuple(
            _parse_source(item, index, provider_registry=self.provider_registry)
            for index, item in enumerate(sources)
        )
        parsed_rules = tuple(_parse_rule(item, index) for index, item in enumerate(rules))
        if self.notification_topics is not None and any(
            rule.topic is not None and rule.topic not in self.notification_topics for rule in parsed_rules
        ):
            raise AdminError("rule topic is not provisioned for this publisher")
        if "notifications" in data:
            try:
                policy = parse_notification_policy(data["notifications"])
                if self.notification_topics is not None:
                    validate_notification_topics(policy, self.notification_topics)
            except ValueError as exc:
                raise AdminError(str(exc)) from exc
        source_ids = self.base_source_ids | {source.id for source in parsed_sources}
        rule_ids = self.base_rule_ids | {rule.id for rule in parsed_rules}
        if len(source_ids) != len(self.base_source_ids) + len(parsed_sources):
            raise AdminError("managed source IDs duplicate a base source or each other")
        if len(rule_ids) != len(self.base_rule_ids) + len(parsed_rules):
            raise AdminError("managed rule IDs duplicate a base rule or each other")
        unknown = sorted({source_id for rule in parsed_rules for source_id in rule.source_ids} - source_ids)
        if unknown:
            raise AdminError(f"rule references unknown sources: {', '.join(unknown)}")
        return {"sources": len(parsed_sources), "rules": len(parsed_rules), "source_ids": sorted(source_ids), "rule_ids": sorted(rule_ids)}

    def _snapshot(self) -> tuple[dict[str, Any], int]:
        if self.database is not None:
            active = self.database.get_active_config_revision()
            payload = active["payload"] if active is not None else {}
            revision = int(active["revision"]) if active is not None else 0
        else:
            payload = self._read_file_envelope() or {}
            revision = int(payload.get("revision", 0))
        result: dict[str, Any] = {
            "sources": list(payload.get("sources", [])),
            "rules": list(payload.get("rules", [])),
        }
        if isinstance(payload.get("analysis"), Mapping):
            result["analysis"] = dict(payload["analysis"])
        if isinstance(payload.get("digest"), Mapping):
            result["digest"] = dict(payload["digest"])
        if "notifications" in payload:
            result["notifications"] = payload["notifications"]
        return result, revision

    def set_notifications(
        self, value: Mapping[str, Any], actor: str = "admin", *, expected_revision: int,
    ) -> int:
        current, _ = self._snapshot()
        current["notifications"] = dict(value)
        return self.write(current, actor, "notification routing update", expected_revision=expected_revision)

    def write(
        self,
        data: Mapping[str, Any],
        actor: str = "admin",
        reason: str = "configuration update",
        *,
        expected_revision: int | None = None,
    ) -> int:
        self.validate(data)
        current_revision = self.revision
        expected = current_revision if expected_revision is None else expected_revision
        if self.database is not None:
            revision = self.database.save_managed_config(
                data, actor, reason, expected_revision=expected
            )
        else:
            if expected != current_revision:
                raise RevisionConflictError(
                    f"configuration changed: expected revision {expected}, current revision {current_revision}"
                )
            revision = current_revision + 1
        try:
            self._materialize(data, revision, actor, reason)
        except OSError as exc:
            LOGGER.warning("managed_config_materialize_failed revision=%d error=%s", revision, exc)
        return revision

    def set_analysis(
        self,
        value: Mapping[str, Any],
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> int:
        """Replace only the analysis policy without overwriting sources or rules."""
        _reject_secret_values(value, "analysis")
        try:
            _parse_analysis(value)
        except (ConfigError, TypeError) as exc:
            raise AdminError(str(exc)) from exc
        current, revision = self._snapshot()
        current["analysis"] = dict(value)
        return self.write(
            current,
            actor,
            "analysis policy update",
            expected_revision=revision if expected_revision is None else expected_revision,
        )

    def set_digest(
        self,
        value: Mapping[str, Any],
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> int:
        _reject_secret_values(value, "digest")
        try:
            _parse_digest(value)
        except (ConfigError, TypeError) as exc:
            raise AdminError(str(exc)) from exc
        current, revision = self._snapshot()
        current["digest"] = dict(value)
        return self.write(
            current,
            actor,
            "digest policy update",
            expected_revision=revision if expected_revision is None else expected_revision,
        )

    def upsert(
        self,
        kind: str,
        value: Mapping[str, Any],
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        _reject_secret_values(value)
        index = "sources" if kind == "source" else "rules"
        parsed = (
            _parse_source(value, 0, provider_registry=self.provider_registry)
            if kind == "source"
            else _parse_rule(value, 0)
        )
        reserved = self.base_source_ids if kind == "source" else self.base_rule_ids
        if parsed.id in reserved:
            raise AdminError(f"{parsed.id} is defined in the base configuration and cannot be overwritten here")
        item = dict(value)
        item["id"] = parsed.id
        data, base_revision = self._snapshot()
        if kind == "rule":
            known_sources = self.base_source_ids | {
                str(row.get("id")) for row in data["sources"] if isinstance(row, Mapping)
            }
            unknown = sorted(set(parsed.source_ids) - known_sources)
            if unknown:
                raise AdminError(f"rule references unknown sources: {', '.join(unknown)}")
        rows = [row for row in data[index] if isinstance(row, Mapping) and row.get("id") != parsed.id]
        rows.append(item)
        data[index] = rows
        self.write(
            data,
            actor=actor,
            reason=f"upsert {kind} {parsed.id}",
            expected_revision=(base_revision if expected_revision is None else expected_revision),
        )
        return item

    def upsert_bundle(
        self,
        source_value: Mapping[str, Any],
        rule_value: Mapping[str, Any] | None = None,
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None, int]:
        """Save a source and its optional notification rule in one revision."""
        _reject_secret_values(source_value, "source")
        parsed_source = _parse_source(
            source_value, 0, provider_registry=self.provider_registry
        )
        if parsed_source.id in self.base_source_ids:
            raise AdminError(
                f"{parsed_source.id} is defined in the base configuration and cannot be overwritten here"
            )
        source = dict(source_value)
        source["id"] = parsed_source.id
        data, base_revision = self._snapshot()
        data["sources"] = [
            row
            for row in data["sources"]
            if isinstance(row, Mapping) and row.get("id") != parsed_source.id
        ] + [source]

        rule: dict[str, Any] | None = None
        if rule_value is not None:
            _reject_secret_values(rule_value, "rule")
            parsed_rule = _parse_rule(rule_value, 0)
            if parsed_rule.id in self.base_rule_ids:
                raise AdminError(
                    f"{parsed_rule.id} is defined in the base configuration and cannot be overwritten here"
                )
            if parsed_source.id not in parsed_rule.source_ids:
                raise AdminError("bundle rule must reference the saved source")
            rule = dict(rule_value)
            rule["id"] = parsed_rule.id
            data["rules"] = [
                row
                for row in data["rules"]
                if isinstance(row, Mapping) and row.get("id") != parsed_rule.id
            ] + [rule]

        revision = self.write(
            data,
            actor=actor,
            reason=f"upsert source bundle {parsed_source.id}",
            expected_revision=(base_revision if expected_revision is None else expected_revision),
        )
        return source, rule, revision

    def delete_bundle(
        self,
        identifier: str,
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> tuple[bool, list[str], int]:
        """Delete a managed source and every managed rule that references it."""
        data, base_revision = self._snapshot()
        existing = [
            row
            for row in data["sources"]
            if isinstance(row, Mapping) and row.get("id") == identifier
        ]
        if not existing:
            return False, [], self.revision
        removed_rules = [
            str(row.get("id"))
            for row in data["rules"]
            if isinstance(row, Mapping) and identifier in row.get("source_ids", [])
        ]
        data["sources"] = [
            row
            for row in data["sources"]
            if not (isinstance(row, Mapping) and row.get("id") == identifier)
        ]
        data["rules"] = [
            row
            for row in data["rules"]
            if not (isinstance(row, Mapping) and identifier in row.get("source_ids", []))
        ]
        revision = self.write(
            data,
            actor=actor,
            reason=f"delete source bundle {identifier}",
            expected_revision=(base_revision if expected_revision is None else expected_revision),
        )
        return True, removed_rules, revision

    def delete(
        self,
        kind: str,
        identifier: str,
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> bool:
        index = "sources" if kind == "source" else "rules"
        data, base_revision = self._snapshot()
        if kind == "source":
            references = [
                str(row.get("id")) for row in data["rules"]
                if isinstance(row, Mapping) and identifier in row.get("source_ids", [])
            ]
            if references:
                raise AdminError(f"source is still referenced by rules: {', '.join(references)}")
        before = len(data[index])
        data[index] = [row for row in data[index] if row.get("id") != identifier]
        if len(data[index]) == before:
            return False
        self.write(
            data,
            actor=actor,
            reason=f"delete {kind} {identifier}",
            expected_revision=(base_revision if expected_revision is None else expected_revision),
        )
        return True

    def read_revision(self, revision: int) -> dict[str, Any]:
        if revision == self.revision:
            return self.read()
        if self.database is not None:
            item = self.database.get_config_revision(revision)
            if item is None:
                raise AdminError(f"configuration revision {revision} does not exist")
            data = item.get("payload", {})
            if not isinstance(data, Mapping):
                raise AdminError("configuration revision payload is invalid")
            result = {"sources": data.get("sources", []), "rules": data.get("rules", [])}
            for section in ("analysis", "digest", "notifications"):
                if section in data:
                    result[section] = data[section]
            self.validate(result)
            return result
        snapshot = self.history_path / f"{int(revision):08d}.json"
        if not snapshot.exists():
            raise AdminError(f"configuration revision {revision} does not exist")
        try:
            data = json.loads(snapshot.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AdminError(f"cannot read configuration revision: {exc}") from exc
        if not isinstance(data, Mapping):
            raise AdminError("configuration revision must be an object")
        result = {"sources": data.get("sources", []), "rules": data.get("rules", [])}
        for section in ("analysis", "digest", "notifications"):
            if section in data:
                result[section] = data[section]
        self.validate(result)
        return result

    def rollback(
        self,
        revision: int,
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> int:
        base_revision = self.revision
        data = self.read_revision(revision)
        return self.write(
            data,
            actor=actor,
            reason=f"rollback to revision {revision}",
            expected_revision=(base_revision if expected_revision is None else expected_revision),
        )


_WEB_ROOT = Path(__file__).with_name("admin_web")
_STATIC_CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}


def _static_file(request_path: str) -> Path | None:
    path = urllib.parse.urlsplit(request_path).path
    is_spa_route = any(
        path == root or path.startswith(f"{root}/")
        for root in ("/digests", "/events", "/daily-events")
    )
    relative = (
        "index.html" if path in {"/", "/index.html"} or is_spa_route else path.lstrip("/")
    )
    if relative == "favicon.ico":
        relative = "favicon.svg"
    if not relative or relative.startswith("."):
        return None
    candidate = (_WEB_ROOT / relative).resolve()
    try:
        candidate.relative_to(_WEB_ROOT.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _digest_payload(digest: DigestDocument, *, details: bool) -> dict[str, Any]:
    """Build the stable HTTP representation without exposing persistence details."""
    payload: dict[str, Any] = {
        "digest_key": digest.digest_key,
        "version": digest.version,
        "period_start": digest.period_start,
        "period_end": digest.period_end,
        "timezone": digest.timezone,
        "title": digest.title,
        "summary": digest.summary,
        "generation_kind": digest.generation_kind,
        "status": digest.status,
        "created_at": digest.created_at,
        "published_at": digest.published_at,
        "item_count": len(digest.items),
        "source_count": len(digest.coverage),
        "social_count": len(digest.social),
        "web_path": f"/digests/{urllib.parse.quote(digest.digest_key, safe='')}",
    }
    if not details:
        return payload
    payload["social"] = [item.to_payload() for item in digest.social]
    items: list[dict[str, Any]] = []
    for item in digest.items:
        item_payload: dict[str, Any] = {
            "cluster_key": item.cluster_key,
            "title": item.title,
            "summary": item.summary,
            "score": item.score,
            "importance": item.importance,
            "urgency": item.urgency,
            "relevance": item.relevance,
            "confidence": item.confidence,
            "published_at": item.published_at,
            "regions": list(item.regions),
            "topics": list(item.topics),
            "source_ids": list(item.source_ids),
            "observation_ids": list(item.observation_ids),
            "links": list(item.links),
            "source_tiers": list(item.source_tiers),
            "handling": item.handling,
            "section": "technology" if is_technology(item) else "news",
            "facts": asdict(item.facts) if item.facts is not None else None,
        }
        # Event-centric projections are optional during the migration. Keep the
        # legacy item shape stable while exposing nested reports when present.
        event_id = getattr(item, "event_id", None)
        event_key = getattr(item, "event_key", None)
        reports = getattr(item, "reports", None)
        if event_id:
            item_payload["event_id"] = str(event_id)
        if event_key:
            item_payload["event_key"] = str(event_key)
        if reports:
            serialized_reports: list[dict[str, Any]] = []
            for report in reports:
                if isinstance(report, Mapping):
                    serialized_reports.append(dict(report))
                    continue
                serialized_reports.append(
                    {
                        key: value
                        for key in (
                            "report_id",
                            "observation_id",
                            "source_id",
                            "publisher",
                            "source_tier",
                            "relation",
                            "match_score",
                            "is_representative",
                            "published_at",
                            "title",
                            "summary",
                            "url",
                            "score",
                            "contradicts",
                        )
                        if (value := getattr(report, key, None)) is not None
                    }
                )
            if serialized_reports:
                item_payload["reports"] = serialized_reports
        items.append(item_payload)
    payload["items"] = items
    payload["coverage"] = [
        {
            "source_id": item.source_id,
            "status": item.status,
            "observation_count": item.observation_count,
            "last_attempt_at": item.last_attempt_at,
            "last_success_at": item.last_success_at,
            "consecutive_failures": item.consecutive_failures,
        }
        for item in digest.coverage
    ]
    return payload


def _news_event_payload(item: EventListItem) -> dict[str, Any]:
    event = item.event
    return {
        "event_key": event.event_key,
        "title": event.title,
        "summary": event.summary,
        "score": event.score,
        "importance": event.importance,
        "urgency": event.urgency,
        "relevance": event.relevance,
        "confidence": event.confidence,
        "first_seen_at": event.first_seen_at,
        "last_seen_at": event.last_seen_at,
        "regions": list(event.regions),
        "topics": list(event.topics),
        "status": event_lifecycle(event.last_seen_at, int(time.time())),
        "independent_source_count": event.independent_source_count,
        "report_count": item.report_count,
        "reports_truncated": item.reports_truncated,
        "handling": item.handling,
        "reports": [
            {
                "report_id": report.report_id,
                "observation_id": report.observation_id,
                "source_id": report.source_id,
                "publisher": report.publisher,
                "source_tier": report.source_tier,
                "relation": report.relation,
                "match_score": report.match_score,
                "is_representative": report.is_representative,
                "published_at": report.published_at,
                "title": report.title,
                "summary": report.summary,
                "url": report.url,
            }
            for report in item.reports
        ],
    }


def _social_payload(database: ControlPlaneRepository, *, hours: int, now: int) -> dict[str, Any]:
    """Accepted hot topics with where and how long they were seen."""
    store = database.social
    topics = [item for item in store.list_topics(since=now - hours * 3600, limit=200) if (item.value or 0) >= DIGEST_MIN_VALUE]
    return {
        "window_hours": hours, "server_time": now, "totals": store.totals(since=now - hours * 3600),
        "topics": [{
            **present_topic(item).to_payload(), "original": item.title, "detail": item.detail, "last_seen_at": item.last_seen_at,
            "reviewed": item.judged_by is not None,
            "boards": [{"name": board.board, "rank": board.best_rank, "last_rank": board.last_rank, "url": board.url, "last_seen_at": board.last_seen_at}
                       for board in sorted(item.boards, key=lambda board: board.best_rank)],
        } for item in topics],
    }


def _ai_payload(database: ControlPlaneRepository, *, summary_chain: Sequence[str], now: int) -> dict[str, Any]:
    """Model choice, what the gateway offers, health and recent use."""
    store = database.ai
    settings, revision = store.load_settings()
    catalogue = store.list_catalogue()
    available = store.available_models()
    defaults = {**DEFAULT_CHAINS, TASK_DIGEST: tuple(summary_chain)}
    families = sorted({parsed[0] for item in available if (parsed := model_family(item)) is not None})
    return {
        "settings": settings.to_payload(), "revision": revision, "models": catalogue,
        "catalogue_at": store.catalogue_time(), "server_time": now,
        "families": [{"value": f"{LATEST_PREFIX}{family}", "family": family, "current": latest_in_family(family, available)}
                     for family in families],
        "tasks": {task: {
            "default": list(defaults[task]),
            "resolved": list(resolve_chain(settings.models.get(task) or defaults[task], available)
                             or resolve_chain(defaults[task], available)),
        } for task in TASKS},
        "gateway": store.health_details(GATEWAY_SCOPE),
        "usage": store.usage(since=now - 30 * 86400),
        "links": store.link_totals(since=now - 7 * 86400),
        "waiting_review": len(database.attention.list_events_needing_review(since=now - 86400, limit=200)),
    }


def _attention_payload(database: ControlPlaneRepository, *, hours: int, now: int) -> dict[str, Any]:
    """Settings, recent decisions and model use for the attention page."""
    store = database.attention
    settings, revision = store.load_settings()
    model = store.get_news_model(MODEL_KIND)
    learned: dict[str, Any] | None = None
    if model is not None:
        try:
            parsed = CoverageModel.from_json(model[0])
            ranked = sorted(parsed.weights.items(), key=lambda item: -item[1])
            learned = {"trained_at": model[1], "examples": parsed.examples, "vocabulary": len(parsed.weights),
                       "rising": [token for token, _ in ranked if token.isalpha()][:16]}
        except (ValueError, KeyError, TypeError):
            learned = None
    return {
        "settings": settings.to_payload(), "revision": revision, "window_hours": hours,
        "decisions": store.list_decisions(since=now - hours * 3600, limit=80),
        "totals": store.decision_totals(since=now - hours * 3600),
        "feedback": store.feedback_summary(since=now - 90 * 86400),
        "learned": learned, "unassessed": store.unassessed_count(),
    }


def make_handler(
    store: ManagedConfigStore,
    database: ControlPlaneRepository,
    auth_token: str | None,
    *,
    heartbeat_timeout_seconds: int = 90,
    provider_registry: ProviderRegistry | None = None,
    notification_topic: str = "eos-news",
    notification_routing: NotificationRoutingService | None = None,
    notification_base_url: str = "",
):
    registry = provider_registry or store.provider_registry
    authenticator = AdminAuth(database, auth_token)
    place_resolver = PlaceResolutionService(_place_provider, OpenMeteoProvider().resolve_timezone)
    class Handler(BaseHTTPRequestHandler):
        server_version = f"ArgusAdmin/{__version__}"

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(15.0)
            self.request_id = secrets.token_hex(8)


        def log_message(self, format: str, *args: object) -> None:
            LOGGER.info(
                "admin_http request_id=%s remote=%s message=%s",
                self.request_id,
                self.client_address[0],
                sanitize_error(format % args),
            )

        def _authenticate(self) -> AuthContext | None:
            direct_loopback = (
                self.client_address[0] in {"127.0.0.1", "::1"}
                and not self.headers.get("X-Real-IP")
            )
            context = authenticator.authenticate(
                self.headers,
                now=int(time.time()),
                allow_emergency=direct_loopback,
            )
            self.auth_context = context
            return context

        def _authorized(self, permission: str = "read") -> bool:
            context = getattr(self, "auth_context", None) or self._authenticate()
            return bool(context and context.allows(permission))

        def _actor(self) -> str:
            context = getattr(self, "auth_context", None)
            return context.username if context is not None else "anonymous"

        def _same_origin(self) -> bool:
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "").strip().lower()
            if not origin or not host:
                return False
            parsed = urllib.parse.urlsplit(origin)
            forwarded = self.headers.get("X-Forwarded-Proto", "").split(",", 1)[0].strip()
            scheme = forwarded if forwarded in {"http", "https"} else "http"
            return bool(
                parsed.scheme == scheme
                and parsed.netloc.lower() == host
                and not parsed.username
                and not parsed.password
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
            )

        @staticmethod
        def _write_permission(path: str) -> str:
            if path == "/api/auth/logout":
                return "read"
            if path.startswith("/api/users"):
                return "users:manage"
            if path.startswith("/api/reminders"):
                return "reminders:write"
            if path == "/api/events":
                return "events:write"
            if path.startswith("/api/news-events/"):
                return "read" if path.endswith("/preference") or not path.endswith(("/digest-choice", "/repair/preview", "/repair/apply", "/quality-label")) else "events:write"
            if path.startswith("/api/source-quality"):
                return "quality:write"
            if path.startswith(("/api/outbox", "/api/jobs", "/api/digest-runs", "/api/content-jobs")):
                return "operations:write"
            if path.startswith("/api/event-facts"):
                return "events:write"
            if path.startswith(("/api/weather/providers", "/api/attention", "/api/ai")):
                return "settings:write"
            if path.startswith(("/api/sources", "/api/source-bundles", "/api/rules", "/api/test-source")):
                return "sources:write"
            return "settings:write"

        def _body(self) -> Mapping[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 256 * 1024:
                raise AdminError("request body size is invalid")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, Mapping):
                raise AdminError("request body must be an object")
            return data

        def _expected_revision(self) -> int | None:
            value = self.headers.get("If-Match")
            if value is None:
                return None
            normalized = value.strip().strip('"')
            if not normalized.isdigit():
                raise AdminError("If-Match must contain a configuration revision")
            return int(normalized)

        def _json(
            self, status: int, payload: Any, *, headers: tuple[tuple[str, str], ...] = ()
        ) -> None:
            encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Request-ID", self.request_id)
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)

        def _static(self, path: Path) -> None:
            encoded = path.read_bytes()
            content_type = _STATIC_CONTENT_TYPES.get(path.suffix.lower())
            if content_type is None:
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header(
                "Cache-Control",
                "no-store" if path.name == "index.html" else "public, max-age=31536000, immutable",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("X-Request-ID", self.request_id)
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; "
                "img-src 'self' data: https://tile.openstreetmap.org; "
                "font-src 'self'; form-action 'self'; frame-ancestors 'none'; "
                "base-uri 'none'; manifest-src 'self'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)

        def _health(self) -> dict[str, Any]:
            status = database.status()
            engine = status.get("engine") or {}
            desired_revision = store.revision
            applied_revision = engine.get("applied_revision")
            heartbeat_age = engine.get("heartbeat_age_seconds")
            engine_online = (
                engine.get("state") in {"running", "degraded"}
                and isinstance(heartbeat_age, int)
                and heartbeat_age <= heartbeat_timeout_seconds
            )
            revision_applied = (
                (desired_revision == 0 and applied_revision is None)
                or applied_revision == desired_revision
            )
            stale_sources = [
                str(source["source_id"])
                for source in status.get("sources", [])
                if source.get("configured_enabled")
                and (
                    source.get("runtime_status") not in {"active", "degraded"}
                    or int(time.time()) - max(
                        int(source.get("last_attempt_at") or 0),
                        int(source.get("registered_at") or 0),
                    ) > max(90, int(source.get("expected_interval_seconds") or 60) * 3)
                )
            ]
            return {
                "ok": bool(engine_online and revision_applied and not stale_sources),
                "engine_online": engine_online,
                "desired_revision": desired_revision,
                "applied_revision": applied_revision,
                "config_pending": not revision_applied,
                "heartbeat_age_seconds": heartbeat_age,
                "stale_sources": stale_sources,
                "status": status,
            }

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            static = _static_file(self.path)
            if static is not None:
                self._static(static)
                return
            request = urllib.parse.urlsplit(self.path)
            path = request.path
            required = "users:manage" if path.startswith("/api/users") else "read"
            if path == "/api/weather/place-resolution":
                required = "settings:write"
            if not self._authorized(required):
                status = HTTPStatus.FORBIDDEN if getattr(self, "auth_context", None) else HTTPStatus.UNAUTHORIZED
                self._json(status, {"error": "forbidden", "code": "forbidden"})
                return
            query = urllib.parse.parse_qs(request.query)
            if path == "/api/auth/session":
                assert self.auth_context is not None
                self._json(HTTPStatus.OK, {"user": self.auth_context.public()})
                return
            if path == "/api/users":
                self._json(HTTPStatus.OK, {"users": database.list_admin_users()})
                return
            if path == "/api/users/audit":
                self._json(HTTPStatus.OK, {"audit": database.list_admin_auth_audit()})
                return
            if path == "/api/config":
                status = database.status()
                for name in ("engine", "runtime"):
                    if status.get(name) is not None:
                        status[name]["heartbeat_timeout_seconds"] = heartbeat_timeout_seconds
                self._json(HTTPStatus.OK, {
                    "managed": _public(store.read()),
                    "revision": store.metadata(),
                    "status": status,
                })
                return
            if path == "/api/notifications":
                if notification_routing is None:
                    self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "notification routing is not configured"})
                    return
                result = notification_routing.public()
                result["base_url"] = notification_base_url
                result["topics"] = database.notification_topic_status(notification_routing.allowed_topics)
                self._json(HTTPStatus.OK, result)
                return
            if path in {"/api/health", "/health"}:
                health = self._health()
                self._json(HTTPStatus.OK, {"ok": True, "engine": health})
                return
            if path in {"/api/readiness", "/ready"}:
                health = self._health()
                self._json(HTTPStatus.OK if health["ok"] else HTTPStatus.SERVICE_UNAVAILABLE, health)
                return
            if path in {"/api/metrics", "/metrics"}:
                payload = database.metrics_prometheus().encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Request-ID", self.request_id)
                self.end_headers()
                self.wfile.write(payload)
                return
            if path == "/api/providers":
                self._json(HTTPStatus.OK, {"providers": registry.describe()})
                return
            if path == "/api/news-catalog":
                self._json(HTTPStatus.OK, {"sources": NEWS_SOURCE_CATALOG.describe()})
                return
            if path == "/api/prompts":
                self._json(HTTPStatus.OK, {"prompts": _public(database.list_prompts())})
                return
            if path == "/api/source-quality":
                self._json(HTTPStatus.OK, {
                    "profiles": database.list_source_quality(),
                    "logic": {
                        "half_life_days": 90,
                        "min_effective_samples": 30,
                        "min_span_days": 90,
                        "weight_range": [0.70, 1.15],
                        "max_change_per_30_days": 0.05,
                        "scope": "digest_ranking_only",
                    },
                })
                return
            if path.startswith("/api/source-health/"):
                source_id = urllib.parse.unquote(path[len("/api/source-health/"):])
                try:
                    health = database.get_source_health(source_id)
                except ValueError:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid source ID"})
                    return
                if health is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "source not found"})
                else:
                    self._json(HTTPStatus.OK, {"health": health})
                return
            if path.startswith("/api/source-quality/") and path.endswith("/audit"):
                source_id = urllib.parse.unquote(path[len("/api/source-quality/") : -len("/audit")]).strip("/")
                try:
                    audit = database.list_source_quality_audit(source_id)
                except ValueError:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid source ID", "code": "invalid_source_id"})
                    return
                self._json(HTTPStatus.OK, {"source_id": source_id, "audit": audit})
                return
            if path == "/api/social":
                try:
                    hours = int(query.get("hours", ["48"])[0])
                    if not 1 <= hours <= 720:
                        raise ValueError
                except ValueError:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "social window must be between 1 and 720 hours", "code": "invalid_window"})
                    return
                self._json(HTTPStatus.OK, _social_payload(database, hours=hours, now=int(time.time())))
                return
            if path == "/api/ai":
                analysis = store.read().get("analysis", {})
                chain = digest_chain(str(item or "") for item in (analysis.get("api_model"), *analysis.get("api_model_fallbacks", ())))
                self._json(HTTPStatus.OK, _ai_payload(database, summary_chain=chain, now=int(time.time())))
                return
            if path == "/api/attention":
                try:
                    hours = int(query.get("hours", ["48"])[0])
                    if not 1 <= hours <= 720:
                        raise ValueError("attention window must be between 1 and 720 hours")
                    self._json(HTTPStatus.OK, _attention_payload(database, hours=hours, now=int(time.time())))
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_query"})
                return
            if path == "/api/news-events/quality":
                try:
                    hours = int(query.get("hours", ["28"])[0])
                    if not 1 <= hours <= 720:
                        raise ValueError("event window must be between 1 and 720 hours")
                    now = int(time.time())
                    since = max(0, now-hours*3600)
                    labels = database.list_event_quality_labels(since=since, until=now+1)
                    self._json(HTTPStatus.OK, {
                        **event_quality(database, since=since, until=now+1, labels=labels),
                        "labels": labels, "label_window_basis": "review_created_at",
                        "label_sample_limit": 1000, "label_sample_may_be_truncated": len(labels) == 1000,
                    })
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_query"})
                return
            if path.startswith("/api/news-events/"):
                event_key = urllib.parse.unquote(path[len("/api/news-events/"):])
                try:
                    canonical = database.canonical_event_key(event_key)
                    detail = event_match_evidence(database, canonical)
                    self._json(HTTPStatus.OK, {**detail, "event_key": canonical, "requested_key": event_key,
                                             "audit": database.list_event_audit(event_key),
                                             "state": database.event_workspace_state([canonical], self._actor()).get(canonical, {})})
                except ValueError as exc:
                    self._json(HTTPStatus.NOT_FOUND, {"error": str(exc), "code": "not_found"})
                return
            if path == "/api/news-events":
                try:
                    hours = int(query.get("hours", ["28"])[0])
                    limit = int(query.get("limit", ["50"])[0])
                    sort = query.get("sort", ["newest"])[0]
                    cursor = query.get("cursor", [None])[0]
                    if not 1 <= hours <= 720:
                        raise ValueError("event window must be between 1 and 720 hours")
                    if not 1 <= limit <= 100:
                        raise ValueError("event limit is out of range")
                    if sort not in {"newest", "importance"}:
                        raise ValueError("event sort is invalid")
                    now = int(time.time())
                    page = database.list_event_page(
                        since=max(0, now - hours * 3600),
                        until=now + 1,
                        sort="latest" if sort == "newest" else "importance",
                        limit=limit,
                        cursor=cursor,
                    )
                except ValueError as exc:
                    self._json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": str(exc), "code": "invalid_query"},
                    )
                    return
                keys = [item.event.event_key for item in page.items]
                states = database.event_workspace_state(keys, self._actor())
                insights = database.attention.event_insights(keys)
                self._json(
                    HTTPStatus.OK,
                    {
                        "events": [{**_news_event_payload(item), "workspace": states.get(item.event.event_key, {}),
                                    "insight": insights.get(item.event.event_key)}
                                   for item in page.items],
                        "window": {
                            "hours": hours,
                            "since": page.window_since,
                            "until": page.window_until if page.window_until is not None else now + 1,
                        },
                        "sort": sort,
                        "pagination": {
                            "next_cursor": page.next_cursor,
                            "has_more": page.next_cursor is not None,
                        },
                    },
                )
                return
            if path == "/api/digest-runs" or path.startswith("/api/digest-runs/"):
                try:
                    if path == "/api/digest-runs":
                        runs = database.list_digest_runs(now=int(time.time()), limit=int(query.get("limit", ["30"])[0]))
                        self._json(HTTPStatus.OK, {"runs": runs})
                    else:
                        key = urllib.parse.unquote(path[len("/api/digest-runs/"):])
                        if not key or "/" in key or len(key) > 128:
                            raise ValueError("invalid digest run key")
                        run = database.get_digest_run(key, now=int(time.time()))
                        self._json(HTTPStatus.OK if run else HTTPStatus.NOT_FOUND,
                                   {"run": run} if run else {"error": "digest run not found", "code": "not_found"})
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_query"})
                return
            if path == "/api/digests":
                status_filter = query.get("status", ["published"])[0]
                try:
                    limit = int(query.get("limit", ["30"])[0])
                    if status_filter not in {"published", "draft", "superseded", "all"}:
                        raise ValueError("digest status is invalid")
                    if not 1 <= limit <= 100:
                        raise ValueError("digest limit is out of range")
                    rows = database.list_digests(
                        status=None if status_filter == "all" else status_filter,
                        limit=limit + 1,
                    )
                except ValueError as exc:
                    self._json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": str(exc), "code": "invalid_query"},
                    )
                    return
                truncated = len(rows) > limit
                visible = rows[:limit]
                self._json(
                    HTTPStatus.OK,
                    {
                        "digests": [
                            _digest_payload(digest, details=False) for digest in visible
                        ],
                        "pagination": {"total": len(visible), "truncated": truncated},
                    },
                )
                return
            if path.startswith("/api/digests/"):
                digest_key = urllib.parse.unquote(path[len("/api/digests/") :])
                try:
                    if not digest_key or "/" in digest_key or len(digest_key) > 128:
                        raise ValueError("digest key is invalid")
                    raw_version = query.get("version", [None])[0]
                    version = int(raw_version) if raw_version is not None else None
                    if version is not None and version < 1:
                        raise ValueError("digest version is invalid")
                    digest = database.get_digest(
                        digest_key,
                        version,
                        published_only=version is None,
                    )
                except ValueError as exc:
                    self._json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": str(exc), "code": "invalid_query"},
                    )
                    return
                if digest is None:
                    self._json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "digest not found", "code": "not_found"},
                    )
                else:
                    self._json(
                        HTTPStatus.OK,
                        {"digest": _digest_payload(digest, details=True)},
                    )
                return
            if path == "/api/revisions":
                rows = database.list_config_revisions()
                self._json(HTTPStatus.OK, {"revisions": rows, "pagination": {"total": len(rows)}})
                return
            if path.startswith("/api/revisions/"):
                try:
                    revision = int(path.rsplit("/", 1)[-1])
                except ValueError:
                    revision = -1
                item = database.get_config_revision(revision)
                if item is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "revision not found", "code": "not_found"})
                else:
                    self._json(HTTPStatus.OK, _public(item))
                return
            if path == "/api/incidents":
                rows = database.list_incidents()
                self._json(HTTPStatus.OK, {"incidents": rows, "pagination": {"total": len(rows)}})
                return
            if path.startswith("/api/alerts/"):
                raw_alert_id = path[len("/api/alerts/") :]
                try:
                    if not raw_alert_id.isdigit():
                        raise ValueError("alert ID is invalid")
                    alert_id = int(raw_alert_id)
                    if alert_id < 1:
                        raise ValueError("alert ID is invalid")
                except ValueError as exc:
                    self._json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": str(exc), "code": "invalid_query"},
                    )
                    return
                detail = database.get_alert_detail(alert_id)
                if detail is None:
                    self._json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "notification not found", "code": "not_found"},
                    )
                else:
                    self._json(HTTPStatus.OK, detail)
                return
            if path == "/api/reminders":
                rows = database.list_reminders()
                self._json(HTTPStatus.OK, {
                    "reminders": rows,
                    "server_time": int(time.time()),
                    "pagination": {"total": len(rows)},
                })
                return
            if path == "/api/weather/places":
                name = query.get("q", [""])[0]
                try:
                    places = OpenMeteoProvider().search_places(name)
                except WeatherProviderError as exc:
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc), "code": "place_search_failed"})
                    return
                self._json(HTTPStatus.OK, {"places": places})
                return
            if path in {"/api/weather/place-timezone", "/api/weather/place-resolution"}:
                latitude_values, longitude_values = query.get("lat", []), query.get("lon", [])
                if (set(query) != {"lat", "lon"} or len(latitude_values) != 1
                        or len(longitude_values) != 1
                        or not all(0 < len(value) <= 32 and value == value.strip()
                                   for value in (*latitude_values, *longitude_values))):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "valid lat and lon are required", "code": "invalid_query"})
                    return
                try:
                    latitude, longitude = float(latitude_values[0]), float(longitude_values[0])
                    if path == "/api/weather/place-resolution":
                        resolution = place_resolver.resolve(latitude, longitude)
                    else:
                        timezone = OpenMeteoProvider().resolve_timezone(latitude, longitude)
                except ValueError:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid coordinates", "code": "invalid_query"})
                    return
                except WeatherProviderError as exc:
                    self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc), "code": "timezone_lookup_failed"})
                    return
                except PlaceLookupLimited:
                    self._json(HTTPStatus.TOO_MANY_REQUESTS, {
                        "error": "地点识别次数过多，请稍后重试或手动填写名称与时区。", "code": "place_lookup_limited",
                    })
                    return
                self._json(HTTPStatus.OK, asdict(resolution) if path == "/api/weather/place-resolution"
                           else {"timezone": timezone})
                return
            if path == "/api/weather":
                self._json(HTTPStatus.OK, database.weather.status())
                return
            if path == "/api/content-jobs":
                source_id = query.get("source_id", [""])[0]
                try:
                    self._json(HTTPStatus.OK, {"jobs": database.list_content_fetch_jobs(source_id)})
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_query"})
                return
            if path == "/api/weather/providers":
                subscription_id = query.get("subscription_id", ["home"])[0]
                if (not isinstance(subscription_id, str) or not subscription_id
                        or len(subscription_id) > 64):
                    self._json(HTTPStatus.BAD_REQUEST, {
                        "error": "weather subscription ID is invalid", "code": "invalid_query",
                    })
                    return
                self._json(HTTPStatus.OK, {
                    "subscription_id": subscription_id,
                    "policies": database.list_weather_provider_policies(subscription_id),
                })
                return
            if path == "/api/event-facts/diagnostics":
                raw_version = query.get("version", [None])[0]
                try:
                    version = int(raw_version) if raw_version is not None else None
                    diagnostics = database.event_fact_diagnostics(version=version, now=int(time.time()))
                except (TypeError, ValueError) as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {
                        "error": str(exc), "code": "invalid_query",
                    })
                    return
                self._json(HTTPStatus.OK, diagnostics)
                return
            if path.startswith("/api/reminders/occurrences/"):
                raw_id = path[len("/api/reminders/occurrences/") :].strip("/")
                if not raw_id.isdigit() or int(raw_id) < 1:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "reminder occurrence id is invalid", "code": "invalid_query"})
                    return
                occurrence = database.get_reminder_occurrence(int(raw_id))
                if occurrence is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "reminder occurrence not found", "code": "not_found"})
                else:
                    self._json(HTTPStatus.OK, {"occurrence": occurrence})
                return
            if path.startswith("/api/reminders/"):
                identifier = urllib.parse.unquote(path[len("/api/reminders/"):].strip())
                item = database.get_reminder(identifier)
                if item is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "reminder not found", "code": "not_found"})
                else:
                    self._json(HTTPStatus.OK, {"reminder": item, "server_time": int(time.time())})
                return
            if path.startswith("/api/jobs/"):
                job_id = urllib.parse.unquote(path[len("/api/jobs/"):].strip())
                item = database.get_admin_job(job_id)
                if item is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "job not found", "code": "not_found"})
                else:
                    self._json(HTTPStatus.OK, {"job": _public(item)})
                return
            if path == "/api/outbox":
                status_filter = query.get("status", [None])[0]
                try:
                    limit = int(query.get("limit", ["100"])[0])
                    before_id = query.get("before_id", [None])[0]
                    before = int(before_id) if before_id is not None else None
                    rows = database.list_alerts(status=status_filter, limit=limit, before_id=before)
                except ValueError as exc:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_query"})
                    return
                next_cursor = rows[-1]["id"] if len(rows) == max(1, min(limit, 500)) else None
                self._json(HTTPStatus.OK, {
                    "alerts": _public(rows),
                    "pagination": {"next_cursor": next_cursor, "truncated": next_cursor is not None},
                })
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found", "code": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            try:
                data = self._body()
                if path == "/api/auth/login":
                    if not self._same_origin():
                        self._json(
                            HTTPStatus.FORBIDDEN,
                            {"error": "origin validation failed", "code": "origin_failed"},
                        )
                        return
                    username = str(data.get("username", ""))
                    password = str(data.get("password", ""))
                    remote = self.headers.get("X-Real-IP", self.client_address[0])[:128]
                    try:
                        context, session_token, csrf_token = authenticator.login(
                            username, password, remote, now=int(time.time())
                        )
                    except LoginBlockedError:
                        raise
                    except AuthError:
                        self._json(
                            HTTPStatus.UNAUTHORIZED,
                            {"error": "invalid username or password", "code": "login_failed"},
                        )
                        return
                    cookies = tuple(
                        ("Set-Cookie", value)
                        for value in authenticator.cookie_headers(session_token, csrf_token)
                    )
                    self.auth_context = context
                    self._json(HTTPStatus.OK, {"user": context.public()}, headers=cookies)
                    return
                if not self._authorized(self._write_permission(path)):
                    status = HTTPStatus.FORBIDDEN if getattr(self, "auth_context", None) else HTTPStatus.UNAUTHORIZED
                    self._json(status, {"error": "forbidden", "code": "forbidden"})
                    return
                assert self.auth_context is not None
                if not self.auth_context.emergency and not self._same_origin():
                    self._json(
                        HTTPStatus.FORBIDDEN,
                        {"error": "origin validation failed", "code": "origin_failed"},
                    )
                    return
                if not authenticator.validate_csrf(self.auth_context, self.headers):
                    self._json(HTTPStatus.FORBIDDEN, {"error": "CSRF validation failed", "code": "csrf_failed"})
                    return
                expected_revision = self._expected_revision()
                actor = self._actor()
                if path == "/api/notifications":
                    if notification_routing is None:
                        raise AdminError("notification routing is not configured")
                    if expected_revision is None:
                        raise AdminError("If-Match is required for notification routing changes")
                    policy = parse_notification_policy(data)
                    validate_notification_topics(policy, notification_routing.allowed_topics)
                    revision = store.set_notifications(data, actor, expected_revision=expected_revision)
                    self._json(HTTPStatus.OK, {"revision": revision, "restart_required": False})
                    return
                if path == "/api/attention":
                    if expected_revision is None:
                        raise AdminError("If-Match is required for attention settings changes")
                    attention_settings = AttentionSettings.from_payload(data)
                    revision = database.attention.save_settings(
                        attention_settings, expected_revision=expected_revision, actor=actor, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"revision": revision, "restart_required": False})
                    return
                if path == "/api/ai":
                    if expected_revision is None:
                        raise AdminError("If-Match is required for AI settings changes")
                    ai_settings = AiSettings.from_payload(data)
                    revision = database.ai.save_settings(
                        ai_settings, expected_revision=expected_revision, actor=actor, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"revision": revision, "restart_required": False})
                    return
                if path == "/api/ai/resume":
                    database.ai.clear_pauses()
                    self._json(HTTPStatus.OK, {"resumed": True})
                    return
                if path in {"/api/ai/refresh", "/api/ai/trial"}:
                    request: dict[str, Any] = {}
                    if path.endswith("/trial"):
                        model = data.get("model")
                        if not isinstance(model, str) or model not in database.ai.available_models():
                            raise AdminError("trial needs a text model the gateway offers")
                        request = {"model": model}
                    job = database.create_admin_job(
                        "ai_trial" if request else "ai_refresh", request, actor, int(time.time()), ttl_seconds=1800)
                    self._json(HTTPStatus.ACCEPTED, {"job": _public(job)})
                    return
                if path.startswith("/api/news-events/") and path.endswith("/feedback"):
                    event_key = urllib.parse.unquote(path[len("/api/news-events/"):-len("/feedback")])
                    verdict = data.get("verdict")
                    if not isinstance(verdict, str):
                        raise AdminError("feedback verdict is required")
                    database.attention.save_feedback(
                        database.canonical_event_key(event_key), actor, verdict, int(time.time()))
                    self._json(HTTPStatus.OK, {"saved": True})
                    return
                if path == "/api/notifications/test":
                    if notification_routing is None:
                        raise AdminError("notification routing is not configured")
                    topic = data.get("topic")
                    if not isinstance(topic, str) or topic not in notification_routing.allowed_topics:
                        raise AdminError("notification test topic is not provisioned")
                    alert_id = database.enqueue_notification_test(topic, actor, int(time.time()))
                    self._json(HTTPStatus.ACCEPTED, {"alert_id": alert_id, "queued": True})
                    return
                if path in {"/api/news-events/repair/preview", "/api/news-events/repair/apply"}:
                    action = data.get("action")
                    keys = data.get("event_keys")
                    identifiers = data.get("observation_ids", [])
                    if (not isinstance(action, str) or not isinstance(keys, list)
                            or not all(isinstance(key, str) for key in keys)
                            or not isinstance(identifiers, list) or not all(type(value) is int for value in identifiers)):
                        raise ValueError("event repair selection is invalid")
                    if path.endswith("/preview"):
                        self._json(HTTPStatus.OK, database.preview_event_repair(action, keys, observation_ids=identifiers))
                    else:
                        revision, reason = data.get("expected_revision"), data.get("reason")
                        if not isinstance(revision, str) or not isinstance(reason, str):
                            raise ValueError("preview revision and reason are required")
                        key = database.apply_event_repair(action, keys, observation_ids=identifiers,
                                                          expected_revision=revision, actor=actor, reason=reason, now=int(time.time()))
                        self._json(HTTPStatus.OK, {"event_key": key, "changed": True})
                    return
                if path.startswith("/api/news-events/") and path.endswith(("/preference", "/digest-choice")):
                    key, command = urllib.parse.unquote(path[len("/api/news-events/"):]).rsplit("/", 1)
                    if command == "preference":
                        database.set_event_preference(key, actor, read=data.get("read"), followed=data.get("followed"),
                                                      ignored=data.get("ignored"), now=int(time.time()))
                    else:
                        choice, reason = data.get("choice"), data.get("reason")
                        if not isinstance(choice, str) or not isinstance(reason, str):
                            raise ValueError("digest choice and reason are required")
                        database.set_event_digest_choice(key, choice, actor=actor, reason=reason, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"state": database.event_workspace_state([key], actor)[key]})
                    return
                if path.startswith("/api/digest-runs/") and path.endswith("/retry"):
                    key = urllib.parse.unquote(path[len("/api/digest-runs/"):-len("/retry")])
                    request_id = data.get("request_id")
                    if not key or "/" in key or not isinstance(request_id, str):
                        raise AdminError("invalid digest retry request")
                    try:
                        job = database.request_digest_retry_now(key, actor=actor, request_id=request_id, now=int(time.time()))
                    except KeyError:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "digest run not found", "code": "not_found"})
                    except ValueError as exc:
                        self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "invalid_state"})
                    else:
                        self._json(HTTPStatus.OK, {"job": job})
                    return
                if path == "/api/auth/logout":
                    if self.auth_context.session_hash:
                        database.revoke_admin_session(self.auth_context.session_hash, int(time.time()))
                    cookies = tuple(
                        ("Set-Cookie", value) for value in authenticator.clear_cookie_headers()
                    )
                    self._json(HTTPStatus.OK, {"logged_out": True}, headers=cookies)
                    return
                if path == "/api/users":
                    if not all(isinstance(data.get(key), str) for key in (
                        "username", "display_name", "password", "role"
                    )):
                        raise AdminError("user identity, password, and role must be strings")
                    username = authenticator.validate_username(data["username"])
                    password_hash = authenticator.hash_password(data["password"])
                    role = data["role"]
                    saved = database.create_admin_user(
                        username, data["display_name"], password_hash,
                        role, actor, int(time.time()),
                    )
                    self._json(HTTPStatus.CREATED, {"user": saved})
                    return
                if path.startswith("/api/users/"):
                    parts = path.strip("/").split("/")
                    if len(parts) not in {3, 4}:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "not found", "code": "not_found"})
                        return
                    user_id = int(parts[2])
                    if len(parts) == 4 and parts[3] == "password":
                        if not isinstance(data.get("password"), str):
                            raise AdminError("password must be a string")
                        changed = database.set_admin_user_password(
                            user_id, authenticator.hash_password(data["password"]),
                            actor, int(time.time()),
                        )
                        if not changed:
                            raise AdminError("admin user not found")
                        self._json(HTTPStatus.OK, {"changed": True})
                        return
                    if len(parts) == 4 and parts[3] == "revoke-sessions":
                        count = database.revoke_admin_user_sessions(user_id, actor, int(time.time()))
                        self._json(HTTPStatus.OK, {"revoked": count})
                        return
                    if len(parts) != 3:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "not found", "code": "not_found"})
                        return
                    if (
                        not isinstance(data.get("display_name"), str)
                        or not isinstance(data.get("role"), str)
                        or not isinstance(data.get("enabled"), bool)
                    ):
                        raise AdminError("display_name and role must be strings; enabled must be boolean")
                    saved = database.update_admin_user(
                        user_id, data["display_name"], data["role"], data["enabled"],
                        actor, int(time.time()),
                    )
                    self._json(HTTPStatus.OK, {"user": saved})
                    return
                if path == "/api/reminders":
                    now = int(time.time())
                    reminder = parse_reminder(data, now)
                    saved = database.upsert_reminder(reminder, actor, now)
                    self._json(HTTPStatus.OK, {"saved": saved, "restart_required": False})
                    return
                if path.startswith("/api/reminders/occurrences/") and path.endswith("/acknowledge"):
                    raw_id = path[len("/api/reminders/occurrences/") : -len("/acknowledge")].strip("/")
                    if not raw_id.isdigit() or int(raw_id) < 1:
                        raise AdminError("reminder occurrence id is invalid")
                    occurrence = database.acknowledge_reminder_occurrence(
                        int(raw_id), actor, int(time.time())
                    )
                    if occurrence is None:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "reminder occurrence not found", "code": "not_found"})
                    else:
                        self._json(HTTPStatus.OK, {"occurrence": occurrence, "restart_required": False})
                    return
                if path == "/api/weather":
                    saved = database.weather.update_subscription(data, actor=actor, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"subscription": asdict(saved), "restart_required": False})
                    return
                if path == "/api/weather/settings":
                    settings = database.weather.update_settings(data, actor=actor, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"settings": asdict(settings), "restart_required": False})
                    return
                if path == "/api/content-jobs/retry":
                    ids, reason = data.get("ids"), data.get("reason")
                    if not isinstance(ids, list) or not isinstance(reason, str):
                        raise AdminError("content job IDs and reason are required")
                    changed = database.retry_content_parser_jobs(ids, reason=reason, actor=actor, now=int(time.time()))
                    self._json(HTTPStatus.OK, {"changed": changed})
                    return
                if path.startswith("/api/news-events/") and path.endswith("/quality-label"):
                    event_key = urllib.parse.unquote(path[len("/api/news-events/"):-len("/quality-label")])
                    label, reason = data.get("label"), data.get("reason")
                    if not isinstance(label, str) or not isinstance(reason, str):
                        raise AdminError("review label and reason are required")
                    saved = database.save_event_quality_label(
                        database.canonical_event_key(event_key), label=label, reason=reason,
                        actor=actor, now=int(time.time()),
                    )
                    self._json(HTTPStatus.OK, {"label": saved})
                    return
                if path.startswith("/api/weather/providers/"):
                    prefix = "/api/weather/providers/"
                    parts = [urllib.parse.unquote(item) for item in path[len(prefix):].strip("/").split("/")]
                    if len(parts) != 2 or any(not item or len(item) > 64 for item in parts):
                        raise AdminError("weather provider policy path is invalid")
                    provider, kind = parts
                    subscription_id = data.get("subscription_id", "home")
                    if not isinstance(subscription_id, str) or not subscription_id:
                        raise AdminError("weather subscription ID is invalid")
                    enabled = data.get("enabled")
                    interval_seconds = data.get("interval_seconds")
                    daily_budget = data.get("daily_budget")
                    if (type(enabled) is not bool or type(interval_seconds) is not int
                            or type(daily_budget) is not int):
                        raise AdminError(
                            "enabled, interval_seconds, and daily_budget have invalid types"
                        )
                    policy = database.update_weather_provider_policy(
                        provider, kind, enabled=enabled, interval_seconds=interval_seconds,
                        daily_budget=daily_budget, actor=actor, now=int(time.time()),
                        subscription_id=subscription_id,
                    )
                    self._json(HTTPStatus.OK, {"policy": policy, "restart_required": False})
                    return
                if path in {"/api/event-facts/correction/preview", "/api/event-facts/correction/apply"}:
                    keys = [data.get(name) for name in ("event_key", "old_claim_key", "new_claim_key")]
                    report_id = data.get("report_id")
                    if any(not isinstance(key, str) or not key for key in keys) or type(report_id) is not int:
                        raise AdminError("event, old and new claim keys and primary report ID are required")
                    if path.endswith("/preview"):
                        result = database.preview_event_fact_correction(*keys, report_id)
                    else:
                        reason, revision = data.get("reason"), data.get("expected_revision")
                        if not isinstance(reason, str) or not isinstance(revision, str):
                            raise AdminError("correction reason and preview revision are required")
                        if data.get("confirmed_primary_correction") is not True:
                            raise AdminError("explicit primary correction reading confirmation is required")
                        result = database.apply_event_fact_correction(
                            *keys, report_id, expected_revision=revision, actor=actor,
                            reason=reason, topic=notification_topic, now=int(time.time()),
                        )
                    self._json(HTTPStatus.OK, result)
                    return
                if path in {"/api/event-facts/retry", "/api/event-facts/backfill"}:
                    version = data.get("version")
                    limit = data.get("limit", 100)
                    if type(version) is not int or type(limit) is not int:
                        raise AdminError("fact retry version and limit must be integers")
                    operation = (database.backfill_event_fact_jobs if path.endswith("/backfill")
                                 else database.retry_event_fact_jobs)
                    changed = operation(
                        version=version, limit=limit, actor=actor, now=int(time.time())
                    )
                    self._json(HTTPStatus.OK, {"changed": changed, "count": changed})
                    return
                if path == "/api/events":
                    now = int(time.time())
                    event = parse_manual_event(data)
                    detail = database.create_manual_event(
                        event, actor, now, notification_topic
                    )
                    self._json(HTTPStatus.CREATED, detail)
                    return
                if path == "/api/prompts":
                    prompt_id = data.get("prompt_id")
                    version = data.get("version")
                    system_text = data.get("system_text")
                    if not isinstance(prompt_id, str) or not isinstance(version, int) or isinstance(version, bool) or not isinstance(system_text, str):
                        raise AdminError("prompt requires prompt_id, integer version, and system_text")
                    database.save_prompt(prompt_id, version, system_text, actor, int(time.time()))
                    self._json(HTTPStatus.OK, {"saved": _public(database.get_prompt(prompt_id, version)), "restart_required": False})
                    return
                if path.startswith("/api/source-quality/"):
                    suffix = path[len("/api/source-quality/") :]
                    if suffix.endswith("/feedback"):
                        source_id = urllib.parse.unquote(suffix[: -len("/feedback")]).strip("/")
                        observation_id = data.get("observation_id")
                        feedback_id = database.record_source_quality_feedback(
                            source_id,
                            int(data.get("signal")),
                            str(data.get("reason", "")),
                            actor,
                            int(time.time()),
                            int(observation_id) if observation_id is not None else None,
                        )
                        self._json(HTTPStatus.CREATED, {"id": feedback_id, "profile": database.list_source_quality(source_ids=[source_id])[0]})
                        return
                    if suffix.endswith("/override"):
                        source_id = urllib.parse.unquote(suffix[: -len("/override")]).strip("/")
                        database.set_source_quality_override(
                            source_id,
                            float(data.get("weight")),
                            str(data.get("reason", "")),
                            actor,
                            int(time.time()),
                        )
                        self._json(HTTPStatus.OK, {"profile": database.list_source_quality(source_ids=[source_id])[0]})
                        return
                if path == "/api/analysis":
                    revision = store.set_analysis(
                        data,
                        actor=actor,
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "saved": _public(store.read().get("analysis", {})),
                        "revision": revision,
                        "restart_required": True,
                    })
                    return
                if path == "/api/digest-config":
                    revision = store.set_digest(
                        data, actor=actor, expected_revision=expected_revision
                    )
                    self._json(HTTPStatus.OK, {
                        "saved": _public(store.read().get("digest", {})),
                        "revision": revision,
                        "restart_required": True,
                    })
                    return
                if path.startswith("/api/reminders/") and path.endswith(("/enable", "/disable")):
                    parts = path.strip("/").split("/")
                    identifier = urllib.parse.unquote(parts[2])
                    enabled = path.endswith("/enable")
                    saved = database.set_reminder_enabled(identifier, enabled, actor, int(time.time()))
                    self._json(HTTPStatus.OK, {"saved": saved, "restart_required": False})
                    return
                if path == "/api/source-bundles":
                    raw_source = data.get("source")
                    raw_rule = data.get("rule")
                    if not isinstance(raw_source, Mapping):
                        raise AdminError("source bundle requires a source object")
                    if raw_rule is not None and not isinstance(raw_rule, Mapping):
                        raise AdminError("source bundle rule must be an object")
                    source, rule, revision = store.upsert_bundle(
                        raw_source,
                        raw_rule,
                        actor=actor,
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "saved": {"source": _public(source), "rule": _public(rule)},
                        "revision": revision,
                        "restart_required": True,
                    })
                    return
                if path in {"/api/sources", "/api/rules"}:
                    kind = "source" if path.endswith("sources") else "rule"
                    item = store.upsert(
                        kind,
                        data,
                        actor=actor,
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "saved": _public(item),
                        "revision": store.revision,
                        "restart_required": True,
                    })
                    return
                if path == "/api/validate":
                    result = store.validate(data)
                    self._json(HTTPStatus.OK, {"valid": True, "summary": result})
                    return
                if path == "/api/test-source":
                    raw = data.get("source", data)
                    if not isinstance(raw, Mapping):
                        raise AdminError("test-source requires a source object")
                    _reject_secret_values(raw, "source")
                    raw_source = dict(raw)
                    raw_source["enabled"] = True
                    _parse_source(raw_source, 0, provider_registry=registry)
                    job = database.create_admin_job(
                        "test_source", {"source": raw_source}, actor, int(time.time())
                    )
                    self._json(HTTPStatus.ACCEPTED, {"job": _public(job)})
                    return
                if path.startswith("/api/sources/") and path.endswith(("/enable", "/disable")):
                    parts = path.strip("/").split("/")
                    identifier = urllib.parse.unquote(parts[2])
                    current = store.read()
                    source = next((row for row in current["sources"] if row.get("id") == identifier), None)
                    if source is None:
                        raise AdminError("source not found")
                    source = dict(source)
                    source["enabled"] = path.endswith("/enable")
                    item = store.upsert(
                        "source",
                        source,
                        actor=actor,
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "saved": _public(item),
                        "revision": store.revision,
                        "restart_required": True,
                    })
                    return
                if path.startswith("/api/revisions/") and path.endswith(("/rollback", "/activate")):
                    parts = path.strip("/").split("/")
                    target = int(parts[2])
                    new_revision = store.rollback(
                        target,
                        actor=actor,
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "revision": new_revision,
                        "rolled_back_from": target,
                        "restart_required": True,
                    })
                    return
                if path.startswith("/api/outbox/") and path.endswith(("/retry", "/cancel")):
                    parts = path.strip("/").split("/")
                    alert_id = int(parts[2])
                    changed = (
                        database.retry_alert(alert_id, int(time.time()))
                        if path.endswith("/retry")
                        else database.cancel_alert(alert_id, int(time.time()))
                    )
                    if not changed:
                        self._json(HTTPStatus.CONFLICT, {
                            "error": "alert state does not allow this action",
                            "code": "invalid_state",
                        })
                    else:
                        self._json(HTTPStatus.OK, {"changed": True, "alert": database.get_alert(alert_id)})
                    return
                if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                    job_id = urllib.parse.unquote(path[len("/api/jobs/"):-len("/cancel")].strip("/"))
                    changed = database.cancel_admin_job(job_id, int(time.time()))
                    self._json(HTTPStatus.OK, {"changed": changed})
                    return
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found", "code": "not_found"})
            except (AttentionConflict, AiSettingsConflict) as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "revision_conflict"})
            except EventWorkspaceConflict as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "event_revision_conflict"})
            except RevisionConflictError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "revision_conflict"})
            except LoginBlockedError as exc:
                self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": str(exc), "code": "login_blocked"})
            except (
                AdminError, AuthError, ConfigError, ManualEventError, ReminderError,
                KeyError, ValueError, TypeError,
            ) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_request"})
            except (OSError, RuntimeError) as exc:
                LOGGER.error("admin_request_failed request_id=%s error=%s", self.request_id, sanitize_error(exc))
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": "internal management error",
                    "code": "internal_error",
                })

        def do_DELETE(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            if not self._authorized(self._write_permission(path)):
                status = HTTPStatus.FORBIDDEN if getattr(self, "auth_context", None) else HTTPStatus.UNAUTHORIZED
                self._json(status, {"error": "forbidden", "code": "forbidden"})
                return
            assert self.auth_context is not None
            if not self.auth_context.emergency and not self._same_origin():
                self._json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "origin validation failed", "code": "origin_failed"},
                )
                return
            if not authenticator.validate_csrf(self.auth_context, self.headers):
                self._json(HTTPStatus.FORBIDDEN, {"error": "CSRF validation failed", "code": "csrf_failed"})
                return
            try:
                expected_revision = self._expected_revision()
                if path.startswith("/api/outbox/"):
                    alert_id = int(urllib.parse.unquote(path[len("/api/outbox/"):].strip()))
                    removed = database.discard_alert(alert_id)
                    if removed:
                        self._json(HTTPStatus.OK, {"removed": True})
                    else:
                        self._json(HTTPStatus.CONFLICT, {
                            "error": "alert state does not allow this action",
                            "code": "invalid_state",
                            "removed": False,
                        })
                    return
                if path.startswith("/api/reminders/"):
                    identifier = urllib.parse.unquote(path[len("/api/reminders/"):].strip())
                    removed = database.delete_reminder(identifier, self._actor(), int(time.time()))
                    self._json(HTTPStatus.OK, {"removed": removed, "restart_required": False})
                    return
                if path.startswith("/api/source-quality/") and path.endswith("/override"):
                    source_id = urllib.parse.unquote(path[len("/api/source-quality/") : -len("/override")]).strip("/")
                    changed = database.clear_source_quality_override(source_id, self._actor(), int(time.time()))
                    profiles = database.list_source_quality(source_ids=[source_id])
                    self._json(HTTPStatus.OK, {"changed": changed, "profile": profiles[0] if profiles else None})
                    return
                if path.startswith("/api/source-bundles/"):
                    identifier = urllib.parse.unquote(path[len("/api/source-bundles/"):].strip())
                    removed, removed_rules, revision = store.delete_bundle(
                        identifier,
                        actor=self._actor(),
                        expected_revision=expected_revision,
                    )
                    self._json(HTTPStatus.OK, {
                        "removed": removed,
                        "removed_rules": removed_rules,
                        "revision": revision,
                        "restart_required": removed,
                    })
                    return
                prefix = "/api/sources/" if path.startswith("/api/sources/") else "/api/rules/"
                if not path.startswith(prefix):
                    self._json(HTTPStatus.NOT_FOUND, {"error": "not found", "code": "not_found"})
                    return
                identifier = urllib.parse.unquote(path[len(prefix):].strip())
                removed = store.delete(
                    "source" if prefix.endswith("sources/") else "rule",
                    identifier,
                    actor=self._actor(),
                    expected_revision=expected_revision,
                )
                self._json(HTTPStatus.OK, {
                    "removed": removed,
                    "revision": store.revision,
                    "restart_required": removed,
                })
            except RevisionConflictError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "revision_conflict"})
            except AdminError as exc:
                self._json(HTTPStatus.CONFLICT, {"error": str(exc), "code": "conflict"})
            except (ValueError, TypeError) as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "invalid_request"})

    return Handler


def serve(
    config: AdminConfig,
    store: ManagedConfigStore,
    database: ControlPlaneRepository,
    environment: Mapping[str, str] | None = None,
    *,
    heartbeat_timeout_seconds: int = 90,
    notification_topic: str = "eos-news",
    notification_routing: NotificationRoutingService | None = None,
    notification_base_url: str = "",
) -> None:
    env = os.environ if environment is None else environment
    token = env.get(config.auth_token_env, "") if config.auth_token_env else None
    if config.auth_token_env and not token:
        raise AdminError(f"required environment variable {config.auth_token_env} is missing")
    # A single-threaded server keeps the SQLite connection in its owner thread.
    # Requests are local management calls and intentionally bounded in size.
    server = HTTPServer(
        (config.bind, config.port),
        make_handler(
            store,
            database,
            token,
            heartbeat_timeout_seconds=heartbeat_timeout_seconds,
            notification_topic=notification_topic,
            notification_routing=notification_routing,
            notification_base_url=notification_base_url,
        ),
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
