"""Reviewed source selection, separate from the reusable catalog and live configuration."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping

from .agenda import agenda_source
from .news_catalog import NEWS_SOURCE_CATALOG


# The December 2026 review measured a month of independently listed world events
# and three days of all candidate feeds; see docs/SOURCES.md. The number is the
# polling interval: two minutes for the newsrooms that break or confirm news.
COVERAGE_SELECTION: tuple[tuple[str, str, int], ...] = (
    ("bbc", "world", 120), ("al_jazeera", "all", 120), ("guardian", "world", 300), ("france24", "english", 180),
    ("deutsche_welle", "top", 300), ("npr", "world", 600), ("straits_times", "world", 120), ("straits_times", "asia", 300),
    ("the_hindu", "international", 300), ("anadolu", "world", 300), ("middle_east_eye", "all", 300), ("kyiv_independent", "news", 300),
    ("africanews", "all", 600), ("mercopress", "all", 900),
    ("south_china_morning_post", "china", 300), ("south_china_morning_post", "world", 600), ("yonhap", "english", 300),
    ("focus_taiwan", "english", 300), ("nikkei_asia", "all", 600), ("rthk", "greater_china", 300), ("rthk", "international", 600),
    ("china_news_service", "china", 300), ("china_news_service", "world", 600), ("china_news_service", "finance", 300),
    ("wall_street_journal", "world", 180), ("wall_street_journal", "markets", 180), ("wall_street_journal", "business", 300),
    ("wall_street_journal", "technology", 300), ("cnbc", "top", 120), ("techmeme", "top", 300), ("techcrunch", "all", 600),
    ("bleeping_computer", "all", 600), ("ars_technica", "all", 600), ("the_verge", "all", 600), ("solidot", "all", 900),
    ("hot_baidu", "realtime", 600), ("hot_toutiao", "board", 600), ("hot_zhihu", "board", 600), ("hot_douyin", "board", 900),
    ("hot_tieba", "board", 1200), ("hot_thepaper", "board", 900), ("hot_tencent", "board", 900), ("hot_bluesky", "trending", 900),
    ("hot_new_york_times", "most_viewed", 1800), ("hot_google_trends", "us", 1800), ("hot_google_trends", "gb", 3600),
    ("hot_google_trends", "jp", 3600),
    ("china_pboc", "announcements", 300), ("china_safe", "announcements", 900), ("china_mofcom", "announcements", 300),
    ("china_miit", "announcements", 900), ("us_treasury", "announcements", 300), ("us_state_department", "announcements", 900),
    ("hong_kong_monetary_authority", "press", 900), ("bank_of_canada", "press", 600), ("reserve_bank_of_australia", "media", 600),
    ("swiss_national_bank", "news", 600), ("us_bea", "releases", 600), ("white_house", "presidential_actions", 600),
    ("us_trade_representative", "press", 900), ("eu_council", "press", 900), ("uk_ministries", "downing_street", 900),
    ("uk_ministries", "treasury", 900), ("gdacs", "alerts", 600),
)
# Seconds before and after; an interval the operator chose is left alone.
COVERAGE_FASTER: Mapping[str, tuple[int, int]] = {
    "ft_world": (300, 120), "channel_news_asia_news": (300, 120), "new_york_times_world": (300, 120),
    "china_mfa_announcements": (900, 300), "china_state_council_announcements": (900, 300), "china_stats_announcements": (900, 300),
    "china_ndrc_announcements": (900, 600), "china_mof_announcements": (900, 600),
}
# Two hundred routine notices a day, one in three hundred of them news.
COVERAGE_RETIRED = ("uk_government_government",)


def plan_coverage(current: Mapping[str, Any], base_sources: tuple[Any, ...] = ()) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Add the reviewed newsrooms and authorities; never touch other choices."""
    result = deepcopy(dict(current))
    sources = result.setdefault("sources", [])
    ids = {source["id"] for source in sources} | {source.id for source in base_sources}
    urls = {source.get("url") for source in sources} | {source.url for source in base_sources}
    changes: dict[str, list[Any]] = {"added": [], "faster": [], "retired": []}
    for source in sources:
        expected = COVERAGE_FASTER.get(source["id"])
        if expected is not None and source.get("poll_interval_seconds") == expected[0]:
            source["poll_interval_seconds"] = expected[1]
            changes["faster"].append(source["id"])
        if source["id"] in COVERAGE_RETIRED and source.get("enabled", True):
            source["enabled"] = False
            changes["retired"].append(source["id"])
    for entry_id, feed_id, interval in COVERAGE_SELECTION:
        source_id = f"{entry_id}_{feed_id}"
        source = NEWS_SOURCE_CATALOG.source_template(
            entry_id, feed_id, source_id, enabled=True, user_confirmed=True, poll_interval_seconds=interval)
        if source_id in ids or source["url"] in urls:
            continue
        sources.append(source)
        changes["added"].append(source)
        ids.add(source_id)
        urls.add(source["url"])
    return result, changes


# Findings of the audit of 28 December 2026, see docs/SOURCES.md.
#   JMA: the subscribed feed carries weather bulletins, never the earthquakes it
#   was meant for; in three months nothing passed its filter. USGS, GDACS and the
#   newsrooms report great earthquakes and tsunami within minutes.
AUDIT_RETIRED = ("japan_meteorological_agency_high_frequency",)
QUOTES_SOURCE = "market_quotes"
# Newsrooms the owner had named; none has a feed, all three have a public index page.
AUDIT_ADDITIONS: tuple[tuple[str, str, int], ...] = (
    ("zaobao", "china", 300), ("zaobao", "world", 600), ("huanqiu", "world", 300), ("huanqiu", "china", 900), ("huanqiu", "society", 900),
    ("sina_technology", "roll", 300),
)


