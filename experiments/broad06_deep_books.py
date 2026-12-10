"""Long-only, separately financed books for the locked early industry-delay comparison."""

import json
from collections import defaultdict
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from . import broad06_delay as pilot
from . import sector_shock_pilot as source


def fees(notional, day, selling, multiple, cfg):
    transfer = (
        cfg["transfer_bp_before_20220429"]
        if day < pd.Timestamp("2022-04-29")
        else cfg["transfer_bp_after"]
    )
    tax = 0
    if selling:
        tax = (
            cfg["stamp_sale_bp_before_20230828"]
            if day < pd.Timestamp("2023-08-28")
            else cfg["stamp_sale_bp_after"]
        )
    return round(
        multiple
        * (
            max(cfg["minimum_commission_cny"], notional * cfg["commission_bp"] / 10000)
            + notional * (transfer + tax) / 10000
        ),
        2,
    )


def trade_quote(p, t, j, shares, selling, multiple, cfg):
    raw = (p["close"] if selling else p["open"])[t, j]
    prior_vol = p["volume"][t - 1, j]
    if not np.isfinite(raw) or raw <= 0 or p["trade_status"][t, j] != 1:
        return None, "suspended_or_missing"
    if not selling and p["is_st"][t, j] != 0:
        return None, "st_entry"
    lo, hi = p["down"][t, j], p["up"][t, j]
    if not np.isfinite(lo + hi) or raw < lo - 0.00001 or raw > hi + 0.00001:
        return None, "outside_price_band"
    if (selling and raw <= lo + 0.000001) or (not selling and raw >= hi - 0.000001):
        return None, "limit_locked"
    if (
        not np.isfinite(prior_vol)
        or p["trade_status"][t - 1, j] != 1
        or shares > prior_vol * cfg["volume_cap"]
    ):
        return None, "past_volume_cap"
    slip = cfg["slippage_bp"] * multiple / 10000
    modeled = (
        max(lo, np.floor(raw * (1 - slip) * 100 + 1e-8) / 100)
        if selling
        else min(hi, np.ceil(raw * (1 + slip) * 100 - 1e-8) / 100)
    )
    return (modeled, abs(raw - modeled) * shares), None


def order_units(budget, closing_price, code):
    if not np.isfinite(closing_price) or closing_price <= 0:
        return 0
    floor = int(budget / closing_price)
    if code.startswith("68"):
        return floor if floor >= 200 else 0
    return floor // 100 * 100


