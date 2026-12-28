#!/usr/bin/env python3
"""Replay past evenings with the released weather rules and score them against an airport.

``download`` stores what ten models said one to three days ahead (Open-Meteo
Previous Runs API) and the half-hourly airport reports (Iowa State archive).
``score`` rebuilds each evening from data available at 20:30, runs the released
combination and rules, and compares tomorrow with what the airport reported.
A day runs from six to six, as in the product.
Everything stays in the given directory; no production data is read.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from multiprocessing import Pool
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from argus.open_meteo import MODELS  # noqa: E402
from argus.weather import WeatherAlertSettings  # noqa: E402
from argus.weather_blend import ForecastMember, MemberHour, blend, daily_extremes, weather_date  # noqa: E402
from argus.weather_rules import find_hazards  # noqa: E402

DAY, HOUR = 86400, 3600
VARIABLES = ("temperature_2m", "precipitation", "wind_gusts_10m")
LEADS = ("", "_previous_day1", "_previous_day2", "_previous_day3")
WET = re.compile(r"RA|SN|DZ|GS|GR|PL|SG|UP")
Forecasts = dict[str, list[dict[int, tuple[Any, ...]]]]
STATE: dict[str, Any] = {}


def fetch(url: str) -> bytes:
    for attempt in range(6):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "EyeOfSauron evaluation"})
            with urllib.request.urlopen(request, timeout=170) as response:
                return bytes(response.read())
        except OSError as exc:
            print(f"retry {attempt + 1}: {exc}", flush=True)
            time.sleep(45)
    raise SystemExit("the archive did not answer")


def download(directory: Path, latitude: float, longitude: float, airport: str, start: date, end: date) -> None:
    """One request at a time: the archive limits parallel ones, and production shares the address."""
    directory.mkdir(parents=True, exist_ok=True)
    for model in MODELS:
        first = start
        while first <= end:
            last = min(first + timedelta(91), end)
            path = directory / f"forecast.{model}.{first}.json"
            if not path.exists():
                query = urllib.parse.urlencode({
                    "latitude": latitude, "longitude": longitude, "timezone": "UTC", "start_date": first, "end_date": last,
                    "models": model, "hourly": ",".join(name + lead for name in VARIABLES for lead in LEADS)})
                path.write_bytes(fetch(f"https://previous-runs-api.open-meteo.com/v1/forecast?{query}"))
                print(path.name, flush=True)
            first = last + timedelta(1)
    for year in range(start.year, end.year + 1):
        query = urllib.parse.urlencode([("station", airport), *(("data", name) for name in ("tmpc", "sknt", "gust", "wxcodes")),
                                        ("year1", year), ("month1", 1), ("day1", 1), ("year2", year + 1), ("month2", 1), ("day2", 1),
                                        ("tz", "UTC"), ("format", "onlycomma"), ("missing", "M"), ("trace", "T"), ("report_type", 3), ("report_type", 4)])
        (directory / f"airport.{year}.csv").write_bytes(fetch(f"https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?{query}"))


def load(directory: Path) -> tuple[Forecasts, dict[int, dict[str, Any]]]:
    forecasts: Forecasts = {}
    for path in sorted(directory.glob("forecast.*.json")):
        hourly = json.loads(path.read_text())["hourly"]
        times = [int(datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()) for value in hourly["time"]]
        tables = forecasts.setdefault(path.name.split(".")[1], [{} for _ in LEADS])
        for table, lead in zip(tables, LEADS):
            columns = [hourly.get(name + lead) or [None] * len(times) for name in VARIABLES]
            table.update({at: row for at, *row in zip(times, *columns) if row[0] is not None or row[1] is not None})  # type: ignore[misc]
    reports: dict[int, dict[str, Any]] = {}

    def number(value: str) -> float | None:
        return None if value in ("M", "") else float(value)
    for path in sorted(directory.glob("airport.*.csv")):
        for row in csv.DictReader(path.read_text().splitlines()):
            at = int(datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC).timestamp())
            speed = max(number(row["sknt"]) or 0.0, number(row["gust"]) or 0.0) * 1.852
            words = [word for word in row["wxcodes"].split() if not word.startswith(("VC", "M"))]
            reports[at] = {"temperature": number(row["tmpc"]), "gust": speed, "wet": any(WET.search(word) for word in words),
                           "snow": any("SN" in word for word in words)}
    return forecasts, reports


def evening(day: date) -> tuple[date, Any, list[Any]] | None:
    forecasts, reports, zone = STATE["forecasts"], STATE["reports"], STATE["zone"]
    midnight = int(datetime(day.year, day.month, day.day, tzinfo=zone).timestamp())
    now = midnight + 20 * HOUR + 1800
    members = []
    for name, tables in forecasts.items():
        hours = []
        for at in range(midnight - 30 * DAY, midnight + 4 * DAY, HOUR):
            table = tables[0 if at <= now else max(1, (at - midnight) // DAY)]
            row, following = table.get(at), table.get(at + HOUR)
            if row is not None and following is not None:
                hours.append(MemberHour(at, row[0], following[1], following[2]))
        if sum(hour.at > now for hour in hours) > 48:
            members.append(ForecastMember(name, tuple(hours)))
    if len(members) < 3:
        return None
    seen = {at: reports[at]["temperature"] for at in range(midnight - 30 * DAY, now, HOUR)
            if at in reports and reports[at]["temperature"] is not None}
    combined = blend(members, seen, zone=zone, now=now, current=seen.get(now // HOUR * HOUR))
    past = {key.isoformat(): value for key, value in daily_extremes(seen.items(), zone).items() if key < day}
    tomorrow = (day + timedelta(1)).isoformat()
    hazards = [hazard for hazard in find_hazards(combined.days, past, WeatherAlertSettings(), zone, day) if hazard.date == tomorrow]
    return day + timedelta(1), next((item for item in combined.days if item.date == tomorrow), None), hazards


def score(directory: Path, zone: ZoneInfo, start: date, end: date) -> None:
    forecasts, reports = load(directory)
    STATE.update(forecasts=forecasts, reports=reports, zone=zone)
    with Pool(3) as pool:
        evenings = [item for item in pool.map(evening, [start + timedelta(index) for index in range((end - start).days)], chunksize=20) if item]
    measured = daily_extremes(((at, row["temperature"]) for at, row in reports.items()
                               if at % HOUR == 0 and row["temperature"] is not None), zone)
    by_day: dict[date, list[dict[str, Any]]] = {}
    for at, row in reports.items():
        by_day.setdefault(weather_date(at, zone), []).append(row)

    def drop(day: date) -> float | None:
        before = day - timedelta(1)
        return None if day not in measured or before not in measured else max(
            measured[before][side] - measured[day][side] for side in (0, 1))

    def line(name: str, kinds: tuple[str, ...], happened: Callable[[date], bool | None], level: int = 1) -> None:
        pairs = [(any(hazard.kind in kinds and hazard.level >= level for hazard in hazards), truth)
                 for day, _, hazards in evenings if (truth := happened(day)) is not None]
        hit = sum(said and truth for said, truth in pairs)
        said, events = sum(said for said, _ in pairs), sum(truth for _, truth in pairs)
        print(f"{name:28s} happened {events:4d}  announced {hit / max(1, events):4.0%}  of {said:4d} messages wrong {1 - hit / max(1, said):4.0%}")

    errors = [(abs(outlook.low - measured[day][0]), abs(outlook.high - measured[day][1]))
              for day, outlook, _ in evenings if outlook is not None and day in measured]
    print(f"{len(evenings)} evenings, {len(forecasts)} models")
    print(f"day-ahead error: low {sum(a for a, _ in errors) / len(errors):.2f} C, high {sum(b for _, b in errors) / len(errors):.2f} C")
    full = {day: rows for day, rows in by_day.items() if len(rows) >= 40}
    line("rain or snow", ("rain", "snow"), lambda day: sum(row["wet"] for row in full[day]) >= 2 if day in full else None)
    line("snow", ("snow",), lambda day: sum(row["snow"] for row in full[day]) >= 2 if day in full else None)
    for limit in (6, 8):
        line(f"colder by {limit} C or more", ("cold",), lambda day, limit=limit: None if (value := drop(day)) is None else value >= limit)  # type: ignore[misc]
    for limit in (50, 62):
        line(f"gusts of {limit} km/h or more", ("wind",), lambda day, limit=limit: max(row["gust"] for row in full[day]) >= limit if day in full else None)  # type: ignore[misc]
    line("35 C or more", ("heat",), lambda day: measured[day][1] >= 35 if day in measured else None)
    print(f"evenings with a message: {sum(any(hazard.level >= 1 for hazard in hazards) for _, _, hazards in evenings) / len(evenings):.0%}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("download", "score"))
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 12, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 12, 26))
    parser.add_argument("--latitude", type=float, default=40.08)
    parser.add_argument("--longitude", type=float, default=116.58)
    parser.add_argument("--airport", default="ZBAA")
    parser.add_argument("--timezone", type=ZoneInfo, default=ZoneInfo("Asia/Shanghai"))
    args = parser.parse_args()
    if args.action == "download":
        download(args.directory, args.latitude, args.longitude, args.airport, args.start, args.end)
    else:
        score(args.directory, args.timezone, args.start + timedelta(31), args.end)


if __name__ == "__main__":
    main()
