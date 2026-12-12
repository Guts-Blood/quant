"""Reproduce the review on research@004f2fc with the Python 3.11+ standard library.

Usage: python3 -B -m experiments.six_studies.forecast .
Only reads tracked inputs from the named Git object. No AI forecasts are issued.
Pass --candidates after the path to send the proposed benchmark panel to stdout.
"""

import csv
import hashlib
import io
import json
import math
import subprocess
import sys
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from statistics import mean

REV = "004f2fc511c4686549bbd94e941fb3da935219f0"
BASE = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
PREFIX = "research/hypotheses/daily/"


def git(*argv):
    return subprocess.check_output(["git", "-C", str(BASE), *argv])


def read(file):
    return git("show", f"{REV}:{file}")


def clock(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError("missing timezone")
    return t


def audit():
    report_files = sorted(
        p
        for p in git("ls-tree", "-r", "--name-only", REV, "--", PREFIX)
        .decode()
        .splitlines()
        if p.endswith(".json")
    )
    reports = [json.loads(read(p)) for p in report_files]
    cards, reviews, evidence_rows = {}, [], 0
    for day in reports:
        t, c, s = (clock(day[x]) for x in ("cutoff", "captured_at", "sealed_at"))
        assert t <= c <= s
        for value in day["evidence"].values():
            assert clock(value["public_at"]) <= t
            evidence_rows += 1
        for entry in day["new"] + day["reviews"]:
            assert all(ref in day["evidence"] for ref in entry["refs"])
        for entry in day["new"]:
            assert entry["id"] not in cards
            cards[entry["id"]] = entry
        reviews.extend(day["reviews"])
    probability_keys = {
        "p",
        "probability",
        "p0",
        "p_base",
        "forecast",
        "baseline_probability",
    }
    assert not any(
        probability_keys.intersection(entry) for entry in [*cards.values(), *reviews]
    )
    quotes = reports[-1]["evidence"]
    assert quotes["csi-relative-2026-12-10"]["recent_closes_500_300"]["2026-12-10"] == [
        6561.45,
        4016.95,
    ]
    return {
        "daily_reports": len(reports),
        "unique_case_ids": len(set(cards) | {x["id"] for x in reviews}),
        "new": len(cards),
        "reviews": len(reviews),
        "evidence_rows": evidence_rows,
        "numeric_forecasts": 0,
        "brier": None,
    }


def operating(r):
    return int(Decimal(r["current_cfo"]) > Decimal(r["current_profit"]) > 0)


def smoothed(obs):
    return (1 + sum(obs)) / (2 + len(obs))


def baseline():
    data = read("research/cash-value/filings.csv")
    assert (
        hashlib.sha256(data).hexdigest()
        == json.loads(read("research/cash-value/replay-receipt.json"))["filings_sha256"]
    )
    f = {}
    for row in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))):
        if row["reliable"] != "True":
            continue
        year = int(row["fiscal_year"])
        code = row["code"]
        assert (code, year) not in f
        assert row["available_at"][:10] <= row["date"] <= f"{year + 1}-12-31"
        f[code, year] = operating(row)
    trans = [
        (yr, code, f[code, yr - 1], y)
        for (code, yr), y in f.items()
        if (code, yr - 1) in f
    ]
    if "--candidates" in sys.argv[2:]:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(
            [
                "code",
                "previous_fiscal_year",
                "previous_event",
                "target_fiscal_year",
                "proposed_baseline",
                "issuance_status",
            ]
        )
        for (code, yr), state in sorted(f.items()):
            if yr == 2025:
                rate = smoothed([y for _, _, x, y in trans if x == state])
                writer.writerow([code, yr, state, 2026, rate, "draft_unsealed"])
        return None
    losses = []
    runs = {}
    for t in range(2022, 2026):
        train = [(x, y) for yr, _, x, y in trans if yr < t]
        test = [(x, y) for yr, _, x, y in trans if yr == t]
        p_pool = smoothed([y for _, y in train])
        p_cond = [smoothed([y for x, y in train if x == i]) for i in [0, 1]]
        pairs = [((p_pool - y) ** 2, (p_cond[x] - y) ** 2) for x, y in test]
        losses.extend(pairs)
        runs[t] = {
            "training": len(train),
            "paired": len(test),
            "pooled_brier": mean(a for a, b in pairs),
            "conditional_brier": mean(b for a, b in pairs),
        }
    return {
        "paired_years": len(trans),
        "count_transition": dict(Counter(f"{x}->{y}" for _, _, x, y in trans)),
        "labelled": len(losses),
        "unique_test_firms": len({code for yr, code, _, _ in trans if yr >= 2022}),
        "pooled_brier": mean(a for a, b in losses),
        "conditional_brier": mean(b for a, b in losses),
        "annual": runs,
        "proposed_2026_base_if_prev_0_then_1": [
            smoothed([y for _, _, x, y in trans if x == i]) for i in [0, 1]
        ],
        "proposed_2026_counts_by_prev": dict(
            Counter(y for (_, yr), y in f.items() if yr == 2025)
        ),
    }


def synthetic():
    # Narrow scoring contract demonstration. Dates and probabilities here are invented.
    def score(predictions, outcome, condition, lock, public):
        if condition is not True or outcome is None:
            return None
        if outcome not in (0, 1) or not predictions:
            raise ValueError
        previous = None
        for p, baseline, evidence, capture, seal in predictions:
            if not all(
                type(x) in (float, int) and math.isfinite(x) and 0 <= x <= 1
                for x in (p, baseline)
            ):
                raise ValueError
            if (
                not clock(evidence)
                <= clock(capture)
                <= clock(seal)
                < min(clock(lock), clock(public))
            ):
                raise ValueError
            if previous is not None and clock(seal) <= previous:
                raise ValueError
            previous = clock(seal)
        p, baseline, *_ = predictions[0]
        return (baseline - outcome) ** 2 - (p - outcome) ** 2

    h = lambda hour: f"2000-12-10T{hour:02d}:00:00+08:00"
    first = (0.8, 0.5, h(1), h(2), h(3))
    update = (0.2, 0.5, h(4), h(5), h(6))
    scenarios = [
        ([first], 1, False, h(7), h(9), None),
        ([first], 1, None, h(7), h(9), None),
        ([first], None, True, h(7), h(9), None),
        ([first, update], 1, True, h(7), h(9), 0.21),
        ([first], 0, True, h(7), h(9), -0.39),
        ([first, update], 1, True, h(6), h(9), "reject"),
        ([first, update], 1, True, h(7), h(5), "reject"),
        ([first, first], 1, True, h(7), h(9), "reject"),
        ([(0.8, 0.5, h(4), h(2), h(3))], 1, True, h(7), h(9), "reject"),
        ([(float("nan"), 0.5, h(1), h(2), h(3))], 1, True, h(7), h(9), "reject"),
        ([(1.1, 0.5, h(1), h(2), h(3))], 1, True, h(7), h(9), "reject"),
    ]
    for *args, expected in scenarios:
        try:
            observed = score(*args)
        except ValueError:
            observed = "reject"
        assert observed == expected or (
            isinstance(observed, float)
            and isinstance(expected, float)
            and math.isclose(observed, expected)
        )
    return {"synthetic_checks_passed": len(scenarios)}


if __name__ == "__main__":
    if "--candidates" in sys.argv[2:]:
        baseline()
        sys.exit(0)
    print(
        json.dumps(
            {
                "revision": REV,
                "published": audit(),
                "historical_benchmark": baseline(),
                "checks": synthetic(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
