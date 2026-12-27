"""Preview and explicitly activate the news-quality operating choices.

Two independent, reversible changes: poll a few leading sources more often, and
switch the model tasks (push review, digest review, same-event judgement) on or
off. Models themselves are chosen on the AI page. Without ``--apply``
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
    parser.add_argument("--ai", choices=("keep", "on", "off"), default="keep", help="all optional model tasks")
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
        settings, ai_revision = database.ai.load_settings()
        wanted = settings if args.ai == "keep" else replace(
            settings, review_pushes=args.ai == "on", review_digest=args.ai == "on", link_events=args.ai == "on",
            sort_hot_topics=args.ai == "on")
        print(json.dumps({"revision": revision, "faster_sources": changed, "ai_revision": ai_revision,
                          "ai": wanted.to_payload()}, ensure_ascii=False), flush=True)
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
        if wanted != settings:
            print("AI settings revision", database.ai.save_settings(
                wanted, expected_revision=ai_revision, actor="operations:news-quality", now=int(time.time())))
    finally:
        database.close()


if __name__ == "__main__":
    main()
