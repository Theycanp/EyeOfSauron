"""Preview, probe and explicitly activate the reviewed official news rollout."""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from argus.adapters import build_collector
from argus.admin import ManagedConfigStore
from argus.config import load_config, parse_source_config
from argus.database import Database
from argus.models import SourceState
from argus.news_rollout import (
    plan_coverage,
    plan_disaster_signal_policy,
    plan_event_metadata,
    plan_official_news,
)
from argus.runtime_rollout import plan_runtime_audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expect-revision", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--runtime-audit", action="store_true", help="apply the reviewed v0.15 runtime fixes")
    mode.add_argument("--event-metadata", action="store_true", help="fill missing legacy Fed source metadata")
    mode.add_argument(
        "--disaster-signal-policy", action="store_true",
        help="retain only globally significant JMA evidence while preserving global alerts",
    )
    mode.add_argument("--coverage", action="store_true", help="broad coverage reviewed in December 2026")
    parser.add_argument("--skip-failing", action="store_true",
                        help="leave out additions that cannot be read now instead of refusing the whole rollout")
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
        current = active["payload"] if active else {}
        if args.disaster_signal_policy:
            planned, additions = plan_disaster_signal_policy(current)
        elif args.event_metadata:
            planned, additions = plan_event_metadata(current)
        elif args.coverage:
            planned, changes = plan_coverage(current, base.sources)
            additions = changes["added"]
            print(json.dumps({name: changes[name] for name in ("faster", "retired")}, ensure_ascii=False), flush=True)
        else:
            planned, additions = (plan_runtime_audit(current) if args.runtime_audit
                                  else plan_official_news(current, base.sources))
        config = load_config(args.config, managed_override=planned)
        print(json.dumps({"revision": revision, "additions": [item["id"] for item in additions],
                          "enabled_after": sum(s.enabled for s in config.sources)}, ensure_ascii=False), flush=True)

        def probe(raw):
            source = parse_source_config(raw)
            state = SourceState(source.id, False, None, None, None, None, 0, False, None)
            result = build_collector(source).fetch(state)
            return {"source": source.id, "items": len(result.observations) or len(result.hot_entries),
                    "newest": max((item.published_at for item in result.observations), default=None),
                    "warnings": result.warnings}

        def attempt(raw):
            try:
                return probe(raw)
            except Exception as exc:
                if not args.skip_failing:
                    raise
                return {"source": raw["id"], "error": f"{type(exc).__name__}: {exc}"[:200]}

        # Every addition must fetch and parse successfully before any write.
        failing = set()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for result in pool.map(attempt, additions):
                print(json.dumps(result, ensure_ascii=False, default=str), flush=True)
                if "error" in result:
                    failing.add(result["source"])
        # Only a source this plan adds may be left out; one that is configured
        # already keeps its place, whatever this single attempt said.
        failing -= {item["id"] for item in current.get("sources", [])}
        if failing:
            planned["sources"] = [item for item in planned["sources"] if item["id"] not in failing]
            for rule in planned.get("rules", []):
                if isinstance(rule.get("source_ids"), list):
                    rule["source_ids"] = [item for item in rule["source_ids"] if item not in failing]
            print(json.dumps({"left_out": sorted(failing)}, ensure_ascii=False), flush=True)
        if not args.apply or planned == current:
            print("preview passed; no configuration changes")
            return
        store = ManagedConfigStore(
            base.service.managed_sources_path,
            {source.id for source in base.sources}, {rule.id for rule in base.rules}, database,
        )
        revision = store.write(planned, actor="operations:news-rollout",
                               reason=("reduce JMA to low-frequency globally significant evidence"
                                       if args.disaster_signal_policy else
                                       "fill legacy Fed source metadata" if args.event_metadata else
                                       "broaden news coverage after the December 2026 source review" if args.coverage else
                                       "runtime audit: host monitoring, API digest, official sources and JMA correction"
                                       if args.runtime_audit else "activate user-requested CN/JP/US/international official sources"),
                               expected_revision=args.expect_revision)
        if args.runtime_audit:
            repaired = database.backfill_default_topics({
                source.id: str(source.settings.get("topic", "general"))
                for source in config.sources
            })
            print(f"repaired default topics on {repaired} existing observations")
        print(f"activated configuration revision {revision}; verify daemon acknowledgement and source baselines")
    finally:
        database.close()


if __name__ == "__main__":
    main()
