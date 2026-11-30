"""V-LOWVOL stage 1: which risk measure best lowers industry E/P drawdowns in the two-year replay.

Every arm shares the historical-replay-v1 universe, execution, costs and industry seats.
Risk measures come from factorlab.factors.CATALOG. The selection period alone picks
whether any measure replaces the incumbent 20-session blend; the holdout is reported.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from experiments.market_version import checksum
from experiments.two_year_inference import block_means
from experiments.two_year_rankings import (
    EXECUTION,
    GZIP_OPTIONS,
    TABLES,
    MarketTape,
    allocate,
    prepare,
    read_frame,
    replay,
    retain,
)
from factorlab.artifacts import write_json
from factorlab.factors import CATALOG, compute

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "configs/market-data/lowvol-two-year.json"
FACTOR_SOURCES = (
    ROOT / "src/factorlab/factors/__init__.py",
    ROOT / "src/factorlab/factors/price_volume.py",
)
SESSIONS_PER_YEAR = 242


def number(value):
    """JSON-safe float: NaN and infinities become null."""
    value = float(value)
    return value if np.isfinite(value) else None


def source_key(path):
    path = Path(path).resolve()
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else path.name


def load_protocol(path):
    protocol = json.loads(Path(path).read_text(encoding="utf-8"))
    measures = protocol["measures"]
    if protocol["incumbent"] != "blend_vol20" or "vol20" not in measures:
        raise ValueError("The incumbent must be the 20-session total-volatility blend")
    for key, spec in measures.items():
        if not key.isidentifier() or spec["factor"] not in CATALOG:
            raise ValueError(f"Unknown risk measure {key}: {spec}")
    if not 0 < protocol["filter_share"] < 1:
        raise ValueError("filter_share must lie strictly between 0 and 1")
    return protocol


def market_series(benchmark, dates):
    levels = benchmark.assign(date=pd.to_datetime(benchmark.date)).set_index("date")
    market = levels["return"].reindex(dates)
    if market.isna().any() or not np.isfinite(market.to_numpy()).all():
        raise ValueError("Benchmark returns must cover every panel session, warmup included")
    return market


def risk_measures(frame, market, dates, measures):
    """Return catalog safety scores (higher is safer) indexed like the replay frame."""
    long = frame.adj_return.rename("return").reset_index()
    long = long.rename(columns={"stock_code": "symbol"})
    long["market_return"] = long.date.map(market)
    scores = {}
    for key, spec in measures.items():
        result = compute(long, spec["factor"], calendar=dates,
                         parameters=spec.get("parameters", {}))
        scores[key] = result.set_index(["date", "symbol"]).value
    table = pd.DataFrame(scores)
    table.index = table.index.set_names(["date", "stock_code"])
    return table.reindex(frame.index)


def common_pool(score, measures):
    """Restrict to names with every measure and recompute within-industry percentiles."""
    keys = list(measures.columns)
    joined = score[["value", "industry"]].join(measures)
    complete = joined[keys].notna().all(axis=1)
    dates = joined.index.get_level_values("date")
    coverage = pd.DataFrame({"eligible": 1, "common_pool": complete})
    for key in keys:
        coverage[f"missing_{key}"] = joined[key].isna()
    coverage = coverage.groupby(dates).sum().rename_axis("date")
    pool = joined[complete].copy()
    groups = pool.groupby([pool.index.get_level_values("date"), pool.industry])
    pool["ep_pct"] = groups["value"].rank(pct=True)
    for key in keys:
        pool[f"safe_{key}"] = groups[key].rank(pct=True)
        pool[f"blend_{key}"] = (pool.ep_pct + pool[f"safe_{key}"]) / 2
    return pool, coverage


def arm_specs(keys):
    """Map each arm to (ordering column, optional safety gate column)."""
    specs = {"ep": ("ep_pct", None)}
    for key in keys:
        specs[f"risk_{key}"] = (f"safe_{key}", None)
        specs[f"blend_{key}"] = (f"blend_{key}", None)
        specs[f"filter_{key}"] = ("ep_pct", f"safe_{key}")
    return specs


def target_books(dates, frame, pool, start, cfg, specs, share):
    first = dates.get_loc(pd.Timestamp(start))
    seats = allocate(pool.loc[dates[first - 1]].industry, cfg["max_positions"])
    books = {arm: {} for arm in specs}
    previous = {}
    for i in range(first, len(dates)):
        signal, trade = dates[i - 1], dates[i]
        day = pool.loc[signal]
        members = frame.loc[trade].member.eq(True)
        groups = dict(tuple(day.groupby("industry", sort=False)))
        for arm, (key, gate) in specs.items():
            chosen = []
            for sector, n in seats[seats.gt(0)].items():
                local = groups.get(sector)
                if local is None:
                    previous[arm, sector] = []
                    continue
                if gate is not None:
                    local = local[local[gate].gt(share)]
                ordered = local.sort_values(key, ascending=False, kind="stable").index.tolist()
                latest = retain(ordered, previous.get((arm, sector), []), n)
                previous[arm, sector] = latest
                chosen.extend(latest)
            # Names deleted from the index at the open are blocked, as in the base replay.
            books[arm][trade] = [code for code in chosen if members.get(code, False)]
    return seats, books


def forward_labels(frame, horizon, return_horizons):
    returns = frame.adj_return.unstack()
    log_return = np.log1p(returns)
    labels = {"future_volatility": -returns.rolling(horizon, min_periods=horizon)
              .std().shift(-horizon)}
    peak = pd.DataFrame(0.0, index=returns.index, columns=returns.columns)
    worst = peak.copy()
    for k in range(1, horizon + 1):
        path = log_return.rolling(k, min_periods=k).sum().shift(-k)
        peak = np.maximum(peak, path)
        worst = np.minimum(worst, path - peak)
    labels["future_drawdown"] = np.expm1(worst)
    tradable = frame.tradable.eq(True)
    open_gap = frame.open.where(tradable).unstack().div(
        frame.preclose.where(frame.preclose.gt(0)).unstack())
    for h in return_horizons:
        between = log_return.rolling(h, min_periods=h).sum().shift(-h)
        labels[f"future_return_{h}"] = (np.exp(between) * open_gap.shift(-h - 1)
                                        / open_gap.shift(-1) - 1)
    return pd.DataFrame({name: table.stack(future_stack=True)
                         for name, table in labels.items()})


def industry_ic(sample, score, label):
    keys = [sample.index.get_level_values("date"), sample.industry]
    ranks = sample.groupby(keys)[[score, label]].rank(pct=True)
    ranks -= ranks.groupby(keys).transform("mean")
    sums = pd.DataFrame({"cross": ranks[score] * ranks[label], "x2": ranks[score] ** 2,
                         "y2": ranks[label] ** 2}).groupby(level="date").sum()
    return (sums.cross / np.sqrt(sums.x2 * sums.y2)).replace([np.inf, -np.inf], np.nan).dropna()


def period_slices(index, split):
    return {"all": index, "selection": index[index <= split], "holdout": index[index > split]}


def summarize_ic(series, split, bootstrap):
    out = {}
    for period, dates in period_slices(series.index, split).items():
        values = series.loc[dates]
        if len(values) >= bootstrap["block_sessions"]:
            out[period] = block_means(values, block=bootstrap["block_sessions"],
                                      draws=bootstrap["draws"])
        else:
            out[period] = {"n": int(len(values)),
                           "mean": float(values.mean()) if len(values) else None}
    return out


def prediction_tables(pool, labels, keys, first_signal, split, bootstrap):
    sample = pool.join(labels, how="left")
    sample = sample[sample.index.get_level_values("date") >= first_signal]
    by_date, estimates = [], {}
    for key in keys:
        for label in labels.columns:
            rows = sample[[key, label, "industry"]].dropna()
            ic = industry_ic(rows, key, label)
            by_date.append(pd.DataFrame({"signal_date": ic.index, "measure": key,
                                         "label": label, "industry_rank_ic": ic.to_numpy()}))
            estimates.setdefault(key, {})[label] = summarize_ic(ic, split, bootstrap)
    return pd.concat(by_date, ignore_index=True), estimates


def period_metrics(daily, pnl, benchmark, capital, split):
    pivot = {name: daily.pivot(index="date", columns="arm", values=name).sort_index()
             for name in ("nav", "return", "fees", "slippage", "half_turnover")}
    nav = pivot["nav"]
    market = benchmark.assign(date=pd.to_datetime(benchmark.date)).set_index("date")
    market = market["return"].reindex(nav.index)
    if market.isna().any():
        raise ValueError("Incomplete benchmark")
    opening = nav.shift(1, fill_value=capital)
    rows = []
    for period, dates in period_slices(nav.index, split).items():
        if not len(dates):
            continue
        window = pnl[pnl.date.isin(dates)]
        by_code = window.groupby(["arm", "code"]).net_pnl.sum()
        by_sector = window.groupby(["arm", "industry"], dropna=False).net_pnl.sum()
        benchmark_return = float((1 + market.loc[dates]).prod() - 1)
        for arm in nav.columns:
            start = float(opening.at[dates[0], arm])
            path = nav.loc[dates, arm].to_numpy(dtype=float)
            peaks = np.maximum.accumulate(np.r_[start, path])[1:]
            daily_return = pivot["return"].loc[dates, arm]
            spread = daily_return.std(ddof=1)
            cost = float(pivot["fees"].loc[dates, arm].sum()
                         + pivot["slippage"].loc[dates, arm].sum())
            net = path[-1] / start - 1
            codes = (by_code.loc[arm] if arm in by_code.index.get_level_values(0)
                     else pd.Series(dtype=float))
            sectors = (by_sector.loc[arm] if arm in by_sector.index.get_level_values(0)
                       else pd.Series(dtype=float))
            top = sectors.idxmax() if len(sectors) else None
            top_pnl = float(sectors.max()) if len(sectors) else 0.0
            rows.append({
                "period": period, "arm": arm, "start": dates[0], "end": dates[-1],
                "sessions": len(dates), "net_return": net,
                "excess_vs_H00905": net - benchmark_return,
                "max_drawdown": float((path / peaks - 1).min()),
                "annual_volatility": float(spread * np.sqrt(SESSIONS_PER_YEAR)),
                "sharpe": (float(daily_return.mean() / spread * np.sqrt(SESSIONS_PER_YEAR))
                           if spread > 0 else np.nan),
                "half_turnover": float(pivot["half_turnover"].loc[dates, arm].sum()),
                "costs": cost,
                "fixed_path_double_cost_return": net - cost / start,
                "fixed_path_no_cost_return": net + cost / start,
                "securities_held": int(len(codes)),
                "loss_share": float((codes < 0).mean()) if len(codes) else np.nan,
                "top_industry": top,
                "net_return_ex_top_industry": net - top_pnl / start,
            })
    return pd.DataFrame(rows)


def choose(summary, protocol):
    """Apply the frozen selection rule to selection-period metrics only."""
    rule, incumbent = protocol["selection_rule"], protocol["incumbent"]
    chosen_period = summary[summary.period.eq(rule["period"])].set_index("arm")
    base = chosen_period.loc[incumbent]
    checks = []
    for arm, row in chosen_period.iterrows():
        if arm == incumbent or not arm.startswith(("blend_", "filter_")):
            continue
        passed = {
            "shallower_drawdown": bool(row.max_drawdown > base.max_drawdown),
            "higher_sharpe": bool(row.sharpe > base.sharpe),
            "return_within_tolerance": bool(
                row.net_return >= base.net_return - rule["net_return_tolerance"]),
        }
        checks.append({"arm": arm, "qualified": all(passed.values()), **passed,
                       "net_return": number(row.net_return),
                       "max_drawdown": number(row.max_drawdown), "sharpe": number(row.sharpe)})
    qualified = sorted((c for c in checks if c["qualified"]),
                       key=lambda c: (-(c["sharpe"] or 0.0), c["arm"]))
    chosen = qualified[0]["arm"] if qualified else incumbent
    holdout = summary[summary.period.eq("holdout")].set_index("arm")
    compare = [arm for arm in dict.fromkeys([chosen, incumbent, "ep"]) if arm in holdout.index]
    return {
        "rule_period": rule["period"], "incumbent": incumbent, "chosen": chosen,
        "replaces_incumbent": chosen != incumbent,
        "incumbent_selection_metrics": {k: number(base[k]) for k in
                                        ("net_return", "max_drawdown", "sharpe")},
        "checks": checks,
        "holdout_after_choice": {
            arm: {k: number(holdout.at[arm, k]) for k in
                  ("net_return", "max_drawdown", "sharpe", "loss_share")}
            for arm in compare
        },
    }


def run(panel_path, benchmark_path, out, mode, *, protocol_path=PROTOCOL,
        execution_path=EXECUTION):
    sources = (panel_path, benchmark_path, protocol_path, execution_path,
               Path(__file__), *FACTOR_SOURCES)
    sources = tuple(Path(p) for p in sources)
    hashes = {source_key(p): checksum(p) for p in sources}
    cfg = json.loads(Path(execution_path).read_bytes())
    protocol = load_protocol(protocol_path)
    start, end = protocol["evaluation_start"], protocol["evaluation_end"]
    split = pd.Timestamp(protocol["selection_end"])
    panel = read_frame(panel_path)
    benchmark = read_frame(benchmark_path)
    if mode == "strict" and not {"action", "cash_per_share", "pay_date"} <= set(panel.columns):
        raise ValueError("Strict execution requires a corporate-action inventory")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError("Choose a new output directory")
    out.mkdir(parents=True, exist_ok=True)
    dates, frame, score, eligibility = prepare(panel, start, end, cfg)
    del panel
    print("Computing catalog risk measures", flush=True)
    measures = risk_measures(frame, market_series(benchmark, dates), dates,
                             protocol["measures"])
    keys = list(protocol["measures"])
    pool, coverage = common_pool(score, measures)
    eligibility.to_csv(out / "eligibility.csv")
    coverage.to_csv(out / "measure-coverage.csv")
    specs = arm_specs(keys)
    seats, books = target_books(dates, frame, pool, start, cfg, specs,
                                protocol["filter_share"])
    seats.rename("seats").to_csv(out / "industry-seats.csv")
    pd.DataFrame(
        ((day, arm, code) for arm, plan in books.items() for day, codes in plan.items()
         for code in codes),
        columns=["trade_date", "arm", "stock_code"],
    ).to_csv(out / "targets.csv.gz", index=False, compression=GZIP_OPTIONS)
    print("Scoring risk prediction", flush=True)
    risk = protocol["risk_prediction"]
    labels = forward_labels(frame, risk["horizon"], protocol["return_prediction"]["horizons"])
    first_signal = dates[dates.get_loc(pd.Timestamp(start)) - 1]
    ic_by_date, ic = prediction_tables(pool, labels, keys, first_signal, split,
                                       risk["bootstrap"])
    ic_by_date.to_csv(out / "risk-ic-by-date.csv.gz", index=False, compression=GZIP_OPTIONS)
    write_json(out / "risk-ic.json", {"bootstrap": risk["bootstrap"], "estimates": ic})
    tape = MarketTape(frame)
    tables = {name: [] for name in TABLES}
    for arm, book in books.items():
        history = replay(arm, book, tape, dates, cfg, mode)
        for name, values in zip(TABLES, history):
            tables[name].extend(values)
        print(f"{arm}: {history[0][-1][2]:.2f}", flush=True)
    tables = {name: pd.DataFrame(rows, columns=TABLES[name]) for name, rows in tables.items()}
    for name, table in tables.items():
        table.to_csv(out / f"{name}.csv.gz", index=False, compression=GZIP_OPTIONS)
    summary = period_metrics(tables["daily"], tables["pnl"], benchmark, cfg["initial_cash"],
                             split)
    summary.to_csv(out / "summary.csv", index=False)
    (tables["pnl"].groupby(["arm", "industry"], dropna=False).net_pnl.sum()
     .unstack(fill_value=0).to_csv(out / "industry-pnl.csv"))
    selection = choose(summary, protocol)
    write_json(out / "selection.json", selection)
    if hashes != {source_key(p): checksum(p) for p in sources}:
        raise ValueError("An input changed during the run")
    receipt = {
        "mode": mode, "protocol": protocol, "config": cfg, "start": start, "end": end,
        "sessions": len(next(iter(books.values()))), "arms": list(books),
        "chosen": selection["chosen"], "inputs": hashes,
        "outputs": {p.name: checksum(p) for p in sorted(out.iterdir())},
    }
    write_json(out / "run.json", receipt)
    print(json.dumps({"chosen": selection["chosen"],
                      "holdout_after_choice": selection["holdout_after_choice"]}, indent=2),
          flush=True)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("panel", "benchmark", "out"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--mode", choices=["strict", "reference_proxy"], required=True)
    parser.add_argument("--protocol", type=Path, default=PROTOCOL)
    args = parser.parse_args()
    run(args.panel, args.benchmark, args.out, args.mode, protocol_path=args.protocol)
