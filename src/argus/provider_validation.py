from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .providers import (
    DEFAULT_PROVIDER_REGISTRY,
    ProviderConfigError,
    ProviderRegistry,
    UrlMode,
)
from .content import parse_content_policy


# Keys of argus.hot_boards.BOARD_FORMATS; repeated because the parsers import
# the configuration that is validated here.
INDEX_FORMATS = frozenset({"html", "html_dated", "govcn_json", "sina_roll", "huanqiu"})
HOT_BOARD_FORMATS = frozenset({
    "baidu", "toutiao", "zhihu", "douyin", "tieba", "thepaper", "tencent", "bluesky", "google_trends", "rss_rank"})

_ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
# A source names the variables that hold its credentials, and the engine sends
# their values to the host the source names. Both ends are therefore fixed
# here: otherwise editing a source could send the push or AI key anywhere.
CREDENTIAL_PREFIXES = {
    "x": ("X_", "TWITTER_"),
    "market": ("ALPACA_", "APCA_"),
    "imap": ("IMAP_", "MAIL_"),
}
CREDENTIAL_HOSTS = {
    "x": frozenset({"api.x.com", "api.twitter.com"}),
    "market": frozenset({"data.alpaca.markets", "api.alpaca.markets", "paper-api.alpaca.markets"}),
}
_PUBLIC_NAME_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".intranet", ".lan", ".home", ".corp", ".arpa", ".onion")


@dataclass(frozen=True, slots=True)
class ProviderValidationResult:
    settings: Mapping[str, Any]
    credential_refs: Mapping[str, str]


def _secret_ref(settings: Mapping[str, Any], key: str, location: str) -> str:
    value = settings.get(key)
    if not isinstance(value, str) or not _ENV_RE.fullmatch(value):
        raise ProviderConfigError(f"{location}.{key} is invalid")
    return value


def _setting_int(
    settings: Mapping[str, Any], key: str, default: int, location: str, low: int, high: int
) -> int:
    value = settings.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ProviderConfigError(f"{location}.{key} must be between {low} and {high}")
    return value


def _setting_float(
    settings: Mapping[str, Any], key: str, default: float, location: str, low: float, high: float
) -> float:
    value = settings.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ProviderConfigError(f"{location}.{key} must be a number")
    result = float(value)
    if not math.isfinite(result) or not low <= result <= high:
        raise ProviderConfigError(
            f"{location}.{key} must be finite and between {low} and {high}"
        )
    return result


