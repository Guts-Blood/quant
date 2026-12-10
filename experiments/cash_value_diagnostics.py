"""Diagnostics for operating cash flow, paired incremental IC and NAV return uncertainty."""

import duckdb
import numpy as np
import pandas as pd

from .broad03_persistence import financials
from .cash_value_panel import ALIAS, DEST, ROOT


def operating_results(frame):
    with duckdb.connect() as con:
        table = con.execute(
            "select * from read_parquet(?)",
            [str(ROOT / "outputs/broad03/annual.parquet")],
        ).df()
    future = financials(table)[["code", "fiscal", "cfo"]]
    future["code"] = future.code.replace(ALIAS)
    # A renamed or merged issuer can have competing outcome series for the same year.
    future = future.drop_duplicates().drop_duplicates(["code", "fiscal"], keep=False)
    sample = frame[frame.date.dt.month.eq(5)].copy()
    # First complete calendar year beginning after May's ranking, e.g. 2022 for May 2021.
    sample["fiscal"] = sample.date.dt.year + 1
    rows = []
    for date, g in sample.merge(
        future, on=["code", "fiscal"], how="left", validate="many_to_one"
    ).groupby("date"):
        v = g.dropna(subset=["cfo"])
        if len(v) < 3:
            continue
        for name in ["ep", "cash_quality", "blend", "screen"]:
            raw = v[name].rank().corr(v.cfo.rank())
            rank = v[[name, "cfo"]].rank()
            residual = rank - rank.groupby(v.industry).transform("mean")
            adjusted = residual.iloc[:, 0].corr(residual.iloc[:, 1])
            rows.append((date, name, len(g), len(v), raw, adjusted))
    return pd.DataFrame(
        rows,
        columns=[
            "date",
            "factor",
            "eligible",
            "labelled",
            "operating_rank_ic",
            "industry_residual_ic",
        ],
    )


def incremental_ic(periods):
    rows = []
    for h, p in periods.groupby("horizon"):
        wide = p.pivot(index="date", columns="factor", values="rank_ic")
        for factor in ["blend", "screen", "cash_quality"]:
            change = (wide[factor] - wide.ep).dropna()
            vintage = change.index.year - (change.index.month < 5).astype(int)
            annual = change.groupby(vintage).agg(["sum", "count"])
            draws = np.random.default_rng(20261210).integers(
                0, len(annual), size=(5000, len(annual))
            )
            boot = annual["sum"].to_numpy()[draws].sum(axis=1) / annual[
                "count"
            ].to_numpy()[draws].sum(axis=1)
            lo, hi = np.quantile(boot, [0.025, 0.975])
            rows.append(
                (
                    factor,
                    h,
                    len(change),
                    len(annual),
                    change.mean(),
                    change.gt(0).sum(),
                    lo,
                    hi,
                )
            )
    return pd.DataFrame(
        rows,
        columns=[
            "factor",
            "horizon",
            "dates",
            "vintages",
            "ic_minus_ep",
            "better_dates",
            "vintage_cluster_low",
            "vintage_cluster_high",
        ],
    )


def year_returns(nav):
    sample = nav[nav.cost_multiplier.eq(1) & nav.era.eq("quarterly")].copy()
    wide = sample.pivot(index="date", columns="arm", values="nav").sort_index()
    net = wide.pct_change().dropna(how="all")
    result = (1 + net).groupby(net.index.year).prod() - 1
    result.index.name = "calendar_year_or_partial"
    return result


def quantile_returns(frame):
    rows = []
    for date, g in frame.groupby("date"):
        for name in ("ep", "cash_quality", "blend", "screen"):
            # Assign all eligible names before any outcome is inspected. Preserve ties.
            midpoint = (g[name].rank(method="average") - 0.5) / len(g)
            buckets = (5 * midpoint).astype(int) + 1
            for horizon in (20, 60):
                for bucket, values in g.groupby(buckets):
                    ret = values[f"r{horizon}"]
                    rows.append(
                        (date, name, horizon, bucket, len(ret), ret.count(), ret.mean())
                    )
    return pd.DataFrame(
        rows,
        columns=[
            "date",
            "factor",
            "horizon",
            "quintile",
            "scored",
            "labelled",
            "gross_forward_return",
        ],
    )


def main():
    frame = pd.read_csv(
        DEST / "scores.csv",
        dtype={"code": str},
        parse_dates=["date"],
        float_precision="round_trip",
    )
    periods = pd.read_csv(DEST / "rank-ic-by-date.csv", parse_dates=["date"])
    nav = pd.read_csv(DEST / "nav.csv.gz", parse_dates=["date"])
    quantile_returns(frame).to_csv(
        DEST / "quintiles.csv", index=False, float_format="%.12g"
    )
    operating_results(frame).to_csv(
        DEST / "operating-ic.csv", index=False, float_format="%.12g"
    )
    incremental_ic(periods).to_csv(
        DEST / "incremental-ic.csv", index=False, float_format="%.12g"
    )
    year_returns(nav).to_csv(DEST / "annual-returns.csv", float_format="%.12g")


if __name__ == "__main__":
    main()
