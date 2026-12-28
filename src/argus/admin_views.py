"""What the console's pages are made of: plain dictionaries out of stored facts."""

from __future__ import annotations

import json
import time
import urllib.parse
from dataclasses import asdict
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from . import __version__
from .admin_queries import ConsoleQueries
from .agenda import agenda_items
from .ai_gateway import GATEWAY_SCOPE
from .ai_models import (
    DEFAULT_CHAINS, KIND_AUTH, KIND_QUOTA, LATEST_PREFIX, TASK_DIGEST, TASKS, latest_in_family, model_family, resolve_chain,
)
from .attention import EventJudgement, blended_score
from .config import DigestConfig
from .coverage_model import MODEL_KIND, CoverageModel
from .digest import DigestDocument
from .digest_selection import section_of
from .events import EventListItem, PersistedEventReport, event_lifecycle
from .market_course import MONTH_DAYS, price_tile
from .market_watch import GROUP_NAMES, quote_group
from .news_assessment import importance_from_salience
from .news_catalog import NEWS_SOURCE_CATALOG
from .persistence import ControlPlaneRepository
from .social_topics import DIGEST_MIN_VALUE, SocialTopic, mix_regions, one_per_event, present_topic


def report_payload(report: PersistedEventReport) -> dict[str, Any]:
    return {name: getattr(report, name) for name in (
        "report_id", "observation_id", "source_id", "publisher", "source_tier", "relation", "match_score",
        "is_representative", "published_at", "title", "summary", "url")}


def digest_payload(digest: DigestDocument) -> dict[str, Any]:
    """Build the stable HTTP representation without exposing persistence details."""
    payload: dict[str, Any] = {
        "digest_key": digest.digest_key,
        "version": digest.version,
        "period_start": digest.period_start,
        "period_end": digest.period_end,
        "timezone": digest.timezone,
        "title": digest.title,
        "summary": digest.summary,
        "generation_kind": digest.generation_kind,
        "status": digest.status,
        "created_at": digest.created_at,
        "published_at": digest.published_at,
        "item_count": len(digest.items),
        "source_count": len(digest.coverage),
        "social_count": len(digest.social),
        "web_path": f"/digests/{urllib.parse.quote(digest.digest_key, safe='')}",
    }
    payload["social"] = [item.to_payload() for item in digest.social]
    items: list[dict[str, Any]] = []
    for item in digest.items:
        item_payload: dict[str, Any] = {
            "cluster_key": item.cluster_key,
            "title": item.title,
            "summary": item.summary,
            "score": item.score,
            "importance": item.importance,
            "urgency": item.urgency,
            "relevance": item.relevance,
            "confidence": item.confidence,
            "published_at": item.published_at,
            "regions": list(item.regions),
            "topics": list(item.topics),
            "source_ids": list(item.source_ids),
            "observation_ids": list(item.observation_ids),
            "links": list(item.links),
            "source_tiers": list(item.source_tiers),
            "handling": item.handling,
            "section": item.note.section if item.note is not None else section_of(item),
            "note": asdict(item.note) if item.note is not None else None,
        }
        if item.event_id:
            item_payload["event_id"] = item_payload["event_key"] = item.event_id
        if item.reports:
            item_payload["reports"] = [report_payload(report) for report in item.reports]
        items.append(item_payload)
    payload["items"] = items
    payload["coverage"] = [
        {
            "source_id": item.source_id,
            "status": item.status,
            "observation_count": item.observation_count,
            "last_attempt_at": item.last_attempt_at,
            "last_success_at": item.last_success_at,
            "consecutive_failures": item.consecutive_failures,
        }
        for item in digest.coverage
    ]
    return payload


