from __future__ import annotations

import difflib
import re
import json
import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from .provider_validation import validate_provider_configuration
from .providers import (
    DEFAULT_PROVIDER_REGISTRY,
    ProviderConfigError,
    ProviderRegistry,
)
from .safe_regex import UnsafeRegexError, compile_safe_regex
from .regions import normalize_region
from .notifications import NotificationPolicy, parse_notification_policy, validate_notification_topics


LOGGER = logging.getLogger("argus")
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_+-]{1,64}$")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ServiceConfig:
    database_path: Path
    lock_path: Path
    log_level: str
    source_failure_alert_after: int
    retention_days: int
    delivery_lease_seconds: int
    max_delivery_retry_seconds: int
    max_delivery_attempts: int = 12
    max_delivery_age_seconds: int = 604800
    max_source_concurrency: int = 8
    source_start_jitter_seconds: int = 15
    heartbeat_interval_seconds: int = 15
    incident_retention_days: int = 365
    audit_retention_days: int = 730
    dead_letter_retention_days: int = 365
    managed_sources_path: Path | None = None


@dataclass(frozen=True, slots=True)
class NtfyConfig:
    enabled: bool
    base_url_env: str
    token_env: str
    default_topic: str
    timeout_seconds: int
    allowed_topics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceConfig:
    id: str
    kind: str
    publisher: str
    section: str
    dedupe_scope: str
    poll_interval_seconds: int
    request_timeout_seconds: int
    request_attempts: int
    retry_base_seconds: int
    max_response_bytes: int
    url: str | None = None
    allowed_hosts: tuple[str, ...] = ()
    enabled: bool = True
    settings: Mapping[str, Any] = field(default_factory=dict)
    region: str = "GLOBAL"
    source_tier: str = "secondary"
    default_importance: int = 3


# Kept as an alias for integrations written against the 0.1 RSS-only API.
RssSourceConfig = SourceConfig


@dataclass(frozen=True, slots=True)
class AdminConfig:
    enabled: bool
    bind: str
    port: int
    auth_token_env: str | None = None
    public_base_url: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    """Opt-in semantic processing and personal relevance policy."""

    enabled: bool = False
    local_enabled: bool = False
    local_base_url: str = "http://127.0.0.1:11434/v1"
    local_model: str = ""
    local_model_fallbacks: tuple[str, ...] = ()
    api_enabled: bool = False
    api_triage_enabled: bool = False
    shadow_mode: bool = True
    api_base_url: str = ""
    api_model: str = ""
    api_model_fallbacks: tuple[str, ...] = ()
    api_key_env: str = ""
    prompt_id: str = "triage"
    prompt_version: int = 1
    timeout_seconds: int = 20
    max_input_chars: int = 12000
    max_response_bytes: int = 65536
    max_tokens: int = 300
    max_items_per_run: int = 50
    daily_api_budget: int = 2
    send_full_text: bool = False
    region_weights: Mapping[str, int] = field(
        default_factory=lambda: {"CN": 5, "JP": 4, "US": 5, "GLOBAL": 3, "OTHER": 3}
    )


@dataclass(frozen=True, slots=True)
class DigestConfig:
    """Daily digest publication policy. Disabled until explicitly configured."""

    enabled: bool = False
    timezone: str = "Asia/Shanghai"
    daily_time: str = "20:00"
    item_limit: int = 50
    observation_limit: int = 5000
    notify: bool = True
    public_base_url: str = ""
    api_summary: bool = True
    prompt_id: str = "digest"
    prompt_version: int = 4


@dataclass(frozen=True, slots=True)
class PatternConfig:
    label: str
    regex: str
    title_weight: float
    summary_weight: float


@dataclass(frozen=True, slots=True)
class WeightedTextRuleConfig:
    id: str
    kind: str
    source_ids: tuple[str, ...]
    threshold: float
    max_item_age_seconds: int
    notification_title: str
    priority: int
    tags: tuple[str, ...]
    patterns: tuple[PatternConfig, ...]
    topic: str | None = None


