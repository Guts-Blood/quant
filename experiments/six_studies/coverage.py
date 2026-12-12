"""Read-only checks on 01's cash items, follow-up coverage, and industry labels."""

import csv
import gzip
import hashlib
import itertools
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

BASE = Path(__file__).resolve().parents[2] / "research"
CASH = BASE / "cash-value"
REVIEW = BASE / "six-studies"


def read(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, mode="rt", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def verify_cash(filings, scores):
    data = read(REVIEW / "01/cash-source.csv")
    sample = {
        s["code"]: s
        for s in scores
        if s["date"] == "2025-05-30"
        and s["industry"] in {"计算机", "公用事业", "有色金属"}
    }
    keys = {(s["code"], int(s["fiscal_year"])) for s in data}
    assert len(keys) == len(data) and keys == {
        (c, y) for c in sample for y in [2024, 2025]
    }
    matched = 0
    eligible = Counter()
    covered = Counter()
    for s in data:
        code = s["code"]
        fiscal = int(s["fiscal_year"])
        match = filings.get((code, fiscal))
        if match:
            assert match["sha256"] == s["sha256"]
            assert Decimal(match["current_cfo"]) == Decimal(s["CFO_CNY"])
            matched += 1
        score = Decimal(sample[code]["cash_quality"])
        assert abs(score - Decimal(s["cash_score_20250530"])) <= Decimal("0.00000051")
        rest = Decimal(s["CFO_CNY"]) - Decimal(s["capex_CNY"])
        assert rest == Decimal(s["CFO_less_capex_CNY"])
        if s["broker_net_test_CNY"]:
            assert rest - Decimal(s["broker_net_test_CNY"]) == Decimal(
                s["CFO_less_capex_less_broker_test_CNY"]
            )
        if score > 0:
            eligible[fiscal] += 1
            covered[fiscal] += int(rest > 0)
    return {
        "firm_years": len(data),
        "original_matches": matched,
        "positive_scores": eligible,
        "positive_remainders": covered,
    }


def coverage(filings):
    last = max(y for _, y in filings)
    groups = {s: Counter() for s in ("met", "other")}
    for (code, year), r in filings.items():
        if year == last:
            continue
        met = Decimal(r["current_cfo"]) > Decimal(r["current_profit"]) > 0
        block = groups["met" if met else "other"]
        block["starting"] += 1
        block["observable_next"] += int((code, year + 1) in filings)
    return groups


def industry(scores):
    days = sorted(
        {r["date"] for r in read(CASH / "nav.csv.gz") if r["era"] == "quarterly"}
    )
    following = dict(itertools.pairwise(days))
    actual = {(following[s["date"]], s["code"]): s["industry"] for s in scores}
    fixed = {r["code"]: r["industry"] for r in read(CASH / "stock-pnl.csv")}
    first = {}
    for item in sorted(scores, key=lambda row: row["date"]):
        first.setdefault(item["code"], item["industry"])
    assert all(first[c] == label for c, label in fixed.items())
    changes = {
        (d, c) for (d, c), sector in actual.items() if c in fixed and fixed[c] != sector
    }
    seats = [
        (r["entry"], r["code"])
        for r in read(CASH / "selections.csv")
        if r["schedule"] == "quarterly" and r["arm"] == "blend"
    ]
    assert all(key in actual and key[1] in fixed for key in seats)
    mismatch = [code for day, code in seats if (day, code) in changes]
    return {
        "scored_rows": len(scores),
        "rows_with_pnl_label": sum(c in fixed for d, c in actual),
        "different_rows": len(changes),
        "affected_companies": len({c for d, c in changes}),
        "blend_picks": len(seats),
        "affected_blend_picks": len(mismatch),
        "affected_blend_codes": sorted(set(mismatch)),
    }


if __name__ == "__main__":
    expected = json.loads((CASH / "replay-receipt.json").read_bytes())
    assert (
        hashlib.sha256((CASH / "filings.csv").read_bytes()).hexdigest()
        == expected["filings_sha256"]
    )
    pool = [r for r in read(CASH / "filings.csv") if r["reliable"] == "True"]
    data = {(r["code"], int(r["fiscal_year"])): r for r in pool}
    assert len(data) == len(pool)
    scores = read(CASH / "scores.csv")
    print(
        json.dumps(
            {
                "cash": verify_cash(data, scores),
                "followup": coverage(data),
                "industry": industry(scores),
            },
            indent=2,
        )
    )