def simulate(days, p, chosen, scans, arm, multiple, cfg, conversions=None):
    grouped = {int(k): v for k, v in chosen.groupby("index", sort=True)}
    cash = float(cfg["initial_cash_cny"])
    accrual = 0.0
    pending = defaultdict(float)
    holdings, scheduled = {}, []
    daily, orders = [], []
    fees_paid, slip_paid = 0.0, 0.0
    prev_nav = cash
    for t in range(int(scans["index"].iloc[0]), len(days)):
        day = days[t]
        paid = pending.pop(t, 0.0)
        cash += paid
        accrual -= paid
        bought, sold = 0.0, 0.0
        for old, new, ratio, new_code in (conversions or {}).get(t, ()):
            if old in holdings:
                if new in holdings:
                    raise ValueError("Multiple lots require consolidation before conversion")
                lot = holdings.pop(old)
                lot["qty_before_conversion"] = lot["qty"]
                lot["qty"] = int(np.floor(lot["qty"] * ratio + 1e-10))
                lot["exit_security"] = new_code
                lot["mark"] = p["preclose"][t, new]
                holdings[new] = lot
        # Ex-day reference reset is booked as a signed cash-equivalent receivable, unavailable for 20 sessions.
        for j, lot in holdings.items():
            ref = p["preclose"][t, j]
            if np.isfinite(ref) and ref > 0 and abs(lot["mark"] - ref) > 0.005:
                credit = lot["qty"] * (lot["mark"] - ref)
                pending[t + cfg["corporate_proxy_cash_lag_sessions"]] += credit
                accrual += credit
                lot["corp_proxy"] += credit
                lot["resets"] += 1
                lot["mark"] = ref
        for o in scheduled:
            j = o["j"]
            if o["qty"] == 0:
                o["status"] = "below_minimum"
                continue
            if j in holdings:
                o["status"] = "prior_holding"
                continue
            quote, reason = trade_quote(p, t, j, o["qty"], False, multiple, cfg)
            if reason:
                o["status"] = reason
                continue
            price, slip = quote
            gross = o["qty"] * price
            fee = fees(gross, day, False, multiple, cfg)
            if gross + fee > cash + 0.00001:
                o["status"] = "cash_shortage"
                continue
            cash -= gross + fee
            bought += gross
            fees_paid += fee
            slip_paid += slip
            o.update(
                status="holding",
                entry=t,
                basis=gross + fee,
                entry_fees=fee,
                mark=p["open"][t, j],
                corp_proxy=0.0,
                resets=0,
                retries=0,
            )
            holdings[j] = o
        scheduled = []
        open_value = sum(
            lot["qty"]
            * (
                p["open"][t, j]
                if np.isfinite(p["open"][t, j]) and p["open"][t, j] > 0
                else lot["mark"]
            )
            for j, lot in holdings.items()
        )
        open_nav = cash + accrual + open_value
        for j, lot in list(holdings.items()):
            close = p["close"][t, j]
            if p["trade_status"][t, j] == 1 and np.isfinite(close) and close > 0:
                lot["mark"] = close
            if t < lot["due"]:
                continue
            quote, reason = trade_quote(p, t, j, lot["qty"], True, multiple, cfg)
            if reason:
                lot["retries"] += 1
                lot["last_exit_reject"] = reason
                continue
            price, slip = quote
            gross = lot["qty"] * price
            fee = fees(gross, day, True, multiple, cfg)
            cash += gross - fee
            sold += gross
            fees_paid += fee
            slip_paid += slip
            lot.update(
                status="closed",
                exit=t,
                exit_fees=fee,
                net_ratio=(gross - fee + lot["corp_proxy"]) / lot["basis"] - 1,
            )
            del holdings[j]
        held = sum(lot["qty"] * lot["mark"] for lot in holdings.values())
        nav = cash + accrual + held
        if cash < -0.01 or abs(nav - (cash + accrual + held)) > 0.01:
            raise ValueError("Book failed cash/mark reconciliation")
        daily.append(
            {
                "date": str(day.date()),
                "nav": nav,
                "cash": cash,
                "accrual": accrual,
                "open_exposure": open_value / open_nav,
                "close_exposure": held / nav,
                "two_way_notional": bought + sold,
                "one_way_turnover": (bought + sold) / (2 * prev_nav),
                "fees": fees_paid,
                "slippage": slip_paid,
            }
        )
        prev_nav = nav
        if t in grouped:
            names = grouped[t]
            budget = nav * (1 - cfg["cash_buffer"]) / len(names)
            for k in names.itertuples():
                j = getattr(k, arm + "_j")
                code = getattr(k, arm)
                record = {
                    "pair_id": k.pair_id,
                    "date": k.date,
                    "sector": k.sector,
                    "j": j,
                    "code": code,
                    "qty": order_units(budget, p["close"][t, j], code),
                    "due": t + cfg["horizon"],
                    "status": "planned",
                }
                scheduled.append(record)
                orders.append(record)
    return pd.DataFrame(daily), pd.DataFrame(orders)


def account_stats(daily, orders, initial):
    nav = daily.nav
    r = nav.pct_change().dropna()
    dd = nav / nav.cummax() - 1
    elapsed = (pd.Timestamp(daily.date.iloc[-1]) - pd.Timestamp(daily.date.iloc[0])).days / 365.25
    return {
        "total_return_pct": 100 * (nav.iloc[-1] / initial - 1),
        "annualized_return_pct": 100 * ((nav.iloc[-1] / initial) ** (1 / elapsed) - 1),
        "max_drawdown_pct": 100 * dd.min(),
        "drawdown_trough": daily.loc[dd.idxmin(), "date"],
        "annual_vol_pct": 100 * np.sqrt(252) * r.std(),
        "sharpe_rf_zero": np.sqrt(252) * r.mean() / r.std(),
        "mean_open_exposure_pct": 100 * daily.open_exposure.mean(),
        "annual_one_way_turnover_multiple": daily.one_way_turnover.sum() / elapsed,
        "fee_cny": daily.fees.iloc[-1],
        "slippage_cny": daily.slippage.iloc[-1],
        "status_counts": {str(k): int(v) for k, v in orders.status.value_counts().items()},
        "exit_retries": int(orders.retries.sum()),
        "reset_orders": int(orders.resets.gt(0).sum()),
        "proxy_signed_cny": float(orders.corp_proxy.sum()),
        "at_end_receivable": daily.accrual.iloc[-1],
    }


