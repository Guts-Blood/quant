"""Paired next-open/T+1 execution diagnostic for the peer-news pilot."""

import argparse
import hashlib
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .peer_news_pilot import load_table
from .tech_sue_data import build_industries, sha256


def release_clocks(cache):
    """Historical date-only information is activated at 16:00 on the recorded day, never backdated."""
    clocks = []
    for name in ("cpd", "clock", "guidance", "express"):
        frame = load_table(cache, name)
        release = frame.notice + pd.Timedelta(hours=16)
        if name in ("cpd", "express"):
            recorded = pd.to_datetime(frame.EITIME)
            date_delta = (recorded.dt.normalize() - frame.notice).dt.days
            release = recorded.where(date_delta.between(-2, 1), release)
        clocks.append(frame.assign(available=release)[["period", "code", "available"]])
    return pd.concat(clocks).groupby(["period", "code"]).available.min()


def market_data(quotes):
    paths = sorted(quotes.glob("*.parquet"))
    if not paths:
        raise ValueError("Missing dated unadjusted quote partitions")
    quote_hashes = hashlib.sha256()
    for path in paths:
        quote_hashes.update((path.name + " " + sha256(path) + "\n").encode())
    sql = """SELECT date, symbol AS code, open, close, preclose, trade_status, is_st,
                    amount, volume,
                    avg(amount) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS adv,
                    count(amount) OVER (PARTITION BY symbol ORDER BY date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS count_adv
               FROM read_parquet(?) WHERE adjustflag='3'"""
    with duckdb.connect() as con:
        bars = con.execute(sql, [str(quotes / "*.parquet")]).df()
    return {
        pd.Timestamp(k): v.set_index("code") for k, v in bars.groupby("date")
    }, quote_hashes.hexdigest()


def trade_outcomes(group, days, start, tape, horizon):
    """One lot per eligible name; minimum commission, slippage and capacity included; waiting sales marked separately."""
    entry = tape[days[start]].reindex(group.index)
    previous_volume = tape[days[start - 1]].volume.reindex(group.index)
    # Liquid six-digit A-shares only. 20% STAR/ChiNext price bands, 10% elsewhere.
    width = pd.Series(
        np.where(entry.index.str.startswith(("30", "68")), 0.20, 0.10), index=entry.index
    )
    buy_limit = np.floor(entry.preclose * (1 + width) * 100 + 0.5) / 100
    lots = pd.Series(np.where(entry.index.str.startswith("68"), 200, 100), index=entry.index)
    liquid = entry.adv.ge(30_000_000) & entry.count_adv.eq(20) & entry.is_st.eq(0)
    valid = (
        liquid
        & entry.trade_status.eq(1)
        & entry.open.gt(0)
        & previous_volume.mul(0.01).ge(lots)
        & entry.open.lt(buy_limit)
    )
    purchased = entry[valid].copy()
    lot = lots[valid]
    # Each ticker is an independent minimum-size test order, with actual minimum fee.
    paid = purchased.open * 1.0005 * lot
    spent = paid + np.maximum(5, paid * 0.0003) + paid * 0.00001
    growth = purchased.close / purchased.open
    ret = pd.Series(np.nan, index=purchased.index)
    lag = pd.Series(np.nan, index=purchased.index)
    first_due = pd.Series(np.nan, index=purchased.index)
    for offset in range(1, min(horizon + 5, len(days) - start)):
        live = ret.index[ret.isna()]
        if len(live) == 0:
            break
        row = tape[days[start + offset]].reindex(live)
        # A missing/nontraded session leaves the sale outstanding. Preclose handles corporate actions on resumption.
        ready = row.trade_status.eq(1) & row.open.gt(0) & row.preclose.gt(0)
        previous_volume = tape[days[start + offset - 1]].volume.reindex(live)
        sell_width = pd.Series(
            np.where(
                live.str.startswith(("30", "68")), 0.20, np.where(row.is_st.eq(1), 0.05, 0.10)
            ),
            index=live,
        )
        floor = np.floor(row.preclose * (1 - sell_width) * 100 + 0.5) / 100
        news = group.reindex(live).le(days[start + offset] + pd.Timedelta(hours=9, minutes=30))
        due = news | (offset >= horizon)
        newly_due = live[due & first_due.loc[live].isna()]
        first_due.loc[newly_due] = offset
        sold = due & ready & row.open.gt(floor) & previous_volume.mul(0.01).ge(lot.reindex(live))
        selling = sold[sold].index
        nominal = (
            (purchased.open * lot).loc[selling]
            * growth.loc[selling]
            * (row.open / row.preclose).loc[selling]
            * 0.9995
        )
        net = nominal - np.maximum(5, nominal * 0.0003) - nominal * (0.00001 + 0.0005)
        ret.loc[selling] = net / spent.loc[selling] - 1
        lag.loc[selling] = offset
        carry = live[ready & ~sold]
        growth.loc[carry] *= (row.close / row.preclose).loc[carry]
    return pd.DataFrame({"net": ret, "sell_session": lag, "first_due": first_due}), {
        "eligible": int(liquid.sum()),
        "bought": len(purchased),
    }