def news_event_payload(item: EventListItem) -> dict[str, Any]:
    event = item.event
    return {
        "event_key": event.event_key,
        "title": event.title,
        "summary": event.summary,
        "score": event.score,
        "importance": event.importance,
        "urgency": event.urgency,
        "relevance": event.relevance,
        "confidence": event.confidence,
        "first_seen_at": event.first_seen_at,
        "last_seen_at": event.last_seen_at,
        "regions": list(event.regions),
        "topics": list(event.topics),
        "status": event_lifecycle(event.last_seen_at, int(time.time())),
        "independent_source_count": event.independent_source_count,
        "report_count": item.report_count,
        "reports_truncated": item.reports_truncated,
        "handling": item.handling,
        "reports": [report_payload(report) for report in item.reports],
    }


def talk(topic: SocialTopic) -> dict[str, Any]:
    """What people make of an event, for the event's own page and lists."""
    shown = present_topic(topic)
    return {"topic_id": shown.topic_id, "reason": shown.reason, "heat": shown.heat, "boards": [{"name": name, "rank": rank} for name, rank in shown.boards]}


def social_payload(database: ControlPlaneRepository, *, hours: int, now: int) -> dict[str, Any]:
    """Accepted hot topics with where and how long they were seen, and the news about them."""
    store = database.social
    topics = [item for item in store.list_topics(since=now - hours * 3600, limit=200) if (item.value or 0) >= DIGEST_MIN_VALUE]
    links = store.linked_events([item.topic_id for item in topics])
    media = store.media_count(list(links.values()))

    def news(topic_id: int) -> dict[str, Any] | None:
        key = links.get(topic_id, "")
        return {"event_key": key, "publishers": media[key]} if media.get(key) else None

    return {
        "window_hours": hours, "server_time": now, "totals": store.totals(since=now - hours * 3600),
        "topics": [{
            **present_topic(item).to_payload(), "original": item.title, "detail": item.detail, "last_seen_at": item.last_seen_at,
            "reviewed": item.judged_by is not None, "news": news(item.topic_id),
            # When the reader could first see it: a topic waits for its judgement.
            "listed_at": max(item.first_seen_at, item.judged_at or 0),
            "boards": [{"name": board.board, "rank": board.best_rank, "last_rank": board.last_rank, "url": board.url, "last_seen_at": board.last_seen_at}
                       for board in sorted(item.boards, key=lambda board: board.best_rank)],
        } for item in mix_regions(one_per_event(topics, links))],
    }


def ai_payload(database: ControlPlaneRepository, *, summary_chain: Sequence[str], now: int) -> dict[str, Any]:
    """Model choice, what the gateway offers, health and recent use."""
    store = database.ai
    settings, revision = store.load_settings()
    catalogue = store.list_catalogue()
    available = store.available_models()
    defaults = {**DEFAULT_CHAINS, TASK_DIGEST: tuple(summary_chain)}
    families = sorted({parsed[0] for item in available if (parsed := model_family(item)) is not None})
    return {
        "settings": settings.to_payload(), "revision": revision, "models": catalogue,
        "catalogue_at": store.catalogue_time(), "server_time": now,
        "families": [{"value": f"{LATEST_PREFIX}{family}", "family": family, "current": latest_in_family(family, available)}
                     for family in families],
        "tasks": {task: {
            "default": list(defaults[task]),
            "resolved": list(resolve_chain(settings.models.get(task) or defaults[task], available)
                             or resolve_chain(defaults[task], available)),
        } for task in TASKS},
        "gateway": store.health_details(GATEWAY_SCOPE),
        "usage": store.usage(since=now - 30 * 86400),
        "links": store.link_totals(since=now - 7 * 86400),
        "waiting_review": len(database.attention.list_events_needing_review(since=now - 86400, limit=200)),
    }