def paired_checks(left, right, scans, rules):
    # Cash-neutral, retrospective diagnostic on orders both books actually bought and sold at their scheduled exit.
    joined = left.merge(
        right, on=["pair_id", "date"], suffixes=("_fast", "_slow"), validate="one_to_one"
    )
    selected = joined[
        (joined.status_fast == "closed")
        & (joined.status_slow == "closed")
        & joined.exit_fast.eq(joined.due_fast)
        & joined.exit_slow.eq(joined.due_slow)
    ].copy()
    selected["difference"] = selected.net_ratio_fast - selected.net_ratio_slow
    out = {}
    for name, df in (
        ("all", selected),
        (
            "no_reference_resets",
            selected[(selected.resets_fast == 0) & (selected.resets_slow == 0)],
        ),
    ):
        daily = df.groupby("date").difference.mean().reindex(scans.date)
        out[name] = {
            "n": len(df),
            "planned": len(joined),
            "dates": int(daily.count()),
            "fast_minus_slow_equal_notional_pp": 100 * daily.mean(),
            "block95_pp": pilot.interval_pp(daily, rules),
        }
    return out


def same_capital_path(days, p, plans, scans, arm, joined, cfg):
    """Ex-post same filled names, weights and holding dates. Omitted pairs remain cash in both arms."""
    start = int(scans["index"].iloc[0])
    result = np.full(len(days), np.nan)
    previous = float(cfg["initial_cash_cny"])
    last = start
    for t, group in plans.groupby("index", sort=True):
        result[last : t + 1] = previous
        h = cfg["horizon"]
        common = joined[joined.date.eq(str(days[t].date()))]
        slot = (1 - cfg["cash_buffer"]) / len(group)
        profile = np.ones(h)
        for row in common.itertuples():
            j = getattr(row, "j_" + arm)
            shares = getattr(row, "qty_" + arm)
            basis = getattr(row, "basis_" + arm)
            mark = p["open"][t + 1, j]
            accrued = 0.0
            for step in range(1, h + 1):
                idx = t + step
                ref = p["preclose"][idx, j]
                if step > 1 and np.isfinite(ref) and ref > 0 and abs(mark - ref) > 0.005:
                    accrued += shares * (mark - ref)
                    mark = ref
                close = p["close"][idx, j]
                if p["trade_status"][idx, j] == 1 and np.isfinite(close) and close > 0:
                    mark = close
                value = (shares * mark + accrued) / basis
                if step == h:
                    value = 1 + getattr(row, "net_ratio_" + arm)
                profile[step - 1] += slot * (value - 1)
        result[t + 1 : t + h + 1] = previous * profile
        previous = result[t + h]
        last = t + h
    result[last:] = previous
    return pd.Series(result[start:], index=[str(d.date()) for d in days[start:]])


def calendar_years(nav, label):
    prev = float(nav.iloc[0])
    records = []
    for year, series in nav.groupby(nav.index.astype(str).str[:4]):
        local = np.r_[prev, series.values]
        dd = (local / np.maximum.accumulate(local) - 1).min() * 100
        records.append(
            {
                "book": label,
                "year": year,
                "first": series.index[0],
                "last": series.index[-1],
                "year_or_partial_return_pct": 100 * (series.iloc[-1] / prev - 1),
                "period_mdd_pct": dd,
            }
        )
        prev = series.iloc[-1]
    return records