def run(out, cohorts, members, clocks, tape, tape_hash, horizon):
    dates = sorted(tape)
    results = []
    for event in cohorts.itertuples():
        when = pd.Timestamp(event.when)
        if when < dates[0] or when.normalize() >= dates[-1]:
            continue
        start = int(
            np.searchsorted(
                np.array(dates, dtype="datetime64[ns]"), when.to_datetime64(), side="right"
            )
        )
        # Require complete liquidity warmup and a five-session maximum resolution window.
        if start < 20 or start + horizon + 4 >= len(dates):
            continue
        opening = dates[start] + pd.Timedelta(hours=9, minutes=30)
        sector = members[
            members.snapshot_date.eq(pd.Timestamp(event.snapshot_date)) & members.l1.eq(event.l1)
        ]
        timing = clocks.xs(pd.Period(event.quarter, freq="Q").end_time.normalize(), level="period")
        sector = sector.merge(timing, how="left", on="code")
        unknown = sector.available.isna() | sector.available.gt(opening)
        sector = sector[unknown & ~sector.code.isin(event.lead_codes.split("/"))]
        row = {
            "quarter": event.quarter,
            "l2": event.l2,
            "when": event.when,
            "entry": str(opening.date()),
        }
        for name, subset in [
            ("target", sector[sector.l2.eq(event.l2)]),
            ("control", sector[sector.l2.ne(event.l2)]),
        ]:
            trades, counts = trade_outcomes(
                subset.set_index("code").available, dates, start, tape, horizon
            )
            for k, n in counts.items():
                row[name + "_" + k] = n
            row[name + "_sold"] = int(trades.net.count())
            row[name + "_delayed"] = int(trades.sell_session.gt(trades.first_due).sum())
            row[name + "_early"] = int(trades.sell_session.lt(horizon).sum())
            row[name + "_net"] = trades.net.mean()
            # Keep every eligible but unfilled order in cash; unresolved purchased lines prevent scoring.
            if counts["eligible"] and not trades.net.isna().any():
                row[name + "_cash_net"] = trades.net.sum() / counts["eligible"]
        results.append(row)
    result = pd.DataFrame(results)
    suffix = "" if horizon == 1 else f"-{horizon}d"
    filename = f"execution{suffix}-cohorts.csv"
    result.to_csv(out / filename, index=False)
    paired = result.dropna(subset=["target_cash_net", "control_cash_net"])
    spread = paired.target_cash_net - paired.control_cash_net
    per_period = paired.assign(spread=spread).groupby("quarter").spread.agg(["sum", "count"])
    sampled = np.random.default_rng(20261209).integers(
        0, len(per_period), size=(10000, len(per_period))
    )
    block_means = per_period["sum"].to_numpy()[sampled].sum(axis=1) / per_period[
        "count"
    ].to_numpy()[sampled].sum(axis=1)
    summary = {
        "horizon_sessions": horizon,
        "attempted_cohorts": len(result),
        "paired_resolved_cohorts": len(paired),
        "quarter_count": paired.quarter.nunique(),
        "quarter_cluster_bootstrap_95": np.quantile(block_means, [0.025, 0.975]).tolist(),
        "positive_net_spread_count": int(spread.gt(0).sum()),
        "target_mean": float(paired.target_cash_net.mean()),
        "control_mean": float(paired.control_cash_net.mean()),
        "mean_paired_spread": float(spread.mean()),
        "median_paired_spread": float(spread.median()),
        "order_counts_including_unresolved_cohorts": {
            c: int(result[c].sum())
            for c in result.columns
            if c.endswith(("_eligible", "_bought", "_sold", "_delayed", "_early"))
        },
        "quotes_first": str(dates[0].date()),
        "quotes_last": str(dates[-1].date()),
        "quotes_digest": tape_hash,
        "cohorts_sha256": sha256(out / filename),
    }
    (out / f"execution{suffix}.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False) + "\n"
    )


def main():
    a = argparse.ArgumentParser(description=__doc__)
    for arg in ("cache", "industry", "quotes", "out"):
        a.add_argument(arg, type=Path)
    params = a.parse_args()
    out = params.out
    targets = pd.read_csv(out / "targets.csv", dtype={"code": str, "lead_codes": str})
    cohorts = targets[targets.all_up & targets.history_lag_years.notna()].drop_duplicates(
        ["quarter", "l2"]
    )
    clocks = release_clocks(params.cache)
    members = build_industries(params.industry)
    tape, tape_hash = market_data(params.quotes)
    for horizon in (1, 20):
        run(out, cohorts, members, clocks, tape, tape_hash, horizon)


if __name__ == "__main__":
    main()
