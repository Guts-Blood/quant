"""Summarize the three identical-calendar CSI 500 ranking jobs; all returns are decimals."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd


ARMS = ("value", "lowvol", "value_lowvol")


def daily_profit(holdings, orders, nav, arm, initial_cash):
    # In this pilot, none of the books carried a dividend entitlement. Verify the
    # full mark-to-market and fill ledger against every daily NAV change to cents.
    fills = orders.loc[orders.reason.eq("filled")].copy()
    fills["cashflow"] = fills.gross.where(fills.side.eq("sell"), -fills.gross) - fills.fees
    marks = holdings.pivot(index="date", columns="symbol", values="market_value").fillna(0)
    cashflow = fills.pivot_table(index="date", columns="symbol", values="cashflow", aggfunc="sum")
    delta = marks - marks.shift(1, fill_value=0)
    pnl = delta.add(cashflow, fill_value=0)
    expected = nav.nav - nav.nav.shift(1, fill_value=initial_cash)
    np.testing.assert_array_equal((pnl.sum(axis=1)*100).round(), (expected*100).round())
    sector = holdings[["symbol", "industry"]].drop_duplicates().set_index("symbol").industry
    if not sector.index.is_unique:
        raise ValueError("Industry changed inside this window")
    daily_pnl = pnl.rename_axis(columns="symbol").stack().rename("net_profit_yuan").round(2).reset_index()
    daily_pnl["ranking"] = arm
    daily_pnl["industry"] = daily_pnl.symbol.map(sector)
    return daily_pnl


def main(root):
    summaries, navs, sectors, overlaps = [], [], [], []
    held = {}
    daily_pnl_tables = []
    bench = pd.read_csv(root / "value_lowvol/benchmark.csv").set_index("date")
    if bench["return"].isna().any():
        raise ValueError("Missing benchmark return")
    protocol = None
    benchmark_return = (bench["return"] + 1).prod() - 1
    for arm in ARMS:
        path = root / arm
        record = json.loads((path / "run.json").read_bytes())
        if record["status"] != "ok":
            raise ValueError(f"{arm} unavailable: {record['reasons']}")
        if record["ranking"] != arm or record["mode"] != "baseline":
            raise ValueError(f"Unexpected ranking or mode for {arm}")
        for name, digest in record["outputs"].items():
            with (path / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(f"Changed input: {arm}/{name}")
        identity_keys = ("manifest_sha256", "config_sha256", "evaluation_window", "code")
        current = [record[key] for key in identity_keys]
        if protocol is not None and protocol != current:
            raise ValueError(f"Incompatible data, configuration, dates or code for {arm}")
        protocol = current
        pd.testing.assert_frame_equal(bench, pd.read_csv(path / "benchmark.csv").set_index("date"))
        nav = pd.read_csv(path / "original-daily.csv").set_index("date")
        ledger = pd.read_csv(path / "original-reconciliation.csv").set_index("date")
        holdings = pd.read_csv(path / "original-exposures.csv", dtype={"symbol": str})
        orders = pd.read_csv(path / "original-orders.csv", dtype={"symbol": str})
        daily_pnl_tables.append(daily_profit(holdings, orders, nav, arm, record["config"]["initial_cash"]))
        pd.testing.assert_index_equal(nav.index, bench.index)
        schedule = pd.read_csv(path / "schedule.csv")
        effective_dates = pd.Index(schedule.loc[schedule.effective, "trade_date"], name="date")
        pd.testing.assert_index_equal(effective_dates, bench.index)
        if record["effective_rebalances"] != len(nav):
            raise ValueError(f"Not all dates had eligible candidates: {arm}")
        for col in ("cash", "receivables", "market_value", "nav", "fees", "positions"):
            pd.testing.assert_series_equal(nav[col], ledger[col], check_dtype=False, check_exact=True)
        held[arm] = holdings.groupby("date").symbol.apply(set)
        industry = holdings.industry.fillna("未知")
        sector_summary = holdings.groupby(industry).nav_weight.sum().div(len(nav)).sort_values(ascending=False)
        sectors.append(sector_summary.rename("mean_nav_weight").rename_axis("industry").reset_index().assign(ranking=arm))
        stats = record["metrics"]["original"]
        summaries.append({
            "ranking": arm, "sessions": len(nav), "initial_cash": stats["initial_cash"],
            "ending_nav": stats["ending_nav"], "net_return": stats["net_return"],
            "first_close_to_last_close_return": nav.nav.iloc[-1] / nav.nav.iloc[0] - 1,
            "benchmark_first_close_to_last_close_return": bench.close.iloc[-1] / bench.close.iloc[0] - 1,
            "benchmark_return": benchmark_return, "excess_return_pp_decimal": stats["net_return"] - benchmark_return,
            "max_drawdown": stats["max_drawdown"], "fees_yuan": stats["fees"],
            "slippage_yuan": orders.slippage_cost.sum(),
            "half_gross_turnover": stats["half_gross_turnover"], "mean_actual_exposure": stats["mean_actual_exposure"],
            "orders": stats["orders"], "fills": stats["fills"], "unique_held_stocks": holdings.symbol.nunique(),
            "top_industry": sector_summary.index[0], "top_industry_mean_nav_weight": sector_summary.iloc[0],
            "reconciled_sessions": len(ledger),
        })
        navs.append(nav.reset_index().assign(ranking=arm, benchmark_return=bench["return"].to_numpy(),
                                             benchmark_nav_100k=100000*(1+bench["return"]).cumprod().to_numpy()))
    for left, right in itertools.combinations(ARMS, 2):
        for day in bench.index:
            a, b = held[left][day], held[right][day]
            overlaps.append({"date": day, "ranking_a": left, "ranking_b": right, "holdings_a": len(a),
                             "holdings_b": len(b), "common": len(a & b), "jaccard": len(a & b)/len(a | b)})
    daily_stock_pnl = pd.concat(daily_pnl_tables, ignore_index=True)
    daily_stock_pnl.to_csv(root / "daily-stock-pnl.csv", index=False)
    daily_stock_pnl.groupby(["date", "ranking", "industry"], as_index=False, dropna=False).net_profit_yuan.sum().round(2).to_csv(
        root / "daily-industry-pnl.csv", index=False)
    pnl_total = daily_stock_pnl.groupby(
        ["ranking", "symbol", "industry"], as_index=False, dropna=False
    ).net_profit_yuan.sum().round(2)
    pnl_total.to_csv(root / "stock-pnl.csv", index=False)
    pnl_total.groupby(["ranking", "industry"], as_index=False, dropna=False).net_profit_yuan.sum().round(2).to_csv(
        root / "industry-pnl.csv", index=False)
    pd.DataFrame(summaries).to_csv(root / "comparison.csv", index=False)
    pd.concat(navs, ignore_index=True).to_csv(root / "daily-comparison.csv", index=False)
    pd.DataFrame(overlaps).to_csv(root / "holding-overlap.csv", index=False)
    pd.concat(sectors, ignore_index=True).to_csv(root / "industry-weights.csv", index=False)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("root", type=Path, help="Directory containing value, lowvol and value_lowvol research runs")
    main(args.parse_args().root)
