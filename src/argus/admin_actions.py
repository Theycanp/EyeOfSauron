"""Changing something: every POST and DELETE of the console.

A change of the configuration names the revision it was made on; the stores
refuse it when somebody else saved in between.
"""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any, Mapping

from .admin_context import Console, route
from .admin_http import PUBLIC, HttpError, Reply, Request, not_found
from .admin_views import VERDICTS
from .ai_models import AiSettings
from .attention import AttentionSettings
from .auth import AuthError, LoginBlockedError, LoginBusyError
from .config import _parse_source
from .managed_config import AdminError, public_view, reject_secret_values
from .manual_events import parse_manual_event
from .notifications import parse_notification_policy, validate_notification_topics
from .open_meteo import WeatherProviderError
from .places import PlaceLookupLimited
from .reminders import parse_reminder, preview_reminder


def _strings(data: Mapping[str, Any], *names: str) -> list[str]:
    values = [data.get(name) for name in names]
    if not all(isinstance(value, str) for value in values):
        raise AdminError(f"缺少内容或格式不对：{'、'.join(names)}")
    return values  # type: ignore[return-value]


# --- signing in ---------------------------------------------------------------------

def _cookies(values: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    return tuple(("Set-Cookie", value) for value in values)


@route("POST", "/api/auth/login", PUBLIC)
def login(console: Console, request: Request) -> Reply:
    data = request.body()
    try:
        context, session_token, csrf_token = console.auth.login(
            str(data.get("username", "")), str(data.get("password", "")), request.address,
            now=request.now, browser=request.headers.get("User-Agent", ""))
    except (LoginBlockedError, LoginBusyError):
        raise
    except AuthError as exc:
        raise HttpError(401, str(exc), "login_failed") from exc
    return Reply({"user": context.public()}, headers=_cookies(console.auth.cookie_headers(session_token, csrf_token)))


@route("POST", "/api/auth/logout", "read")
def logout(console: Console, request: Request) -> Reply:
    assert request.auth is not None
    if request.auth.session_hash:
        console.database.revoke_admin_session(request.auth.session_hash, request.now)
    return Reply({"logged_out": True}, headers=_cookies(console.auth.clear_cookie_headers()))


@route("POST", "/api/users", "users:manage")
def create_user(console: Console, request: Request) -> Reply:
    username, display_name, password, role = _strings(request.body(), "username", "display_name", "password", "role")
    saved = console.database.create_admin_user(
        console.auth.validate_username(username), display_name, console.auth.hash_password(password), role,
        request.actor, request.now)
    return Reply({"user": saved}, 201)


@route("POST", "/api/users/{user_id}", "users:manage")
def update_user(console: Console, request: Request) -> Reply:
    data = request.body()
    display_name, role = _strings(data, "display_name", "role")
    if not isinstance(data.get("enabled"), bool):
        raise AdminError("必须写明是否启用（enabled）。")
    return Reply({"user": console.database.update_admin_user(
        request.identifier("user_id"), display_name, role, data["enabled"], request.actor, request.now)})


@route("POST", "/api/users/{user_id}/password", "users:manage")
def reset_password(console: Console, request: Request) -> Reply:
    (password,) = _strings(request.body(), "password")
    if not console.database.set_admin_user_password(
            request.identifier("user_id"), console.auth.hash_password(password), request.actor, request.now):
        raise AdminError("找不到这个用户。")
    return Reply({"changed": True})


@route("POST", "/api/users/{user_id}/revoke-sessions", "users:manage")
def revoke_sessions(console: Console, request: Request) -> Reply:
    return Reply({"revoked": console.database.revoke_admin_user_sessions(
        request.identifier("user_id"), request.actor, request.now)})


# --- policies -------------------------------------------------------------------------

@route("POST", "/api/notifications", "settings:write")
def save_notifications(console: Console, request: Request) -> Reply:
    data, revision = request.body(), request.revision()
    if console.routing is None:
        raise AdminError("还没有配置通知主题。")
    validate_notification_topics(parse_notification_policy(data), console.routing.allowed_topics)
    return Reply({"revision": console.store.set_notifications(data, request.actor, expected_revision=revision),
                  "restart_required": False})


@route("POST", "/api/notifications/test", "settings:write")
def test_notification(console: Console, request: Request) -> Reply:
    topic = request.body().get("topic")
    if console.routing is None or topic not in console.routing.allowed_topics:
        raise AdminError("这个通知主题没有开通。")
    return Reply({"alert_id": console.database.enqueue_notification_test(topic, request.actor, request.now), "queued": True}, 202)


@route("POST", "/api/attention", "settings:write")
def save_attention(console: Console, request: Request) -> Reply:
    settings = AttentionSettings.from_payload(request.body())
    return Reply({"revision": console.database.attention.save_settings(
        settings, expected_revision=request.revision(), actor=request.actor, now=request.now), "restart_required": False})


@route("POST", "/api/ai", "settings:write")
def save_ai(console: Console, request: Request) -> Reply:
    settings = AiSettings.from_payload(request.body())
    return Reply({"revision": console.database.ai.save_settings(
        settings, expected_revision=request.revision(), actor=request.actor, now=request.now), "restart_required": False})


@route("POST", "/api/ai/resume", "settings:write")
def resume_ai(console: Console, request: Request) -> Reply:
    console.database.ai.clear_pauses()
    return Reply({"resumed": True})


@route("POST", "/api/ai/refresh", "settings:write")
def refresh_ai(console: Console, request: Request) -> Reply:
    return _queued(console, request, "ai_refresh", {}, ttl_seconds=1800)


@route("POST", "/api/ai/trial", "settings:write")
def try_ai(console: Console, request: Request) -> Reply:
    model = request.body().get("model")
    if not isinstance(model, str) or model not in console.database.ai.available_models():
        raise AdminError("只能试用服务商目前提供的文字模型。")
    return _queued(console, request, "ai_trial", {"model": model}, ttl_seconds=1800)


def _policy_saved(console: Console, name: str, revision: int) -> Reply:
    return Reply({"saved": public_view(console.store.read().get(name, {})), "revision": revision, "restart_required": True})


@route("POST", "/api/analysis", "settings:write")
def save_analysis(console: Console, request: Request) -> Reply:
    return _policy_saved(console, "analysis", console.store.set_analysis(
        request.body(), request.actor, expected_revision=request.revision()))


@route("POST", "/api/digest-config", "settings:write")
def save_digest_policy(console: Console, request: Request) -> Reply:
    return _policy_saved(console, "digest", console.store.set_digest(
        request.body(), request.actor, expected_revision=request.revision()))


@route("POST", "/api/revisions/{revision}/rollback", "settings:write")
def rollback(console: Console, request: Request) -> Reply:
    target = request.identifier("revision")
    revision = console.store.rollback(target, actor=request.actor, expected_revision=request.revision())
    return Reply({"revision": revision, "rolled_back_from": target, "restart_required": True})


# --- sources and rules ---------------------------------------------------------------------

@route("POST", "/api/source-bundles", "sources:write")
def save_bundle(console: Console, request: Request) -> Reply:
    data = request.body()
    source, rule = data.get("source"), data.get("rule")
    if not isinstance(source, Mapping) or rule is not None and not isinstance(rule, Mapping):
        raise AdminError("缺少来源，或者规则的格式不对。")
    saved, saved_rule, revision = console.store.upsert_bundle(
        source, rule, actor=request.actor, expected_revision=request.revision())
    return Reply({"saved": {"source": public_view(saved), "rule": public_view(saved_rule)},
                  "revision": revision, "restart_required": True})


@route("DELETE", "/api/source-bundles/{source_id}", "sources:write")
def delete_bundle(console: Console, request: Request) -> Reply:
    removed, removed_rules, changed_rules, revision = console.store.delete_bundle(
        request.params["source_id"], actor=request.actor, expected_revision=request.revision())
    return Reply({"removed": removed, "removed_rules": removed_rules, "changed_rules": changed_rules,
                  "revision": revision, "restart_required": removed})


def _saved(console: Console, item: Mapping[str, Any]) -> Reply:
    return Reply({"saved": public_view(item), "revision": console.store.revision, "restart_required": True})


@route("POST", "/api/sources", "sources:write")
def save_source(console: Console, request: Request) -> Reply:
    return _saved(console, console.store.upsert("source", request.body(), actor=request.actor, expected_revision=request.revision()))


@route("POST", "/api/rules", "sources:write")
def save_rule(console: Console, request: Request) -> Reply:
    return _saved(console, console.store.upsert("rule", request.body(), actor=request.actor, expected_revision=request.revision()))


@route("DELETE", "/api/rules/{rule_id}", "sources:write")
def delete_rule(console: Console, request: Request) -> Reply:
    removed = console.store.delete_rule(request.params["rule_id"], actor=request.actor, expected_revision=request.revision())
    return Reply({"removed": removed, "revision": console.store.revision, "restart_required": removed})


def _switch_source(console: Console, request: Request, enabled: bool) -> Reply:
    source = next((row for row in console.store.read()["sources"] if row.get("id") == request.params["source_id"]), None)
    if source is None:
        raise AdminError("找不到这个来源，或者它写在服务器的配置文件里。")
    return _saved(console, console.store.upsert(
        "source", {**source, "enabled": enabled}, actor=request.actor, expected_revision=request.revision()))


@route("POST", "/api/sources/{source_id}/enable", "sources:write")
def enable_source(console: Console, request: Request) -> Reply:
    return _switch_source(console, request, True)


@route("POST", "/api/sources/{source_id}/disable", "sources:write")
def disable_source(console: Console, request: Request) -> Reply:
    return _switch_source(console, request, False)


@route("POST", "/api/test-source", "sources:write")
def test_source(console: Console, request: Request) -> Reply:
    data = request.body()
    raw = data.get("source", data)
    if not isinstance(raw, Mapping):
        raise AdminError("缺少要测试的来源。")
    reject_secret_values(raw, "source")
    source = {**raw, "enabled": True}
    _parse_source(source, 0, provider_registry=console.store.provider_registry)
    return _queued(console, request, "test_source", {"source": source})


# --- jobs, queue and digest runs --------------------------------------------------------------

def _queued(console: Console, request: Request, kind: str, details: Mapping[str, Any], **options: Any) -> Reply:
    job = console.database.create_admin_job(kind, details, request.actor, request.now, **options)
    return Reply({"job": public_view(job)}, 202)


@route("POST", "/api/jobs/{job_id}/cancel", "operations:write")
def cancel_job(console: Console, request: Request) -> Reply:
    return Reply({"changed": console.database.cancel_admin_job(request.params["job_id"], request.now)})


def _wrong_state() -> HttpError:
    return HttpError(409, "这条消息现在的状态不能这样处理，请刷新后再看。", "invalid_state")


@route("POST", "/api/outbox/{alert_id}/retry", "operations:write")
def retry_message(console: Console, request: Request) -> Reply:
    identifier = request.identifier("alert_id")
    if not console.database.retry_alert(identifier, request.now):
        raise _wrong_state()
    return Reply({"changed": True, "alert": console.database.get_alert(identifier)})


@route("POST", "/api/outbox/{alert_id}/cancel", "operations:write")
def cancel_message(console: Console, request: Request) -> Reply:
    identifier = request.identifier("alert_id")
    if not console.database.cancel_alert(identifier, request.now):
        raise _wrong_state()
    return Reply({"changed": True, "alert": console.database.get_alert(identifier)})


@route("DELETE", "/api/outbox/{alert_id}", "operations:write")
def discard_message(console: Console, request: Request) -> Reply:
    if not console.database.discard_alert(request.identifier("alert_id")):
        raise HttpError(409, "这条消息还在发送，不能删除。", "invalid_state", removed=False)
    return Reply({"removed": True})


@route("POST", "/api/digest-runs/{digest_key}/retry", "operations:write")
def retry_digest(console: Console, request: Request) -> Reply:
    key = request.params["digest_key"]
    (request_id,) = _strings(request.body(), "request_id")
    if "/" in key:
        raise AdminError("日报编号不正确。")
    try:
        job = console.database.request_digest_retry_now(key, actor=request.actor, request_id=request_id, now=request.now)
    except KeyError as exc:
        raise not_found("找不到这一期日报。") from exc
    except ValueError as exc:
        raise HttpError(409, "这一期日报现在不能重做。", "invalid_state") from exc
    return Reply({"job": job})


# --- events ----------------------------------------------------------------------------------------

@route("POST", "/api/events", "events:write")
def create_event(console: Console, request: Request) -> Reply:
    event = parse_manual_event(request.body())
    return Reply(console.database.create_manual_event(event, request.actor, request.now, console.topic), 201)


@route("POST", "/api/news-events/{event_key}/feedback", "events:write")
def event_feedback(console: Console, request: Request) -> Reply:
    """``null`` takes an earlier opinion back."""
    data = request.body()
    if "verdict" not in data or not isinstance(data["verdict"], (str, type(None))):
        raise AdminError("缺少你的判断：该推还是不该推。")
    key, verdict = console.database.canonical_event_key(request.params["event_key"]), data["verdict"]
    if verdict is None:
        console.queries.withdraw_verdict(key)
    else:
        console.database.attention.save_feedback(key, request.actor, VERDICTS.get(verdict, verdict), request.now)
    return Reply({"saved": True})


def _repair_selection(data: Mapping[str, Any]) -> tuple[str, list[str], list[int]]:
    action, keys, observations = data.get("action"), data.get("event_keys"), data.get("observation_ids", [])
    if (not isinstance(action, str) or not isinstance(keys, list) or not all(isinstance(key, str) for key in keys)
            or not isinstance(observations, list) or not all(type(item) is int for item in observations)):
        raise AdminError("没有选好要合并或拆分的事件。")
    return action, keys, observations


@route("POST", "/api/news-events/repair/preview", "events:write")
def preview_repair(console: Console, request: Request) -> Reply:
    action, keys, observations = _repair_selection(request.body())
    return Reply(console.database.preview_event_repair(action, keys, observation_ids=observations))


@route("POST", "/api/news-events/repair/apply", "events:write")
def apply_repair(console: Console, request: Request) -> Reply:
    data = request.body()
    action, keys, observations = _repair_selection(data)
    expected, reason = _strings(data, "expected_revision", "reason")
    key = console.database.apply_event_repair(
        action, keys, observation_ids=observations, expected_revision=expected, actor=request.actor,
        reason=reason, now=request.now)
    return Reply({"event_key": key, "changed": True})


# --- weather ------------------------------------------------------------------------------------------

@route("POST", "/api/weather", "settings:write")
def save_weather_place(console: Console, request: Request) -> Reply:
    saved = console.database.weather.update_subscription(request.body(), actor=request.actor, now=request.now)
    return Reply({"subscription": asdict(saved), "restart_required": False})


@route("POST", "/api/weather/settings", "settings:write")
def save_weather_settings(console: Console, request: Request) -> Reply:
    saved = console.database.weather.update_settings(request.body(), actor=request.actor, now=request.now)
    return Reply({"settings": asdict(saved), "restart_required": False})


@route("POST", "/api/weather/providers/{provider}/{kind}", "settings:write")
def save_weather_provider(console: Console, request: Request) -> Reply:
    data = request.body()
    subscription = data.get("subscription_id", "home")
    enabled, interval, budget = (data.get(name) for name in ("enabled", "interval_seconds", "daily_budget"))
    if (not isinstance(subscription, str) or not subscription or type(enabled) is not bool
            or type(interval) is not int or type(budget) is not int):
        raise AdminError("天气数据的开关、间隔或每日次数格式不对。")
    policy = console.database.update_weather_provider_policy(
        request.params["provider"], request.params["kind"], enabled=enabled, interval_seconds=interval,
        daily_budget=budget, actor=request.actor, now=request.now, subscription_id=subscription)
    return Reply({"policy": policy, "restart_required": False})


def _lookup(console: Console, work: Any, code: str, message: str) -> Any:
    """Ask an outside service while other requests go on using the database."""
    try:
        with console.gate.released():
            return work()
    except ValueError as exc:
        raise HttpError(400, str(exc), "invalid_query") from exc
    except PlaceLookupLimited as exc:
        raise HttpError(429, "这一小时查找地点的次数太多，请稍后再试，或者手动填写名称与时区。", "place_lookup_limited") from exc
    except WeatherProviderError as exc:
        raise HttpError(502, message, code) from exc


@route("GET", "/api/weather/places", "settings:write")
def find_places(console: Console, request: Request) -> Reply:
    name = request.text("q")
    return Reply({"places": _lookup(console, lambda: console.places.search(name),
                                    "place_search_failed", "地点搜索没有成功，请稍后再试。")})


@route("GET", "/api/weather/place-resolution", "settings:write")
def resolve_place(console: Console, request: Request) -> Reply:
    values = [request.query.get(name, []) for name in ("lat", "lon")]
    if set(request.query) != {"lat", "lon"} or any(
            len(value) != 1 or not re.fullmatch(r"-?[0-9]{1,3}(?:\.[0-9]{1,24})?", value[0]) for value in values):
        raise HttpError(400, "经纬度不正确。", "invalid_query")
    latitude, longitude = float(values[0][0]), float(values[1][0])
    return Reply(asdict(_lookup(console, lambda: console.places.resolve(latitude, longitude),
                                "timezone_lookup_failed", "没能查到这个地点的时区，请稍后再试或手动填写。")))


# --- reminders -------------------------------------------------------------------------------------------

@route("POST", "/api/reminders", "reminders:write")
def save_reminder(console: Console, request: Request) -> Reply:
    reminder = parse_reminder(request.body(), request.now)
    return Reply({"saved": console.database.upsert_reminder(reminder, request.actor, request.now), "restart_required": False})


@route("POST", "/api/reminders/preview", "reminders:write")
def show_reminder(console: Console, request: Request) -> Reply:
    """What a line such as “每周一 9 点 交周报” would become; nothing is saved."""
    return Reply({"preview": preview_reminder(request.body(), request.now)})


@route("DELETE", "/api/reminders/{reminder_id}", "reminders:write")
def delete_reminder(console: Console, request: Request) -> Reply:
    return Reply({"removed": console.database.delete_reminder(request.params["reminder_id"], request.actor, request.now),
                  "restart_required": False})


def _switch_reminder(console: Console, request: Request, enabled: bool) -> Reply:
    saved = console.database.set_reminder_enabled(request.params["reminder_id"], enabled, request.actor, request.now)
    return Reply({"saved": saved, "restart_required": False})


@route("POST", "/api/reminders/{reminder_id}/enable", "reminders:write")
def enable_reminder(console: Console, request: Request) -> Reply:
    return _switch_reminder(console, request, True)


@route("POST", "/api/reminders/{reminder_id}/disable", "reminders:write")
def disable_reminder(console: Console, request: Request) -> Reply:
    return _switch_reminder(console, request, False)


@route("POST", "/api/reminders/occurrences/{occurrence_id}/acknowledge", "reminders:write")
def acknowledge(console: Console, request: Request) -> Reply:
    occurrence = console.database.acknowledge_reminder_occurrence(
        request.identifier("occurrence_id"), request.actor, request.now)
    if occurrence is None:
        raise not_found("找不到这次提醒。")
    return Reply({"occurrence": occurrence, "restart_required": False})


# The buttons under a reminder on the phone. The ntfy app sends these without
# cookies, origin or body; the key in the address is all it has, belongs to one
# reminder and opens nothing else. Every key that does not work gets the same answer.
_KEY = re.compile(r"[A-Za-z0-9_-]{16,128}")


def _phone_key(console: Console, request: Request) -> str:
    console.phone_limit.check(request.network)
    return request.params["token"]


def _phone_answer(done: bool) -> Reply:
    if not done:
        raise not_found("这个提醒已经处理过，或者按钮已经过期。")
    return Reply({"done": True})


@route("POST", "/api/reminders/ack/{token}", PUBLIC, keyed=True)
def phone_acknowledge(console: Console, request: Request) -> Reply:
    token = _phone_key(console, request)
    return _phone_answer(bool(_KEY.fullmatch(token)) and console.database.acknowledge_by_token(token, request.now))


@route("POST", "/api/reminders/snooze/{token}", PUBLIC, keyed=True)
def phone_snooze(console: Console, request: Request) -> Reply:
    token, minutes = _phone_key(console, request), request.number("minutes", 10, 1, 1440)
    return _phone_answer(bool(_KEY.fullmatch(token)) and console.database.snooze_by_token(token, minutes, request.now))
