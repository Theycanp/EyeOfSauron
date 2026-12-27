"""Preview and explicitly activate the news-quality operating choices.

Two independent, reversible changes: poll a few leading sources more often, and
switch the optional model review on with a small daily cap. Without ``--apply``
nothing is written. Operator-owned values that already differ are left alone.
"""
from __future__ import annotations

import argparse
import copy
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from argus.admin import ManagedConfigStore
from argus.config import load_config
from argus.database import Database

# Feeds whose reports most often confirm a breaking event. The conditional
# requests stay cheap: an unchanged feed answers 304.
POLL_SECONDS = {
    "channel_news_asia_news": (900, 300), "new_york_times_world": (900, 300), "financial_times_global_economy": (900, 300),
    "ecb_press_releases": (900, 300), "bank_of_japan_whats_new": (900, 300), "bank_of_england_news": (900, 300),
}
DAILY_CALLS = 40


def plan_sources(payload: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    planned = copy.deepcopy(dict(payload))
    changed = []
    for source in planned.get("sources", []):
        expected = POLL_SECONDS.get(source["id"])
        if expected is not None and source.get("poll_interval_seconds") == expected[0]:
            source["poll_interval_seconds"] = expected[1]
            changed.append(source["id"])
    return planned, changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--expect-revision", type=int, required=True)
    parser.add_argument("--review", choices=("keep", "on", "off"), default="keep", help="model review of candidate events")
    parser.add_argument("--daily-calls", type=int, default=DAILY_CALLS)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    base = load_config(args.config, include_managed=False)
    if base.service.managed_sources_path is None:
        parser.error("managed configuration path is required")
    database = Database(base.service.database_path)
    try:
        active = database.get_active_config_revision()
        revision = int(active["revision"]) if active else 0
        if revision != args.expect_revision:
            parser.error(f"configuration changed: expected {args.expect_revision}, found {revision}")
        planned, changed = plan_sources(active["payload"] if active else {})
        config = load_config(args.config, managed_override=planned)
        settings, attention_revision = database.attention.load_settings()
        reviewed = settings if args.review == "keep" else replace(
            settings, ai_push_enabled=args.review == "on", ai_digest_enabled=args.review == "on", ai_daily_calls=args.daily_calls)
        print(json.dumps({
            "revision": revision, "faster_sources": changed, "attention_revision": attention_revision,
            "review_push": reviewed.ai_push_enabled, "review_digest": reviewed.ai_digest_enabled,
            "daily_calls": reviewed.ai_daily_calls,
        }, ensure_ascii=False), flush=True)
        if not args.apply:
            print("Preview only; nothing changed.")
            return
        if changed:
            store = ManagedConfigStore(
                base.service.managed_sources_path, {source.id for source in base.sources}, {rule.id for rule in base.rules},
                database, notification_topics=config.ntfy.allowed_topics)
            print("configuration revision", store.write(
                planned, actor="operations:news-quality", reason="Poll leading news sources every five minutes",
                expected_revision=revision))
        if reviewed != settings:
            print("attention revision", database.attention.save_settings(
                reviewed, expected_revision=attention_revision, actor="operations:news-quality", now=int(time.time())))
    finally:
        database.close()


if __name__ == "__main__":
    main()