def successor_tape(days, codes, p, quote_dir):
    # A successor can be outside the CSI 500, so append only its execution fields, after signal generation.
    action_file = pilot.ROOT / "research/broad-pilots/06-deep-corporate-actions.json"
    actions = json.loads(action_file.read_text())["mergers"]
    index = {code: i for i, code in enumerate(codes)}
    events = defaultdict(list)
    for row in actions:
        new, old = row["new"], row["old"]
        first = pd.Timestamp(row["first_tradable_date"])
        t = days.get_loc(first)
        if new not in index:
            paths = [str(quote_dir / f"{d.date()}.parquet") for d in days[days >= first]]
            with duckdb.connect() as db:
                extra = (
                    db.execute(
                        """SELECT date,open,close,preclose,volume,is_st,trade_status
                                    FROM read_parquet(?) WHERE adjustflag='3' AND symbol=?
                                    ORDER BY date""",
                        [paths, new],
                    )
                    .df()
                    .set_index("date")
                    .reindex(days)
                )
            if extra.loc[first, ["open", "close", "volume"]].isna().any():
                raise ValueError("Successor's listing-day price is missing")
            reference = extra.preclose.round(2) * 100
            extra["up"] = np.floor(reference * 1.10 + 0.50001) / 100
            extra["down"] = np.floor(reference * 0.90 + 0.50001) / 100
            extra.at[first, "up"] = np.floor(reference.loc[first] * 1.44 + 0.50001) / 100
            extra.at[first, "down"] = np.floor(reference.loc[first] * 0.64 + 0.50001) / 100
            index[new] = p["close"].shape[1]
            for key in extra:
                p[key] = np.column_stack(
                    [p[key], extra[key].to_numpy(dtype=float, na_value=np.nan)]
                )
        events[t].append((index[old], index[new], row["ratio"], new))
    return events