def attention_payload(database: ControlPlaneRepository, *, hours: int, now: int) -> dict[str, Any]:
    """Settings, recent decisions and model use for the attention page."""
    store = database.attention
    settings, revision = store.load_settings()
    model = store.get_news_model(MODEL_KIND)
    learned: dict[str, Any] | None = None
    if model is not None:
        try:
            parsed = CoverageModel.from_json(model[0])
            ranked = sorted(parsed.weights.items(), key=lambda item: -item[1])
            learned = {"trained_at": model[1], "examples": parsed.examples, "vocabulary": len(parsed.weights),
                       "rising": [token for token, _ in ranked if token.isalpha()][:16]}
        except (ValueError, KeyError, TypeError):
            learned = None
    return {
        "settings": settings.to_payload(), "revision": revision, "window_hours": hours,
        "decisions": [{**item, "verdict": _spoken_verdict(item["verdict"])} for item in store.list_decisions(since=now - hours * 3600, limit=80)],
        "totals": store.decision_totals(since=now - hours * 3600),
        "feedback": store.feedback_summary(since=now - 90 * 86400),
        "learned": learned, "unassessed": store.unassessed_count(),
    }


# --- names and words -----------------------------------------------------------

@lru_cache(maxsize=1)
def _catalogue_names() -> dict[str, str]:
    """Sources of the server's own file are known here only by identifier."""
    return {f"{entry['id']}_{feed['id']}": f"{entry['publisher']} · {feed['section']}"
            for entry in NEWS_SOURCE_CATALOG.describe() for feed in entry["feeds"]}


def source_names(managed: Mapping[str, Any]) -> dict[str, str]:
    named = {str(item["id"]): " · ".join(str(item[key]) for key in ("publisher", "section") if item.get(key))
             for item in managed.get("sources", []) if isinstance(item, Mapping) and item.get("id")}
    return {**_catalogue_names(), **named}


def lasting(seconds: int) -> str:
    if seconds < 5400:
        return f"{max(1, seconds // 60)} 分钟"
    return f"{round(seconds / 3600)} 小时" if seconds < 48 * 3600 else f"{seconds // 86400} 天"


def message_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """One notification with the page of the console that belongs to it."""
    href = f"/events/{row['id']}"
    if (path := urllib.parse.urlsplit(str(row["click_url"] or "")).path).startswith("/digests/") and str(row["rule_id"]).startswith("digest."):
        href = path
    elif row["reminder_occurrence_id"] is not None:
        href = f"/#/reminders?occurrence={row['reminder_occurrence_id']}"
    return {**{name: row[name] for name in (
        "id", "title", "message", "category", "priority", "status", "created_at", "delivered_at", "event_key")}, "href": href}


# --- state ------------------------------------------------------------------------

LOST_WINDOW = 48 * 3600
WEATHER_STALE = 6 * 3600
PART_FAILING = 3600


def _problem(kind: str, text: str, href: str) -> dict[str, str]:
    return {"kind": kind, "text": text, "href": href}


def _digest_problem(queries: ConsoleQueries, managed: Mapping[str, Any], now: int) -> dict[str, str] | None:
    settings = {**asdict(DigestConfig()), **(managed.get("digest") or {})}
    if not settings["enabled"]:
        return None
    local = datetime.fromtimestamp(now, ZoneInfo(settings["timezone"]))
    hour, minute = (int(part) for part in settings["daily_time"].split(":"))
    # The day whose digest should be there by now; the engine gets an hour.
    due = (local - timedelta(hours=hour + 1, minutes=minute)).date().isoformat()
    latest, total = queries.digests(limit=1)
    if total and latest[0]["date"] < due:
        return _problem("digest", f"{int(due[5:7])} 月 {int(due[8:])} 日的日报没有做出来，正常应该在 {hour:02d}:{minute:02d} 发出。", "/#/digest-runs")
    days = queries.digest_failure_days()
    return _problem("digest", f"日报已经连续 {days} 天没有 AI 总结，只有新闻列表。", "/#/ai") if days >= 2 else None


