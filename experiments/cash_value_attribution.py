"""Reconcile closed quarterly books and rerun exclusions without reallocating empty seats."""

import pandas as pd

from .broad01_deep_replay import simulate
from .cash_value_panel import CFG, RIGHTS


def contributions(orders, events, final, sectors):
    tickets = orders.loc[orders.reason.eq("filled")].copy()
    tickets["net"] = (
        tickets.gross.where(tickets.side.eq("sell"), -tickets.gross) - tickets.fees
    )
    # Realized sale cash already includes stock dividends. Only cash entries are added.
    extra = events.loc[
        events.method.isin(
            ["dividend_receivable", "fractional_share_proxy", "reference_reset_proxy"]
        )
    ]
    out = (
        tickets.groupby("code")
        .net.sum()
        .add(extra.groupby("code").amount.sum(), fill_value=0)
    )
    if abs(out.sum() - (final - CFG["initial_cash"])) > 0.02:
        raise ValueError(
            "Per-security cash flows do not agree with the final liquidated account"
        )
    return out.rename("pnl").to_frame().join(sectors)


def exclusions(frame, baseline, schedule, tape, actions, days):
    sectors = (
        frame.sort_values("date").drop_duplicates("code").set_index("code").industry
    )
    by_code = {}
    for arm, ledger in baseline.items():
        by_code[arm] = contributions(
            ledger["orders"], ledger["actions"], ledger["nav"].nav.iat[-1], sectors
        )
    pnl = (
        pd.DataFrame({name: g.pnl for name, g in by_code.items()})
        .fillna(0)
        .join(sectors)
    )
    tests = []
    targets, weights = schedule
    for combo in ("blend", "screen"):
        gap = pnl[combo] - pnl.ep
        peak_code = gap.idxmax()
        sector_diff = gap.groupby(pnl.industry).sum()
        peak_sector = sector_diff.idxmax()
        for kind, label, dropped, contribution in [
            ("stock", peak_code, {peak_code}, gap.at[peak_code]),
            (
                "industry",
                peak_sector,
                set(pnl.index[pnl.industry.eq(peak_sector)]),
                sector_diff.at[peak_sector],
            ),
        ]:
            values = {}
            for arm in (combo, "ep"):
                target = {
                    dt: [c for c in names if c not in dropped]
                    for dt, names in targets[arm].items()
                }
                result = simulate(
                    arm,
                    target,
                    tape,
                    actions,
                    days,
                    1,
                    CFG,
                    "excluded",
                    seat_counts=weights[arm],
                    unsubscribed_rights=RIGHTS,
                    round_partial_lots=True,
                )
                last = result["nav"].iloc[-1]
                if (
                    last.equity
                    or last.receivables
                    or result["actions"].method.eq("reference_reset_proxy").any()
                ):
                    raise ValueError("Unreconciled exclusion book")
                values[arm] = last.nav / CFG["initial_cash"] - 1
            tests.append(
                (
                    combo,
                    kind,
                    label,
                    contribution / CFG["initial_cash"],
                    values[combo],
                    values["ep"],
                    values[combo] - values["ep"],
                )
            )
    return pnl, pd.DataFrame(
        tests,
        columns=[
            "combo",
            "exclusion",
            "removed",
            "original_contribution",
            "combo_return",
            "ep_return",
            "spread",
        ],
    )
