"""Run continuous, self-financing cash/value portfolios and compute quarter-level rank IC."""

import argparse
import json
import warnings
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from .broad01_deep_replay import simulate
from .cash_value_attribution import exclusions
from .cash_value_panel import (
    ALIAS,
    CACHE,
    CFG,
    DEST,
    FACTORS,
    RIGHTS,
    join_filings,
    select_books,
    sha,
)


def correlations(frame):
    rows = []
    for date, data in frame.groupby("date"):
        for horizon in CFG["ic_horizons"]:
            for name in FACTORS:
                sample = data.dropna(subset=[name, f"r{horizon}"]).copy()
                ranks = sample[[name, f"r{horizon}"]].rank()
                raw = ranks.iloc[:, 0].corr(ranks.iloc[:, 1])
                residual = ranks - ranks.groupby(sample.industry).transform("mean")
                net = residual.iloc[:, 0].corr(residual.iloc[:, 1])
                rows.append((date, name, horizon, len(data), len(ranks), raw, net))
    return pd.DataFrame(
        rows,
        columns=[
            "date",
            "factor",
            "horizon",
            "eligible",
            "labelled",
            "rank_ic",
            "industry_residual_ic",
        ],
    )


def ic_summary(periods):
    out = []
    for label, subset in [
        ("all", periods),
        ("early", periods[periods.date.lt(CFG["split_first_late_signal"])]),
        ("late", periods[periods.date.ge(CFG["split_first_late_signal"])]),
        ("may", periods[periods.date.dt.month.eq(5)]),
    ]:
        for (name, horizon), g in subset.groupby(["factor", "horizon"]):
            # Resample May-to-next-Feb reporting vintages as clusters because earnings inputs repeat.
            vintage = g.date.dt.year - g.date.dt.month.lt(5).astype(int)
            sums = g.rank_ic.groupby(vintage).agg(["sum", "count"])
            draws = np.random.default_rng(20261210).integers(
                0, len(sums), size=(5000, len(sums))
            )
            boot = sums["sum"].to_numpy()[draws].sum(axis=1) / sums["count"].to_numpy()[
                draws
            ].sum(axis=1)
            lo, hi = np.quantile(boot, [0.025, 0.975])
            out.append(
                (
                    label,
                    name,
                    horizon,
                    g.rank_ic.count(),
                    len(sums),
                    g.rank_ic.mean(),
                    g.industry_residual_ic.mean(),
                    g.rank_ic.gt(0).sum(),
                    lo,
                    hi,
                )
            )
    return pd.DataFrame(
        out,
        columns=[
            "period",
            "factor",
            "horizon",
            "score_dates",
            "annual_vintages",
            "mean_ic",
            "mean_industry_residual_ic",
            "positive_dates",
            "cluster_low",
            "cluster_high",
        ],
    )


def portfolio_metrics(g, calendar):
    daily = g.set_index("date").sort_index().reindex(calendar)
    initial = CFG["initial_cash"]
    daily.nav = daily.nav.ffill().fillna(initial)
    daily.equity = daily.equity.ffill().fillna(0)
    returns = daily.nav.pct_change()
    subsets = {
        "all": daily.index > daily.index[0],
        "early": (daily.index > daily.index[0])
        & (daily.index <= CFG["split_first_late_signal"]),
        "late": daily.index > CFG["split_first_late_signal"],
    }
    output = []
    for period, mask in subsets.items():
        r = returns[mask].dropna()
        previous = daily.nav.shift().at[r.index[0]]
        last = daily.nav.at[r.index[-1]]
        wealth = np.r_[previous, daily.loc[r.index, "nav"]]
        first_day = daily.index[daily.index.get_loc(r.index[0]) - 1]
        years = (r.index[-1] - first_day).days / 365.25
        vol = r.std(ddof=1) * np.sqrt(CFG["annual_trading_days"])
        rf_daily = (1 + CFG["rf_annual"]) ** (1 / CFG["annual_trading_days"]) - 1
        sharpe = (
            (r.mean() - rf_daily) * CFG["annual_trading_days"] / vol
            if vol > 0
            else np.nan
        )
        output.append(
            {
                "period": period,
                "from_close": first_day.date(),
                "through_close": r.index[-1].date(),
                "sessions": len(r),
                "total_return": last / previous - 1,
                "cagr": (last / previous) ** (1 / years) - 1,
                "volatility": vol,
                "sharpe": sharpe,
                "max_drawdown": (wealth / np.maximum.accumulate(wealth) - 1).min(),
                "mean_equity": (
                    daily.loc[r.index, "equity"] / daily.loc[r.index, "nav"]
                ).mean(),
                "annual_turnover": daily.loc[r.index, "half_turnover"].sum() / years,
                "fees": daily.loc[r.index, "fees"].sum(),
                "slippage": daily.loc[r.index, "slippage"].sum(),
            }
        )
    return output


