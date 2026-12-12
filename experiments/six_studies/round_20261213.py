"""Replay the December 13 follow-up from published extracts. No forecasts or trading."""

import csv
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from statistics import mean

RESEARCH = Path(__file__).resolve().parents[2] / "research"
ROUND = RESEARCH / "rounds/2026-12-13"


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def event(row):
    return int(Decimal(row["current_cfo"]) > Decimal(row["current_profit"]) > 0)


def probability(pairs, state=None):
    values = [y for _, x, y in pairs if state is None or x == state]
    return (sum(values) + 1) / (len(values) + 2)


def audit(starts, outcomes):
    pairs = [(k[1], x, outcomes[k]) for k, x in starts.items() if k in outcomes]
    groups = {}
    for g in [0, 1]:
        full = sum(v == g for v in starts.values())
        known = [y for _, x, y in pairs if x == g]
        groups[str(g)] = {
            "total": full,
            "observed": len(known),
            "hit": sum(known),
            "min_rate": sum(known) / full,
            "max_rate": (sum(known) + full - len(known)) / full,
        }
    by_year = {}
    errors = []
    for yr in range(2022, 2026):
        train = [r for r in pairs if r[0] < yr]
        p = {g: probability(train, g) for g in (None, 0, 1)}
        sample = [(x, y) for year, x, y in pairs if year == yr]
        losses = [((y - p[None]) ** 2, (y - p[x]) ** 2) for x, y in sample]
        by_year[str(yr)] = {
            "paired": len(sample),
            "counts_prev_then_current": dict(Counter(f"{x}{y}" for x, y in sample)),
            "pooled_brier": mean(v[0] for v in losses),
            "conditional_brier": mean(v[1] for v in losses),
        }
        errors.extend(losses)
    return {
        "paired": len(pairs),
        "by_previous_event": groups,
        "lower_difference": groups["1"]["min_rate"] - groups["0"]["max_rate"],
        "upper_difference": groups["1"]["max_rate"] - groups["0"]["min_rate"],
        "yearly": by_year,
        "scored": len(errors),
        "pooled_brier": mean(v[0] for v in errors),
        "conditional_brier": mean(v[1] for v in errors),
    }


def meters():
    rows = records(ROUND / "meter.csv")
    keyed = {(r["code"], int(r["year"]), int(r["batch"]), r["stage"]): r for r in rows}
    assert len(rows) == len(keyed)
    candidate = keyed["300360", 2026, 2, "candidate"]
    confirmed = keyed["300360", 2026, 2, "award"]
    for field in ("total_wan", "a_count", "a_wan", "b_count", "b_wan"):
        assert candidate[field] == confirmed[field]
    out = {}
    for code, year, stage in [("603556", 2025, "candidate"), ("300360", 2026, "award")]:
        for batch in (1, 2):
            old = keyed[code, year - 1, batch, stage]
            new = keyed[code, year, batch, stage]
            item = {
                "total_change": float(new["total_wan"]) / float(old["total_wan"]) - 1,
                "fixed_price_change": None,
            }
            if new["a_count"] and new["b_count"]:
                base = sum(Decimal(old[t + "_wan"]) for t in "ab")
                constant = sum(
                    Decimal(new[t + "_wan"])
                    * Decimal(old[t + "_count"])
                    / Decimal(new[t + "_count"])
                    for t in "ab"
                )
                item["fixed_price_change"] = float(constant / base - 1)
            out[f"{code}-{year}-{batch}"] = item
    return out


def run():
    rows = records(RESEARCH / "cash-value/filings.csv")
    raw = {(r["code"], int(r["fiscal_year"])): r for r in rows}
    assert len(raw) == len(rows)
    original = {k: event(r) for k, r in raw.items() if r["reliable"] == "True"}
    # Added outcome rows never become new starting observations.
    starts = {(c, y + 1): v for (c, y), v in original.items() if 2020 <= y <= 2024}
    extra = records(ROUND / "followup.csv")
    added = {(r["code"], int(r["year"])): event(r) for r in extra}
    assert len(extra) == len(added) and added.keys() <= starts.keys() - original.keys()
    all_outcomes = original | added
    candidates = records(RESEARCH / "six-studies/06/candidates.csv")
    q3 = records(ROUND / "q3-index.csv")
    codes = {r["code"] for r in candidates}
    assert len(q3) == len(codes) == len(candidates) and codes == {r["code"] for r in q3}
    assert codes == {c for c, y in original if y == 2025}
    train = [(k[1], v, original[k]) for k, v in starts.items() if k in original]
    for r in candidates:
        state = original[r["code"], 2025]
        assert int(r["previous_event"]) == state
        assert abs(probability(train, state) - float(r["proposed_baseline"])) < 1e-12
        assert r["issuance_status"] == "draft_unsealed"

    def status(k):
        return raw[k]["status"] if k in raw else "not_in_panel"

    return {
        "original": audit(starts, original),
        "supplemented": audit(starts, all_outcomes),
        "unmatched_before": dict(Counter(map(status, starts.keys() - original.keys()))),
        "unmatched_after": dict(
            Counter(map(status, starts.keys() - all_outcomes.keys()))
        ),
        "candidates": {
            "q3_units": dict(Counter(r["unit"] for r in q3)),
            "fy2024_in_original_panel": dict(
                Counter(status((c, 2024)) for c in sorted(codes))
            ),
        },
        "meters": meters(),
    }


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2, sort_keys=True))
