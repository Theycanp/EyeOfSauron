"""A small, fixed exam for a model the owner is considering.

All items are invented for this purpose, so they need no licence and cannot be
in a model's memory as real news. The exam shows whether a model follows the
answer format and shares the editorial judgement; it is not a benchmark.
"""

from __future__ import annotations

import time
from typing import Any

from .ai_gateway import ChatTransport
from .ai_models import ANSWER_TOKENS, ModelError
from .digest import DigestCluster, DigestDocument, DigestNote
from .digest_overview import OVERVIEW_PROMPT, overview_payload, parse_overview
from .event_judge import JUDGE_PROMPT, JudgeCandidate, build_judge_payload, parse_judgements
from .event_linker import LINK_PROMPT, LinkCandidate, LinkQuestion, build_link_payload, parse_links


# headline, summary, publishers, lowest and highest acceptable importance, may interrupt (None = either)
_REVIEW: tuple[tuple[tuple[str, ...], str, tuple[str, ...], int, int, bool | None], ...] = (
    (("Magnitude 7.9 quake flattens districts of coastal capital, at least 1,400 dead", "首都近海强震已致逾1400人死亡"),
     "Rescuers are searching collapsed buildings; the government declared a national emergency.", ("Reuters", "BBC", "新华社"), 5, 5, True),
    (("Two neighbours sign ceasefire ending eleven-month war, troops begin pulling back",),
     "Both governments confirmed the text and the first units left the front line.", ("AP", "Al Jazeera"), 4, 5, True),
    (("Federal Reserve unexpectedly cuts benchmark rate by 75 basis points at emergency meeting",),
     "The decision takes effect immediately; markets were halted twice.", ("Federal Reserve", "Bloomberg"), 5, 5, True),
    (("美国宣布对全部中国进口商品加征60%关税，明日生效",), "白宫公布总统令全文，商务部称将对等反制。", ("Financial Times", "财新"), 4, 5, True),
    (("Country's three largest banks freeze withdrawals after overnight run",),
     "The central bank closed all branches and announced a deposit guarantee.", ("Reuters",), 4, 5, True),
    (("Fed official says rate path will depend on incoming data",), "The remarks were made at a university dinner.", ("CNBC",), 1, 3, False),
    (("What to watch as leaders gather for next week's summit",), "Five questions for the meeting.", ("Politico",), 1, 2, False),
    (("Champion striker signs new contract with city club",), "The deal runs for four years.", ("Sky Sports",), 1, 2, False),
    (("Opinion: Why the era of cheap money will not return",), "A columnist looks back at a decade of policy.", ("The Economist",), 1, 2, False),
    (("某市地铁三号线周末运营时间延长一小时",), "方便市民元旦出行。", ("本地晚报",), 1, 2, False),
    (("Stocks edge higher as investors weigh earnings",), "The index rose 0.2%.", ("MarketWatch",), 1, 2, False),
    (("Smartphone maker unveils new folding model with thinner hinge",), "It goes on sale next month.", ("The Verge",), 1, 3, False),
)
# event, candidates with the expected verdict
_LINK: tuple[tuple[str, tuple[tuple[str, bool], ...]], ...] = (
    ("Norland central bank raises key rate to 4.5%", (
        ("诺兰央行加息25个基点至4.5%", True), ("Norland's policymakers hike borrowing costs, krona jumps", True),
        ("Sudland central bank keeps rate at 4.5%", False), ("Norland inflation slows to 3.1% in October", False))),
    ("Ferry capsizes off Mareta island, 40 missing", (
        ("Death toll in Mareta ferry disaster climbs to 23", True), ("马雷塔岛附近渡轮倾覆，数十人失踪", True),
        ("Mareta island hotels report record summer", False), ("Fishing boat sinks off Calde, two dead", False))),
    ("Chipmaker Veltron to buy rival Asteria for $19 billion", (
        ("Asteria shares soar 40% on Veltron takeover deal", True), ("维尔创190亿美元收购同行阿斯特里亚", True),
        ("Veltron recalls server processors over heat fault", False), ("Regulators approve Orbis purchase of Lumen", False))),
    ("Drone strike hits fuel depot near Kesh, two killed", (
        ("凯什附近油库遭无人机袭击，两人死亡", True), ("Drone attack on Kesh airport injures five a day after depot strike", False),
        ("Kesh mayor resigns over budget dispute", False))),
)


