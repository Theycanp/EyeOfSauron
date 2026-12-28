"""Preview, probe and explicitly activate a reviewed change of the news sources."""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from argus.adapters import build_collector
from argus.admin import ManagedConfigStore
from argus.config import load_config, parse_source_config
from argus.database import Database
from argus.models import SourceState
from argus.news_rollout import plan_audit, plan_coverage, plan_finance


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expect-revision", type=int, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--coverage", action="store_true", help="broad coverage reviewed in December 2026")
    mode.add_argument("--audit", action="store_true",
                      help="audit of 2026-12-28: retire JMA, add market moves, watch backup, certificate and failed units")
    mode.add_argument("--finance", action="store_true", help="sources for the markets, December 2026; drops the load limits of the server check")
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
        if args.audit:
            console = urlsplit(base.admin.public_base_url or base.digest.public_base_url)
            planned, changes = plan_audit(
                current, state_directory=str(base.service.database_path.parent), console_host=console.netloc,
                taken=frozenset(source.id for source in base.sources))
        elif args.finance:
            planned, changes = plan_finance(current, taken=frozenset(source.id for source in base.sources))
        else:
            planned, changes = plan_coverage(current, base.sources)
        additions = changes["added"]
        print(json.dumps({name: items for name, items in changes.items() if name != "added"}, ensure_ascii=False), flush=True)
        config = load_config(args.config, managed_override=planned)
        print(json.dumps({"revision": revision, "additions": [item["id"] for item in additions],
                          "enabled_after": sum(s.enabled for s in config.sources)}, ensure_ascii=False), flush=True)

        def probe(raw):
            source = parse_source_config(raw)
            state = SourceState(source.id, False, None, None, None, None, 0, False, None)
            result = build_collector(source).fetch(state)
            return {"source": source.id, "items": (len(result.observations) or len(result.hot_entries) or len(result.quotes)
                                                    or sum(map(len, result.agenda.values()))),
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
            planned["rules"] = [rule for rule in planned.get("rules", []) if rule.get("source_ids")]
            print(json.dumps({"left_out": sorted(failing)}, ensure_ascii=False), flush=True)
        if not args.apply or planned == current:
            print("preview passed; no configuration changes")
            return
        store = ManagedConfigStore(
            base.service.managed_sources_path,
            {source.id for source in base.sources}, {rule.id for rule in base.rules}, database,
        )
        revision = store.write(planned, actor="operations:news-rollout",
                               reason=("findings of the audit of 2026-12-28: JMA retired, market moves, server checks" if args.audit else
                                       "sources for rates, bonds, policy and the largest companies" if args.finance else
                                       "broaden news coverage after the December 2026 source review"),
                               expected_revision=args.expect_revision)
        print(f"activated configuration revision {revision}; verify daemon acknowledgement and source baselines")
    finally:
        database.close()


if __name__ == "__main__":
    main()