def run_books(days, codes, p, pairs, chosen, scans, rules, cfg, meta, events, out, quote_dir):
    for field in ("volume", "trade_status", "is_st"):
        value = p[field]
        p[field] = (
            pd.array(value.ravel(), dtype="Float64")
            .to_numpy(dtype=float, na_value=np.nan)
            .reshape(value.shape)
        )
    conversions = successor_tape(days, codes, p, quote_dir)
    summaries = {}
    common = {}
    all_nav = []
    all_orders = []
    batch = []
    annual = []
    for sign, label in [(-1, "weak"), (1, "strong")]:
        for subset, multiple in [("all", 1), ("all", 2), ("exclude_rebalance", 1)]:
            tag = f"{label}_{subset}_cost{multiple}"
            use = chosen[chosen.sign.eq(sign)]
            if subset == "exclude_rebalance":
                use = use[
                    use["index"].map(
                        lambda t: (
                            not np.isin(days[t - 4 : t + cfg["horizon"] + 1].month, [6, 12]).any()
                        )
                    )
                ]
            books = {}
            for arm in ("slow", "fast"):
                daily, orders = simulate(days, p, use, scans, arm, multiple, cfg, conversions)
                books[arm] = (daily, orders)
                summaries[tag + "_" + arm] = account_stats(daily, orders, cfg["initial_cash_cny"])
                column = tag + "_" + arm
                all_nav.append(
                    daily.set_index("date")[
                        ["nav", "cash", "accrual", "open_exposure", "close_exposure"]
                    ].add_prefix(column + "_")
                )
                annual.extend(calendar_years(daily.set_index("date").nav, column))
                all_orders.append(orders.assign(scenario=tag, arm=arm))
            fast, slow = books["fast"][0], books["slow"][0]
            if not fast.date.equals(slow.date):
                raise ValueError("Different ledger calendars")
            gap = fast.nav.pct_change() - slow.nav.pct_change()
            blocks = gap.groupby(np.arange(len(gap)) // rules["sample_stride"]).sum()
            common[tag] = paired_checks(books["fast"][1], books["slow"][1], scans, rules)
            common[tag].update(
                {
                    "terminal_fast_minus_slow_pp": 100
                    * (fast.nav.iloc[-1] - slow.nav.iloc[-1])
                    / cfg["initial_cash_cny"],
                    "fast_minus_slow_mean_open_exposure_pp": 100
                    * (fast.open_exposure - slow.open_exposure).mean(),
                    "both_in_market_days": int(
                        (fast.open_exposure.gt(0) & slow.open_exposure.gt(0)).sum()
                    ),
                    "mean_abs_difference_open_exposure_pp": 100
                    * (fast.open_exposure - slow.open_exposure).abs().mean(),
                    "mean_daily_active_return_bp": 10000 * gap.mean(),
                    "active_block_interval_5d_pp": pilot.interval_pp(blocks, rules),
                }
            )
            blend = (fast.set_index("date").nav + slow.set_index("date").nav) / 2
            all_nav.append(blend.to_frame(tag + "_equal_mix_nav"))
            annual.extend(calendar_years(blend, tag + "_equal_mix"))
            common[tag]["equal_mix_return_pct"] = 100 * (
                blend.iloc[-1] / cfg["initial_cash_cny"] - 1
            )
            common[tag]["equal_mix_mdd_pct"] = 100 * (blend / blend.cummax() - 1).min()
            full = books["fast"][1].merge(
                books["slow"][1], on=["pair_id", "date"], suffixes=("_fast", "_slow")
            )
            filled = full[
                (full.status_fast == "closed")
                & (full.status_slow == "closed")
                & (full.exit_fast == full.due_fast)
                & (full.exit_slow == full.due_slow)
            ]
            for arm in ("fast", "slow"):
                matched = same_capital_path(days, p, use, scans, arm, filled, cfg)
                all_nav.append(matched.to_frame(tag + "_" + arm + "_common_nav"))
                annual.extend(calendar_years(matched, tag + "_" + arm + "_common"))
                common[tag][arm + "_common_return_pct"] = 100 * (
                    matched.iloc[-1] / cfg["initial_cash_cny"] - 1
                )
                common[tag][arm + "_common_mdd_pct"] = 100 * (matched / matched.cummax() - 1).min()
            for d, gs in use.groupby("date"):
                batch.append(
                    {
                        "scenario": tag,
                        "date": d,
                        "selected_sectors": len(gs),
                        "names": "|".join(gs.industry),
                        "pair_ids": "|".join(gs.pair_id),
                        "avg_abs_shock": gs.mean_abs_shock.mean(),
                    }
                )
    daily_file = out / "06-deep-nav.csv"
    orders_file = out / "06-deep-orders.csv"
    batches_file = out / "06-deep-batches.csv"
    annual_file = out / "06-deep-annual.csv"
    pd.DataFrame(annual).to_csv(annual_file, index=False, float_format="%.8f")
    pd.concat(all_nav, axis=1).to_csv(daily_file, float_format="%.8f")
    pd.concat(all_orders, ignore_index=True).to_csv(orders_file, index=False, float_format="%.8f")
    pd.DataFrame(batch).to_csv(batches_file, index=False, float_format="%.8f")
    receipt = {
        "sources": meta,
        "config_sha256": source.digest(
            Path(__file__).parents[1] / "research/broad-pilots/06-deep-protocol.json"
        ),
        "script_sha256": source.digest(Path(__file__).with_name("broad06_deep.py")),
        "merger_manifest_sha256": source.digest(
            pilot.ROOT / "research/broad-pilots/06-deep-corporate-actions.json"
        ),
        "books_sha256": source.digest(Path(__file__)),
        "original_signal_code_sha256": source.digest(Path(pilot.__file__)),
        "primary_protocol_sha256": source.digest(pilot.PROTOCOL),
        "calendar": {
            "n": len(scans),
            "first": scans.date.iloc[0],
            "last": scans.date.iloc[-1],
            "score_median": float(scans.scored.median()),
        },
        "coverage": {},
        "events": events,
        "accounts": summaries,
        "paired": common,
        "nav_sha256": source.digest(daily_file),
        "orders_sha256": source.digest(orders_file),
        "batches_sha256": source.digest(batches_file),
        "annual_sha256": source.digest(annual_file),
    }
    for sign, k in [(-1, "weak"), (1, "strong")]:
        area = pairs[pairs.sign.eq(sign)]
        u = chosen[chosen.sign.eq(sign)]
        n = u.groupby("date").size().reindex(scans.date, fill_value=0)
        receipt["coverage"][k] = {
            "matched_industries": int(area.sector.nunique()),
            "matched_pair_dates": int(area.date.nunique()),
            "selected_pair_orders": len(u),
            "selected_sectors_mean": float(n.mean()),
            "selected_sectors_p10_median_p90": n.quantile([0.1, 0.5, 0.9]).tolist(),
            "no_selection_dates": int(n.eq(0).sum()),
        }
    (out / "06-deep-results.json").write_text(
        json.dumps(receipt, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    )
