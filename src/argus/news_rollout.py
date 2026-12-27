"""Reviewed source selection, separate from the reusable catalog and live configuration."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Mapping
from urllib.parse import urlsplit

from .news_catalog import NEWS_SOURCE_CATALOG


OFFICIAL_NEWS_SELECTION = (
    ("china_mof", "announcements"),
    ("china_ndrc", "announcements"),
    ("china_stats", "announcements"),
    ("china_mfa", "announcements"),
    ("china_most", "announcements"),
    ("bank_of_japan", "whats_new"),
    ("japan_cabinet", "announcements"),
    ("japan_mhlw", "news"),
    ("japan_meteorological_agency", "high_frequency"),
    ("jaxa", "press"),
    ("sec", "press_releases"),
    ("nasa", "news_releases"),
    ("ecb", "press_releases"),
    ("usgs_earthquakes", "significant_month"),
    ("un_news", "chinese"),
    ("economist", "science_technology"),
    ("nvidia_newsroom", "news"),
    ("european_commission", "press"),
    ("uk_government", "government"),
    ("bank_of_england", "news"),
    ("asean_secretariat", "news"),
    ("channel_news_asia", "news"),
    ("who_africa", "news"),
    ("un_news_africa", "africa"),
    ("who_paho", "news"),
    ("un_news_middle_east", "middle_east"),
    ("iaea_news", "news"),
    ("nist_news", "news"),
    ("new_york_times", "world"),
)

# These first-party feeds are valuable evidence for the event pool and digest,
# but their local bulletin cadence is not itself evidence of international
# significance. Global media and reviewed global disaster feeds decide whether
# the event should interrupt the user.
DIGEST_ONLY_OFFICIAL_SOURCES = frozenset({
    "japan_meteorological_agency_high_frequency",
})


def plan_event_metadata(current: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fill legacy Fed defaults only; explicit operator choices are preserved."""
    result = deepcopy(dict(current))
    probes = []
    for source in result.get("sources", []):
        if source.get("id") != "fed_monetary" or urlsplit(str(source.get("url", ""))).hostname != "www.federalreserve.gov":
            continue
        before = dict(source)
        for name, value in {"region": "US", "source_tier": "primary", "default_importance": 4}.items():
            source.setdefault(name, value)
        if source != before and source.get("enabled", True):
            probes.append(source)
    return result, probes