def problems(database: Any, queries: ConsoleQueries, managed: Mapping[str, Any],
             revision: Mapping[str, Any], sources: Sequence[Mapping[str, Any]], *, now: int, heartbeat_timeout: int) -> list[dict[str, str]]:
    """What the owner can or should act on. Things that heal alone or are over do not belong here."""
    found = []
    engine = queries.engine()
    silent = now - int(engine["heartbeat_at"] or 0)
    running = engine["state"] in {"running", "degraded"} and silent <= max(300, heartbeat_timeout)
    if not running:
        since = f"已经停了 {lasting(silent)}" if engine["heartbeat_at"] else "没有在运行"
        found.append(_problem("engine", f"后台程序{since}，新闻、天气和提醒都收不到。", "/#/settings"))
    delivery = queries.delivery(lost_since=now - LOST_WINDOW, stuck_before=now - 1800)
    if delivery["lost"]:
        found.append(_problem("delivery", f"最近两天有 {delivery['lost']} 条消息没能送到手机。", "/#/notifications"))
    if delivery["stuck"]:
        found.append(_problem("delivery", f"有 {delivery['stuck']} 条消息一直发不出去，最早的一条已经等了 {lasting(now - delivery['stuck_since'])}。", "/#/notifications"))
    found += [_problem("host", f"这台服务器有异常：{text}", "/events") for text in queries.open_host_problems()]
    if not running:
        return found  # everything below only repeats that nothing is running
    if (missing := _digest_problem(queries, managed, now)) is not None:
        found.append(missing)
    for part in database.loop_health():
        if part["failing_since"] and now - int(part["failing_since"]) > PART_FAILING:
            found.append(_problem("engine", f"{part['label']}已经 {lasting(now - int(part['failing_since']))}没有成功，EOS 会一直重试。", "/#/settings"))
    subscription = database.weather.subscription()
    updated = queries.weather_updated_at(subscription.id)
    if (subscription.daily_enabled or subscription.alerts_enabled) and updated is not None and now - updated > WEATHER_STALE:
        found.append(_problem("weather", f"天气已经 {lasting(now - updated)}没有更新，早晚的天气消息可能不准。", "/#/weather"))
    gateway = database.ai.health_details(GATEWAY_SCOPE)
    if gateway["failures"] and now - int(gateway["last_ok_at"] or 0) > 3600:
        cause = {KIND_QUOTA: "额度用完了", KIND_AUTH: "不接受现在的密钥"}.get(gateway["kind"], "连不上")
        found.append(_problem("ai", f"AI 服务{cause}，新闻判断和日报总结暂时只靠规则。", "/#/ai"))
    troubled = database.source_problems(now)
    if len(troubled) > 3:
        found.append(_problem("sources", f"{'、'.join(item['name'] for item in troubled[:3])} 等 {len(troubled)} 个来源读不到，或很久没有新内容。", "/#/sources"))
    else:
        found += [_problem("sources", f"{item['text']}。", "/#/sources") for item in troubled]
    wanted, applied = int(revision["revision"]), engine["applied_revision"]
    if wanted and applied != wanted and now - int(revision["updated_at"] or now) > 600:
        found.append(_problem("settings", "有一处设置保存后还没有生效。", "/#/settings"))
    return found


def status_payload(database: Any, queries: ConsoleQueries, managed: Mapping[str, Any],
                   revision: Mapping[str, Any], *, now: int, heartbeat_timeout: int) -> dict[str, Any]:
    engine, sources = queries.engine(), queries.sources()
    enabled = [item for item in sources if item["enabled"]]
    quiet = database.preferences.quiet_hours()
    return {
        "version": __version__, "now": now, "revision": int(revision["revision"]),
        "engine": {"state": engine["state"],
                   "heartbeat_age_seconds": max(0, now - int(engine["heartbeat_at"])) if engine["heartbeat_at"] else None},
        "problems": problems(database, queries, managed, revision, sources, now=now, heartbeat_timeout=heartbeat_timeout),
        "counts": {"sources": len(enabled), "failing": sum(item["failures"] > 0 for item in enabled),
                   "pending": queries.delivery(lost_since=now, stuck_before=0)["pending"]},
        "quiet_hours": list(quiet) if quiet[0] != quiet[1] else None,
    }


# --- today --------------------------------------------------------------------------

