"""Kept only until the console stops asking for it."""

from __future__ import annotations

from typing import Any


def event_quality(*_: Any, **__: Any) -> dict[str, Any]:
    return {}


def event_match_evidence(repository: Any, event_key: str) -> dict[str, Any]:
    return {"reports": [report.title for report in repository.list_event_reports(event_key, limit=200)]}
