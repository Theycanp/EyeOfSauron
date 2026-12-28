"""Reading: every GET of the console, from the first page to one digest."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

from .admin_context import Console, route
from .admin_http import HttpError, Reply, Request, bad_query, not_found
from .admin_queries import DIGEST_KINDS
from .admin_views import (
    TALK_SECONDS, ai_payload, attention_payload, digest_payload, event_detail, message_payload, news_event_payload, source_report,
    social_payload, status_payload, today_payload,
)
from .ai_models import digest_chain
from .managed_config import public_view
from .news_catalog import NEWS_SOURCE_CATALOG
from .notifications import CATEGORIES
from .review_schedule import review_settings as review_settings_of


# --- state ----------------------------------------------------------------------

def _state(console: Console, request: Request, build: Callable[..., dict[str, Any]]) -> Reply:
    return Reply(build(console.database, console.queries, console.store.read(), console.store.metadata(),
                       now=request.now, heartbeat_timeout=console.heartbeat_timeout))


@route("GET", "/api/status", "read")
def status(console: Console, request: Request) -> Reply:
    return _state(console, request, status_payload)


@route("GET", "/api/today", "read")
def today(console: Console, request: Request) -> Reply:
    return _state(console, request, today_payload)


@route("GET", "/api/health", "read")
def health(console: Console, request: Request) -> Reply:
    """For the release scripts: is the engine alive and working with the saved settings?"""
    state = console.database.status()
    engine = state.get("engine") or {}
    desired, applied = console.store.revision, engine.get("applied_revision")
    age = engine.get("heartbeat_age_seconds")
    online = engine.get("state") in {"running", "degraded"} and isinstance(age, int) and age <= console.heartbeat_timeout
    current = applied == desired or (desired == 0 and applied is None)
    stale = [
        str(source["source_id"]) for source in state.get("sources", [])
        if source.get("configured_enabled") and (
            source.get("runtime_status") not in {"active", "degraded"}
            or request.now - max(int(source.get("last_attempt_at") or 0), int(source.get("registered_at") or 0))
            > max(90, int(source.get("expected_interval_seconds") or 60) * 3))
    ]
    return Reply({"ok": True, "engine": {
        "ok": online and current and not stale, "engine_online": online, "desired_revision": desired,
        "applied_revision": applied, "config_pending": not current, "heartbeat_age_seconds": age,
        "stale_sources": stale, "status": state,
    }})


@route("GET", "/metrics", "read")
def metrics(console: Console, request: Request) -> Reply:
    return Reply(content=console.database.metrics_prometheus().encode("utf-8"), content_type="text/plain; version=0.0.4")


# --- messages -------------------------------------------------------------------

@route("GET", "/api/messages", "read")
def messages(console: Console, request: Request) -> Reply:
    limit = request.number("limit", 50, 1, 100)
    before = request.number("before_id", 0, 0, 2**63 - 1) or None
    category = request.text("category") or None
    if category is not None and category not in CATEGORIES:
        raise bad_query("没有这一类消息。")
    rows, total = console.queries.messages(
        limit=limit + 1, before_id=before, category=category, text=request.text("q").strip()[:100])
    page = rows[:limit]
    return Reply({"items": [message_payload(row) for row in page], "total": total,
                  "next_before": page[-1]["id"] if len(rows) > limit else None})


@route("GET", "/api/alerts/{alert_id}", "read")
def alert(console: Console, request: Request) -> Reply:
    identifier = request.identifier("alert_id")
    detail = console.database.get_alert_detail(identifier)
    if detail is None:
        raise not_found("找不到这条消息，可能已经过了保存期限。")
    key = console.queries.alert_event_key(identifier)
    event = event_detail(console.database, console.queries, key, request.now) if key is not None else None
    return Reply({**detail, "event_key": key, "event": event})


@route("GET", "/api/outbox", "read")
def outbox(console: Console, request: Request) -> Reply:
    state = request.text("status") or None
    if state not in {None, "pending", "sending", "delivered", "dead", "cancelled"}:
        raise bad_query("没有这种状态。")
    limit = request.number("limit", 100, 1, 500)
    rows = console.database.list_alerts(
        status=state, limit=limit, before_id=request.number("before_id", 0, 0, 2**63 - 1) or None)
    cursor = rows[-1]["id"] if len(rows) == limit else None
    return Reply({"alerts": public_view(rows), "pagination": {"next_cursor": cursor, "truncated": cursor is not None}})


# --- events ----------------------------------------------------------------------

@route("GET", "/api/news-events", "read")
def news_events(console: Console, request: Request) -> Reply:
    hours, limit = request.number("hours", 28, 1, 720), request.number("limit", 50, 1, 100)
    sort = request.text("sort", "newest")
    if sort not in {"newest", "importance"}:
        raise bad_query("没有这种排序。")
    try:
        page = console.database.list_event_page(
            since=max(0, request.now - hours * 3600), until=request.now + 1,
            sort="latest" if sort == "newest" else "importance", limit=limit, cursor=request.text("cursor") or None)
    except ValueError as exc:  # the cursor
        raise bad_query("列表已经变化，请刷新后继续翻页。") from exc
    insights = console.database.attention.event_insights([item.event.event_key for item in page.items])
    talked = console.database.social.topics_of_events(request.now - max(TALK_SECONDS, hours * 3600))
    return Reply({
        "events": [{**news_event_payload(item), "insight": insights.get(item.event.event_key), "talked": item.event.event_key in talked}
                   for item in page.items],
        "window": {"hours": hours, "since": page.window_since,
                   "until": page.window_until if page.window_until is not None else request.now + 1},
        "sort": sort,
        "pagination": {"next_cursor": page.next_cursor, "has_more": page.next_cursor is not None},
    })


@route("GET", "/api/news-events/{event_key}", "read")
def news_event(console: Console, request: Request) -> Reply:
    detail = event_detail(console.database, console.queries, request.params["event_key"], request.now)
    if detail is None:
        raise not_found("找不到这个事件，可能已经过了保存期限。")
    return Reply(detail)


@route("GET", "/api/social", "read")
def social(console: Console, request: Request) -> Reply:
    return Reply(social_payload(console.database, hours=request.number("hours", 48, 1, 720), now=request.now))


@route("GET", "/api/attention", "read")
def attention(console: Console, request: Request) -> Reply:
    return Reply(attention_payload(console.database, hours=request.number("hours", 48, 1, 720), now=request.now))


@route("GET", "/api/ai", "read")
def ai(console: Console, request: Request) -> Reply:
    analysis = console.store.read().get("analysis", {})
    chain = digest_chain(str(item or "") for item in (analysis.get("api_model"), *analysis.get("api_model_fallbacks", ())))
    return Reply(ai_payload(console.database, summary_chain=chain, now=request.now))


# --- digests -----------------------------------------------------------------------

def _digest_key(request: Request) -> str:
    key = request.params["digest_key"]
    if not key or "/" in key or len(key) > 128:
        raise bad_query("日报编号不正确。")
    return key


@route("GET", "/api/digests", "read")
def digests(console: Console, request: Request) -> Reply:
    limit, before = request.number("limit", 30, 1, 100), request.text("before") or None
    if before is not None:
        try:
            before = date.fromisoformat(before).isoformat()
        except ValueError as exc:
            raise bad_query("日期要写成 2026-01-31 这样。") from exc
    kind = request.text("kind") or DIGEST_KINDS[0]
    if kind not in DIGEST_KINDS:
        raise bad_query("没有这种报告。")
    rows, total = (console.queries.digests(limit=limit + 1, before=before) if kind == DIGEST_KINDS[0]
                   else console.database.reviews.page(kind, limit=limit + 1, before=before))
    page = rows[:limit]
    return Reply({"items": page, "total": total, "next_before": page[-1]["date"] if len(rows) > limit else None})


@route("GET", "/api/digest-dates", "read")
def digest_dates(console: Console, request: Request) -> Reply:
    return Reply({"dates": console.queries.digest_dates()})


@route("GET", "/api/digests/{digest_key}", "read")
def digest(console: Console, request: Request) -> Reply:
    key = _digest_key(request)
    version = request.number("version", 0, 1, 2**31) if "version" in request.query else None
    document = console.database.get_digest(key, version, published_only=version is None)
    if document is None:
        raise not_found("找不到这一期日报。")
    return Reply({"digest": digest_payload(document)})


@route("GET", "/api/reviews", "read")
def review_settings(console: Console, request: Request) -> Reply:
    return Reply({"settings": review_settings_of(console.database)})


@route("GET", "/api/reviews/{review_key}", "read")
def review(console: Console, request: Request) -> Reply:
    found = console.database.reviews.get(request.params["review_key"])
    if found is None:
        raise not_found("找不到这一期。")
    return Reply({"review": found})


@route("GET", "/api/digest-runs", "read")
def digest_runs(console: Console, request: Request) -> Reply:
    return Reply({"runs": console.database.list_digest_runs(now=request.now, limit=request.number("limit", 30, 1, 100))})


@route("GET", "/api/digest-runs/{digest_key}", "read")
def digest_run(console: Console, request: Request) -> Reply:
    run = console.database.get_digest_run(_digest_key(request), now=request.now)
    if run is None:
        raise not_found("找不到这一期日报。")
    return Reply({"run": run})


# --- sources and settings ------------------------------------------------------------

@route("GET", "/api/config", "read")
def config(console: Console, request: Request) -> Reply:
    state = console.database.status()
    for name in ("engine", "runtime"):
        if state.get(name) is not None:
            state[name]["heartbeat_timeout_seconds"] = console.heartbeat_timeout
    return Reply({"managed": public_view(console.store.read()), "revision": console.store.metadata(), "status": state})


@route("GET", "/api/revisions", "read")
def revisions(console: Console, request: Request) -> Reply:
    rows = console.database.list_config_revisions()
    return Reply({"revisions": rows, "pagination": {"total": len(rows)}})


@route("GET", "/api/news-catalog", "read")
def news_catalog(console: Console, request: Request) -> Reply:
    return Reply({"sources": NEWS_SOURCE_CATALOG.describe()})


@route("GET", "/api/source-report", "read")
def sources_report(console: Console, request: Request) -> Reply:
    return Reply(source_report(console.queries, console.store.read(), days=request.number("days", 30, 1, 90), now=request.now))


@route("GET", "/api/source-health/{source_id}", "read")
def source_health(console: Console, request: Request) -> Reply:
    try:
        found = console.database.get_source_health(request.params["source_id"])
    except ValueError as exc:
        raise bad_query("来源标识不正确。") from exc
    if found is None:
        raise not_found("找不到这个来源。")
    return Reply({"health": found})


@route("GET", "/api/notifications", "read")
def notifications(console: Console, request: Request) -> Reply:
    if console.routing is None:
        raise HttpError(503, "还没有配置通知主题。", "not_configured")
    return Reply({**console.routing.public(), "base_url": console.subscription_url,
                  "topics": console.database.notification_topic_status(console.routing.allowed_topics)})


@route("GET", "/api/jobs/{job_id}", "read")
def job(console: Console, request: Request) -> Reply:
    found = console.database.get_admin_job(request.params["job_id"])
    if found is None:
        raise not_found("找不到这个任务。")
    return Reply({"job": public_view(found)})


# --- weather and reminders --------------------------------------------------------------

@route("GET", "/api/weather", "read")
def weather(console: Console, request: Request) -> Reply:
    return Reply(console.database.weather.status())


@route("GET", "/api/weather/providers", "read")
def weather_providers(console: Console, request: Request) -> Reply:
    subscription = request.text("subscription_id", "home")
    if not 1 <= len(subscription) <= 64:
        raise bad_query("天气地点标识不正确。")
    return Reply({"subscription_id": subscription, "policies": console.database.list_weather_provider_policies(subscription)})


@route("GET", "/api/reminders", "read")
def reminders(console: Console, request: Request) -> Reply:
    rows = console.database.list_reminders()
    return Reply({"reminders": rows, "open": console.database.list_open_occurrences(request.now), "server_time": request.now,
                  "pagination": {"total": len(rows)}})


@route("GET", "/api/reminders/occurrences/{occurrence_id}", "read")
def reminder_occurrence(console: Console, request: Request) -> Reply:
    occurrence = console.database.get_reminder_occurrence(request.identifier("occurrence_id"))
    if occurrence is None:
        raise not_found("找不到这次提醒。")
    return Reply({"occurrence": occurrence})


# --- accounts -----------------------------------------------------------------------------

@route("GET", "/api/auth/session", "read")
def session(console: Console, request: Request) -> Reply:
    assert request.auth is not None
    return Reply({"user": request.auth.public()})


@route("GET", "/api/users", "users:manage")
def users(console: Console, request: Request) -> Reply:
    return Reply({"users": console.database.list_admin_users()})


@route("GET", "/api/users/audit", "users:manage")
def users_audit(console: Console, request: Request) -> Reply:
    return Reply({"audit": console.database.list_admin_auth_audit()})
