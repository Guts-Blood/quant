"""Build quarter-end E/P and future-return labels, then join May issuer filings."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from factorlab.factors.broad import cash_value_rank_blend, two_year_cash_floor

from ..sector_shock_pilot import industries, market_panel
from ..two_year_rankings import allocate

ROOT = Path(__file__).resolve().parents[2]
DEST = ROOT / "research/cash-value"
CACHE = ROOT / "outputs/cash-value"
QUOTE = ROOT / "datasets/broad-common/quotes"
MARKET = ROOT / "datasets/sector-shock/sources"
MEMBERS = ROOT / "datasets/research-pilot-common"
CFG = json.loads((DEST / "protocol.json").read_text())
FACTORS = ("ep", "cash_quality", "blend", "screen")
ALIAS = {"300114": "302132"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# Lapsing a non-transferable rights offer generates no cash. Use the actual drop
# from the previous close on these dates for the same treatment as the portfolio.
RIGHTS = {
    (pd.Timestamp(day), code)
    for day, code in [
        ("2022-02-24", "000970"),
        ("2022-11-28", "601016"),
        ("2021-06-10", "600909"),
        ("2022-01-13", "002948"),
    ]
}


def open_return(field, k, horizon):
    """Next open to a later open, including the ex-date reference reset on the exit day."""
    entry = k + 1
    exit_day = entry + horizon
    close = field["close"].iloc[entry : exit_day + 1]
    ref = field["preclose"].iloc[entry : exit_day + 1]
    op0, op1 = field["open"].iloc[[entry, exit_day]].to_numpy()
    tr0, tr1 = field["trade_status"].iloc[[entry, exit_day]].to_numpy()
    valid = (tr0 == 1) & (tr1 == 1) & (op0 > 0) & (op1 > 0)
    growth = (close / ref.where(ref.gt(0))).where(close.gt(0))
    for day, code in RIGHTS:
        if close.index[0] < day <= close.index[-1] and code in close.columns:
            prior = field["close"][code].shift(1).at[day]
            growth.at[day, code] = close.at[day, code] / prior if prior > 0 else np.nan
    middle = growth.iloc[1:].prod(min_count=horizon)
    out = (
        close.iloc[0] / np.where(op0 > 0, op0, np.nan) * middle * op1 / close.iloc[-1]
        - 1
    )
    return out.where(valid)


def prepare_market():
    CACHE.mkdir(exist_ok=True, parents=True)
    paths = sorted(
        p for p in QUOTE.glob("*.parquet") if "2021-04" <= p.stem <= CFG["mark_through"]
    )
    # The tree hash and per-file Git blobs pin every quote input independently of filenames.
    tree = json.loads((MARKET / "quote-tree.json").read_text())
    shared = json.loads((ROOT / "research/broad-pilots/shared-inputs.json").read_text())
    if tree["sha"] != shared["quote_revision"] or tree["truncated"]:
        raise ValueError("Unexpected upstream quote tree")
    expected = {
        Path(r["path"]).name: r["sha"]
        for r in tree["tree"]
        if r["path"].startswith("data/v5/daily/")
        and r["path"].endswith(".parquet")
        and "2021-04" <= Path(r["path"]).stem <= CFG["mark_through"]
    }
    if {p.name for p in paths} != set(expected):
        raise ValueError("Missing quote partitions")
    for p in paths:
        buf = p.read_bytes()
        if (
            hashlib.sha1(f"blob {len(buf)}\0".encode() + buf).hexdigest()
            != expected[p.name]
        ):
            raise ValueError(f"Quote verification failed: {p}")
    days, codes, roster, field = market_panel(
        {"inputs_start": "2021-04-01"},
        paths,
        MEMBERS / "csi500.tsv",
        MEMBERS / "corrections/membership.parquet",
    )
    source = MARKET / "shenwan.zip"
    if sha(source) != shared["industry_sha256"]:
        raise ValueError("Industry archive changed")
    sectors, names = industries(source, days, codes)
    dates = days.to_series().groupby(days.to_period("M")).max()
    dates = dates[
        (dates.dt.month.isin(CFG["months"]))
        & dates.between(CFG["first_signal"], CFG["last_signal"])
    ]
    with duckdb.connect() as db:
        vals = db.execute(
            """SELECT date,stock_code AS code,pe_ttm FROM read_parquet(?)
            WHERE date IN (SELECT unnest(?))""",
            [str(MARKET / "valuation.parquet"), list(dates)],
        ).df()
    vals["code"] = vals.code.replace(ALIAS)
    if vals.duplicated(["code", "date"]).any():
        raise ValueError("Duplicate historical valuation")
    panels = []
    for dt in dates:
        k = days.get_loc(dt)
        pool = (
            roster.loc[dt]
            & field["trade_status"].loc[dt].eq(1)
            & field["is_st"].loc[dt].eq(0)
        )
        pool &= field["close"].loc[dt].gt(0) & field["amount"].loc[dt].gt(0)
        pool &= ~sectors.loc[dt].isin([-1, 48, 49])
        g = vals.loc[
            vals.date.eq(dt) & vals.pe_ttm.gt(0) & vals.code.isin(pool.index[pool])
        ].copy()
        g["vintage"] = dt.year - int(dt.month < 5)
        g["industry"] = g.code.map(sectors.loc[dt]).map(names)
        g["ep"] = 1 / g.pe_ttm
        for horizon in CFG["ic_horizons"]:
            g[f"r{horizon}"] = g.code.map(open_return(field, k, horizon))
        panels.append(g)
    pd.concat(panels, ignore_index=True).to_csv(
        CACHE / "market-signals.csv", index=False
    )
    with duckdb.connect() as db:
        db.register("wanted", pd.DataFrame({"symbol": sorted(set(codes) | set(ALIAS))}))
        query = """SELECT date, CASE WHEN symbol='300114' THEN '302132' ELSE symbol END AS code,
            open,close,preclose,volume,is_st,trade_status FROM read_parquet(?) JOIN wanted USING(symbol)
            WHERE adjustflag=3 AND NOT (symbol='300114' AND date>='2025-02-17'
                                      OR symbol='302132' AND date<'2025-02-17') ORDER BY date,code"""
        db.sql(query, params=[[str(p) for p in paths]]).write_parquet(
            str(CACHE / "bars.parquet"), compression="zstd"
        )
    pd.Series(days, name="date").to_csv(CACHE / "calendar.csv", index=False)
    receipt = {
        "quote_files": len(paths),
        "quote_revision": tree["sha"],
        "valuation_sha256": sha(MARKET / "valuation.parquet"),
        "membership_interval_sha256": sha(MEMBERS / "csi500.tsv"),
        "member_day_sha256": sha(MEMBERS / "corrections/membership.parquet"),
        "industry_sha256": sha(source),
        "first": str(days[0].date()),
        "last": str(days[-1].date()),
    }
    (CACHE / "market-inputs.json").write_text(json.dumps(receipt, indent=2) + "\n")


def join_filings(filings):
    m = pd.read_csv(
        CACHE / "market-signals.csv", dtype={"code": str}, parse_dates=["date"]
    )
    f = pd.read_csv(filings, dtype={"code": str}, parse_dates=["date", "available_at"])
    f = f[f.reliable.astype(str).str.lower().isin(["true", "1"])].copy()
    f["vintage"] = f.date.dt.year
    if not (f.fiscal_year.eq(f.vintage - 1) & f.available_at.le(f.date)).all():
        raise ValueError("Filing availability or vintage violation")
    f["code"] = f.code.replace(ALIAS)
    f = f.rename(columns={"date": "may_signal"})
    metrics = ["current_cfo", "current_profit", "prior_cfo", "prior_profit"]
    frame = m.merge(
        f[["vintage", "may_signal", "available_at", "code", *metrics]],
        on=["vintage", "code"],
        validate="many_to_one",
    )
    if not frame.available_at.le(frame.date).all():
        raise ValueError("Future filing in scoring sample")
    frame["cash_quality"] = two_year_cash_floor(*(frame[c] for c in metrics))
    frame = frame.dropna(subset=["ep", "cash_quality", "industry"]).copy()
    # Keep economically identical returns tied even if chained prices differ at machine precision.
    frame[["r20", "r60"]] = frame[["r20", "r60"]].round(12)
    ranks = frame.groupby("date")[["ep", "cash_quality"]].rank(
        pct=True, method="average"
    )
    frame["blend"] = cash_value_rank_blend(ranks.ep, ranks.cash_quality).round(12)
    frame["screen"] = ranks.ep.where(frame.cash_quality.gt(0), 0.0)
    if frame.duplicated(["date", "code"]).any() or frame.date.nunique() != 21:
        raise ValueError("Incomplete or duplicated quarterly sample")
    return frame.sort_values(["date", "code"])


def select_books(g, positions):
    targets = {"equal_weight": sorted(g.code)}
    quotas = allocate(g.industry, min(positions, len(g)))
    for name in FACTORS:
        eligible = g[g.screen.gt(0)] if name == "screen" else g
        chosen = []
        for industry, block in eligible.groupby("industry"):
            ordered = block.sort_values([name, "code"], ascending=[False, True])
            chosen.extend(ordered.head(int(quotas[industry])).code)
        targets[name] = sorted(chosen)
    return targets


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-market", action="store_true")
    args = parser.parse_args()
    if args.prepare_market:
        prepare_market()
    else:
        join_filings(DEST / "filings.csv").to_csv(
            DEST / "scores.csv", index=False, float_format="%.17g"
        )
