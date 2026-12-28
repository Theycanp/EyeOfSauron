"""How a digest reads on the phone.

The notification is what the owner reads; the page is where he looks things
up. So the title names the news, every line is a complete item, and lines that
do not fit are left out whole and counted instead of being cut in the middle.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Sequence
from zoneinfo import ZoneInfo

from .digest import DigestCluster, DigestDocument

# ntfy turns a message above 4,096 bytes into an attachment.
MESSAGE_BYTES = 3600
TITLE_CHARACTERS = 60
PLAIN_ITEMS = 8
# Lines of a section below the text; fewer before a point of the text has to go.
LINES = (4, 2, 1)
_SECTIONS = {"markets": "财经", "technology": "科技"}
_REFERENCE = re.compile(r"\s*(?:\[\d+\])+")
_NUMBER = re.compile(r"\[(\d+)\]")


def digest_date(digest: DigestDocument) -> str:
    day = datetime.fromtimestamp(digest.period_end, ZoneInfo(digest.timezone))
    return f"{day.month}月{day.day}日"


def phone_title(digest: DigestDocument, *, complete: bool = False) -> str:
    """``complete``: the written overview follows a plain list sent earlier."""
    lead = digest.items[0].title if digest.items else "今天没有重要新闻"
    return f"{digest_date(digest)}日报{'（综述）' if complete else ''}：{lead}"[:TITLE_CHARACTERS]


def _line(item: DigestCluster) -> str:
    note = item.note
    detail = "" if note is None else note.news or note.reason
    return f"· {item.title}" + (f"——{detail}" if detail else "")


def phone_message(digest: DigestDocument, *, market: str = "", ahead: Sequence[str] = ()) -> str:
    """The written overview where there is one, otherwise the leading entries.

    ``market`` is one line of prices, ``ahead`` what the coming night and day will bring.
    """
    # Each block of text with the entries it speaks of.
    if digest.generation_kind == "api":
        blocks = [(_REFERENCE.sub("", part).strip(), {int(number) for number in _NUMBER.findall(part)}) for part in digest.summary.split("\n") if part.strip()]
    else:
        blocks = [(_line(item), {number}) for number, item in enumerate(digest.items, 1)
                  if item.note is None or item.note.section not in _SECTIONS or number <= 3][:PLAIN_ITEMS]
    for limit in LINES:
        text = _compose(digest, blocks, limit, market, ahead)
        if len(text.encode("utf-8")) <= MESSAGE_BYTES:
            return text
    while len(blocks) > 1 and len(text.encode("utf-8")) > MESSAGE_BYTES:
        blocks.pop()
        text = _compose(digest, blocks, LINES[-1], market, ahead)
    return text


def _compose(digest: DigestDocument, blocks: Sequence[tuple[str, set[int]]], limit: int, market: str, ahead: Sequence[str]) -> str:
    mentioned = {number for _, numbers in blocks for number in numbers}
    sections = {section: [f"· {item.title}" for number, item in enumerate(digest.items, 1)
                          if number not in mentioned and item.note is not None and item.note.section == section][:limit]
                for section in _SECTIONS}
    social = [f"· {item.title}" for item in digest.social[:limit]]
    tail = [line for section, lines in sections.items() if lines or (section == "markets" and market)
            for line in ("", _SECTIONS[section], *([market] if section == "markets" and market else []), *lines)]
    tail += [*(["", "社会热点", *social] if social else []), *(["", "接下来", *(f"· {line}" for line in ahead[:limit + 2])] if ahead else [])]
    more = len(digest.items) - len(mentioned) - sum(map(len, sections.values()))
    if more > 0:
        tail += ["", f"还有 {more} 条，点开看全文"]
    return "\n".join([*(text for text, _ in blocks), *tail]).strip()