@dataclass(frozen=True, slots=True)
class AppConfig:
    schema_version: int
    service: ServiceConfig
    ntfy: NtfyConfig
    sources: tuple[SourceConfig, ...]
    rules: tuple[WeightedTextRuleConfig, ...]
    admin: AdminConfig = AdminConfig(False, "127.0.0.1", 18080, None)
    analysis: AnalysisConfig = AnalysisConfig()
    digest: DigestConfig = DigestConfig()
    notifications: NotificationPolicy | None = None


def _mapping(value: Any, location: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{location} must be a table")
    return value


def _reject_unknown(data: Mapping[str, Any], allowed: set[str], location: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"unknown {location} keys: {', '.join(unknown)}")


def _required(data: Mapping[str, Any], key: str, expected: type, location: str) -> Any:
    if key not in data:
        raise ConfigError(f"missing {location}.{key}")
    value = data[key]
    if expected is int and (not isinstance(value, int) or isinstance(value, bool)):
        raise ConfigError(f"{location}.{key} must be an integer")
    if expected is float and (not isinstance(value, (int, float)) or isinstance(value, bool)):
        raise ConfigError(f"{location}.{key} must be a number")
    if expected not in (int, float) and not isinstance(value, expected):
        raise ConfigError(f"{location}.{key} must be {expected.__name__}")
    return value


def _bounded_int(data: Mapping[str, Any], key: str, location: str, low: int, high: int) -> int:
    value = _required(data, key, int, location)
    if not low <= value <= high:
        raise ConfigError(f"{location}.{key} must be between {low} and {high}")
    return value


def _absolute_path(data: Mapping[str, Any], key: str, location: str) -> Path:
    value = Path(_required(data, key, str, location))
    if not value.is_absolute():
        raise ConfigError(f"{location}.{key} must be an absolute path")
    return value


def _identifier(value: str, location: str) -> str:
    if not _ID_RE.fullmatch(value):
        raise ConfigError(f"{location} must match {_ID_RE.pattern}")
    return value


def _string_list(value: Any, location: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{location} must be a non-empty string array")
    return tuple(value)


def _https_url(value: str, location: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ConfigError(f"{location} must be an HTTPS URL without embedded credentials")
    return value


def _parse_service(raw: Any) -> ServiceConfig:
    data = _mapping(raw, "service")
    allowed = {
        "database_path", "lock_path", "log_level", "source_failure_alert_after",
        "retention_days", "delivery_lease_seconds", "max_delivery_retry_seconds",
        "max_delivery_attempts", "max_delivery_age_seconds", "max_source_concurrency",
        "source_start_jitter_seconds", "heartbeat_interval_seconds",
        "incident_retention_days", "audit_retention_days", "dead_letter_retention_days",
        "managed_sources_path",
    }
    _reject_unknown(data, allowed, "service")
    log_level = _required(data, "log_level", str, "service").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigError("service.log_level is invalid")
    return ServiceConfig(
        database_path=_absolute_path(data, "database_path", "service"),
        lock_path=_absolute_path(data, "lock_path", "service"),
        log_level=log_level,
        source_failure_alert_after=_bounded_int(data, "source_failure_alert_after", "service", 1, 100),
        retention_days=_bounded_int(data, "retention_days", "service", 1, 3650),
        delivery_lease_seconds=_bounded_int(data, "delivery_lease_seconds", "service", 10, 3600),
        max_delivery_retry_seconds=_bounded_int(data, "max_delivery_retry_seconds", "service", 30, 86400),
        max_delivery_attempts=_bounded_int({"max_delivery_attempts": data.get("max_delivery_attempts", 12)}, "max_delivery_attempts", "service", 1, 1000),
        max_delivery_age_seconds=_bounded_int({"max_delivery_age_seconds": data.get("max_delivery_age_seconds", 604800)}, "max_delivery_age_seconds", "service", 60, 31536000),
        max_source_concurrency=_bounded_int({"max_source_concurrency": data.get("max_source_concurrency", 8)}, "max_source_concurrency", "service", 1, 64),
        source_start_jitter_seconds=_bounded_int({"source_start_jitter_seconds": data.get("source_start_jitter_seconds", 15)}, "source_start_jitter_seconds", "service", 0, 3600),
        heartbeat_interval_seconds=_bounded_int({"heartbeat_interval_seconds": data.get("heartbeat_interval_seconds", 15)}, "heartbeat_interval_seconds", "service", 5, 300),
        incident_retention_days=_bounded_int({"incident_retention_days": data.get("incident_retention_days", 365)}, "incident_retention_days", "service", 1, 3650),
        audit_retention_days=_bounded_int({"audit_retention_days": data.get("audit_retention_days", 730)}, "audit_retention_days", "service", 1, 3650),
        dead_letter_retention_days=_bounded_int({"dead_letter_retention_days": data.get("dead_letter_retention_days", 365)}, "dead_letter_retention_days", "service", 1, 3650),
        managed_sources_path=(
            _absolute_path(data, "managed_sources_path", "service")
            if data.get("managed_sources_path") is not None else None
        ),
    )


def _parse_ntfy(raw: Any) -> NtfyConfig:
    data = _mapping(raw, "ntfy")
    allowed = {"enabled", "base_url_env", "token_env", "default_topic", "timeout_seconds", "allowed_topics"}
    _reject_unknown(data, allowed, "ntfy")
    base_env = _required(data, "base_url_env", str, "ntfy")
    token_env = _required(data, "token_env", str, "ntfy")
    topic = _required(data, "default_topic", str, "ntfy")
    if not _ENV_RE.fullmatch(base_env) or not _ENV_RE.fullmatch(token_env):
        raise ConfigError("ntfy environment variable names are invalid")
    if not _TOPIC_RE.fullmatch(topic):
        raise ConfigError("ntfy.default_topic is invalid")
    topics = data.get("allowed_topics", [topic])
    if (not isinstance(topics, list) or not 1 <= len(topics) <= 16
            or any(not isinstance(item, str) or not _TOPIC_RE.fullmatch(item) for item in topics)
            or len(set(topics)) != len(topics) or topic not in topics):
        raise ConfigError("ntfy.allowed_topics must be unique valid topics and include default_topic")
    return NtfyConfig(
        enabled=_required(data, "enabled", bool, "ntfy"),
        base_url_env=base_env,
        token_env=token_env,
        default_topic=topic,
        timeout_seconds=_bounded_int(data, "timeout_seconds", "ntfy", 1, 120),
        allowed_topics=tuple(topics),
    )




# The catalogue writes these beside the settings of every collector.
_COMMON_SETTINGS = frozenset({
    "catalog_entry", "catalog_feed", "content_policy", "max_content_age_seconds", "topic", "user_confirmed_official_url"})


def _check_settings(source_id: str, kind: str, settings: Mapping[str, Any], registry: ProviderRegistry) -> None:
    """A mistyped setting must not leave the owner believing that it works."""
    known = {field.name for field in registry.require(kind).settings} | _COMMON_SETTINGS
    for name in sorted(set(settings) - known):
        close = difflib.get_close_matches(name, sorted(known), n=1)
        raise ConfigError(f"来源 {source_id} 的设置里有不认识的项目 {name}" + (f"，是不是想写 {close[0]}？" if close else ""))
    if kind == "host":
        from .host import port_spec
        for name in ("allowed_listen_ports", "required_listen_ports"):
            for value in settings.get(name, []):
                if port_spec(value) is None:
                    raise ConfigError(f"来源 {source_id} 的 {name} 里“{value}”不是有效端口，应写成 443、tcp:443 或 tcp:ipv4:443")
    elif kind == "quotes":
        from .quotes import parse_watch
        try:
            parse_watch(settings.get("watch", []))
        except ValueError as exc:
            raise ConfigError(f"来源 {source_id}：{exc}") from exc


def _parse_source(
    raw: Any,
    index: int,
    *,
    provider_registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
    strict: bool = True,
) -> SourceConfig:
    location = f"sources[{index}]"
    data = _mapping(raw, location)
    allowed = {
        "id", "kind", "publisher", "section", "dedupe_scope", "url", "allowed_hosts",
        "poll_interval_seconds", "request_timeout_seconds", "request_attempts",
        "retry_base_seconds", "max_response_bytes", "enabled", "settings", "region",
        "source_tier", "default_importance",
    }
    _reject_unknown(data, allowed, location)
    source_id = _identifier(_required(data, "id", str, location), f"{location}.id")
    kind = _required(data, "kind", str, location)
    try:
        provider_registry.require(kind)
    except ProviderConfigError as exc:
        raise ConfigError(f"{location}.kind is unsupported: {kind}") from exc
    raw_hosts = data.get("allowed_hosts", [])
    allowed_hosts = tuple(host.lower() for host in _string_list(raw_hosts, f"{location}.allowed_hosts")) if raw_hosts else ()
    raw_url = data.get("url")
    url = _https_url(raw_url, f"{location}.url") if raw_url is not None else None
    settings = data.get("settings", {})
    if not isinstance(settings, Mapping):
        raise ConfigError(f"{location}.settings must be a table")
    if any(not isinstance(key, str) for key in settings):
        raise ConfigError(f"{location}.settings keys must be strings")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"{location}.enabled must be bool")
    max_response_bytes = _bounded_int(
        data, "max_response_bytes", location, 1024, 10485760
    )
    try:
        provider_validation = validate_provider_configuration(
            kind=kind,
            url=url,
            allowed_hosts=allowed_hosts,
            settings=settings,
            enabled=enabled,
            max_response_bytes=max_response_bytes,
            location=f"{location}.settings",
            registry=provider_registry,
        )
    except ProviderConfigError as exc:
        raise ConfigError(str(exc)) from exc
    if enabled:
        try:
            _check_settings(source_id, kind, settings, provider_registry)
        except ConfigError as exc:
            if strict:
                raise
            # Saving refuses such a setting. A service that starts must not go
            # dark over one it has been ignoring all along.
            LOGGER.warning("source_setting_ignored source=%s detail=%s", source_id, exc)
    normalized_settings = dict(provider_validation.settings)
    publisher = _required(data, "publisher", str, location).strip()
    section = _required(data, "section", str, location).strip()
    dedupe_scope = _identifier(
        _required(data, "dedupe_scope", str, location), f"{location}.dedupe_scope"
    )
    if not publisher or not section:
        raise ConfigError(f"{location} publisher and section cannot be empty")
    region = _required(data, "region", str, location).strip().upper() if "region" in data else "GLOBAL"
    try:
        region = normalize_region(region)
    except ValueError as exc:
        raise ConfigError(f"{location}.region is invalid") from exc
    source_tier = _required(data, "source_tier", str, location).strip().lower() if "source_tier" in data else "secondary"
    if source_tier not in {"primary", "secondary", "social"}:
        raise ConfigError(f"{location}.source_tier is invalid")
    default_importance = _bounded_int(
        {"default_importance": data.get("default_importance", 3)},
        "default_importance", location, 1, 5,
    )
    return SourceConfig(
        id=source_id,
        kind=kind,
        publisher=publisher,
        section=section,
        dedupe_scope=dedupe_scope,
        url=url,
        allowed_hosts=allowed_hosts,
        poll_interval_seconds=_bounded_int(data, "poll_interval_seconds", location, 30, 86400),
        request_timeout_seconds=_bounded_int(data, "request_timeout_seconds", location, 1, 120),
        request_attempts=_bounded_int(data, "request_attempts", location, 1, 5),
        retry_base_seconds=_bounded_int(data, "retry_base_seconds", location, 1, 30),
        max_response_bytes=max_response_bytes,
        enabled=enabled,
        settings=normalized_settings,
        region=region,
        source_tier=source_tier,
        default_importance=default_importance,
    )


def parse_source_config(
    raw: Mapping[str, Any],
    *,
    provider_registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
) -> SourceConfig:
    """Validate one source for control-plane jobs and provider tooling."""
    return _parse_source(raw, 0, provider_registry=provider_registry)


def _parse_admin(raw: Any) -> AdminConfig:
    if raw is None:
        return AdminConfig(False, "127.0.0.1", 18080)
    data = _mapping(raw, "admin")
    _reject_unknown(data, {"enabled", "bind", "port", "auth_token_env", "public_base_url"}, "admin")
    enabled = _required(data, "enabled", bool, "admin")
    bind = _required(data, "bind", str, "admin").strip()
    if not bind:
        raise ConfigError("admin.bind cannot be empty")
    if bind not in {"127.0.0.1", "::1", "localhost"}:
        raise ConfigError("admin.bind must be loopback-only")
    port = _bounded_int(data, "port", "admin", 1024, 65535)
    auth_env = data.get("auth_token_env")
    if auth_env is not None and (not isinstance(auth_env, str) or not _ENV_RE.fullmatch(auth_env)):
        raise ConfigError("admin.auth_token_env is invalid")
    public_base_url = data.get("public_base_url", "")
    if not isinstance(public_base_url, str) or len(public_base_url) > 512:
        raise ConfigError("admin.public_base_url is invalid")
    if public_base_url:
        public_base_url = _https_url(public_base_url.rstrip("/"), "admin.public_base_url")
        parsed_public_url = urlsplit(public_base_url)
        if parsed_public_url.path or parsed_public_url.query or parsed_public_url.fragment:
            raise ConfigError("admin.public_base_url must be an HTTPS origin without a path")
    if enabled and auth_env is None:
        raise ConfigError("admin.auth_token_env is required when admin.enabled is true")
    return AdminConfig(enabled, bind, port, auth_env, public_base_url)


def _parse_analysis(raw: Any) -> AnalysisConfig:
    if raw is None:
        return AnalysisConfig()
    data = _mapping(raw, "analysis")
    allowed = {
        "enabled", "local_enabled", "local_base_url", "local_model", "local_model_fallbacks", "api_enabled",
        "api_base_url", "api_model", "api_model_fallbacks", "api_key_env", "prompt_id", "prompt_version",
        "timeout_seconds", "max_input_chars", "max_response_bytes", "max_tokens",
        "max_items_per_run", "daily_api_budget", "send_full_text", "region_weights",
        "shadow_mode", "api_triage_enabled",
    }
    _reject_unknown(data, allowed, "analysis")
    booleans = ("enabled", "local_enabled", "api_enabled", "api_triage_enabled", "send_full_text", "shadow_mode")
    values = {key: data.get(key, key == "shadow_mode") for key in booleans}
    for key, value in values.items():
        if not isinstance(value, bool):
            raise ConfigError(f"analysis.{key} must be bool")
    local_base_url = data.get("local_base_url", AnalysisConfig().local_base_url)
    api_base_url = data.get("api_base_url", "")
    local_model = data.get("local_model", "")
    api_model = data.get("api_model", "")
    local_fallbacks = data.get("local_model_fallbacks", [])
    api_fallbacks = data.get("api_model_fallbacks", [])
    api_key_env = data.get("api_key_env", "")
    for key, value in (("local_base_url", local_base_url), ("api_base_url", api_base_url),
                       ("local_model", local_model), ("api_model", api_model),
                       ("api_key_env", api_key_env)):
        if not isinstance(value, str) or len(value) > 256:
            raise ConfigError(f"analysis.{key} is invalid")
    def _models(value: Any, key: str) -> tuple[str, ...]:
        if not isinstance(value, list) or len(value) > 8 or not all(isinstance(item, str) for item in value):
            raise ConfigError(f"analysis.{key} must be an array of at most 8 strings")
        result: list[str] = []
        for item in value:
            model = item.strip()
            if not model or len(model) > 128 or any(ord(char) < 32 for char in model):
                raise ConfigError(f"analysis.{key} contains an invalid model")
            if model not in result:
                result.append(model)
        return tuple(result)
    local_model_fallbacks = _models(local_fallbacks, "local_model_fallbacks")
    api_model_fallbacks = _models(api_fallbacks, "api_model_fallbacks")
    for endpoint in (local_base_url, api_base_url):
        parsed_endpoint = urlsplit(endpoint)
        if parsed_endpoint.username or parsed_endpoint.password or parsed_endpoint.query or parsed_endpoint.fragment:
            raise ConfigError("analysis endpoint cannot include credentials, query or fragment")
    if values["local_enabled"]:
        parsed = urlsplit(local_base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ConfigError("analysis.local_base_url must be loopback HTTP")
        if not local_model.strip():
            raise ConfigError("analysis.local_model is required when local analysis is enabled")
    if values["api_enabled"]:
        api_base_url = _https_url(api_base_url, "analysis.api_base_url")
        if not api_model.strip() or not _ENV_RE.fullmatch(api_key_env):
            raise ConfigError("analysis API model and key environment variable are required")
    prompt_id = data.get("prompt_id", "triage")
    if not isinstance(prompt_id, str) or not _ID_RE.fullmatch(prompt_id):
        raise ConfigError("analysis.prompt_id is invalid")
    prompt_version = _bounded_int({"prompt_version": data.get("prompt_version", 1)}, "prompt_version", "analysis", 1, 10000)
    timeout_seconds = _bounded_int({"timeout_seconds": data.get("timeout_seconds", 20)}, "timeout_seconds", "analysis", 1, 120)
    max_input_chars = _bounded_int({"max_input_chars": data.get("max_input_chars", 12000)}, "max_input_chars", "analysis", 512, 100000)
    max_response_bytes = _bounded_int({"max_response_bytes": data.get("max_response_bytes", 65536)}, "max_response_bytes", "analysis", 1024, 4 * 1024 * 1024)
    max_tokens = _bounded_int({"max_tokens": data.get("max_tokens", 300)}, "max_tokens", "analysis", 1, 4096)
    max_items_per_run = _bounded_int({"max_items_per_run": data.get("max_items_per_run", 50)}, "max_items_per_run", "analysis", 1, 500)
    daily_api_budget = _bounded_int({"daily_api_budget": data.get("daily_api_budget", 2)}, "daily_api_budget", "analysis", 0, 1000)
    weights = data.get("region_weights", {"CN": 5, "JP": 4, "US": 5, "GLOBAL": 3, "OTHER": 3})
    if not isinstance(weights, Mapping):
        raise ConfigError("analysis.region_weights has invalid regions")
    normalized_weights: dict[str, int] = {}
    for raw_region, raw_weight in weights.items():
        if not isinstance(raw_region, str):
            raise ConfigError("analysis.region_weights has invalid regions")
        try:
            region = normalize_region(raw_region)
        except ValueError as exc:
            raise ConfigError("analysis.region_weights has invalid regions") from exc
        normalized_weights[region] = _bounded_int(
            {region: raw_weight}, region, "analysis.region_weights", 1, 5
        )
    return AnalysisConfig(
        **values,
        local_base_url=local_base_url,
        local_model=local_model.strip(),
        local_model_fallbacks=local_model_fallbacks,
        api_base_url=api_base_url,
        api_model=api_model.strip(),
        api_model_fallbacks=api_model_fallbacks,
        api_key_env=api_key_env,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        timeout_seconds=timeout_seconds,
        max_input_chars=max_input_chars,
        max_response_bytes=max_response_bytes,
        max_tokens=max_tokens,
        max_items_per_run=max_items_per_run,
        daily_api_budget=daily_api_budget,
        region_weights=normalized_weights,
    )


def _parse_digest(raw: Any) -> DigestConfig:
    if raw is None:
        return DigestConfig()
    data = _mapping(raw, "digest")
    _reject_unknown(
        data,
        {"enabled", "timezone", "daily_time", "item_limit", "observation_limit", "notify", "public_base_url",
         "api_summary", "prompt_id", "prompt_version"},
        "digest",
    )
    enabled = data.get("enabled", False)
    notify = data.get("notify", True)
    api_summary = data.get("api_summary", True)
    if not isinstance(api_summary, bool):
        raise ConfigError("digest.api_summary must be bool")
    prompt_id = data.get("prompt_id", "digest")
    if not isinstance(prompt_id, str) or not _ID_RE.fullmatch(prompt_id):
        raise ConfigError("digest.prompt_id is invalid")
    if not isinstance(enabled, bool) or not isinstance(notify, bool):
        raise ConfigError("digest.enabled and digest.notify must be bool")
    timezone = data.get("timezone", "Asia/Shanghai")
    daily_time = data.get("daily_time", "20:00")
    public_base_url = data.get("public_base_url", "")
    if not isinstance(timezone, str) or not timezone.strip() or len(timezone) > 128:
        raise ConfigError("digest.timezone is invalid")
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError("digest.timezone is unknown") from exc
    if not isinstance(daily_time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", daily_time):
        raise ConfigError("digest.daily_time must use HH:MM")
    if not isinstance(public_base_url, str) or len(public_base_url) > 512:
        raise ConfigError("digest.public_base_url is invalid")
    if public_base_url:
        public_base_url = _https_url(public_base_url.rstrip("/"), "digest.public_base_url")
    if enabled and notify and not public_base_url:
        raise ConfigError("digest.public_base_url is required when digest notifications are enabled")
    return DigestConfig(
        enabled=enabled,
        timezone=timezone,
        daily_time=daily_time,
        item_limit=_bounded_int({"item_limit": data.get("item_limit", 50)}, "item_limit", "digest", 1, 100),
        observation_limit=_bounded_int({"observation_limit": data.get("observation_limit", 5000)}, "observation_limit", "digest", 1, 5000),
        notify=notify,
        public_base_url=public_base_url,
        api_summary=api_summary,
        prompt_id=prompt_id,
        prompt_version=_bounded_int({"prompt_version": data.get("prompt_version", 4)}, "prompt_version", "digest", 1, 10000),
    )


def _parse_rule(raw: Any, index: int) -> WeightedTextRuleConfig:
    location = f"rules[{index}]"
    data = _mapping(raw, location)
    allowed = {
        "id", "kind", "source_ids", "threshold", "max_item_age_seconds",
        "notification_title", "priority", "tags", "topic", "patterns",
    }
    _reject_unknown(data, allowed, location)
    rule_id = _identifier(_required(data, "id", str, location), f"{location}.id")
    kind = _required(data, "kind", str, location)
    if kind != "weighted_text":
        raise ConfigError(f"{location}.kind is unsupported: {kind}")
    threshold = float(_required(data, "threshold", float, location))
    if threshold <= 0:
        raise ConfigError(f"{location}.threshold must be positive")
    tags = _string_list(data.get("tags"), f"{location}.tags")
    if any(not _TAG_RE.fullmatch(tag) for tag in tags):
        raise ConfigError(f"{location}.tags contains an invalid ntfy tag")
    topic = data.get("topic")
    if topic is not None and (not isinstance(topic, str) or not _TOPIC_RE.fullmatch(topic)):
        raise ConfigError(f"{location}.topic is invalid")
    pattern_rows = data.get("patterns")
    if not isinstance(pattern_rows, list) or not pattern_rows:
        raise ConfigError(f"{location}.patterns must be a non-empty table array")
    patterns: list[PatternConfig] = []
    for pattern_index, raw_pattern in enumerate(pattern_rows):
        pattern_location = f"{location}.patterns[{pattern_index}]"
        pattern = _mapping(raw_pattern, pattern_location)
        _reject_unknown(pattern, {"label", "regex", "title_weight", "summary_weight"}, pattern_location)
        expression = _required(pattern, "regex", str, pattern_location)
        if len(expression) > 512:
            raise ConfigError(f"{pattern_location}.regex is too long")
        try:
            compile_safe_regex(expression)
        except re.error as exc:
            raise ConfigError(f"{pattern_location}.regex is invalid: {exc}") from exc
        except UnsafeRegexError as exc:
            raise ConfigError(f"{pattern_location}.regex is unsafe: {exc}") from exc
        patterns.append(PatternConfig(
            label=_required(pattern, "label", str, pattern_location).strip(),
            regex=expression,
            title_weight=float(_required(pattern, "title_weight", float, pattern_location)),
            summary_weight=float(_required(pattern, "summary_weight", float, pattern_location)),
        ))
    return WeightedTextRuleConfig(
        id=rule_id,
        kind=kind,
        source_ids=_string_list(data.get("source_ids"), f"{location}.source_ids"),
        threshold=threshold,
        max_item_age_seconds=_bounded_int(data, "max_item_age_seconds", location, 60, 2592000),
        notification_title=_required(data, "notification_title", str, location).strip(),
        priority=_bounded_int(data, "priority", location, 1, 5),
        tags=tags,
        patterns=tuple(patterns),
        topic=topic,
    )


def load_config(
    path: str | Path,
    *,
    include_managed: bool = True,
    provider_registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
    managed_override: Mapping[str, Any] | None = None,
) -> AppConfig:
    config_path = Path(path)
    try:
        with config_path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot load configuration: {exc}") from exc

    _reject_unknown(data, {"schema_version", "service", "ntfy", "sources", "rules", "admin", "analysis", "digest", "notifications"}, "top-level")
    version = _required(data, "schema_version", int, "top-level")
    if version not in {1, 2}:
        raise ConfigError(f"unsupported schema_version: {version}")
    raw_sources = data.get("sources")
    raw_rules = data.get("rules")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ConfigError("sources must be a non-empty table array")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ConfigError("rules must be a non-empty table array")

    source_rows = list(raw_sources)
    rule_rows = list(raw_rules)
    analysis_raw = data.get("analysis")
    digest_raw = data.get("digest")
    notifications_raw = data.get("notifications")
    base_service = _parse_service(data.get("service"))
    managed_path = base_service.managed_sources_path
    managed: Mapping[str, Any] | None = None
    if include_managed and managed_override is not None:
        managed = managed_override
    elif include_managed:
        try:
            managed_readable = bool(
                managed_path and managed_path.exists() and os.access(managed_path, os.R_OK)
            )
        except OSError:
            managed_readable = False
        if managed_readable and managed_path is not None:
            try:
                loaded = json.loads(managed_path.read_text(encoding="utf-8"))
            except PermissionError:
                # Operators may validate the base TOML without service-owned files.
                loaded = None
            except (OSError, ValueError) as exc:
                raise ConfigError(f"cannot load managed configuration: {exc}") from exc
            if loaded is not None and not isinstance(loaded, Mapping):
                raise ConfigError("managed configuration must be an object")
            managed = loaded
    if managed is not None:
        if managed is not None and not isinstance(managed, Mapping):
            raise ConfigError("managed configuration must be an object")
        if isinstance(managed.get("sources", []), list):
            overrides = {item.get("id"): item for item in managed.get("sources", []) if isinstance(item, Mapping)}
            source_rows = [overrides.pop(item.get("id"), item) if isinstance(item, Mapping) else item for item in source_rows]
            source_rows.extend(overrides.values())
        if isinstance(managed.get("rules", []), list):
            overrides = {item.get("id"): item for item in managed.get("rules", []) if isinstance(item, Mapping)}
            rule_rows = [overrides.pop(item.get("id"), item) if isinstance(item, Mapping) else item for item in rule_rows]
            rule_rows.extend(overrides.values())
        if isinstance(managed.get("analysis"), Mapping):
            analysis_raw = managed["analysis"]
        if isinstance(managed.get("digest"), Mapping):
            digest_raw = managed["digest"]
        if "notifications" in managed:
            notifications_raw = managed["notifications"]
    sources = tuple(
        _parse_source(source, index, provider_registry=provider_registry, strict=False)
        for index, source in enumerate(source_rows)
    )
    rules = tuple(_parse_rule(rule, index) for index, rule in enumerate(rule_rows))
    source_ids = [source.id for source in sources]
    rule_ids = [rule.id for rule in rules]
    if len(source_ids) != len(set(source_ids)):
        raise ConfigError("source IDs must be unique")
    if len(rule_ids) != len(set(rule_ids)):
        raise ConfigError("rule IDs must be unique")
    unknown_rule_sources = sorted({item for rule in rules for item in rule.source_ids} - set(source_ids))
    if unknown_rule_sources:
        raise ConfigError(f"rules reference unknown sources: {', '.join(unknown_rule_sources)}")

    ntfy = _parse_ntfy(data.get("ntfy"))
    try:
        notifications = parse_notification_policy(notifications_raw) if notifications_raw is not None else None
        if notifications is not None:
            validate_notification_topics(notifications, ntfy.allowed_topics)
        if any(rule.topic is not None and rule.topic not in ntfy.allowed_topics for rule in rules):
            raise ValueError("rule topic is not provisioned for this publisher")
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    return AppConfig(
        schema_version=version,
        service=base_service,
        ntfy=ntfy,
        sources=sources,
        rules=rules,
        admin=_parse_admin(data.get("admin")),
        analysis=_parse_analysis(analysis_raw),
        digest=_parse_digest(digest_raw),
        notifications=notifications,
    )
