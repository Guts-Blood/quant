"""Test two-year annual cash conversion against current-year-only quality in historical CSI 500 stocks."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment

from .broad03_statements import MARKET, MEMBERS, signal_members
from .tech_sue_data import build_industries

CALIPERS = {"quality": 0.03, "ep": 0.04, "margin": 0.08}
OUTCOMES = [
    "future_cfo",
    "full_year_cfo",
    "future_charge",
    "future_quality",
    "r20",
    "r60",
]


def financials(annual):
    lag = annual[["code", "fiscal", "TOTAL_ASSETS", "known_GBALANCE"]].copy()
    lag["fiscal"] += 1
    lag = lag.rename(
        columns={"TOTAL_ASSETS": "prev_assets", "known_GBALANCE": "prev_balance_date"}
    )
    out = annual.merge(lag, how="left", on=["code", "fiscal"], validate="one_to_one")
    average = (out.TOTAL_ASSETS + out.prev_assets) / 2
    average = average.where(out.TOTAL_ASSETS.gt(0) & out.prev_assets.gt(0))
    out["quality"] = (out.NETCASH_OPERATE - out.NETPROFIT) / average
    out["cfo"] = out.NETCASH_OPERATE / average
    out["margin"] = out.NETPROFIT / out.TOTAL_OPERATE_INCOME.where(
        out.TOTAL_OPERATE_INCOME.gt(0)
    )
    # Retain accounting signs; an impairment expense is negative income.
    # Source nulls are not evidence of zero expense.
    out["charge"] = (
        -(out.ASSET_IMPAIRMENT_INCOME + out.CREDIT_IMPAIRMENT_INCOME) / average
    )
    out["known"] = out[
        ["known_GINCOME", "known_GCASHFLOW", "known_GBALANCE", "prev_balance_date"]
    ].max(axis=1, skipna=False)
    previous = out[["code", "fiscal", "quality", "known"]].copy()
    previous["fiscal"] += 1
    out = out.merge(
        previous.rename(
            columns={"quality": "previous_quality", "known": "previous_known"}
        ),
        how="left",
        on=["code", "fiscal"],
        validate="one_to_one",
    )
    return out


def price_labels(members):
    # Adjust unadjusted daily prices with each session's corporate-action reference close.
    # Require valid trading on every date in the window; count missing labels explicitly.
    partitions = sorted((MARKET / "quotes").glob("*.parquet"))
    dates = pd.DatetimeIndex([p.stem for p in partitions])
    result = members[["decision", "code"]].copy()
    for horizon in (20, 60):
        result[f"r{horizon}"] = np.nan
    with duckdb.connect() as db:
        db.execute("set threads=2")
        for dt, cohort in result.groupby("decision"):
            k = dates.get_indexer([dt])[0]
            if k < 0 or k + 61 >= len(dates):
                continue
            seq = dates[k + 1 : k + 62]
            prices = db.execute(
                """select symbol as code,date,open,close,preclose,trade_status from read_parquet(?)
                   where adjustflag='3'""",
                [list(map(str, partitions[k + 1 : k + 62]))],
            ).df()
            prices = prices[
                prices.code.isin(cohort.code)
                & prices.trade_status.eq(1)
                & prices.open.gt(0)
                & prices.close.gt(0)
                & prices.preclose.gt(0)
            ]
            gross = (
                prices.assign(ret=prices.close / prices.preclose)
                .pivot(index="code", columns="date", values="ret")
                .reindex(columns=seq)
            )
            op = prices.pivot(index="code", columns="date", values="open")
            cl = prices.pivot(index="code", columns="date", values="close")
            for n in (20, 60):
                # Next open to open n sessions after buying.
                path = (
                    (cl[seq[0]] / op[seq[0]])
                    * gross.iloc[:, 1:n].prod(axis=1, min_count=n - 1)
                    * gross[seq[n]]
                    * (op[seq[n]] / cl[seq[n]])
                )
                result.loc[cohort.index, f"r{n}"] = cohort.code.map(path - 1)
    return result


def match(group):
    high = group[group.previous_quality.gt(0)].sort_values("code")
    low = group[group.previous_quality.le(0)].sort_values("code")
    if high.empty or low.empty:
        return []
    d = np.stack(
        [
            np.abs(high[c].to_numpy()[:, None] - low[c].to_numpy()[None, :]) / a
            for c, a in CALIPERS.items()
        ]
    )
    feasible = (d <= 1).all(axis=0)
    # Dummy assignments prevent selecting a pair outside any caliper.
    cost = np.column_stack(
        [
            np.where(feasible, (d * d).sum(axis=0), 1e8),
            np.full((len(high), len(high)), 1e5),
        ]
    )
    hi, lo = linear_sum_assignment(cost)
    output = []
    for a, b in zip(hi, lo):
        if b >= len(low):
            continue
        h, l = high.iloc[a], low.iloc[b]
        row = {
            "year": int(h.year),
            "decision": h.decision.date(),
            "fiscal": int(h.fiscal),
            "industry": h.l1,
            "persistent": h.code,
            "one_year": l.code,
        }
        for k in [*CALIPERS, "previous_quality", *OUTCOMES]:
            row["persistent_" + k] = h[k]
            row["one_year_" + k] = l[k]
        output.append(row)
    return output


def summarize(pairs):
    result = {}
    for var in OUTCOMES:
        d = pairs["persistent_" + var] - pairs["one_year_" + var]
        period = (
            pd.DataFrame({"year": pairs.year, "d": d}).groupby("year").d.mean().dropna()
        )
        ok = d.notna()
        result[var] = {
            "pairs": int(ok.sum()),
            "years": len(period),
            "positive_years": int(period.gt(0).sum()),
            "persistent_mean": pairs.loc[ok, "persistent_" + var].mean(),
            "one_year_mean": pairs.loc[ok, "one_year_" + var].mean(),
            "spread": d.mean(),
            "year_equal_spread": period.mean(),
            "positive_pair_fraction": float(d[ok].gt(0).mean()) if ok.any() else None,
        }
    return result


def main(out, dest):
    with duckdb.connect() as db:
        annual = db.execute(
            "select * from read_parquet(?)", [str(out / "annual.parquet")]
        ).df()
        members = signal_members()
        dates = list(members.decision.unique())
        values = db.execute(
            """select date as decision,stock_code as code,pe_ttm,is_st from read_parquet(?)
                             where date in (select unnest(?))""",
            [str(MARKET / "sources/valuation.parquet"), dates],
        ).df()
    financial = financials(annual)
    sectors = build_industries(MARKET / "sources/shenwan.zip")
    labels = price_labels(members)
    panel, coverage = [], []
    for dt, g in members.groupby("decision"):
        snap = sectors.loc[sectors.snapshot_date.lt(dt), "snapshot_date"].max()
        group = g.merge(
            sectors[sectors.snapshot_date.eq(snap)][["code", "l1"]],
            how="left",
            on="code",
        ).merge(values[values.decision.eq(dt)], how="left", on=["code", "decision"])
        group = group[
            group.l1.notna()
            & ~group.l1.isin(["S48", "S49"])
            & group.pe_ttm.gt(0)
            & group.is_st.eq(False)
        ].copy()
        group["ep"] = 1 / group.pe_ttm
        base = len(group)
        # Choose latest complete year among the last two, using only available features.
        f = financial[
            financial.fiscal.between(dt.year - 2, dt.year - 1)
            & financial.known.le(dt)
            & financial.previous_known.le(dt)
        ].dropna(subset=["previous_quality", "quality", "margin"])
        f = f.sort_values("fiscal").drop_duplicates("code", keep="last")
        group = group.merge(f, on="code")
        fresh = int(group.fiscal.eq(dt.year - 1).sum())
        available = len(group)
        group = group[group.quality.gt(0) & group.NETPROFIT.gt(0)].copy()
        counts = {
            "year": int(dt.year),
            "members": len(g),
            "profitable_nonfinancial_ep": base,
            "two_year_scored": available,
            "fresh_scored": fresh,
            "latest_positive_quality_profit": len(group),
            "prior_also_positive": int(group.previous_quality.gt(0).sum()),
        }
        for target_year, cols in [
            (
                dt.year,
                {
                    "cfo": "future_cfo",
                    "charge": "future_charge",
                    "quality": "future_quality",
                },
            ),
            (dt.year + 1, {"cfo": "full_year_cfo"}),
        ]:
            targets = financial[financial.fiscal.eq(target_year)][
                ["code", *cols]
            ].rename(columns=cols)
            group = group.merge(targets, on="code", how="left")
        coverage.append(counts)
        panel.append(group.merge(labels, on=["decision", "code"], how="left"))
    panel = pd.concat(panel, ignore_index=True)
    pairs = pd.DataFrame(
        [p for _, g in panel.groupby(["year", "fiscal", "l1"]) for p in match(g)]
    )
    dest.mkdir(parents=True, exist_ok=True)
    pairs.to_csv(dest / "03-pairs.csv", index=False, float_format="%.9g")
    for row in coverage:
        g = pairs[pairs.year.eq(row["year"])]
        row["matched_pairs"] = len(g)
        row["matched_fresh"] = int(g.fiscal.eq(row["year"] - 1).sum())
    pd.DataFrame(coverage).to_csv(dest / "03-coverage.csv", index=False)
    by_year = {str(int(k)): summarize(g) for k, g in pairs.groupby("year")}
    freshness = {
        str(int(lag)): summarize(g)
        for lag, g in pairs.groupby(pairs.year - pairs.fiscal)
    }
    manifest = json.loads((out / "manifest.json").read_bytes())
    summary = {
        "protocol": "May close, historic CSI500; latest complete annual pair within two years. Positive E/P and latest consolidated annual profit; within year, sector and statement vintage, match two positive annual cash-conversion spreads to only most recent positive spread.",
        "calipers": CALIPERS,
        "summary": summarize(pairs),
        "excluding_utilities": summarize(pairs[pairs.industry.ne("S41")]),
        "by_year": by_year,
        "by_fiscal_lag": freshness,
        "pairs": len(pairs),
        "issuers": len(set(pairs.persistent) | set(pairs.one_year)),
        "industries": int(pairs.industry.nunique()),
        "source_count": len(manifest["entries"]),
        "source_digest": hashlib.sha256(
            "\n".join(sorted(e["sha256"] for e in manifest["entries"])).encode()
        ).hexdigest(),
        "input_rows": len(annual),
        "original_fetch_time": manifest["retrieved_utc"],
        "input_file_sha256": {},
    }
    for f in [
        MARKET / "sources/shenwan.zip",
        MEMBERS / "csi500.tsv",
        MEMBERS / "corrections/membership.parquet",
        MARKET / "sources/valuation.parquet",
    ]:
        summary["input_file_sha256"][str(f)] = hashlib.sha256(
            f.read_bytes()
        ).hexdigest()
    # pandas maps non-finite values to JSON null.
    (dest / "03-receipt.json").write_text(
        json.dumps(
            json.loads(pd.Series(summary).to_json(double_precision=12)),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    for k, v in summary["summary"].items():
        print(k, v)
    print(pd.DataFrame(coverage).to_string(index=False))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=Path("outputs/broad03"))
    p.add_argument("--out", type=Path, default=Path("research/broad-pilots"))
    args = p.parse_args()
    main(args.cache, args.out)
