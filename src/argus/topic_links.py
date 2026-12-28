"""Which news event a hot topic is about.

News is ordered by how much a matter weighs, hot topics by how many people talk
about it: two views of what happens, not two kinds of things. Where both have
the same matter they should know of each other, so that the reader gets from
the talk to the reporting, and a digest does not tell one thing twice.

Words nominate a few events, a model says which of them is the same matter.
Without a model only near-identical wording counts. The answer is a link beside
the topic: neither the event nor what is pushed changes through it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from .ai_models import AiUnavailable
from .event_linker import LinkAnswer, LinkCandidate, LinkQuestion

if TYPE_CHECKING:
    from .event_pool import EventPoolProjector
    from .sqlite_social import SQLiteSocial

LOGGER = logging.getLogger("argus.topic_links")
WINDOW = 26 * 3600
BATCH = 12
CANDIDATES = 5
# Below this two headlines share nothing that is rare; above the other they say the same words.
NOMINATED, OBVIOUS = 0.12, 0.6
# The reporting often follows the talk by hours: unanswered topics are looked at again, a few times.
LOOK_AGAIN, LOOKS = 2 * 3600, 5


class SameEventJudge(Protocol):
    def ready(self) -> bool: ...

    async def same_events(self, questions: Sequence[LinkQuestion]) -> tuple[Mapping[str, LinkAnswer], str]: ...


@dataclass(slots=True)
class TopicLinker:
    social: SQLiteSocial
    projector: EventPoolProjector
    judge: SameEventJudge | None = None

    async def process_once(self, now: int) -> int:
        """Returns how many topics were looked at."""
        waiting = self.social.list_unlinked(since=now - WINDOW, looked_before=now - LOOK_AGAIN, looks=LOOKS, limit=BATCH)
        questions: list[LinkQuestion] = []
        settled: dict[int, str] = {}
        for topic in waiting:
            settled[topic.topic_id] = self.social.reported_event(topic.topic_id) or ""
            if settled[topic.topic_id]:
                continue
            headline = topic.headline_zh or topic.title
            found: dict[str, LinkCandidate] = {}
            for title in dict.fromkeys((headline, topic.title)):
                for item in self.projector.nominate(title, topic.detail, now, floor=NOMINATED, limit=CANDIDATES):
                    if item.event_key not in found or found[item.event_key].similarity < item.similarity:
                        found[item.event_key] = item
            ranked = sorted(found.values(), key=lambda item: (-item.similarity, item.event_key))[:CANDIDATES]
            if ranked and ranked[0].similarity >= OBVIOUS:
                settled[topic.topic_id] = ranked[0].event_key
            elif ranked:
                titles = tuple(dict.fromkeys(text for text in (headline, topic.title, topic.detail[:140]) if text))
                questions.append(LinkQuestion(str(topic.topic_id), titles, 1, tuple(ranked)))
        if questions and self.judge is not None and self.judge.ready():
            try:
                answers, _ = await self.judge.same_events(questions)
            except AiUnavailable as exc:
                LOGGER.warning("topic_links_unavailable topics=%d kind=%s", len(questions), exc.kind)
                answers = {}
            for question in questions:
                answer = answers.get(question.event_key)
                if answer is None:
                    settled.pop(int(question.event_key))  # not looked at: next time
                    continue
                same = [item for item in question.candidates if item.event_key in answer.same]
                if same:
                    # Of several the one more newsrooms wrote about.
                    settled[int(question.event_key)] = max(same, key=lambda item: (item.reports, item.similarity)).event_key
        self.social.save_links(settled, now)
        return len(settled)