def calendars(frame, days):
    schedules = {}
    for schedule in ["quarterly", "may60"]:
        targets, weights = {}, {}
        for dt, g in frame.groupby("date"):
            if schedule == "may60" and dt.month != 5:
                continue
            k = days.get_loc(dt)
            entry = days[k + 1]
            chosen = select_books(g, CFG["positions"])
            for name, names in chosen.items():
                targets.setdefault(name, {})[entry] = names
                weights.setdefault(name, {})[entry] = (
                    len(g) if name == "equal_weight" else CFG["positions"]
                )
                if schedule == "may60":
                    targets[name][days[k + 61]] = []
                    weights[name][days[k + 61]] = 0
        for name, arm_targets in targets.items():
            for dt in days[(days >= CFG["last_exit"]) & (days <= CFG["mark_through"])]:
                arm_targets[dt] = []
                weights[name][dt] = 0
        schedules[schedule] = targets, weights
    return schedules


def run(filings, action_file, dest):
    dest.mkdir(exist_ok=True, parents=True)
    filings_sha = sha(filings)
    frame = join_filings(filings)
    if sha(filings) != filings_sha:
        raise ValueError("Filing snapshot changed while reading")
    frame.to_csv(dest / "scores.csv", index=False, float_format="%.17g")
    period_ic = correlations(frame)
    period_ic.to_csv(dest / "rank-ic-by-date.csv", index=False, float_format="%.12g")
    ic_summary(period_ic).to_csv(
        dest / "rank-ic-summary.csv", index=False, float_format="%.12g"
    )
    days = pd.DatetimeIndex(pd.read_csv(CACHE / "calendar.csv").date)
    calendar = days[(days >= CFG["first_signal"]) & (days <= CFG["mark_through"])]
    with duckdb.connect() as db:
        tape_frame = db.sql(
            """SELECT * FROM read_parquet(?) WHERE code IN (SELECT unnest(?))
                     ORDER BY date,code""",
            params=[str(CACHE / "bars.parquet"), sorted(frame.code.unique())],
        ).df()
    tape_frame["volume"] = tape_frame.volume.astype(float)
    tape_frame["trade_status"] = tape_frame.trade_status.fillna(0)
    tape_frame["is_st"] = tape_frame.is_st.fillna(1)
    tape = {
        day: {r.code: r for r in group.itertuples(index=False)}
        for day, group in tape_frame.groupby("date")
    }
    a = pd.read_csv(
        action_file,
        dtype={"stock_code": str},
        parse_dates=["date", "pay_date", "share_credit_date", "share_listing_date"],
    )
    a["stock_code"] = a.stock_code.replace(ALIAS)
    a["share_listing_date"] = a.share_listing_date.fillna(a.share_credit_date)
    if a.duplicated(["date", "stock_code"]).any():
        raise ValueError("Duplicate action")
    actions = {(r.date, r.stock_code): r for r in a.itertuples(index=False)}
    metrics, nav, trades, events, chosen, failures = [], [], [], [], [], []
    schedules = calendars(frame, days)
    baseline = {}
    for schedule, (targets, weights) in schedules.items():
        for name, target in targets.items():
            for dt, codes in target.items():
                chosen.extend((schedule, name, dt, code) for code in codes)
            for mult in CFG["cost_multipliers"]:
                ledgers = simulate(
                    name,
                    target,
                    tape,
                    actions,
                    days,
                    mult,
                    CFG,
                    schedule,
                    seat_counts=weights[name],
                    unsubscribed_rights=RIGHTS,
                    round_partial_lots=True,
                )
                if mult == 1 and schedule == "quarterly":
                    baseline[name] = {
                        k: ledgers[k] for k in ("nav", "orders", "actions")
                    }
                g = ledgers["nav"]
                for row in portfolio_metrics(g, calendar):
                    row.update(schedule=schedule, arm=name, cost_multiple=mult)
                    metrics.append(row)
                initial_row = {
                    "era": schedule,
                    "arm": name,
                    "cost_multiplier": mult,
                    "date": calendar[0],
                    "nav": CFG["initial_cash"],
                    "cash": CFG["initial_cash"],
                    "equity": 0,
                    "receivables": 0,
                    "stale_value": 0,
                    "positions": 0,
                    "fees": 0,
                    "slippage": 0,
                    "half_turnover": 0,
                }
                nav.extend([pd.DataFrame([initial_row]), g])
                trades.append(ledgers["orders"])
                events.append(ledgers["actions"])
                terminal = g.iloc[-1]
                if terminal.equity or terminal.receivables:
                    failures.append(
                        (schedule, name, mult, terminal.equity, terminal.receivables)
                    )
    pd.DataFrame(metrics).to_csv(
        dest / "performance.csv", index=False, float_format="%.12g"
    )
    for table, filename in [(nav, "nav"), (trades, "orders"), (events, "events")]:
        # One ledger per cost assumption, including empty allocations and denied orders.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            joined = pd.concat([part for part in table if len(part)], ignore_index=True)
        joined.to_csv(
            dest / f"{filename}.csv.gz",
            index=False,
            float_format="%.12g",
            compression={"method": "gzip", "mtime": 0},
        )
    pd.DataFrame(chosen, columns=["schedule", "arm", "entry", "code"]).to_csv(
        dest / "selections.csv", index=False
    )
    proxies = (
        pd.concat(events)
        .query("method=='reference_reset_proxy'")[["date", "code"]]
        .drop_duplicates()
    )
    events_held = pd.concat(events)
    held = events_held.loc[
        events_held.method.isin(["dividend_receivable", "share_allocation"]),
        ["date", "code"],
    ].drop_duplicates()
    audit = held.merge(a.rename(columns={"stock_code": "code"}), on=["date", "code"])
    missing = audit[
        (audit.cash_per_share.gt(0) & audit.pay_date.isna())
        | (audit.bonus_ratio.gt(0) & audit.share_listing_date.isna())
    ]
    missing.to_csv(dest / "unverified-dates.csv", index=False)
    proxies.to_csv(dest / "unexplained-resets.csv", index=False)
    print(
        "Unsettled terminal balances",
        failures,
        "missing settlement dates",
        len(missing),
        "reference proxies",
        len(proxies),
        flush=True,
    )
    if not failures and missing.empty and proxies.empty:
        pnl, tests = exclusions(
            frame, baseline, schedules["quarterly"], tape, actions, days
        )
        pnl.to_csv(dest / "stock-pnl.csv", float_format="%.12g")
        tests.to_csv(dest / "exclusions.csv", index=False, float_format="%.12g")
    receipt = {
        "market": json.loads((CACHE / "market-inputs.json").read_text()),
        "filings_sha256": filings_sha,
        "action_sha256": sha(action_file),
        "protocol_sha256": sha(DEST / "protocol.json"),
        "unsettled": failures,
        "unverified_held_action_dates": len(missing),
        "unexplained_held_resets": len(proxies),
    }
    (dest / "replay-receipt.json").write_text(
        json.dumps(receipt, default=str, indent=2) + "\n"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--filings", type=Path, default=DEST / "filings.csv")
    p.add_argument("--actions", type=Path, default=DEST / "actions.csv")
    p.add_argument("--out", type=Path, default=DEST)
    args = p.parse_args()
    run(args.filings, args.actions, args.out)
