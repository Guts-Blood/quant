"""Build PIT-screened TTM panels and industry-balanced 2x2 attribution tables."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.broad02_pilot import statements


def ttm(points, facts):
    panel = []
    lookup = facts.set_index(["code", "period"])

    def operands(code, period):
        if period.month == 12:
            return [(lookup.loc[(code, period)], 1)]
        prev = period - pd.DateOffset(years=1)
        base = pd.Timestamp(period.year - 1, 12, 31)
        return [
            (lookup.loc[(code, period)], 1),
            (lookup.loc[(code, base)], 1),
            (lookup.loc[(code, prev)], -1),
        ]

    for date, universe in points.loc[~points.annual].groupby("date"):
        known = facts[facts.notice.lt(date)].sort_values(["code", "period"])
        current = known.drop_duplicates("code", keep="last")
        rows = []
        for report in current[current.code.isin(universe.code)].itertuples():
            if (date - report.period).days > 190:
                continue
            try:
                first = operands(report.code, report.period)
                last = operands(report.code, report.period - pd.DateOffset(years=1))
            except KeyError:
                continue
            sides = []
            dates = []
            for source in (first, last):
                rev = sum(row.revenue * sign for row, sign in source)
                profit = sum(row.profit * sign for row, sign in source)
                sides.append(profit / rev if rev > 0 else np.nan)
                dates.extend(
                    max(row.notice, row.updated)
                    if pd.notna(row.notice) and pd.notna(row.updated)
                    else pd.Timestamp.max
                    for row, _ in source
                )
            if not all(np.isfinite(sides)):
                continue
            rows.append(
                {
                    "code": report.code,
                    "margin_delta": sides[0] - sides[1],
                    "strict": max(dates) < date,
                }
            )
        if rows:
            panel.append(universe.merge(pd.DataFrame(rows), on="code"))
    return pd.concat(panel, ignore_index=True)


def summarize(frame, name, midpoint):
    f = frame.merge(midpoint, on=["date", "industry"])
    f["weak"] = f.move.lt(f.mid)
    f["improving"] = f.margin_delta.gt(0)
    f["cell"] = np.where(f.improving, "I", "N") + pd.Series(
        np.where(f.weak, "W", "S"), index=f.index
    )
    output = []
    for horizon in (20, 60):
        ret = f"r{horizon}"
        labeled = f.dropna(subset=[ret]).copy()
        by = labeled.groupby(["date", "industry", "cell"])[ret].agg(["mean", "count"])
        means = (
            by["mean"]
            .unstack("cell")
            .reindex(columns=["IW", "IS", "NW", "NS"])
            .dropna()
        )
        if len(means) == 0:
            continue
        sizes = by["count"].unstack("cell").reindex_like(means)
        for idx, row in means.iterrows():
            out = {
                "sample": name,
                "date": idx[0],
                "industry": idx[1],
                "horizon": horizon,
            }
            out.update(row.to_dict())
            out.update({f"n_{col}": int(n) for col, n in sizes.loc[idx].items()})
            out["improver_reversal"] = row.IW - row.IS
            out["other_reversal"] = row.NW - row.NS
            out["interaction"] = out["improver_reversal"] - out["other_reversal"]
            output.append(out)
    return pd.DataFrame(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("artifacts", type=Path)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    pts = pd.read_pickle(args.work / "prices.pkl")
    facts = statements(args.work / "raw")
    monthly = ttm(pts, facts)
    monthly.to_pickle(args.work / "monthly.pkl")
    midpoint = (
        pts.groupby(["date", "industry"]).move.median().rename("mid").reset_index()
    )
    groups = {
        "vendor_update_date_screen": monthly.loc[monthly.strict],
        "vendor_notice_only_revised_diagnostic": monthly,
    }
    official = args.work / "annual-proof.csv"
    if official.exists():
        selection = pd.read_csv(
            args.work / "annual-selection.csv",
            dtype={"code": str},
            parse_dates=["date"],
        )
        verified = pd.read_csv(official, dtype={"code": str}, parse_dates=["date"])
        ann = selection.merge(
            verified[
                [
                    "date",
                    "code",
                    "verified",
                    "status",
                    "title",
                    "display",
                    "art",
                    "original",
                    "sha256",
                ]
            ],
            on=["date", "code"],
        )
        ann["margin_delta"] = (
            ann.profit / ann.revenue - ann.profit_prev / ann.revenue_prev
        )
        groups["issuer_original_annual"] = ann.loc[ann.verified].copy()
        ann = ann.merge(midpoint, on=["date", "industry"])
        ann["cell"] = np.where(ann.margin_delta.gt(0), "I", "N") + pd.Series(
            np.where(ann.move.lt(ann.mid), "W", "S"), index=ann.index
        )
        ann.loc[~ann.verified, "cell"] = ""
        keep = [
            "date",
            "code",
            "name",
            "year",
            "industry",
            "verified",
            "status",
            "title",
            "display",
            "mid",
            "cell",
            "art",
            "original",
            "sha256",
            "revenue",
            "revenue_prev",
            "profit",
            "profit_prev",
            "margin_delta",
            "move",
            "r20",
            "r60",
        ]
        ann[keep].to_csv(args.artifacts / "02-originals.csv", index=False)
    parts = []
    receipt = {
        "input_fields": ["TOTAL_OPERATE_INCOME", "OPERATE_PROFIT"],
        "version_rule": "max(NOTICE_DATE, UPDATE_DATE) strictly before close-date for every operand; current period selected by notice; financials under 191d old",
        "groups": {},
    }
    for name, data in groups.items():
        detail = summarize(data, name, midpoint)
        if len(detail):
            parts.append(detail)
        record = {
            "scored": len(data),
            "issuers": data.code.nunique(),
            "signals": data.date.nunique(),
            "industries": data.industry.nunique(),
            "eligible_20": int(data.r20.notna().sum()),
            "eligible_60": int(data.r60.notna().sum()),
        }
        if len(detail):
            for h, subset in detail.groupby("horizon"):
                cols = [
                    "IW",
                    "IS",
                    "NW",
                    "NS",
                    "improver_reversal",
                    "other_reversal",
                    "interaction",
                ]
                dates = subset.groupby("date")[cols].mean()
                record[str(h)] = {
                    "dates": len(dates),
                    "matched_sector_dates": len(subset),
                    "matched_stock_dates": int(
                        subset[["n_IW", "n_IS", "n_NW", "n_NS"]].sum().sum()
                    ),
                    "mean_date_balanced": dates.mean().to_dict(),
                    "positive_dates": int((dates.interaction > 0).sum()),
                    "per_year": {
                        str(y): float(s.interaction.mean())
                        for y, s in dates.groupby(dates.index.year)
                    },
                }
        receipt["groups"][name] = record
    partitions = sorted((args.work / "raw").glob("income-*.json"))
    receipt["source_files"] = len(partitions)
    receipt["snapshot_hash"] = hashlib.sha256(
        "".join(hashlib.sha256(p.read_bytes()).hexdigest() for p in partitions).encode()
    ).hexdigest()
    if official.exists():
        receipt["original_status"] = verified.groupby("status").size().to_dict()
    pd.concat(parts, ignore_index=True).to_csv(
        args.artifacts / "02-cells.csv", index=False
    )
    (args.artifacts / "02-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2, default=int) + "\n"
    )
    print(json.dumps(receipt["groups"], ensure_ascii=False, indent=2, default=int))


if __name__ == "__main__":
    main()
