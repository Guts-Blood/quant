"""Replay CF-001 outcome lookups with frozen, pre-supplement forecasts."""

import json
from statistics import fmean

import numpy as np

from experiments.six_studies.round_20261213 import RESEARCH, event, probability, records

YEARS = range(2022, 2026)
THRESHOLDS = (0, 0.005, 0.01, 0.02)
SEED = 20261219
PERMUTATIONS = 10_000


def freeze(original):
    """Only original, consecutive pairs ending before the forecast year can train."""
    starts = {(code, y + 1): x for (code, y), x in original.items() if 2020 <= y <= 2024}
    pairs = [(k[1], x, original[k]) for k, x in starts.items() if k in original]
    rates = {}
    forecasts = {}
    for year in YEARS:
        train = [row for row in pairs if row[0] < year]
        pooled = probability(train)
        conditional = [probability(train, x) for x in (0, 1)]
        rates[str(year)] = {"train": len(train), "pooled": pooled, "conditional": conditional}
        for k, x in starts.items():
            if k[1] == year:
                forecasts[k] = (pooled, conditional[x])
    return rates, forecasts


def advantage(pooled, conditional, outcome):
    return (pooled - outcome) ** 2 - (conditional - outcome) ** 2


def scores(forecasts, outcomes):
    pairs = [(p, q, outcomes[k]) for k, (p, q) in forecasts.items() if k in outcomes]
    pooled = fmean((p - y) ** 2 for p, _, y in pairs)
    conditional = fmean((q - y) ** 2 for _, q, y in pairs)
    return {
        "paired": len(pairs),
        "pooled": pooled,
        "conditional": conditional,
        "difference": pooled - conditional,
    }


def query_orders(width, parser):
    """Every policy gets the same random tie-breaks. No recovered label is an input."""
    rng = np.random.default_rng(SEED)
    shuffle = np.argsort(rng.random((PERMUTATIONS, len(width))), axis=1)
    priorities = {"width": width, "random": None, "parser_first": parser, "smallest": -width}
    for name, priority in priorities.items():
        if priority is None:
            yield name, shuffle
        else:
            ranks = np.argsort(-priority[shuffle], axis=1, kind="stable")
            yield name, np.take_along_axis(shuffle, ranks, axis=1)


def decision(bounds, target):
    lo, hi = bounds
    return "above" if lo > target else "below" if hi < target else "unresolved"


def replay(forecasts, original, recovered, panel):
    pending = sorted(forecasts.keys() - original.keys())
    n = len(forecasts)
    known = sum(advantage(*forecasts[k], original[k]) for k in forecasts if k in original)
    endpoints = np.array([[advantage(*forecasts[k], y) for y in (0, 1)] for k in pending])
    lo, hi = endpoints.min(axis=1), endpoints.max(axis=1)
    initial = [(known + float(side.sum())) / n for side in (lo, hi)]
    # A standalone statement costs one lookup but leaves both endpoints unchanged.
    final_lo, final_hi = lo.copy(), hi.copy()
    for i, k in enumerate(pending):
        if k in recovered:
            final_lo[i] = final_hi[i] = endpoints[i, recovered[k]]
    final = [(known + float(side.sum())) / n for side in (final_lo, final_hi)]
    gain, drop = final_lo - lo, hi - final_hi
    parser = np.array([int(k in panel) for k in pending])
    results = {str(t): {"decision": decision(final, t)} for t in THRESHOLDS}
    width_stops = {}
    for policy, order in query_orders(hi - lo, parser):
        lower = initial[0] + np.cumsum(gain[order], axis=1) / n
        upper = initial[1] - np.cumsum(drop[order], axis=1) / n
        costs = np.cumsum(1 + 4 * parser[order], axis=1)
        for t in THRESHOLDS:
            entry = results[str(t)]
            crossed = (lower > t) | (upper < t)
            if not crossed[:, -1].any():
                entry[policy] = None
                continue
            if not crossed[:, -1].all():
                raise ValueError("Final decision depends on query order")
            stops = crossed.argmax(axis=1) + 1
            if policy == "width":
                width_stops[t] = stops
            if policy == "random":
                entry["width_faster"] = float((width_stops[t] < stops).mean())
            entry[policy] = {
                "mean": float(stops.mean()),
                "q05_q50_q95": np.quantile(stops, [0.05, 0.5, 0.95]).tolist(),
                "by_80": float((stops <= 80).mean()),
                "mean_cost_parser_5x": float(costs[np.arange(len(stops)), stops - 1].mean()),
            }
    return {
        "n": n, "pending": len(pending), "initial": initial, "final": final,
        "scores": {
            "original": scores(forecasts, original),
            "recovered": scores(forecasts, recovered),
            "all": scores(forecasts, original | recovered),
        },
        "thresholds": results,
    }


def run():
    rows = records(RESEARCH / "cash-value/filings.csv")
    panel = {(r["code"], int(r["fiscal_year"])): r for r in rows}
    original = {k: event(r) for k, r in panel.items() if r["reliable"] == "True"}
    rates, forecasts = freeze(original)
    daily = json.loads((RESEARCH / "hypotheses/daily/2026-12-18.json").read_bytes())
    (review,) = [r for r in daily["reviews"] if r["id"] == "CF-AFTERCAPEX-20261214"]
    missing = review["audit"]["missing"]
    answers = {}
    for code, year, _, _, previous, outcome, *_ in missing:
        if previous != original[code, year - 1] or outcome not in (0, 1, None):
            raise ValueError(f"Invalid audit row for {code}/{year}")
        answers[code, year] = outcome
    expected = {(c, y + 1) for c, y in original if 2020 <= y <= 2024} - original.keys()
    if len(panel) != len(rows) or len(answers) != len(missing) or answers.keys() != expected:
        raise ValueError("Duplicate or mismatched filing and audit cohorts")
    recovered = {k: y for k, y in answers.items() if y is not None}
    # Year deletion changes the scoring set only. Never refit the forecasts.
    return {
        "seed": SEED,
        "permutations": PERMUTATIONS,
        "probabilities": rates,
        "full": replay(forecasts, original, recovered, panel),
        "leave_one_year_out": {
            str(y): replay({k: p for k, p in forecasts.items() if k[1] != y},
                           original, recovered, panel)
            for y in YEARS
        },
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, allow_nan=False))
