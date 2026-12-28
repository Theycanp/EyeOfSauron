"""The owner's editable configuration: sources, rules and the policies beside them.

SQLite keeps one immutable revision per change. This module checks a change
before it becomes a revision and never lets a secret into one.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .config import (
    AnalysisConfig, ConfigError, DigestConfig, _parse_analysis, _parse_digest, _parse_rule, _parse_source,
)
from .notifications import parse_notification_policy, validate_notification_topics
from .persistence import ManagedConfigRepository
from .providers import DEFAULT_PROVIDER_REGISTRY, ProviderRegistry


class AdminError(ValueError):
    """A request that cannot be carried out, with a sentence for the reader."""


_SECTIONS = ("analysis", "digest", "notifications")
_SENSITIVE_KEY = re.compile(r"(?:^|_)(?:token|password|secret|key|api_?key|apikey)(?:$|_)")


def _is_sensitive_key(value: object) -> bool:
    name = str(value).lower()
    return not name.endswith("_env") and _SENSITIVE_KEY.search(name) is not None


def reject_secret_values(value: Any, location: str = "config") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _is_sensitive_key(key):
                raise AdminError(f"{location}.{key} 不能直接填写密钥，请填写环境变量名（*_env）。")
            reject_secret_values(item, f"{location}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_secret_values(item, f"{location}[{index}]")


def public_view(value: Any) -> Any:
    """The same value without anything that looks like a credential."""
    if isinstance(value, Mapping):
        return {str(key): public_view(item) for key, item in value.items() if not _is_sensitive_key(key)}
    if isinstance(value, (list, tuple)):
        return [public_view(item) for item in value]
    return value


def _without(rows: list[Any], identifier: str) -> list[Any]:
    return [row for row in rows if isinstance(row, Mapping) and row.get("id") != identifier]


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
        if database is None:
            raise TypeError("managed configuration needs a database")
        # Before 0.13 the configuration was this file; it is read once, when
        # the database holds no revision yet, and never written again.
        self.path = path
        self.database = database
        self.base_source_ids = base_source_ids or set()
        self.base_rule_ids = base_rule_ids or set()
        self.provider_registry = provider_registry
        self.notification_topics = notification_topics
        self._import_legacy_file()

    def _import_legacy_file(self) -> None:
        if self.database.get_active_config_revision() is not None or not self.path.exists():
            return
        try:
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AdminError(f"cannot read managed configuration: {exc}") from exc
        if not isinstance(envelope, Mapping):
            raise AdminError("managed configuration must be an object")
        payload = self._sections(envelope)
        self.validate(payload)
        self.database.record_config_revision(
            max(1, int(envelope.get("revision", 1))),
            payload,
            str(envelope.get("updated_by", "migration")),
            "import legacy managed configuration",
            only_if_empty=True,
        )

    @staticmethod
    def _sections(payload: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {name: list(payload.get(name, [])) for name in ("sources", "rules")}
        for name in _SECTIONS:
            if name in payload:
                result[name] = dict(payload[name]) if isinstance(payload[name], Mapping) else payload[name]
        return result

    def _snapshot(self) -> tuple[dict[str, Any], int]:
        """Payload and number of one revision, read together."""
        active = self.database.get_active_config_revision()
        if active is None:
            return self._sections({}), 0
        return self._sections(active["payload"]), int(active["revision"])

    def read(self) -> dict[str, Any]:
        payload, _ = self._snapshot()
        return {name: public_view(value) if name in _SECTIONS else value for name, value in payload.items()}

    def metadata(self) -> dict[str, Any]:
        active = self.database.get_active_config_revision()
        if active is None:
            return {"revision": 0, "updated_at": None, "updated_by": None, "reason": None}
        return {
            "revision": int(active["revision"]),
            "updated_at": active.get("created_at"),
            "updated_by": active.get("actor"),
            "reason": active.get("reason"),
        }

    @property
    def revision(self) -> int:
        return int(self.metadata()["revision"])

    def validate(self, data: Mapping[str, Any]) -> dict[str, Any]:
        reject_secret_values(data)
        sources = data.get("sources", [])
        rules = data.get("rules", [])
        if not isinstance(sources, list) or not isinstance(rules, list):
            raise AdminError("来源和规则必须是列表。")
        for name, parse in (("analysis", _parse_analysis), ("digest", _parse_digest)):
            if name in data:
                try:
                    parse(data[name])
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
            raise AdminError("规则里的通知主题没有开通。")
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
            raise AdminError("有两个来源用了同一个标识。")
        if len(rule_ids) != len(self.base_rule_ids) + len(parsed_rules):
            raise AdminError("有两条规则用了同一个标识。")
        unknown = sorted({source_id for rule in parsed_rules for source_id in rule.source_ids} - source_ids)
        if unknown:
            raise AdminError(f"规则引用了不存在的来源：{'、'.join(unknown)}")
        return {"sources": len(parsed_sources), "rules": len(parsed_rules),
                "source_ids": sorted(source_ids), "rule_ids": sorted(rule_ids)}

    def write(
        self,
        data: Mapping[str, Any],
        actor: str = "admin",
        reason: str = "configuration update",
        *,
        expected_revision: int | None = None,
    ) -> int:
        self.validate(data)
        return self.database.save_managed_config(
            data, actor, reason,
            expected_revision=self.revision if expected_revision is None else expected_revision,
        )

    def _set_policy(self, name: str, value: Mapping[str, Any], known: Mapping[str, Any], actor: str,
                    expected_revision: int | None) -> int:
        """Change the given fields of one policy and keep the others.

        A form that shows only some of the fields must not reset the rest, and
        an empty request must not switch AI or the digest off.
        """
        reject_secret_values(value, name)
        if not isinstance(value.get("enabled"), bool):
            raise AdminError("必须写明是否启用（enabled）。")
        current, revision = self._snapshot()
        stored = {key: item for key, item in current.get(name, {}).items() if key in known}
        current[name] = {**stored, **value}
        return self.write(current, actor, f"{name} policy update",
                          expected_revision=revision if expected_revision is None else expected_revision)

    def set_analysis(self, value: Mapping[str, Any], actor: str = "admin", *,
                     expected_revision: int | None = None) -> int:
        return self._set_policy("analysis", value, AnalysisConfig.__dataclass_fields__, actor, expected_revision)

    def set_digest(self, value: Mapping[str, Any], actor: str = "admin", *,
                   expected_revision: int | None = None) -> int:
        return self._set_policy("digest", value, DigestConfig.__dataclass_fields__, actor, expected_revision)

    def set_notifications(self, value: Mapping[str, Any], actor: str = "admin", *, expected_revision: int) -> int:
        current, _ = self._snapshot()
        current["notifications"] = dict(value)
        return self.write(current, actor, "notification routing update", expected_revision=expected_revision)

    def _checked_source(self, value: Mapping[str, Any]) -> dict[str, Any]:
        reject_secret_values(value, "source")
        parsed = _parse_source(value, 0, provider_registry=self.provider_registry)
        if parsed.id in self.base_source_ids:
            raise AdminError(f"来源“{parsed.publisher}”写在服务器的配置文件里，不能在这里修改。")
        return {**value, "id": parsed.id}

    def _checked_rule(self, value: Mapping[str, Any]) -> dict[str, Any]:
        reject_secret_values(value, "rule")
        parsed = _parse_rule(value, 0)
        if parsed.id in self.base_rule_ids:
            raise AdminError(f"规则“{parsed.notification_title}”写在服务器的配置文件里，不能在这里修改。")
        return {**value, "id": parsed.id}

    def upsert(
        self,
        kind: str,
        value: Mapping[str, Any],
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        item = self._checked_source(value) if kind == "source" else self._checked_rule(value)
        index = "sources" if kind == "source" else "rules"
        data, revision = self._snapshot()
        data[index] = [*_without(data[index], item["id"]), item]
        self.write(data, actor=actor, reason=f"upsert {kind} {item['id']}",
                   expected_revision=revision if expected_revision is None else expected_revision)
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
        source = self._checked_source(source_value)
        rule = None if rule_value is None else self._checked_rule(rule_value)
        if rule is not None and source["id"] not in rule["source_ids"]:
            raise AdminError("一起保存的规则必须用到这个来源。")
        data, base_revision = self._snapshot()
        data["sources"] = [*_without(data["sources"], source["id"]), source]
        if rule is not None:
            data["rules"] = [*_without(data["rules"], rule["id"]), rule]
        revision = self.write(data, actor=actor, reason=f"upsert source bundle {source['id']}",
                              expected_revision=base_revision if expected_revision is None else expected_revision)
        return source, rule, revision

    def delete_bundle(
        self,
        identifier: str,
        actor: str = "admin",
        *,
        expected_revision: int | None = None,
    ) -> tuple[bool, list[str], list[str], int]:
        """Delete a source and take it out of its rules.

        A rule that watches other sources as well keeps watching them; only a
        rule left without any source goes too. Returns whether something was
        removed, the deleted rules, the shortened rules and the revision.
        """
        data, base_revision = self._snapshot()
        sources = _without(data["sources"], identifier)
        if len(sources) == len(data["sources"]):
            return False, [], [], base_revision
        rules: list[Any] = []
        removed: list[str] = []
        changed: list[str] = []
        for rule in data["rules"]:
            watched = rule.get("source_ids", [])
            if identifier not in watched:
                rules.append(rule)
                continue
            others = [item for item in watched if item != identifier]
            if others:
                rules.append({**rule, "source_ids": others})
            (changed if others else removed).append(str(rule.get("id")))
        data["sources"], data["rules"] = sources, rules
        revision = self.write(data, actor=actor, reason=f"delete source bundle {identifier}",
                              expected_revision=base_revision if expected_revision is None else expected_revision)
        return True, removed, changed, revision

    def delete_rule(self, identifier: str, actor: str = "admin", *, expected_revision: int | None = None) -> bool:
        data, base_revision = self._snapshot()
        rules = _without(data["rules"], identifier)
        if len(rules) == len(data["rules"]):
            return False
        data["rules"] = rules
        self.write(data, actor=actor, reason=f"delete rule {identifier}",
                   expected_revision=base_revision if expected_revision is None else expected_revision)
        return True

    def rollback(self, revision: int, actor: str = "admin", *, expected_revision: int | None = None) -> int:
        base_revision = self.revision
        item = self.database.get_config_revision(revision)
        if item is None:
            raise AdminError("找不到这个历史版本。")
        return self.write(self._sections(item["payload"]), actor=actor, reason=f"rollback to revision {revision}",
                          expected_revision=base_revision if expected_revision is None else expected_revision)