def today_weather(status: Mapping[str, Any], now: int) -> dict[str, Any] | None:
    """The morning message as it would read now, while its forecast is fresh."""
    latest = status["latest"]
    preview = latest.get("preview") if isinstance(latest, Mapping) else None
    if not isinstance(preview, Mapping) or now - int(status["last_success_at"] or 0) > 12 * 3600:
        return None
    parts = [part.strip() for part in str(status["subscription"]["label"]).split("·") if part.strip()]
    place = parts[-1] if parts else ""
    # The card is about today; the days ahead are on the weather page.
    lines = [line for line in str(preview["message"]).split("\n") if line.strip()]
    lines = lines[:lines.index("未来三天：")] if "未来三天：" in lines else lines
    return {
        "place": place, "title": str(preview["title"]).removesuffix(f" · {place}"),
        "lines": lines[:4], "as_of": status["last_success_at"],
        "warnings": [{"title": item["title"], "level": item["level"], "ends_at": item["expires_at"]} for item in status["warnings"]],
    }


def today_events(rows: Sequence[Mapping[str, Any]], sections: Mapping[str, str], limit: int = 8) -> list[dict[str, Any]]:
    """The day's most important events by the same score that decides about pushes."""
    ranked = []
    for row in rows:
        judgement = None if row["importance"] is None else EventJudgement(
            int(row["importance"]), bool(row["interrupt"]), str(row["headline_zh"]), str(row["reason_zh"]))
        score = blended_score(float(row["score"]), judgement)
        level = judgement.importance if judgement is not None else importance_from_salience(float(row["score"]))
        # "suppress" means the reader already knows the story from another event.
        if row["last_push_at"] is None and (level < 3 or row["outcome"] == "suppress"):
            continue
        # The last reason explains the push decision, the ones before it the event.
        reasons = [str(item) for item in json.loads(row["reasons_json"] or "[]")][:-1]
        ranked.append((score, int(row["last_seen_at"]), {
            "event_key": row["event_key"], "headline": row["headline_zh"] or row["headline"], "original": row["headline"],
            "reason": row["reason_zh"] or "、".join(reasons[:3]), "importance": level,
            "section": sections.get(row["event_key"], "news"), "publishers": row["publishers"],
            "last_at": row["last_seen_at"], "pushed": row["last_push_at"] is not None,
        }))
    ranked.sort(key=lambda item: (-item[0], -item[1]))
    return [item for _, _, item in ranked[:limit]]


AGENDA_HOURS, AGENDA_LINES = 36, 8
TODAY_TOPICS = 5
TALK_SECONDS = 48 * 3600


def today_markets(rows: Sequence[Mapping[str, Any]], history: Mapping[str, Sequence[tuple[int, float]]], now: int) -> list[dict[str, Any]]:
    """The prices in their groups, each with the line that led to it."""
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in GROUP_NAMES}
    for row in rows:
        code = str(row["symbol"])
        groups[quote_group(code)].append(price_tile(row, history.get(code, ()), now))
    return [{"id": group, "name": GROUP_NAMES[group], "items": items} for group, items in groups.items() if items]


