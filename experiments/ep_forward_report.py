"""Read the immutable prospective ledger and attribute calendar-month performance."""

import argparse
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from .ep_forward_ledger import CST, calendar, events, ledger, verify_protocol


def summarize(root, as_of):
    protocol = verify_protocol()
    initial = protocol["initial_cash"]
    arms = protocol["arms"]
    treated, peers = arms[0], arms[1:]
    with ledger(root / "ledger.sqlite3", protocol, False) as db:
        history, tip = events(db, protocol)
    books = [r for k, d, r in history if k == "settlement" and d <= as_of.isoformat()]
    report = {
        "as_of": as_of.isoformat(),
        "last_booked": books[-1]["date"] if books else None,
        "booked_sessions": len(books),
        "dated_comparisons": sum(r["official_observation"] for r in books),
        "event_chain_at_read": tip,
    }
    now = datetime.now(CST)
    cutoff_day = (
        now.date() if now.time() >= time(16) else now.date() - timedelta(days=1)
    )
    through = min(as_of, cutoff_day)
    first = date.fromisoformat(protocol["first_signal_date"])
    sealed = {d for k, d, _ in history if k == "signal"}
    expected = calendar().sessions_in_range(first, through) if through >= first else []
    report["missed_signal_dates"] = [
        str(d.date()) for d in expected if str(d.date()) not in sealed
    ]
    scheduled = [
        r["trade_date"]
        for k, d, r in history
        if k == "signal" and d <= as_of.isoformat()
    ]
    first_trade = min(scheduled) if scheduled else None
    booked_dates = {b["date"] for b in books}
    marks = (
        calendar().sessions_in_range(first_trade, through)
        if first_trade and first_trade <= through.isoformat()
        else []
    )
    report["unsettled_dates"] = [
        str(d.date()) for d in marks if str(d.date()) not in booked_dates
    ]
    if not books:
        return {**report, "performance": None}
    daily = pd.DataFrame([x for b in books for x in b["daily"]])
    daily["date"] = pd.to_datetime(daily.date)
    nav = daily.pivot(index="date", columns="arm", values="nav").sort_index()[arms]
    equity = daily.pivot(index="date", columns="arm", values="equity").reindex_like(nav)
    positions = pd.DataFrame([p for b in books for p in b["pnl"]])
    if not positions.empty:
        positions["date"] = pd.to_datetime(positions.date)
    periods = {}
    monthly = nav.index.to_period("M")
    for key, mask in [
        ("cumulative", nav.index.notna()),
        *[(str(m), monthly == m) for m in monthly.unique()],
    ]:
        days = nav.index[mask]
        before = nav.index[nav.index < days[0]]
        start = nav.loc[before[-1]] if len(before) else pd.Series(initial, index=arms)
        end = nav.loc[days[-1]]
        # The composite holds five equal initial cash books; do not rebalance it monthly.
        tr = end[treated] / start[treated] - 1
        cr = end[peers].sum() / start[peers].sum() - 1
        weights = equity.loc[days, peers].sum(axis=1) / nav.loc[days, peers].sum(axis=1)
        rows = daily[daily.date.isin(days)]
        result = {
            "start": str(days[0].date()),
            "end": str(days[-1].date()),
            "sessions": len(days),
            "treated_return": tr,
            "composite_return": cr,
            "net_spread": tr - cr,
            "treated_mean_exposure": float(
                (equity.loc[days, treated] / nav.loc[days, treated]).mean()
            ),
            "composite_mean_exposure": float(weights.mean()),
            "fees_yuan_by_book": rows.groupby("arm").fees.sum().to_dict(),
            "slippage_yuan_by_book": rows.groupby("arm").slippage.sum().to_dict(),
            "days_without_fresh_decision": sum(
                b["signal_hash"] is None
                for b in books
                if pd.Timestamp(b["date"]) in days
            ),
        }
        result["mean_exposure_difference"] = (
            result["treated_mean_exposure"] - result["composite_mean_exposure"]
        )
        if not positions.empty:
            p = (
                positions[positions.date.isin(days)]
                .pivot_table(
                    index="industry",
                    columns="arm",
                    values="net_pnl",
                    aggfunc="sum",
                    fill_value=0,
                    dropna=False,
                )
                .reindex(columns=arms, fill_value=0)
            )
            spread = (
                p[treated] / start[treated] - p[peers].sum(axis=1) / start[peers].sum()
            ).sort_values(ascending=False)
            if len(spread):
                result.update(
                    {
                        "industry_contributions": spread.to_dict(),
                        "largest_contributing_industry": spread.index[0],
                        "spread_ex_largest_no_reallocation": tr
                        - cr
                        - float(spread.iloc[0]),
                    }
                )
        periods[key] = result
    return {**report, "performance": periods}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("datasets/ep_forward"))
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    print(json.dumps(summarize(args.root, args.as_of), ensure_ascii=False, indent=2))
