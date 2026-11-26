"""Frozen, fixed-industry-seat CSI 500 value / matched-control historical replay."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from experiments.market_version import checksum
from factorlab.artifacts import write_json
from factorlab.backtest.daily import _costs
from factorlab.backtest.data import Day, Order
from factorlab.backtest.engine import Book, match, money

D = Decimal

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "configs/market-data/ranking-two-year.json"
EXECUTION = ROOT / "configs/market-data/value-lowvol-iv30.json"
RANKINGS = ("value", "lowvol", "value_lowvol")
GZIP_OPTIONS = {"method": "gzip", "mtime": 0}
CONTROLS = tuple(f"match_{i}" for i in range(1, 6))


def read_frame(path):
    with duckdb.connect() as db:
        return db.read_parquet(str(path)).df()


def prepare(panel, start, end, cfg):
    panel = panel.copy()
    panel["date"] = pd.to_datetime(panel.date)
    panel = panel[panel.date.le(end)].copy()
    panel["stock_code"] = panel.stock_code.astype(str).str.zfill(6)
    if panel.duplicated(["date", "stock_code"]).any():
        raise ValueError("Duplicate security session")
    dates = pd.DatetimeIndex(sorted(panel.date.unique()))
    first = dates.get_loc(pd.Timestamp(start))
    if first < cfg["min_history"] or dates[-1] != pd.Timestamp(end):
        raise ValueError("Incomplete warmup or requested bounds")
    dates = dates[first - cfg["min_history"] :]
    panel = panel[panel.date.isin(dates)].set_index(["date", "stock_code"]).sort_index()
    frame = panel.reindex(
        pd.MultiIndex.from_product(
            [dates, sorted(panel.index.get_level_values("stock_code").unique())],
            names=panel.index.names,
        )
    )
    session = frame.close.where(frame.tradable.eq(True)).unstack()
    history = session.rolling(cfg["min_history"]).count()
    liquid = frame.amount.unstack().rolling(cfg["liquidity_window"]).mean()
    lowvol = -frame.adj_return.unstack().rolling(cfg["volatility_window"]).std()
    frame["history"] = history.to_numpy().ravel()
    frame["liquidity"] = liquid.to_numpy().ravel()
    frame["lowvol"] = lowvol.to_numpy().ravel()
    frame["value"] = 1 / frame.pe_ttm.where(frame.pe_ttm.gt(0))
    member = frame.member.eq(True)
    valid = (
        member
        & frame.tradable.eq(True)
        & frame.is_st.eq(False)
        & frame.history.ge(cfg["min_history"])
        & frame.liquidity.ge(cfg["min_mean_amount"])
        & frame.lowvol.notna()
    )
    sector = frame.industry.notna() & frame.industry.astype(str).str.strip().ne("")
    scale = frame.market_cap.gt(0) & np.isfinite(frame.market_cap)
    audit = (
        pd.DataFrame(
            {
                "member": member,
                "qualified": valid,
                "industry_known": valid & sector,
                "matchable": valid & sector & scale,
            }
        )
        .groupby(level="date")
        .sum()
    )
    if not audit.member.eq(500).all():
        raise ValueError(
            "CSI 500 supplied membership count is not 500 in every session"
        )
    score = frame.loc[
        valid & sector & scale,
        ["value", "lowvol", "liquidity", "market_cap", "industry"],
    ].copy()
    g = score.groupby(level="date")
    score["value"] = g.value.rank(pct=True, na_option="top")
    score["lowvol"] = g.lowvol.rank(pct=True)
    score["value_lowvol"] = (score.value + score.lowvol) / 2
    sectors = score.groupby(["date", "industry"])
    score["size_rank"] = sectors.market_cap.rank(pct=True)
    score["liquid_rank"] = sectors.liquidity.rank(pct=True)
    # Within each industry the E/P and low-vol rankings preserve global single-factor
    # order. Recompute the combined score from within-industry percentiles.
    score["industry_combo"] = (
        sectors.value.rank(pct=True) + sectors.lowvol.rank(pct=True)
    ) / 2
    return dates, frame, score, audit


def allocate(sectors, n):
    counts = sectors.value_counts().sort_index()
    exact = counts * n / counts.sum()
    seats = np.floor(exact).astype(int)
    order = (exact - seats).sort_values(ascending=False, kind="stable")
    seats.loc[order.iloc[: n - seats.sum()].index] += 1
    return seats


def retain(ordered, previous, n):
    eligible = set(ordered[: 2 * n])
    kept = [code for code in previous if code in eligible]
    return (kept + [code for code in ordered if code not in kept])[:n]


def pair_control(day, treated, previous, kth, trade):
    # Reserve all still-eligible old pairs before filling new pairs.
    ineligible = set(treated)
    peers = {}
    for code in treated:
        peer = previous.get(code)
        if (
            peer in day.index
            and peer not in ineligible
            and day.at[peer, "industry"] == day.at[code, "industry"]
        ):
            peers[code] = peer
            ineligible.add(peer)
    for code in treated:
        if code in peers:
            continue
        group = day[
            day.industry.eq(day.at[code, "industry"]) & ~day.index.isin(ineligible)
        ]
        if group.empty:
            continue
        distances = (group.size_rank - day.at[code, "size_rank"]) ** 2 + (
            group.liquid_rank - day.at[code, "liquid_rank"]
        ) ** 2
        ordered = distances.sort_values(kind="stable").index
        peer = ordered[min(kth, len(ordered)) - 1]
        peers[code] = peer
        ineligible.add(peer)
    details = []
    for code, peer in peers.items():
        details.append(
            (
                trade,
                f"match_{kth}",
                day.at[code, "industry"],
                code,
                peer,
                previous.get(code) != peer,
                day.at[code, "size_rank"] - day.at[peer, "size_rank"],
                day.at[code, "liquid_rank"] - day.at[peer, "liquid_rank"],
            )
        )
    return peers, details


def target_books(dates, frame, scores, start, cfg):
    first = dates.get_loc(pd.Timestamp(start))
    init = scores.loc[dates[first - 1]]
    seats = allocate(init.industry, cfg["max_positions"])
    industries = sorted(init.industry.unique())
    global_books = [*RANKINGS, *(f"ex_{sector}" for sector in industries)]
    industry_books = [f"industry_{rank}" for rank in RANKINGS]
    books = {name: {} for name in [*global_books, *industry_books, *CONTROLS]}
    prev = {name: [] for name in global_books}
    local_prev, pairs = {}, {name: {} for name in CONTROLS}
    details = []
    for i in range(first, len(dates)):
        signal, trade = dates[i - 1], dates[i]
        day = scores.loc[signal]
        prior_members = frame.loc[trade].member.eq(True)
        sectors_by_code = day.industry.to_dict()
        local_groups = dict(tuple(day.groupby("industry", sort=False)))
        orders = {
            r: day.sort_values(r, ascending=False, kind="stable").index.tolist()
            for r in RANKINGS
        }
        selections = {}
        for name in global_books:
            if name.startswith("ex_"):
                sector = name[3:]
                names = [c for c in orders["value"] if sectors_by_code[c] != sector]
            else:
                names = orders[name]
            selections[name] = retain(names, prev[name], cfg["max_positions"])
            prev[name] = selections[name]
        for rank in RANKINGS:
            name = f"industry_{rank}"
            selections[name] = []
            for sector, n in seats[seats.gt(0)].items():
                local = local_groups.get(sector)
                if local is None:
                    local_prev[name, sector] = []
                    continue
                key = "industry_combo" if rank == "value_lowvol" else rank
                ordered = local.sort_values(
                    key, ascending=False, kind="stable"
                ).index.tolist()
                latest = retain(ordered, local_prev.get((name, sector), []), n)
                local_prev[name, sector] = latest
                selections[name].extend(latest)
        for kth, name in enumerate(CONTROLS, 1):
            matched, new_details = pair_control(
                day, selections["industry_value"], pairs[name], kth, trade
            )
            pairs[name] = matched
            details.extend(new_details)
            # Block removed treated names at the open and leave corresponding peer slots in cash.
            selections[name] = [
                peer for code, peer in matched.items() if prior_members[code]
            ]
        for name, selected in selections.items():
            books[name][trade] = [code for code in selected if prior_members[code]]
    matched = pd.DataFrame(
        details,
        columns=[
            "trade_date",
            "arm",
            "industry",
            "treated",
            "control",
            "new_pair",
            "size_rank_gap",
            "liquidity_rank_gap",
        ],
    )
    return seats, books, matched


@dataclass
class SessionBar:
    info: Day
    opening: Decimal | None
    volume: int
    reference: Decimal | None
    sector: str
    share_ratio: Decimal
    listing_date: str


def to_decimal(value):
    return D(str(value)) if pd.notna(value) else None


class MarketTape:
    def __init__(self, frame):
        columns = [
            "open",
            "close",
            "volume",
            "preclose",
            "tradable",
            "limit_down",
            "limit_up",
            "industry",
            "action",
            "cash_per_share",
            "pay_date",
            "share_ratio",
            "share_listing_date",
        ]
        self.data = frame.reset_index().set_index(["date", "stock_code"])
        self.data = self.data.reindex(columns=columns)
        self.by_key = {key: i for i, key in enumerate(self.data.index)}
        self.values = self.data.to_numpy()

        self.get = lru_cache(maxsize=180000)(self._read)

    def _read(self, day, code):
        i = self.by_key.get((day, code))
        if i is None:
            return None
        row = self.values[i]
        (
            op,
            close,
            vol,
            ref,
            tradable,
            lower,
            upper,
            sector,
            action,
            dividend,
            pay,
            shares,
            listing,
        ) = row
        if pd.isna(close) or close <= 0:
            return None
        kind = action if isinstance(action, str) else "none"
        info = Day(
            to_decimal(close),
            to_decimal(lower),
            to_decimal(upper),
            "trading" if pd.notna(tradable) and bool(tradable) else "suspended",
            kind,
            to_decimal(dividend) or D(0),
            pd.Timestamp(pay).date().isoformat() if pd.notna(pay) else "",
        )
        return SessionBar(
            info,
            to_decimal(op) if pd.notna(op) and op > 0 else None,
            int(vol) if pd.notna(vol) else 0,
            to_decimal(ref),
            sector,
            to_decimal(shares) or D(0),
            pd.Timestamp(listing).date().isoformat() if pd.notna(listing) else "",
        )


def replay(arm, targets, tape, dates, cfg, execution_mode, *, sizing_tape=None):
    if sizing_tape is None:
        sizing_tape = tape
    days = list(targets)
    book = Book(D(str(cfg["initial_cash"])))
    prev_nav = book.cash
    costs = _costs(cfg["costs"])
    marks, attribution, daily, orders, holdings, adjustments, last_seen = (
        {},
        [],
        [],
        [],
        [],
        [],
        {},
    )
    locked_shares = Counter()
    for day in days:
        day_index = dates.get_loc(day)
        prior = dates[day_index - 1]
        target = None if targets[day] is None else set(targets[day])
        day_pnl = Counter()
        sectors = {}
        opening_holdings = dict(book.holdings)
        for key in list(locked_shares):
            if key[1] <= day.date().isoformat():
                del locked_shares[key]
        book.sellable = Counter(book.holdings)
        for (code, _), quantity in locked_shares.items():
            book.sellable[code] -= quantity
        for code, quantity in opening_holdings.items():
            bar = tape.get(day, code)
            last = marks[code]
            if bar is None:
                if execution_mode == "strict":
                    raise ValueError(f"No held-security mark: {arm} {day} {code}")
                sectors[code] = last.sector
                continue  # Carry last observed mark, prohibit fills and flag stale exposure below.
            sectors[code] = bar.sector if pd.notna(bar.sector) else last.sector
            day_pnl[code] += quantity * (bar.info.close - last.info.close)
            has_terms = bool(bar.info.cash_per_share or bar.share_ratio)
            if execution_mode == "strict" and (
                (bar.info.cash_per_share and not bar.info.pay_date)
                or (bar.share_ratio and not bar.listing_date)
            ):
                raise ValueError(f"Missing held-action settlement: {arm} {day} {code}")
            if bar.info.cash_per_share:
                amount = money(quantity * bar.info.cash_per_share)
                book.receivables[bar.info.pay_date or "9999-12-31"] += amount
                day_pnl[code] += amount
                method = (
                    "cash_receivable" if bar.info.pay_date else "cash_unknown_pay_date"
                )
                adjustments.append((day, arm, code, method, float(amount)))
            if bar.share_ratio:
                entitlement = quantity * bar.share_ratio
                whole = int(entitlement)
                book.holdings[code] += whole
                listing = bar.listing_date or "9999-12-31"
                if listing <= day.date().isoformat():
                    book.sellable[code] += whole
                else:
                    locked_shares[code, listing] += whole
                if execution_mode == "strict" and entitlement != whole:
                    raise ValueError(
                        f"Fractional share entitlement needs actual allocation: {arm} {day} {code}"
                    )
                fraction = money((entitlement - whole) * bar.info.close)
                book.cash += fraction
                day_pnl[code] += whole * bar.info.close + fraction
                adjustments.append(
                    (
                        day,
                        arm,
                        code,
                        "share_allocation"
                        if bar.listing_date
                        else "share_unknown_listing_date",
                        float(whole * bar.info.close),
                    )
                )
                if fraction:
                    adjustments.append(
                        (day, arm, code, "fractional_share_cash_proxy", float(fraction))
                    )
            gap = (
                bar.reference is not None
                and bar.reference > 0
                and abs(last.info.close - bar.reference) > D(".005")
            )
            if gap and not has_terms:
                if execution_mode == "strict":
                    raise ValueError(
                        f"Unsupported price adjustment: {arm} {day} {code}"
                    )
                reference_mark = (
                    bar.opening if bar.opening is not None else bar.info.close
                )
                amount = money(
                    quantity * (last.info.close / bar.reference - 1) * reference_mark
                )
                book.cash += amount
                day_pnl[code] += amount
                adjustments.append(
                    (day, arm, code, "reference_adjustment_proxy", float(amount))
                )
            elif (
                execution_mode == "strict"
                and not has_terms
                and bar.info.action not in ("none", "cash")
            ):
                raise ValueError(f"Unsupported action: {arm} {day} {code}")
        for pay in list(book.receivables):
            if pay <= day.date().isoformat():
                book.cash += book.receivables.pop(pay)
        planned = []
        # A missed forward signal preserves positions while the close is still marked.
        planned_codes = [] if target is None else sorted(target | set(book.holdings))
        for code in planned_codes:
            qty = 0
            if code in target:
                bar = sizing_tape.get(prior, code)
                if bar is None:
                    raise ValueError(
                        f"Selected name lacks sizing close: {prior} {code}"
                    )
                qty = int(prev_nav / cfg["max_positions"] / bar.info.close / 100) * 100
            delta = qty - opening_holdings.get(code, 0)
            if delta:
                planned.append(
                    Order(
                        code,
                        "buy" if delta > 0 else "sell",
                        abs(delta),
                        str(prior.date()),
                    )
                )
        fees = traded = slippage = D(0)
        for order in sorted(planned, key=lambda o: (o.side != "sell", o.code)):
            code = order.code
            bar, prev = tape.get(day, code), sizing_tape.get(prior, code)
            if (
                order.side == "buy"
                and code not in book.holdings
                and len(book.holdings) >= cfg["max_positions"]
            ):
                fill = {"reason": "position_cap"}
            else:
                exec_bar = (
                    (bar.opening, prev.volume)
                    if bar and bar.opening is not None and prev
                    else None
                )
                info = bar.info if bar else None
                # Absolute proxy captures entitlements separately; unknown actions still block new trades.
                fill = match(book, order, info, exec_bar, costs, day_index)
            executed = fill["reason"] == "filled"
            orders.append(
                (
                    day,
                    arm,
                    code,
                    order.side,
                    order.shares,
                    fill["reason"],
                    float(fill.get("gross", 0)),
                    float(fill.get("fees", 0)),
                    float(fill.get("slippage_cost", 0)),
                )
            )
            if executed:
                signed = order.shares if order.side == "buy" else -order.shares
                explicit = D(fill["fees"])
                fees += explicit
                traded += D(fill["gross"])
                slippage += D(fill["slippage_cost"])
                day_pnl[code] += (
                    signed * (bar.info.close - D(fill["fill_price"])) - explicit
                )
                sectors[code] = bar.sector
        invested = D(0)
        stale = D(0)
        for code, qty in book.holdings.items():
            bar = tape.get(day, code)
            if bar is not None:
                marks[code] = bar
                last_seen[code] = day
            mark = marks[code]
            value = qty * mark.info.close
            invested += value
            if bar is None:
                stale += value
            holdings.append(
                (
                    day,
                    arm,
                    code,
                    qty,
                    mark.sector,
                    float(value),
                    str(last_seen[code].date()),
                )
            )
        receivables = sum(book.receivables.values(), D(0))
        nav = book.cash + receivables + invested
        if money(sum(day_pnl.values(), D(0))) != money(nav - prev_nav):
            raise ValueError(
                f"Unreconciled profit {arm} {day}: {day_pnl} vs {nav - prev_nav}"
            )
        attribution.extend(
            (day, arm, c, sectors[c], float(v)) for c, v in day_pnl.items()
        )
        daily.append(
            (
                day,
                arm,
                float(nav),
                float(nav / prev_nav - 1),
                float(book.cash),
                float(receivables),
                float(invested),
                float(stale),
                float(fees),
                float(slippage),
                float(traded / prev_nav / 2),
                len(book.holdings),
            )
        )
        prev_nav = nav
    return daily, orders, holdings, attribution, adjustments


TABLES = {
    "daily": [
        "date",
        "arm",
        "nav",
        "return",
        "cash",
        "receivables",
        "equity",
        "stale_equity",
        "fees",
        "slippage",
        "half_turnover",
        "n_holdings",
    ],
    "orders": [
        "date",
        "arm",
        "code",
        "side",
        "qty",
        "reason",
        "gross",
        "fees",
        "slippage",
    ],
    "holdings": [
        "date",
        "arm",
        "code",
        "shares",
        "industry",
        "market_value",
        "last_seen",
    ],
    "pnl": ["date", "arm", "code", "industry", "net_pnl"],
    "adjustments": ["date", "arm", "code", "method", "amount"],
}


def period_table(daily, benchmark, capital):
    nav = daily.pivot(index="date", columns="arm", values="nav").sort_index()
    nav["matched_mean"] = nav[list(CONTROLS)].mean(axis=1)
    aligned = benchmark.set_index("date").loc[nav.index]
    if aligned["return"].isna().any() or aligned.close.isna().any():
        raise ValueError("Incomplete benchmark")
    nav["H00905"] = capital * (1 + aligned["return"]).cumprod()
    out = []
    prev = nav.shift(1, fill_value=capital)
    for freq, grouping in [
        ("all", ["all"] * len(nav)),
        ("year", nav.index.year),
        ("quarter", nav.index.to_period("Q")),
    ]:
        for label, rows in nav.groupby(grouping):
            returns = rows.iloc[-1] / prev.loc[rows.index[0]] - 1
            for arm, ret in returns.items():
                out.append(
                    (
                        freq,
                        str(label),
                        rows.index[0],
                        rows.index[-1],
                        len(rows),
                        arm,
                        ret,
                        ret - returns["H00905"],
                        ret - returns["matched_mean"],
                    )
                )
    anchored = (nav.iloc[-1] / nav.iloc[0] - 1).rename("first_to_last_close_return")
    return pd.DataFrame(
        out,
        columns=[
            "frequency",
            "period",
            "start",
            "end",
            "sessions",
            "arm",
            "net_return",
            "excess_vs_H00905",
            "spread_vs_matched_mean",
        ],
    ), anchored


def summarize_run(out, data, benchmark, cfg, matched):
    capital = cfg["initial_cash"]
    daily, orders, holdings, pnl, actions = (data[n] for n in TABLES)
    periods, anchored = period_table(daily, benchmark, capital)
    periods.to_csv(out / "periods.csv", index=False)
    total = periods[periods.frequency.eq("all")].set_index("arm")
    stats = []
    for arm, rows in daily.groupby("arm"):
        names = orders[orders.arm.eq(arm)]
        sector_value = (
            holdings[holdings.arm.eq(arm)]
            .groupby(["date", "industry"], dropna=False)
            .market_value.sum()
        )
        weights = sector_value.div(rows.set_index("date").nav, level="date")
        concentration = weights.groupby(level="date").max().mean()
        avgweights = weights.groupby(level="industry", dropna=False).sum() / len(rows)
        peaks = np.maximum.accumulate(np.r_[capital, rows.nav.to_numpy()])[1:]
        explicit, slip = rows.fees.sum(), rows.slippage.sum()
        net = total.at[arm, "net_return"]
        fixing = actions[
            actions.arm.eq(arm) & actions.method.eq("reference_adjustment_proxy")
        ]
        stats.append(
            (
                arm,
                net,
                anchored[arm],
                total.at[arm, "excess_vs_H00905"],
                (rows.nav / peaks - 1).min(),
                rows.half_turnover.sum(),
                explicit,
                slip,
                net + (explicit + slip) / capital,
                net - (explicit + slip) / capital,
                (rows.equity / rows.nav).mean(),
                len(names),
                names.reason.eq("filled").sum(),
                avgweights.idxmax(),
                avgweights.max(),
                concentration,
                len(fixing),
                fixing.amount.sum(),
                rows.stale_equity.max(),
            )
        )
    summary = pd.DataFrame(
        stats,
        columns=[
            "arm",
            "net_return",
            "first_to_last_close_return",
            "excess_vs_H00905",
            "max_drawdown",
            "half_turnover",
            "fees",
            "slippage",
            "fixed_path_no_cost_return",
            "fixed_path_double_cost_return",
            "mean_exposure",
            "orders",
            "fills",
            "top_industry",
            "top_industry_mean_weight",
            "mean_max_industry_weight",
            "proxy_event_count",
            "proxy_event_amount",
            "max_stale_equity",
        ],
    )
    summary.to_csv(out / "summary.csv", index=False)
    summary[summary.arm.str.startswith("ex_")].to_csv(
        out / "leave-one-industry-out.csv", index=False
    )
    by_sector = (
        pnl.groupby(["arm", "industry"], dropna=False)
        .net_pnl.sum()
        .unstack(fill_value=0)
    )
    sector_delta = (
        by_sector.loc["industry_value"] - by_sector.loc[list(CONTROLS)].mean()
    ) / capital
    effect = total.at["industry_value", "spread_vs_matched_mean"]
    pd.DataFrame(
        {
            "sector_paired_spread_contribution": sector_delta,
            "paired_spread_excluding_sector_no_reallocation": effect - sector_delta,
        }
    ).to_csv(out / "paired-sector-attribution.csv")
    by_sector.to_csv(out / "industry-pnl.csv")
    controls = matched[matched.new_pair].copy()
    controls["abs_size_gap"] = controls.size_rank_gap.abs()
    controls["abs_liquidity_gap"] = controls.liquidity_rank_gap.abs()
    controls.groupby("arm")[["abs_size_gap", "abs_liquidity_gap"]].agg(
        ["mean", "median", "max"]
    ).to_csv(out / "pair-fit.csv")
    return {
        "paired_spread": effect,
        "benchmark_return": total.at["H00905", "net_return"],
        "benchmark_first_close": anchored["H00905"],
        "matched_mean_return": total.at["matched_mean", "net_return"],
        "value_industry_return": total.at["industry_value", "net_return"],
    }


def main(a):
    sources = (a.panel, a.benchmark, PROTOCOL, EXECUTION, Path(__file__))
    hashes = {p.name: checksum(p) for p in sources}
    cfg, protocol = (
        json.loads(EXECUTION.read_bytes()),
        json.loads(PROTOCOL.read_bytes()),
    )
    start, end = protocol["evaluation_start"], protocol["evaluation_end"]
    panel = read_frame(a.panel)
    benchmark = read_frame(a.benchmark)
    benchmark["date"] = pd.to_datetime(benchmark.date)
    if a.mode == "strict" and not {"action", "cash_per_share", "pay_date"} <= set(
        panel.columns
    ):
        raise ValueError("Strict execution requires a corporate-action inventory")
    if a.out.exists() and any(a.out.iterdir()):
        raise ValueError("Choose a new output directory")
    a.out.mkdir(parents=True, exist_ok=True)
    dates, frame, scores, eligibility = prepare(panel, start, end, cfg)
    del panel
    print("Scoring shared universe and locking industry seats", flush=True)
    seats, books, matched = target_books(dates, frame, scores, start, cfg)
    seats.rename("seats").to_csv(a.out / "industry-seats.csv")
    eligibility.to_csv(a.out / "eligibility.csv")
    matched.to_csv(a.out / "pair-history.csv.gz", index=False, compression=GZIP_OPTIONS)
    targets = (
        (day, arm, code)
        for arm, day_map in books.items()
        for day, codes in day_map.items()
        for code in codes
    )
    pd.DataFrame(targets, columns=["trade_date", "arm", "stock_code"]).to_csv(
        a.out / "targets.csv.gz", index=False, compression=GZIP_OPTIONS
    )
    tape = MarketTape(frame)
    tables = {name: [] for name in TABLES}
    for arm, book in books.items():
        history = replay(arm, book, tape, dates, cfg, a.mode)
        for name, values in zip(TABLES, history):
            tables[name].extend(values)
        print(f"{arm}: {history[0][-1][2]:.2f}", flush=True)
    tables = {
        name: pd.DataFrame(rows, columns=TABLES[name]) for name, rows in tables.items()
    }
    for name, table in tables.items():
        table.to_csv(a.out / f"{name}.csv.gz", index=False, compression=GZIP_OPTIONS)
    metrics = summarize_run(a.out, tables, benchmark, cfg, matched)
    if hashes != {p.name: checksum(p) for p in sources}:
        raise ValueError("An input changed during the run")
    receipt = {
        "mode": a.mode,
        "protocol": protocol,
        "config": cfg,
        "start": start,
        "end": end,
        "metrics": metrics,
        "sessions": len(next(iter(books.values()))),
        "arms": list(books),
        "inputs": hashes,
        "outputs": {p.name: checksum(p) for p in sorted(a.out.iterdir())},
    }
    write_json(a.out / "run.json", receipt)
    print(json.dumps(metrics, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("panel", "benchmark", "out"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--mode", choices=["strict", "reference_proxy"], required=True)
    main(parser.parse_args())
