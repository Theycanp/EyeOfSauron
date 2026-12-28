"""What the night did to the markets, before Hong Kong opens.

The evening digest is written two hours before New York opens, so whatever the
session brought used to be read a whole day later unless it was grave enough to
push. This message lies silently in the drawer at eight: how the session ended,
what else happened, and what the day will bring. It repeats nothing the owner
was already told, and it says nothing when there is nothing to say.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .agenda import agenda_lines
from .models import AlertCandidate
from .market_watch import GIANTS, INDICES, MOOD, RATES, YIELDS, lookup, market_of, quote_group, quote_text, signed_change

if TYPE_CHECKING:
    from .database import Database

BRIEF_HOUR = 8
LAST_HOUR = 10  # Hong Kong has opened by then
EVENTS = 5
AGENDA = 5
# A giant that moved less is part of the index, not a line of its own.
GIANT_PERCENT = 3.0
_LAST = "market_brief"


def compose_brief(quotes: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]], ahead: Sequence[str],
                  *, now: int, since: int) -> tuple[str, str] | None:
    """Title and text; None on a morning without a session, an event or an appointment."""
    session = [row for row in quotes if since <= int(row["quoted_at"]) <= now]
    indices = [row for row in session if quote_group(row["symbol"]) == INDICES and market_of(row["symbol"]) == "us"]
    blocks: list[str] = []
    title = ""
    if indices:
        giants = sorted((row for row in session if quote_group(row["symbol"]) == GIANTS and market_of(row["symbol"]) == "us"
                         and abs(float(row["change_percent"])) >= GIANT_PERCENT), key=lambda row: -abs(float(row["change_percent"])))
        rest = [row for row in session if quote_group(row["symbol"]) in {YIELDS, RATES, MOOD} and market_of(row["symbol"]) in {"us", "global"}]
        title = "隔夜美股：" + "，".join(f"{row['name']} {signed_change(row['symbol'], float(row['change_percent']))}" for row in [*indices, *giants[:1]])
        blocks.append("\n".join(" · ".join(quote_text({**row, "name": lookup(row["symbol"]).label}) for row in group) for group in (indices, giants[:6], rest) if group))
    if events:
        blocks.append("\n".join(["昨晚以来", *(f"· {row['headline_zh']}" + (f"——{row['reason_zh']}" if row["reason_zh"] else "") for row in events[:EVENTS])]))
        title = title or f"市场早报：{events[0]['headline_zh']}"
    if ahead:
        blocks.append("\n".join(["今天要看", *(f"· {line}" for line in ahead[:AGENDA])]))
        title = title or "市场早报：今天要看的数据和事件"
    return (title[:80], "\n\n".join(blocks)) if blocks else None


def _untold(database: Database, since: int) -> list[Mapping[str, Any]]:
    """Grave news about the markets that was not worth interrupting for."""
    rows = [dict(row) for row in database.connection.execute(
        "SELECT e.event_key,j.headline_zh,j.reason_zh FROM event_judgements j JOIN events e ON e.id=j.event_id "
        "JOIN event_attention a ON a.event_id=e.id WHERE j.importance>=4 AND j.headline_zh!='' AND e.first_seen_at>=? AND a.last_push_at IS NULL "
        "AND a.outcome!='suppress' ORDER BY j.importance DESC,a.score DESC LIMIT 60", (since,))]
    sections = database.attention.sections([str(row["event_key"]) for row in rows])
    return [row for row in rows if sections.get(str(row["event_key"])) == "markets"]


def queue_market_brief(database: Database, topic: str, now: int) -> bool:
    """Once each morning but Sunday, when Friday's session has long been told."""
    settings, _ = database.attention.load_settings()
    local = datetime.fromtimestamp(now, database.zone)
    today = local.date().isoformat()
    if not settings.market_brief or local.weekday() == 6 or not BRIEF_HOUR <= local.hour < LAST_HOUR or database.preferences.get(_LAST) == today:
        return False
    # The last digest was written at eight in the evening; on Monday the last brief was on Saturday.
    since = int((local - timedelta(hours=12 if local.weekday() else 48)).timestamp())
    evening = int(local.replace(hour=20, minute=0, second=0, microsecond=0).timestamp())
    brief = compose_brief(database.markets.latest(), _untold(database, since), agenda_lines(database, now, evening, database.zone, AGENDA),
                          now=now, since=since)
    with database.unit_of_work():
        database.preferences.set(_LAST, today, "engine", now)
        if brief is None:
            return False
        return database._insert_alert(AlertCandidate(
            rule_id="market.brief", category="news", dedupe_key=f"market-brief:{today}", title=brief[0], message=brief[1], priority=2,
            tags=("bar_chart",), click_url="", topic=topic), None, now)