def _plain_https_base(value: Any, location: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ProviderConfigError(f"{location} is required")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ProviderConfigError(f"{location} must be a plain HTTPS origin/path")
    return value, parsed.hostname.lower()


def _validate_declared_settings(spec: Any, settings: Mapping[str, Any], location: str) -> None:
    """Execute the portable subset of each provider's declared field schema."""
    for field in spec.settings:
        present = field.name in settings
        value = settings.get(field.name)
        if field.required_when_enabled and (
            not present or value is None or value == "" or value == []
        ):
            raise ProviderConfigError(f"{location}.{field.name} is required")
        if not present:
            continue
        value_type = field.value_type
        if value_type in {"string", "hostname", "path_template"}:
            valid = isinstance(value, str)
        elif value_type == "numeric_string":
            valid = isinstance(value, str) and value.isdigit()
        elif value_type in {"environment_variable", "https_url"}:
            valid = isinstance(value, str)
        elif value_type == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif value_type == "number":
            valid = (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
            )
        elif value_type == "boolean":
            valid = isinstance(value, bool)
        elif value_type == "string_array":
            valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
        elif value_type == "listen_endpoint_array":
            valid = isinstance(value, list) and all(
                isinstance(item, (int, str)) and not isinstance(item, bool) for item in value
            )
        else:
            raise ProviderConfigError(
                f"provider {spec.kind} declares unsupported field type {value_type}"
            )
        if not valid:
            raise ProviderConfigError(
                f"{location}.{field.name} must be {value_type}"
            )
        if field.secret_reference or value_type == "environment_variable":
            _secret_ref(settings, field.name, location)
        if value_type == "https_url":
            _plain_https_base(value, f"{location}.{field.name}")
        if field.minimum is not None and float(value) < field.minimum:
            raise ProviderConfigError(
                f"{location}.{field.name} must be at least {field.minimum:g}"
            )
        if field.maximum is not None and float(value) > field.maximum:
            raise ProviderConfigError(
                f"{location}.{field.name} must be at most {field.maximum:g}"
            )


def _validate_market(settings: Mapping[str, Any], location: str) -> dict[str, Any]:
    normalized = dict(settings)
    symbols = settings.get("symbols")
    if (
        not isinstance(symbols, list)
        or not symbols
        or len(symbols) > 500
        or not all(isinstance(item, str) and item.strip() for item in symbols)
    ):
        raise ProviderConfigError(f"{location}.symbols must contain 1 to 500 symbols")
    normalized["symbols"] = list(dict.fromkeys(item.strip().upper() for item in symbols))
    api_base, api_host = _plain_https_base(settings.get("api_base_url"), f"{location}.api_base_url")
    if api_host not in CREDENTIAL_HOSTS["market"]:
        raise ProviderConfigError(
            f"{location}.api_base_url host is not allowed for its credentials"
        )
    normalized["api_base_url"] = api_base
    path_template = settings.get("path_template", "/v2/stocks/{symbol}/snapshot")
    if (
        not isinstance(path_template, str)
        or len(path_template) > 512
        or not path_template.startswith("/")
        or path_template.count("{symbol}") != 1
        or "?" in path_template
        or "#" in path_template
    ):
        raise ProviderConfigError(
            f"{location}.path_template must be a relative path containing exactly one {{symbol}}"
        )
    normalized["path_template"] = path_template
    normalized["price_change_threshold"] = _setting_float(
        settings, "price_change_threshold", 5.0, location, 0.01, 1000.0
    )
    normalized["volume_multiplier"] = _setting_float(
        settings, "volume_multiplier", 3.0, location, 0.01, 1000000.0
    )
    normalized["gap_threshold"] = _setting_float(
        settings, "gap_threshold", 3.0, location, 0.01, 1000.0
    )
    normalized["cooldown_seconds"] = _setting_int(
        settings, "cooldown_seconds", 1800, location, 60, 86400
    )
    normalized["max_quote_age_seconds"] = _setting_int(
        settings, "max_quote_age_seconds", 345600, location, 60, 604800
    )
    require_timestamp = settings.get("require_quote_timestamp", False)
    if not isinstance(require_timestamp, bool):
        raise ProviderConfigError(f"{location}.require_quote_timestamp must be bool")
    normalized["require_quote_timestamp"] = require_timestamp
    return normalized


def _validate_x(settings: Mapping[str, Any], location: str) -> dict[str, Any]:
    normalized = dict(settings)
    if not str(settings.get("user_id", "")).isdigit():
        raise ProviderConfigError(f"{location}.user_id must be numeric")
    api_base, api_host = _plain_https_base(
        settings.get("api_base_url", "https://api.x.com/2"),
        f"{location}.api_base_url",
    )
    if api_host not in CREDENTIAL_HOSTS["x"]:
        raise ProviderConfigError(
            f"{location}.api_base_url host is not allowed for its credential"
        )
    normalized["api_base_url"] = api_base
    normalized["max_pages_per_poll"] = _setting_int(
        settings, "max_pages_per_poll", 5, location, 1, 100
    )
    exclude_replies = settings.get("exclude_replies", True)
    if not isinstance(exclude_replies, bool):
        raise ProviderConfigError(f"{location}.exclude_replies must be bool")
    normalized["exclude_replies"] = exclude_replies
    return normalized


def _validate_imap(
    settings: Mapping[str, Any], max_response_bytes: int, location: str
) -> dict[str, Any]:
    normalized = dict(settings)
    host = settings.get("host")
    name = host.strip().lower() if isinstance(host, str) else ""
    if not _PUBLIC_NAME_RE.fullmatch(name) or name.endswith(_LOCAL_SUFFIXES):
        raise ProviderConfigError(f"{location}.host must be the public name of a mail server")
    normalized["host"] = name
    normalized["port"] = _setting_int(settings, "port", 993, location, 1, 65535)
    normalized["batch_size"] = _setting_int(settings, "batch_size", 100, location, 1, 500)
    normalized["max_message_bytes"] = _setting_int(
        settings,
        "max_message_bytes",
        max_response_bytes,
        location,
        1024,
        10485760,
    )
    return normalized


def _validate_host(settings: Mapping[str, Any], location: str) -> dict[str, Any]:
    normalized = dict(settings)
    for key, default in (
        ("disk_used_percent", 90.0),
        ("inode_used_percent", 90.0),
        ("memory_used_percent", 90.0),
    ):
        normalized[key] = _setting_float(settings, key, default, location, 0.1, 100.0)
    normalized["load1"] = _setting_float(
        settings,
        "load1",
        float(max(1, os.cpu_count() or 1)),
        location,
        0.01,
        1000000.0,
    )
    normalized["load_sustain_seconds"] = _setting_int(
        settings, "load_sustain_seconds", 1800, location, 0, 86400,
    )
    return normalized


def validate_provider_configuration(
    *,
    kind: str,
    url: str | None,
    allowed_hosts: tuple[str, ...],
    settings: Mapping[str, Any],
    enabled: bool,
    max_response_bytes: int,
    location: str,
    registry: ProviderRegistry = DEFAULT_PROVIDER_REGISTRY,
) -> ProviderValidationResult:
    """Validate one provider while preserving disabled-source compatibility."""

    spec = registry.require(kind)
    source_location = (
        location.removesuffix(".settings")
        if location.endswith(".settings")
        else location
    )
    if spec.url_mode is UrlMode.REQUIRED:
        if url is None:
            raise ProviderConfigError(f"missing {source_location}.url")
        host = (urlsplit(url).hostname or "").lower()
        if host not in allowed_hosts:
            raise ProviderConfigError(
                f"{source_location}.url host must be present in allowed_hosts"
            )
    if enabled and not spec.runtime_collector:
        raise ProviderConfigError(
            f"{source_location}.kind {kind} is experimental and has no runtime collector; keep it disabled"
        )
    normalized: dict[str, Any] = dict(settings)
    if kind in {"rss", "official_list"}:
        normalized["max_content_age_seconds"] = _setting_int(
            settings, "max_content_age_seconds", 0, location, 0, 31536000
        )
        try:
            normalized["content_policy"] = parse_content_policy(
                settings.get("content_policy")
            ).value
        except ValueError as exc:
            raise ProviderConfigError(f"{location}.content_policy is invalid") from exc
        normalized["content_max_characters"] = _setting_int(
            settings, "content_max_characters", 100000, location, 1000, 200000
        )
        normalized["content_max_response_bytes"] = _setting_int(
            settings, "content_max_response_bytes", 4194304, location, 1024, 10485760
        )
        normalized["content_timeout_seconds"] = _setting_int(
            settings, "content_timeout_seconds", 20, location, 1, 120
        )
        profile = settings.get("entry_filter_profile", "")
        if profile not in {"", "jma_exceptional_hazards", "jma_global_significance", "gdacs_orange_red"}:
            raise ProviderConfigError(f"{location}.entry_filter_profile is unsupported")
        normalized["entry_filter_profile"] = profile
        notification_eligible = settings.get("notification_eligible", True)
        if not isinstance(notification_eligible, bool):
            raise ProviderConfigError(f"{location}.notification_eligible must be bool")
        normalized["notification_eligible"] = notification_eligible
    if enabled:
        _validate_declared_settings(spec, settings, location)
        if kind == "official_list":
            if settings.get("index_format", "html") not in INDEX_FORMATS:
                raise ProviderConfigError("unsupported official index format")
            prefixes = settings.get("article_url_prefixes", [])
            if not 1 <= len(prefixes) <= 32:
                raise ProviderConfigError("official list requires 1 to 32 article URL prefixes")
            for prefix in prefixes:
                _, host = _plain_https_base(prefix, location)
                if host not in allowed_hosts or not urlsplit(prefix).path.endswith("/"):
                    raise ProviderConfigError("article URL prefix must end in / and use an allowed host")
            try:
                ZoneInfo(str(settings.get("timezone", "UTC")))
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ProviderConfigError("official list timezone is invalid") from exc
        if kind == "market":
            normalized = _validate_market(settings, location)
        elif kind == "x":
            normalized = _validate_x(settings, location)
        elif kind == "hot_board" and settings.get("board_format") not in HOT_BOARD_FORMATS:
            raise ProviderConfigError(f"{location}.board_format is unsupported")
        elif kind == "youtube" and not str(settings.get("channel_id", "")).strip():
            raise ProviderConfigError(f"{location}.channel_id is required")
        elif kind == "imap":
            normalized = _validate_imap(settings, max_response_bytes, location)
        elif kind == "host":
            normalized = _validate_host(settings, location)

    credential_refs: dict[str, str] = {}
    if enabled:
        for requirement in spec.credentials:
            if requirement.required_when_enabled:
                variable = _secret_ref(settings, requirement.setting_name, location)
                prefixes = CREDENTIAL_PREFIXES.get(kind, ())
                if not variable.startswith(prefixes):
                    raise ProviderConfigError(
                        f"{location}.{requirement.setting_name} must name a variable starting with {' or '.join(prefixes)}"
                    )
                credential_refs[requirement.setting_name] = variable
    return ProviderValidationResult(normalized, credential_refs)
