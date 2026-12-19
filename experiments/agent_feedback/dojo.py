"""Read Forecast-Dojo's public site checkout offline. No code from it is executed."""

from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re

SITE = "a3eb08e9e08434b58b7302b2726df1e9d6691cc6"
BY_DATE = re.compile(r" by ([A-Z][a-z]+) (\d{1,2})(?:, (\d{4}))?\?$")
MONTHS = "January February March April May June July August September October November December".split()


def probe(questions):
    """Exploratory, all domains. Date-level rows count correlated repeats."""
    events = Counter()
    steps = Counter()
    ids = []
    for q in questions:
        if q["beliefKind"] != "binary":
            continue
        match = BY_DATE.search(q["title"])
        if not match or match[1] not in MONTHS:
            continue
        year = int(match[3] or q["firstForecastDate"][:4])
        deadline = date(year, MONTHS.index(match[1]) + 1, int(match[2]))
        # Interpret a title with no year as the next occurrence of that date.
        if not match[3] and deadline < date.fromisoformat(q["firstForecastDate"]):
            deadline = deadline.replace(year=year + 1)
        early = date.fromisoformat(q["closeDate"]) < deadline
        key = ("early_" if early else "other_") + q["resolvedLabel"]
        events[key] += 1
        steps[key] += len(q["forecastDates"])
        ids.append(q["id"])
    return {
        "event_counts": dict(events), "step_counts": dict(steps), "ids": sorted(ids),
        "date_correct": events["early_YES"] + events["other_NO"],
        "always_no_correct": events["early_NO"] + events["other_NO"],
    }


def run(site):
    directory = Path(site) / "public" / "data"
    files = sorted((directory / "questions").glob("chunk-*.json"))
    summary = directory / "analysis-summary.json"
    hashes = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in [*files, summary]}
    events = [q for f in files for q in json.loads(f.read_text(encoding="utf-8"))]
    if len(events) != 1568 or len({q["id"] for q in events}) != len(events):
        raise ValueError("Unexpected Forecast-Dojo event set")
    seen = [q for q in events if q["split"] == "eval"]
    finance = [q for q in seen if q["domain"] == "finance"]
    runs = json.loads(summary.read_text(encoding="utf-8"))["runs"]
    scores = [d["infoAlpha"] for r in runs for d in r["byDomain"] if d["key"] == "finance"]
    return {
        "site_commit_expected": SITE,
        "sha256": hashes,
        "eval_events": len(seen),
        "eval_binary_events": sum(q["beliefKind"] == "binary" for q in seen),
        "eval_steps": sum(len(q["forecastDates"]) for q in seen),
        "primary_finance": {
            "events": len(finance),
            "quarterly_earnings": sum("beat quarterly earnings?" in q["title"] for q in finance),
            "steps": sum(len(q["forecastDates"]) for q in finance),
            "configurations": len(scores),
            "positive_info_alpha": sorted(s for s in scores if s > 0),
        },
        "all_domains_by_date": probe(seen),
        "train_by_date": probe([q for q in events if q["split"] == "train"])["event_counts"],
    }