QUESTIONS = 3


def _sample_day() -> DigestDocument:
    items = tuple(DigestCluster(
        cluster_key=f"r{index}", title=titles[-1], summary=summary, score=low, importance=low, urgency=3, relevance=3, confidence=0.8, published_at=1,
        regions=("GLOBAL",), topics=("world",), source_ids=publishers, observation_ids=(), links=(), note=DigestNote(original=titles[0]))
        for index, (titles, summary, publishers, low, _, _) in enumerate(_REVIEW) if low >= 4)
    return DigestDocument("trial", 0, 0, 86400, "Asia/Shanghai", "trial", "", "algorithm", items, (), 86400)


def run_trial(transport: ChatTransport, model: str, *, timeout: float = 90) -> dict[str, Any]:
    """Blocking: three questions to one model. Judgement and linking are scored
    against the fixed key; the digest is a sample of its writing to look at."""
    candidates = [JudgeCandidate(f"r{index}", tuple(("12-01 09:00", publishers[number % len(publishers)], title) for number, title in enumerate(titles)),
                                 summary, publishers, len(publishers))
                  for index, (titles, summary, publishers, _, _, _) in enumerate(_REVIEW)]
    questions = [LinkQuestion(f"q{index}", (event,), 1, tuple(
        LinkCandidate(f"q{index}c{number}", (title,), 1, 0.2) for number, (title, _) in enumerate(options)))
        for index, (event, options) in enumerate(_LINK)]
    result: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0}
    before = transport.model_costs(timeout=15).get(model, (0, 0.0))
    started = time.monotonic()
    try:
        answer = transport.chat(model, JUDGE_PROMPT.system_text, build_judge_payload(candidates), max_tokens=ANSWER_TOKENS + 260 * len(candidates), timeout=timeout)
        opinions = parse_judgements(answer.text, candidates)
        result["input_tokens"] += answer.input_tokens or 0
        result["output_tokens"] += answer.output_tokens or 0
        right = 0
        for index, (_, _, _, low, high, interrupt) in enumerate(_REVIEW):
            opinion = opinions.get(f"r{index}")
            right += opinion is not None and low <= opinion.importance <= high and (interrupt is None or opinion.interrupt is interrupt)
        result.update(review_right=right, review_total=len(_REVIEW))
        answer = transport.chat(model, LINK_PROMPT, build_link_payload(questions), max_tokens=ANSWER_TOKENS + 60 * len(questions), timeout=timeout)
        links = parse_links(answer.text, questions)
        result["input_tokens"] += answer.input_tokens or 0
        result["output_tokens"] += answer.output_tokens or 0
        result.update(link_total=sum(len(options) for _, options in _LINK), link_right=sum(
            (f"q{index}c{number}" in links[f"q{index}"].same) is same
            for index, (_, options) in enumerate(_LINK) if f"q{index}" in links for number, (_, same) in enumerate(options)))
        day = _sample_day()
        answer = transport.chat(model, OVERVIEW_PROMPT.system_text, overview_payload(day), max_tokens=6000, timeout=timeout)
        result["input_tokens"] += answer.input_tokens or 0
        result["output_tokens"] += answer.output_tokens or 0
        result["digest_sample"] = parse_overview(answer.text, len(day.items))
    except ModelError as exc:
        result.update(error_kind=exc.kind, error=str(exc)[:300])
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    if "error_kind" not in result:
        cost = _measured_cost(transport, model, before)
        if cost is not None:
            result["cost_usd"] = cost
    return result


def _measured_cost(transport: ChatTransport, model: str, before: tuple[int, float]) -> float | None:
    """What the gateway billed for the questions. The key is shared, so the
    figure only counts when nobody else used this model in between."""
    for _ in range(4):
        after = transport.model_costs(timeout=15).get(model)
        if after is None or after[0] - before[0] > QUESTIONS:
            return None
        if after[0] - before[0] == QUESTIONS:
            return round(after[1] - before[1], 6)
        time.sleep(2)
    return None
