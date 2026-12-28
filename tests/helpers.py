from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from argus.config import AppConfig, load_config
from argus.models import Observation


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def production_config(tmp_path: Path) -> AppConfig:
    config = load_config(PROJECT_ROOT / "config" / "argus.production.toml")
    return replace(
        config,
        service=replace(
            config.service,
            database_path=tmp_path / "state.db",
            lock_path=tmp_path / "service.lock",
        ),
    )


def observation(
    external_id: str,
    title: str,
    summary: str = "",
    source_id: str = "bloomberg_markets",
    timestamp: int = 1788361200,
) -> Observation:
    return Observation(
        source_id=source_id,
        publisher="Bloomberg",
        dedupe_scope="bloomberg",
        external_id=external_id,
        published_at=datetime.fromtimestamp(timestamp, UTC),
        title=title,
        summary=summary,
        url=f"https://www.bloomberg.com/news/articles/{external_id}",
        attributes={"section": "Markets"},
    )


# The rule installed in production for first-party announcements.
OFFICIAL_RULE = {
    "id": "official_news_critical", "kind": "weighted_text",
    "source_ids": ["china_mof_announcements", "uk_government_government"],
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