def plan_disaster_signal_policy(
    current: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Retain only globally significant JMA evidence without weakening global alerts."""
    result = deepcopy(dict(current))
    source_id = "japan_meteorological_agency_high_frequency"
    probes: list[dict[str, Any]] = []
    for source in result.get("sources", []):
        if source.get("id") != source_id:
            continue
        before = deepcopy(source)
        source["poll_interval_seconds"] = 43200
        source["default_importance"] = 1
        settings = source.setdefault("settings", {})
        settings["entry_filter_profile"] = "jma_global_significance"
        settings["notification_eligible"] = False
        if source != before and source.get("enabled", True):
            probes.append(source)
    for rule in result.get("rules", []):
        source_ids = rule.get("source_ids")
        if isinstance(source_ids, list):
            rule["source_ids"] = [item for item in source_ids if item != source_id]
    return result, probes


def plan_official_news(
    current: Mapping[str, Any], base_sources: tuple[Any, ...] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Add missing sources atomically; preserve existing choices and all other policy.

    Catalog inclusion does not activate a source. This explicit operations plan
    is applied only when an operator requests the reviewed regional rollout.
    """
    result = deepcopy(dict(current))
    sources = result.setdefault("sources", [])
    rules = result.setdefault("rules", [])
    ids = {source["id"] for source in sources} | {source.id for source in base_sources}
    urls = {source.get("url") for source in sources} | {source.url for source in base_sources}
    additions = []
    for entry_id, feed_id in OFFICIAL_NEWS_SELECTION:
        source_id = f"{entry_id}_{feed_id}"
        source = NEWS_SOURCE_CATALOG.source_template(
            entry_id, feed_id, source_id, enabled=True, user_confirmed=True,
            poll_interval_seconds=(
                300 if entry_id == "usgs_earthquakes"
                else 43200 if entry_id == "japan_meteorological_agency"
                else 900
            ),
        )
        if source_id in ids or source["url"] in urls:
            continue
        if source["source_tier"] == "primary":
            source["settings"]["max_content_age_seconds"] = 90 * 86400
        sources.append(source)
        additions.append(source)
        ids.add(source_id)
        urls.add(source["url"])
    if additions:
        rule_id = "official_news_critical"
        official_rule = next((rule for rule in rules if rule.get("id") == rule_id), None)
        if official_rule is None:
            official_rule = {
            "id": rule_id, "kind": "weighted_text",
            "source_ids": [],
            "threshold": 8.0, "max_item_age_seconds": 172800,
            "notification_title": "重大一手信息", "priority": 4,
            "tags": ["rotating_light"],
            "patterns": [
                {"label": "重大灾害或紧急状态",
                 "regex": r"(?i)大津波警報|特別警報|特别重大|一级应急响应|一級應急|state of emergency|public health emergency|M [7-9]\.[0-9]",
                 "title_weight": 8.0, "summary_weight": 4.0},
                {"label": "重大安全事态",
                 "regex": r"(?i)宣战|宣戦|宣布断交|\b(?:declare[ds]?|declaring|declaration\s+of)\b.{0,20}\bwar\b|nuclear emergency|核事故|全面停火|ceasefire agreement",
                 "title_weight": 8.0, "summary_weight": 4.0},
                {"label": "货币政策重大调整",
                 "regex": r"(?i)降息|加息|降准|利上げ|利下げ|policy rate.{0,35}(?:increase|decrease|lower|raise)|(?:cuts|raises).{0,25}interest rate",
                 "title_weight": 8.0, "summary_weight": 4.0},
                {"label": "演习、预告和例行回顾降权",
                 "regex": r"(?i)演练|演習|訓練|drill|exercise|anniversary|回顾|纪念|議事録|minutes of",
                 "title_weight": -12.0, "summary_weight": -4.0},
            ],
            }
            rules.append(official_rule)
        covered = official_rule.setdefault("source_ids", [])
        for source in additions:
            # Secondary and aggregator feeds provide context and corroboration;
            # only reviewed primary sources may enter the first-party critical
            # notification rule.
            if (source["source_tier"] != "primary"
                    or source["id"] in DIGEST_ONLY_OFFICIAL_SOURCES):
                continue
            if source["id"] not in covered:
                covered.append(source["id"])
        embassy_source_id = "us_embassy_china_alerts"
        if embassy_source_id in {source["id"] for source in additions}:
            embassy_rule = next(
                (rule for rule in rules if rule.get("id") == "us_embassy_security_alerts"), None
            )
            if embassy_rule is None:
                rules.append({
                    "id": "us_embassy_security_alerts", "kind": "weighted_text",
                    "source_ids": [embassy_source_id], "threshold": 4.0,
                    "max_item_age_seconds": 172800,
                    "notification_title": "美国驻华使馆安全提醒", "priority": 5,
                    "tags": ["security", "embassy", "rotating_light"],
                    "patterns": [
                        {"label": "灾害与紧急安全提醒",
                         "regex": r"(?i)alert|security|emergency|evacuat|natural disaster|typhoon|flood|earthquake|爆炸|地震|台风|洪水|紧急|安全提醒",
                         "title_weight": 6.0, "summary_weight": 3.0},
                        {"label": "普通信息降权",
                         "regex": r"(?i)reminder|routine|general information|例行|常规",
                         "title_weight": -2.0, "summary_weight": -1.0},
                    ],
                })
            elif embassy_source_id not in embassy_rule.setdefault("source_ids", []):
                embassy_rule["source_ids"].append(embassy_source_id)
    return result, additions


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
