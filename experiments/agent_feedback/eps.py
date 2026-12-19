"""Check EPSBench public CSVs without executing upstream code or loading IBES."""

import csv
from collections import defaultdict
from pathlib import Path
from statistics import median


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _key(row):
    return f"{row['ticker']}/{row['fiscal_quarter']}"


def run(root: Path) -> dict:
    data = root / "data"
    instances = _read(data / "instances.csv")
    prices = {_key(r): r for r in _read(data / "prices.csv")}
    truth = {_key(r): r for r in _read(data / "ground_truth.csv")}
    actual = {k: float(r["eps_gaap_diluted"]) for k, r in truth.items()}
    verification = _read(root / "stage_1_schema_building/schema_verification_149.csv")
    late = [_key(r) for r in instances if prices[_key(r)]["price_date"] > r["cutoff"]]

    full = defaultdict(list)
    news = defaultdict(list)
    covered = checked = 0
    mismatches = []
    flagged = set(late)
    scores = _read(data / "scores.csv")
    for r in scores:
        if not r["eps_pred"]:
            continue
        k = _key(r)
        y = actual[k]
        pde = abs(float(r["eps_pred"]) - y) / float(prices[k]["close_price"])
        checked += 1
        if abs(pde - float(r["pde"])) > 1e-8:
            flagged.add(k)
            mismatches.append(f"{k}/{r['config']}/{r['run']}")
        if r["config"] == "gpt-5.5__opencode__default__full":
            full[k].append(pde)
            covered += float(r["eps_p10"]) <= y <= float(r["eps_p90"])
        elif r["config"] == "gpt-5.5__opencode__default__news_only":
            news[k].append(pde)

    keys = {_key(r) for r in instances}
    if any(len(arm[k]) != 3 for k in keys for arm in (full, news)):
        raise ValueError("Expected three runs per instance in each GPT-5.5 arm")
    # Post hoc sensitivity only. Keep the complete evaluation above.
    comparisons = {}
    for label, cohort in (("all", keys), ("without_flagged", keys - flagged)):
        arms = {"news_only": {k: median(news[k]) for k in cohort}}
        for field in ("eps_last_quarter", "eps_year_ago"):
            arms[field] = {
                k: abs(float(truth[k][field]) - actual[k]) / float(prices[k]["close_price"])
                for k in cohort
            }
        comparisons[label] = {
            "n": len(cohort),
            "full_median_pde_pct": round(100 * median(median(full[k]) for k in cohort), 8),
            "comparators": {
                name: {
                    "median_pde_pct": round(100 * median(loss.values()), 8),
                    "full_wins": sum(median(full[k]) < loss[k] for k in cohort),
                    "ties": sum(median(full[k]) == loss[k] for k in cohort),
                    "median_delta_pp": round(100 * median(loss[k] - median(full[k]) for k in cohort), 8),
                }
                for name, loss in arms.items()
            },
        }
    return {
        "instances": len(keys),
        "issuers": len({r["ticker"] for r in instances}),
        "historical_within_one_cent": sum(float(r["abs_diff"]) <= .01 for r in verification),
        "late_price_ids": sorted(late),
        "score_rows": len(scores),
        "pde_checked": checked,
        "pde_mismatches": sorted(mismatches),
        "gpt55_opencode_default": {
            "paired": comparisons,
            "full_intervals": sum(map(len, full.values())),
            "full_covered": covered,
        },
    }