# What the owner asked for on 28 December 2026: rates, bonds, policy, mood and the
# giants, faster and with the Hong Kong side; see docs/SOURCES.md.
FINANCE_ADDITIONS: tuple[tuple[str, str, int], ...] = (
    ("wallstreetcn", "flash", 120), ("cnbc", "economy", 300), ("financial_times", "markets", 300), ("financial_times", "companies", 300),
    ("rthk", "finance", 300), ("south_china_morning_post", "business", 600), ("hong_kong_exchanges", "news", 900), ("hong_kong_sfc", "press", 900),
)


def plan_finance(current: Mapping[str, Any], *, taken: frozenset[str] = frozenset()) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Add the finance sources; settings that mean nothing any more go."""
    result = deepcopy(dict(current))
    sources = result.setdefault("sources", [])
    changes: dict[str, list[Any]] = {"added": [], "host": []}
    for source in sources:
        if source["kind"] == "host" and {"load1", "load_sustain_seconds"} & set(source.get("settings", {})):
            source["settings"] = {key: value for key, value in source["settings"].items() if key not in ("load1", "load_sustain_seconds")}
            changes["host"].append(source["id"])
    present = {source["id"] for source in sources} | taken
    for entry_id, feed_id, interval in FINANCE_ADDITIONS:
        source_id = f"{entry_id}_{feed_id}"
        if source_id not in present:
            source = NEWS_SOURCE_CATALOG.source_template(
                entry_id, feed_id, source_id, enabled=True, user_confirmed=True, poll_interval_seconds=interval)
            sources.append(source)
            changes["added"].append(source)
    agenda = agenda_source()
    if agenda["id"] not in {source["id"] for source in sources} | taken:
        sources.append(agenda)
        changes["added"].append(agenda)
    return result, changes


def plan_audit(
    current: Mapping[str, Any], *, state_directory: str = "", console_host: str = "", taken: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Retire what cannot work, watch the server and add market moves.

    Choices of the owner stay: a source that exists keeps its settings, a rule
    that exists its text. Running the plan again changes nothing.
    """
    result = deepcopy(dict(current))
    sources = result.setdefault("sources", [])
    rules = result.setdefault("rules", [])
    changes: dict[str, list[Any]] = {"added": [], "retired": [], "limits": [], "host": []}
    for source in sources:
        settings = source.setdefault("settings", {})
        if source["id"] in AUDIT_RETIRED and source.get("enabled", True):
            source["enabled"] = False
            changes["retired"].append(source["id"])
        # A feed without any limit could stand still for ever before its own
        # history is long enough to judge it.
        entry = NEWS_SOURCE_CATALOG.get(str(settings.get("catalog_entry", "")))
        feed = next((item for item in entry.feeds if item.id == settings.get("catalog_feed")), None) if entry is not None else None
        if feed is not None and feed.max_content_age_seconds and settings.get("max_content_age_seconds") == 0 and source["kind"] in {"rss", "official_list"}:
            settings["max_content_age_seconds"] = feed.max_content_age_seconds
            changes["limits"].append(source["id"])
        if source["kind"] == "host":
            wanted: dict[str, Any] = {"watch_failed_units": True}
            if state_directory:
                wanted["backup_status_file"] = f"{state_directory}/backup-status.json"
            if console_host:
                wanted["certificate_host"] = console_host
            missing = {name: value for name, value in wanted.items() if name not in settings}
            if missing:
                settings.update(missing)
                changes["host"].append(source["id"])
    present = {source["id"] for source in sources} | taken
    for entry_id, feed_id, interval in AUDIT_ADDITIONS:
        source_id = f"{entry_id}_{feed_id}"
        if source_id not in present:
            source = NEWS_SOURCE_CATALOG.source_template(
                entry_id, feed_id, source_id, enabled=True, user_confirmed=True, poll_interval_seconds=interval)
            sources.append(source)
            changes["added"].append(source)
    if QUOTES_SOURCE not in {source["id"] for source in sources} | taken:
        source = {
            "id": QUOTES_SOURCE, "kind": "quotes", "publisher": "市场行情", "section": "指数、汇率与商品", "dedupe_scope": QUOTES_SOURCE,
            "enabled": True, "poll_interval_seconds": 300, "request_timeout_seconds": 15, "request_attempts": 2, "retry_base_seconds": 2,
            "max_response_bytes": 262144, "region": "GLOBAL", "source_tier": "secondary", "default_importance": 4, "settings": {},
        }
        sources.append(source)
        changes["added"].append(source)
        if not any(rule["id"] == "market_moves" for rule in rules):
            rules.append({
                "id": "market_moves", "kind": "weighted_text", "source_ids": [QUOTES_SOURCE], "threshold": 1, "max_item_age_seconds": 3600,
                "notification_title": "市场大幅波动", "priority": 4, "tags": ["chart_with_upwards_trend"],
                "patterns": [{"label": "超出这个品种平时的波动范围", "regex": ".", "title_weight": 1, "summary_weight": 1}]})
    return result, changes
