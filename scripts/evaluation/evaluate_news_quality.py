#!/usr/bin/env python3
"""Score recorded or replayed behaviour against human labels.

The same measurements run on a production snapshot (schema 29, what readers
really received) and on a replay database (current code), so a change is judged
by numbers instead of impressions. Label files hold observation IDs and grades
only; no publisher text is stored in the repository.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from argus.news_assessment import ReportSignal, event_salience  # noqa: E402
from argus.news_evaluation import DayLabels, DayMetrics, DayOutput, average, evaluate_day  # noqa: E402

COLUMNS = ("auc_major", "auc_worthy", "rank_ndcg30", "cluster_precision", "cluster_recall", "cluster_f1", "digest_items",
           "digest_ndcg", "digest_worthy", "digest_major", "digest_major_recall", "pushes", "push_precision", "push_top_recall",
           "gate_recall", "night_pushes", "repeats")


def window(day: str) -> tuple[int, int]:
    end = int(datetime.fromisoformat(f"{day}T12:00:00+00:00").timestamp())
    return end - 86400, end


def load_labels(directory: Path, day: str) -> list[DayLabels]:
    result = []
    for path in sorted(directory.glob(f"*/{day}.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        result.append(DayLabels({int(key): float(value) for key, value in data["grades"].items()},
                                {int(key): str(value) for key, value in data["events"].items()}))
    return result


def day_output(connection: sqlite3.Connection, day: str, *, legacy: bool) -> DayOutput:
    since, until = window(day)
    clusters: dict[int, str] = {}
    scores: dict[int, float] = {}
    if legacy:
        for row in connection.execute(
                "SELECT r.observation_id,r.event_id,o.importance*.35+o.urgency*.15+o.relevance*.25+o.confidence*.5"
                "+(o.source_tier='primary')*.35 FROM event_reports r JOIN observations o ON o.id=r.observation_id "
                "WHERE o.published_at>=? AND o.published_at<?", (since, until)):
            clusters[int(row[0])], scores[int(row[0])] = str(row[1]), float(row[2])
    else:
        members: dict[str, list[tuple[int, ReportSignal]]] = {}
        for row in connection.execute(
                "SELECT r.observation_id,r.event_id,o.salience,o.publisher,o.published_at,json_extract(o.assessment_json,'$.kind'),"
                "o.source_tier,o.title FROM event_reports r JOIN observations o ON o.id=r.observation_id "
                "WHERE o.published_at>=? AND o.published_at<?", (since, until)):
            members.setdefault(str(row[1]), []).append(
                (int(row[0]), ReportSignal(float(row[2] or 0), str(row[3]), int(row[4]), str(row[5] or "event"), str(row[6]), str(row[7]))))
        for key, reports in members.items():
            salience, _ = event_salience([signal for _, signal in reports])
            for identifier, signal in reports:
                clusters[identifier] = key
                scores[identifier] = salience + signal.salience * 0.001
    digest = [json.loads(row[0]) for row in connection.execute(
        "SELECT i.observation_ids_json FROM digest_items i JOIN digests d ON d.id=i.digest_id "
        "WHERE d.digest_key=? AND d.status='published' ORDER BY i.position", (f"daily:{day}",))]
    pushes = [int(row[0]) for row in connection.execute(
        "SELECT observation_id FROM alerts WHERE created_at>=? AND created_at<? AND notification_category='news' "
        "AND observation_id IS NOT NULL AND rule_id NOT LIKE 'tibo%' AND rule_id NOT LIKE 'host%' ORDER BY id", (since, until))]
    told_events = {str(row[0]) for row in connection.execute(
        "SELECT DISTINCT r.event_id FROM alerts a JOIN event_reports r ON r.observation_id=a.observation_id "
        "WHERE a.created_at>=? AND a.created_at<? AND a.notification_category='news' AND a.rule_id NOT LIKE 'tibo%' "
        "AND a.rule_id NOT LIKE 'host%'", (since - 36 * 3600, until))}
    told = frozenset(identifier for identifier, event in clusters.items() if event in told_events)
    if legacy:
        return DayOutput(scores, clusters, digest, pushes, told)
    # What a review could see: judged events, and those strong enough to be asked about.
    seen = {str(row[0]) for row in connection.execute(
        "SELECT event_id FROM event_judgements UNION SELECT r.event_id FROM event_reports r JOIN observations o ON o.id=r.observation_id WHERE o.salience>=35")}
    rows = connection.execute(
        "SELECT created_at,incident_key,title FROM alerts WHERE created_at>=? AND created_at<? AND rule_id='attention.event'", (since, until)).fetchall()
    earlier = {str(row[0]) for row in connection.execute(
        "SELECT incident_key FROM alerts WHERE rule_id='attention.event' AND created_at<? AND created_at>=?", (since, since - 72 * 3600))}
    repeats, known = 0, set(earlier)
    for _, key, title in rows:
        repeats += key in known and not str(title).startswith("续报")
        known.add(key)
    night = sum(((int(row[0]) + 8 * 3600) % 86400) // 3600 in {23, 0, 1, 2, 3, 4, 5, 6} for row in rows)
    return DayOutput(scores, clusters, digest, pushes, told, frozenset(i for i, event in clusters.items() if event in seen), night, repeats)


def evaluate(database: Path, labels: Path, days: list[str], *, universe: Path) -> list[DayMetrics]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    legacy = int(connection.execute("PRAGMA user_version").fetchone()[0]) < 30
    items = json.loads(universe.read_text(encoding="utf-8"))
    return [evaluate_day(day, [int(item) for item in items[day]], load_labels(labels, day),
                         day_output(connection, day, legacy=legacy)) for day in days]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True, help="directory with <annotator>/<day>.json and universe.json")
    parser.add_argument("--days", nargs="*")
    args = parser.parse_args()
    universe = args.labels / "universe.json"
    days = args.days or sorted({path.stem for path in args.labels.glob("*/*.json")})
    results = evaluate(args.database, args.labels, days, universe=universe)
    print(f"{'day':12}" + "".join(f"{name[:18]:>19}" for name in COLUMNS))
    for day in results:
        print(f"{day.day:12}" + "".join(f"{day.values.get(name, float('nan')):19.3f}" for name in COLUMNS))
    mean = average(results)
    print(f"{'average':12}" + "".join(f"{mean.get(name, float('nan')):19.3f}" for name in COLUMNS))


if __name__ == "__main__":
    main()