def today_payload(database: Any, queries: ConsoleQueries, managed: Mapping[str, Any],
                  revision: Mapping[str, Any], *, now: int, heartbeat_timeout: int) -> dict[str, Any]:
    day = now - 86400
    digests, _ = queries.digests(limit=1)
    latest = digests[0] if digests and digests[0]["generated_at"] >= now - 2 * 86400 else None
    considered = queries.considered_events(day)
    pushes = [message_payload(row) for row in queries.recent_pushes(day)]
    events = today_events(considered, database.attention.sections([str(row["event_key"]) for row in considered]))
    talked = database.social.topics_of_events(now - TALK_SECONDS)
    topics = [item for item in database.social.list_topics(since=day, limit=200) if (item.value or 0) >= DIGEST_MIN_VALUE]
    # What stands among the news of this page is marked there instead of being told twice.
    told = {str(item["event_key"]) for item in (*pushes, *events) if item["event_key"]}
    topics = mix_regions(one_per_event(topics, database.social.linked_events([item.topic_id for item in topics]), told=told))[:TODAY_TOPICS]
    return {
        "generated_at": now,
        "weather": today_weather(database.weather.status(now), now),
        "pushes": pushes,
        "events": [{**item, "talked": item["event_key"] in talked} for item in events],
        "social": [{"key": str(item.topic_id), "title": item.title, "reason": item.reason, "heat": item.heat} for item in map(present_topic, topics)],
        # A price that stood still for days is a closed exchange, unless the reading itself is old.
        "markets": today_markets([item for item in database.markets.latest() if now - item["fetched_at"] < 6 * 3600],
                                 database.markets.history(now - (MONTH_DAYS + 8) * 86400), now),
        "agenda": [{"when": clock, "text": text} for clock, text in agenda_items(
            database, now, now + AGENDA_HOURS * 3600, database.zone, AGENDA_LINES)],
        "digest": None if latest is None else {name: latest[name] for name in ("digest_key", "date", "title", "headlines")},
        # Every reminder of the quick form has the same title; what it is about is in its text.
        "reminders": [{"id": item["id"], "next_at": item["next_run_at"],
                       "title": item["title"] if item["title"] != "定时提醒" else str(item["message"]).split("\n", 1)[0][:80]}
                      for item in queries.next_reminders(3)],
        "problems": problems(database, queries, managed, revision, queries.sources(), now=now, heartbeat_timeout=heartbeat_timeout),
    }


# --- one event -------------------------------------------------------------------------

VERDICTS = {"push": "should_push", "no_push": "should_not_push"}


def _spoken_verdict(stored: str | None) -> str | None:
    return next((name for name, value in VERDICTS.items() if value == stored), None)


def event_detail(database: Any, queries: ConsoleQueries, event_key: str, now: int) -> dict[str, Any] | None:
    """What is known about one event, also under the key of an event merged into it."""
    key = database.canonical_event_key(event_key)
    event = queries.event(key)
    if event is None:
        return None
    reports, seen = [], set()
    for row in queries.event_reports(event["id"]):
        # Several feeds of one publisher carry the same article.
        if (shape := (row["publisher"], row["title"])) not in seen:
            seen.add(shape)
            reports.append({**row, "official": bool(row["official"])})
    stored = queries.event_verdict(event["id"])
    return {
        "event_key": key, "title": event["headline_zh"] or event["title"],
        "brief": database.briefs.get(key),
        "reports": reports,
        "pushed": queries.event_pushes(event["id"], database.attention.merged_event_keys(key)),
        "section": database.attention.sections([key]).get(key, "news"),
        "talk": talk(topic) if (topic := database.social.topics_of_events(now - 30 * 86400).get(key)) else None,
        "verdict": _spoken_verdict(stored),
    }


# --- sources ---------------------------------------------------------------------------

def source_report(queries: ConsoleQueries, managed: Mapping[str, Any], *, days: int, now: int) -> dict[str, Any]:
    """What each source brought: most useful first, silent ones last."""
    since = now - days * 86400
    names, results, boards = source_names(managed), queries.source_results(since), queries.board_results(since)
    configured = {str(item.get("id")): item for item in managed.get("sources", []) if isinstance(item, Mapping)}
    items = []
    for source in queries.sources():
        key = source["source_id"]
        if source["kind"] == "host":
            continue  # watches this machine and brings no news
        details = configured.get(key, {})
        found = results.get(key, {})
        if source["kind"] == "hot_board":
            publisher = str(details.get("publisher", ""))
            found = {**found, **(boards.get(f"{publisher}（{details.get('section')}）") or boards.get(publisher) or {})}
        items.append({
            "source_id": key, "name": names.get(key, key), "kind": source["kind"], "enabled": bool(source["enabled"]),
            **{name: int(found.get(name) or 0) for name in ("collected", "notable", "digest", "pushed")},
            "last_item_at": found.get("last_item_at"), "failing_since": source["failing_since"] if source["enabled"] else None,
        })
    items.sort(key=lambda item: (not item["enabled"], -item["pushed"], -item["digest"], -item["notable"], -item["collected"], item["name"]))
    return {"days": days, "items": items}
