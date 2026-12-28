"""Validated domain input for administrator-created events."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping


_REGION_RE = re.compile(r"^[A-Z][A-Z0-9_-]{1,15}$")
_TOPIC_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


class ManualEventError(ValueError):
    """The requested manual event cannot be accepted."""


@dataclass(frozen=True, slots=True)
class ManualEventSpec:
    title: str
    summary: str
    importance: int
    region: str
    topic: str
    source_url: str = ""


def _text(value: Any, name: str, *, maximum: int, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise ManualEventError(f"{name}必须是文字。")
    normalized = value.strip()
    if not normalized:
        raise ManualEventError(f"请填写{name}。")
    if len(normalized) > maximum:
        raise ManualEventError(f"{name}最多 {maximum} 个字。")
    if any(ord(char) < 32 and (not multiline or char not in "\n\t") for char in normalized):
        raise ManualEventError(f"{name}里有不能保存的特殊字符。")
    return normalized


def _source_url(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ManualEventError("来源链接必须是文字。")
    normalized = value.strip()
    if len(normalized) > 2048:
        raise ManualEventError("来源链接太长了。")
    if any(ord(char) < 32 or char.isspace() for char in normalized):
        raise ManualEventError("来源链接里不能有空格。")
    try:
        parsed = urllib.parse.urlsplit(normalized)
        _ = parsed.port
    except ValueError as exc:
        raise ManualEventError("来源链接不正确。") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ManualEventError("来源链接要以 https:// 开头。")
    if parsed.username or parsed.password:
        raise ManualEventError("来源链接里不能带用户名或密码。")
    if parsed.fragment:
        raise ManualEventError("来源链接里不能有 # 后面的部分。")
    return normalized


def parse_manual_event(data: Mapping[str, Any]) -> ManualEventSpec:
    """Normalize an untrusted administration request into a domain value."""
    importance = data.get("importance", 3)
    if not isinstance(importance, int) or isinstance(importance, bool) or not 1 <= importance <= 5:
        raise ManualEventError("重要程度要在 1 到 5 之间。")
    region = _text(data.get("region", "GLOBAL"), "地区", maximum=16).upper()
    topic = _text(data.get("topic", "general"), "主题", maximum=32).lower()
    if not _REGION_RE.fullmatch(region):
        raise ManualEventError("地区代码不正确。")
    if not _TOPIC_RE.fullmatch(topic):
        raise ManualEventError("主题代码不正确。")
    return ManualEventSpec(
        title=_text(data.get("title"), "标题", maximum=180),
        summary=_text(data.get("summary"), "内容", maximum=5000, multiline=True),
        importance=importance,
        region=region,
        topic=topic,
        source_url=_source_url(data.get("source_url", "")),
    )
