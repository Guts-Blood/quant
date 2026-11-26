"""Post-run diagnostics for fixed CSI 500 industry slots and unchanged matched-control targets."""

import argparse
import json
from pathlib import Path

import pandas as pd

from experiments.market_version import checksum
from experiments.two_year_rankings import (
    CONTROLS,
    GZIP_OPTIONS,
    TABLES,
    MarketTape,
    read_frame,
    replay,
)
from factorlab.artifacts import write_json

PRIMARY = ("industry_value", *CONTROLS)


def diagnose(panel_path, benchmark_path, base, out):
    record = json.loads((base / "run.json").read_bytes())
    for path in (panel_path, benchmark_path):
        if record["inputs"][path.name] != checksum(path):
            raise ValueError(f"Input version conflicts with the primary run: {path}")
    for name in ("daily.csv.gz", "pair-history.csv.gz", "targets.csv.gz"):
        if record["outputs"][name] != checksum(base / name):
            raise ValueError(f"Changed primary-run artifact: {name}")
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose a new diagnostic output directory")
    out.mkdir(parents=True, exist_ok=True)
    prices = read_frame(panel_path)
    prices["date"] = pd.to_datetime(prices.date)
    prices["stock_code"] = prices.stock_code.astype(str).str.zfill(6)
    tape = MarketTape(prices.set_index(["date", "stock_code"]))
    calendar = pd.DatetimeIndex(sorted(prices.date.unique()))
    trades = pd.read_csv(
        base / "targets.csv.gz", parse_dates=["trade_date"], dtype={"stock_code": str}
    )
    original = pd.read_csv(base / "daily.csv.gz", parse_dates=["date"])
    dates = pd.DatetimeIndex(sorted(original.date.unique()))
    all_targets = {}
    for arm in PRIMARY:
        chosen = (
            trades[trades.arm.eq(arm)]
            .groupby("trade_date")
            .stock_code.agg(list)
            .to_dict()
        )
        all_targets[arm] = {date: chosen.get(date, []) for date in dates}
    navs = []
    records = []
    benchmark = read_frame(benchmark_path).set_index("date").reindex(dates)
    if benchmark["return"].isna().any():
        raise ValueError("Incomplete benchmark")
    for capital in (record["config"]["initial_cash"], 300000, 500000):
        config = {**record["config"], "initial_cash": capital}
        if capital == record["config"]["initial_cash"]:
            daily = original[original.arm.isin(PRIMARY)].copy()
        else:
            results = []
            for arm in PRIMARY:
                history = replay(
                    arm, all_targets[arm], tape, calendar, config, record["mode"]
                )
                results.extend(history[0])
            daily = pd.DataFrame(results, columns=TABLES["daily"])
        daily["capital"] = capital
        navs.append(daily)
        nav = daily.pivot(index="date", columns="arm", values="nav").sort_index()
        nav["matched_mean"] = nav[list(CONTROLS)].mean(axis=1)
        nav["H00905"] = capital * (1 + benchmark["return"]).cumprod()
        prev = nav.shift(1, fill_value=capital)
        windows = {
            "entire": (dates[0], dates[-1]),
            "first_year": (dates[0], pd.Timestamp("2025-11-19")),
            "second_year": (pd.Timestamp("2025-11-20"), dates[-1]),
            "industry_archive_cutoff": (dates[0], pd.Timestamp("2026-10-23")),
        }
        for name, (begin, end) in windows.items():
            returns = nav.loc[end] / prev.loc[begin] - 1
            current = daily[daily.date.between(begin, end)]
            weights = (
                current.assign(exposure=current.equity / current.nav)
                .groupby("arm")
                .exposure.mean()
            )
            for arm in PRIMARY:
                records.append(
                    {
                        "capital": capital,
                        "window": name,
                        "start": begin,
                        "end": end,
                        "sessions": len(nav.loc[begin:end]),
                        "arm": arm,
                        "net_return": returns[arm],
                        "benchmark_return": returns["H00905"],
                        "matched_mean_return": returns["matched_mean"],
                        "spread_vs_matched_mean": returns[arm]
                        - returns["matched_mean"],
                        "mean_exposure": weights[arm],
                        "mean_control_exposure": weights[list(CONTROLS)].mean(),
                    }
                )
    pd.concat(navs, ignore_index=True).to_csv(
        out / "daily-by-capital.csv.gz", index=False, compression=GZIP_OPTIONS
    )
    pd.DataFrame(records).to_csv(out / "sensitivity.csv", index=False)
    pairs = pd.read_csv(
        base / "pair-history.csv.gz",
        parse_dates=["trade_date"],
        dtype={"treated": str, "control": str},
    )
    balance = []
    for label, rows in [("at_entry", pairs[pairs.new_pair]), ("all_pair_days", pairs)]:
        for arm, entries in rows.groupby("arm"):
            balance.append(
                {
                    "window": label,
                    "arm": arm,
                    "observations": len(entries),
                    "treated_names": entries.treated.nunique(),
                    "control_names": entries.control.nunique(),
                    "mean_abs_size_gap": entries.size_rank_gap.abs().mean(),
                    "mean_abs_liquidity_gap": entries.liquidity_rank_gap.abs().mean(),
                    "mean_signed_size_gap": entries.size_rank_gap.mean(),
                    "mean_signed_liquidity_gap": entries.liquidity_rank_gap.mean(),
                }
            )
    pd.DataFrame(balance).to_csv(out / "pair-balance.csv", index=False)
    write_json(
        out / "run.json",
        {
            "analysis": "post_hoc_unchanged_target_diagnostics",
            "primary_receipt_sha256": checksum(base / "run.json"),
            "source_sha256": checksum(Path(__file__)),
            "outputs": {p.name: checksum(p) for p in sorted(out.iterdir())},
        },
    )


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    for field in ("panel", "benchmark", "base", "out"):
        args.add_argument(field, type=Path)
    a = args.parse_args()
    diagnose(a.panel, a.benchmark, a.base, a.out)
