"""Replay fixed May cash-conversion cohorts in two independent continuous cash accounts."""

import hashlib
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from factorlab.backtest.data import Day, Order
from factorlab.backtest.engine import Book, match, money

from .broad03_deep_actions import BASE, PAIRS, SHARED, frozen
from .broad03_persistence import financials

D = Decimal
INITIAL = D("1000000")
ARMS = ("persistent", "one_year")
DEST = Path("research/broad-pilots")


def load_market():
    pairs = frozen()
    files = sorted((SHARED / "quotes").glob("*.parquet"))
    days = pd.DatetimeIndex([p.stem for p in files])
    specs = {}
    wanted = set()
    for y, g in pairs.groupby("year"):
        i = days.get_loc(g.decision.iloc[0])
        specs[y] = (i, g)
        wanted.update(range(i - 63, i + 81))
    selected = [files[i] for i in sorted(wanted)]
    codes = sorted(set(pairs.persistent) | set(pairs.one_year))
    with duckdb.connect() as con:
        con.execute("set threads=2")
        raw = con.execute(
            """select date,symbol,open,close,preclose,volume,amount,is_st,trade_status
                from read_parquet(?) where adjustflag=3 and symbol in (select unnest(?)) order by date,symbol""",
            [list(map(str, selected)), codes],
        ).df()
    if raw.duplicated(["symbol", "date"]).any():
        raise ValueError("Duplicate quotes")
    tape = raw.set_index(["date", "symbol"]).sort_index()
    source_hash = hashlib.sha256()
    for p in selected:
        source_hash.update(
            (p.name + " " + hashlib.sha256(p.read_bytes()).hexdigest() + "\n").encode()
        )
    return specs, days, tape, source_hash.hexdigest()


def d(x):
    return D(str(x))


def trading_costs(day, mult):
    """History-specific stamp duty and transfer rate; double scenario doubles explicit costs and slip."""
    return {
        "commission_bps": D(3) * mult,
        "min_commission": D(5) * mult,
        "sell_tax_bps": D(10 if day < pd.Timestamp("2023-08-28") else 5) * mult,
        "transfer_bps": D("0.2" if day < pd.Timestamp("2022-04-29") else "0.1") * mult,
        "slippage_bps": D(5) * mult,
        "participation": D("0.01"),
    }


def trade(book, day, idx, code, side, quantity, quote, prior, costs):
    order = Order(code, side, quantity, str(prior[0].date()))
    if quote is None:
        return {"reason": "no_daily_row"}
    width = (
        D("0.2")
        if code.startswith(("30", "68"))
        else D("0.05")
        if quote.is_st and day < pd.Timestamp("2026-07-06")
        else D("0.1")
    )
    reference = d(quote.preclose)
    lower = money(reference * (1 - width))
    upper = money(reference * (1 + width))
    if quote.open <= 0 or quote.trade_status != 1:
        return {"reason": "suspended"}
    if side == "buy" and quote.is_st:
        return {"reason": "entry_ST"}
    if not lower <= d(quote.open) <= upper:
        return {"reason": "unverified_price_band"}
    previous = prior[1]
    capacity = (
        int(previous.volume)
        if previous is not None and previous.trade_status == 1
        else 0
    )
    info = Day(d(quote.close), lower, upper, "trading", "none")
    return match(book, order, info, (d(quote.open), capacity), costs, idx)


def run_book(arm, mult, horizon, specs, days, tape, actions, ref_audit):
    book = Book(INITIAL)
    nav = INITIAL
    daily = []
    orders = []
    dividends = []
    year_rows = []
    # Cache only histories around the six annual purchase windows.
    quotes = {
        key: row
        for key, row in zip(tape.index, tape.itertuples(index=False), strict=True)
    }
    for year, (signal, g) in specs.items():
        start_nav = nav
        selected = list(g[arm])
        weights = len(selected)
        holdings_marks = {}
        locked = {}
        payout = Counter()
        yearly_gross = yearly_fees = yearly_slip = D(0)
        previous = days[signal]
        sizes = {}
        for code in selected:
            bar = quotes.get((previous, code))
            capital = nav * D("0.95") / weights
            raw = (
                int(capital / d(bar.close)) if bar is not None and bar.close > 0 else 0
            )
            units = (
                raw
                if code.startswith("688") and raw >= 200
                else (0 if code.startswith("688") else raw // 100 * 100)
            )
            sizes[code] = units
        # Fixed 20 or 60 open-to-open horizon; leave unfilled purchases in cash, retry exits.
        entry = signal + 1
        final = entry + horizon
        end = final
        for ix in range(entry, signal + 81):
            day = days[ix]
            prior = days[ix - 1]
            dividend_value = D(0)
            share_value = D(0)
            pnl = D(0)
            explicit = D(0)
            slip = D(0)
            gross = D(0)
            before = book.holdings.copy()
            book.sellable = Counter(book.holdings)
            for (code, listing), qty in locked.items():
                if listing > day:
                    book.sellable[code] -= qty
            for code, qty in list(before.items()):
                b = quotes.get((day, code))
                old = holdings_marks[code]
                a = actions.get((day, code))
                if b is None:
                    if a is not None:
                        raise ValueError("Held distribution without current mark")
                    continue
                close = d(b.close)
                ref = d(b.preclose)
                if a is None:
                    if abs(old - ref) > D(".011"):
                        ref_audit.add((str(day.date()), code, str(old), str(ref)))
                    pnl += qty * (close - old)
                else:
                    cash_due = money(d(a.cash_per_share) * qty)
                    if cash_due:
                        if pd.isna(a.pay_date):
                            raise ValueError(f"Missing payout date for {code} {day}")
                        payout[a.pay_date] += cash_due
                        dividend_value += cash_due
                    shares_exact = d(a.bonus_ratio) * qty
                    if shares_exact:
                        listing = (
                            a.share_listing_date
                            if pd.notna(a.share_listing_date)
                            else a.share_credit_date
                        )
                        if pd.isna(listing):
                            raise ValueError(f"Missing share listing {code} {day}")
                        count = int(shares_exact)
                        fraction = shares_exact - count
                        book.holdings[code] += count
                        if listing <= day:
                            book.sellable[code] += count
                        else:
                            locked[code, listing] = (
                                locked.get((code, listing), 0) + count
                            )
                        # Approximate exchange residual allocation with cash in lieu of fractional shares.
                        cash_fraction = money(fraction * close)
                        book.cash += cash_fraction
                        share_value += count * close + cash_fraction
                    if cash_due or shares_exact:
                        dividends.append(
                            (
                                year,
                                day,
                                arm,
                                horizon,
                                mult,
                                code,
                                float(cash_due),
                                float(shares_exact),
                                qty,
                            )
                        )
                    pnl += qty * (close - old)
                holdings_marks[code] = close
            for due in list(payout):
                if due <= day:
                    book.cash += payout.pop(due)
            trades = (
                [(code, "buy", qty) for code, qty in sizes.items()]
                if ix == entry
                else []
            )
            if ix >= final:
                trades.extend(
                    (code, "sell", qty) for code, qty in list(book.holdings.items())
                )
            for code, side, qty in sorted(trades):
                b = quotes.get((day, code))
                if qty == 0:
                    fill = {"reason": "minimum_lot"}
                else:
                    fill = trade(
                        book,
                        day,
                        ix,
                        code,
                        side,
                        qty,
                        b,
                        (prior, quotes.get((prior, code))),
                        trading_costs(day, mult),
                    )
                ok = fill["reason"] == "filled"
                fees = d(fill.get("fees", "0"))
                slippage = d(fill.get("slippage_cost", "0"))
                amount = d(fill.get("gross", "0"))
                orders.append(
                    (
                        year,
                        day,
                        arm,
                        horizon,
                        mult,
                        code,
                        side,
                        qty,
                        fill["reason"],
                        float(amount),
                        float(fees),
                        float(slippage),
                    )
                )
                if ok:
                    explicit += fees
                    slip += slippage
                    gross += amount
                    sign = 1 if side == "buy" else -1
                    pnl += qty * sign * (d(b.close) - d(fill["fill_price"])) - fees
                    holdings_marks[code] = d(b.close)
            yearly_gross += gross
            yearly_fees += explicit
            yearly_slip += slip
            invested = sum(
                (q * holdings_marks[k] for k, q in book.holdings.items()), D(0)
            )
            accrual = sum(payout.values(), D(0))
            next_nav = book.cash + invested + accrual
            if money(next_nav - nav) != money(pnl + share_value + dividend_value):
                raise ValueError(
                    f"Unreconciled {arm} {day} {next_nav - nav} {pnl + share_value + dividend_value}"
                )
            daily.append(
                (
                    day,
                    year,
                    arm,
                    horizon,
                    mult,
                    float(next_nav),
                    float(book.cash),
                    float(invested),
                    float(accrual),
                    float(gross / nav / 2),
                    float(explicit + slip),
                )
            )
            nav = next_nav
            if ix >= final and not book.holdings and not payout:
                end = ix
                break
        if book.holdings or payout:
            raise ValueError(f"Unsettled at end {year} {arm} {book.holdings} {payout}")
        year_rows.append(
            (
                year,
                arm,
                horizon,
                mult,
                len(selected),
                days[entry],
                days[end],
                float(start_nav),
                float(nav),
                float(nav / start_nav - 1),
                float(yearly_gross / start_nav / 2),
                float(yearly_fees),
                float(yearly_slip),
            )
        )
    return daily, orders, dividends, year_rows


def fundamentals():
    pairs = frozen()
    with duckdb.connect() as con:
        annual = con.execute(
            "select * from read_parquet(?)", [str(BASE.parent / "annual.parquet")]
        ).df()
    fs = financials(annual)
    for arm in ARMS:
        pairs = pairs.merge(
            fs[["code", "fiscal", "cfo"]].rename(
                columns={"code": arm, "cfo": arm + "_cfo"}
            ),
            on=[arm, "fiscal"],
            how="left",
            validate="many_to_one",
        )
    rows = []
    for k in ["future_cfo", "full_year_cfo", "future_charge"]:
        f = pairs.dropna(subset=[x + "_" + k for x in ARMS]).copy()
        y = f["persistent_" + k] - f["one_year_" + k]
        f["y"] = y
        for col in ("quality", "margin", "ep", "cfo"):
            f["d_" + col] = f["persistent_" + col] - f["one_year_" + col]
        cov = ["d_quality", "d_margin", "d_ep", "d_cfo"]
        x = np.column_stack([np.ones(len(f)), f[cov]])
        adj = np.linalg.lstsq(x, y, rcond=None)[0][0]
        near = f[f.d_cfo.abs() <= 0.03]
        leave = [f[f.industry.ne(code)].y.mean() for code in f.industry.unique()]
        rows.append(
            {
                "measure": k,
                "pairs": len(f),
                "matched_spread": y.mean(),
                "current_cfo_gap": f.d_cfo.mean(),
                "adjusted_spread": adj,
                "tightened_cfo_pairs": len(near),
                "tightened_cfo_spread": near.y.mean(),
                "leave_one_sector_low": min(leave),
                "leave_one_sector_high": max(leave),
                "year_equal": f.groupby("year").y.mean().mean(),
                "positive_years": int(f.groupby("year").y.mean().gt(0).sum()),
            }
        )
    return pd.DataFrame(rows)


def main():
    specs, days, tape, quote_hash = load_market()
    cols = [
        "date",
        "record_date",
        "pay_date",
        "share_listing_date",
        "share_credit_date",
    ]
    actions = pd.read_csv(
        BASE / "actions.csv", dtype={"stock_code": str}, parse_dates=cols
    )
    key = actions.set_index(["date", "stock_code"], drop=False)
    if key.index.has_duplicates:
        raise ValueError("Duplicate action rows")
    ae = {i: r for i, r in zip(key.index, key.itertuples(), strict=True)}
    dailies = []
    orders = []
    divs = []
    years = []
    audit = set()
    for mult in [1, 2]:
        for horizon in (60, 20):
            for arm in ARMS:
                stage = run_book(arm, mult, horizon, specs, days, tape, ae, audit)
                for dest, part in zip(
                    [dailies, orders, divs, years], stage, strict=True
                ):
                    dest.extend(part)
    df = pd.DataFrame(
        dailies,
        columns=[
            "date",
            "year",
            "arm",
            "horizon",
            "cost_multiple",
            "nav",
            "cash",
            "stock_value",
            "receivables",
            "oneway_turnover",
            "friction",
        ],
    )
    od = pd.DataFrame(
        orders,
        columns=[
            "year",
            "date",
            "arm",
            "horizon",
            "cost_multiple",
            "code",
            "side",
            "requested_shares",
            "reason",
            "gross",
            "fees",
            "slippage",
        ],
    )
    dd = pd.DataFrame(
        divs,
        columns=[
            "year",
            "date",
            "arm",
            "horizon",
            "cost_multiple",
            "code",
            "gross_dividends",
            "bonus_entitlement",
            "shares",
        ],
    )
    yy = pd.DataFrame(
        years,
        columns=[
            "year",
            "arm",
            "horizon",
            "cost_multiple",
            "eligible",
            "entry",
            "last_exit_or_payment",
            "initial_nav",
            "ending_nav",
            "return",
            "half_traded_over_start",
            "fees",
            "slippage",
        ],
    )
    # Expand every trading session including idle cash months, preserving capital between annual windows.
    out = []
    for keys, g in df.groupby(["arm", "horizon", "cost_multiple"]):
        arm, h, m = keys
        cal = days[(days >= min(specs[2021][1].decision)) & (days <= g.date.max())]
        v = g.set_index("date").reindex(cal)
        for col in ["nav", "cash"]:
            v[col] = v[col].ffill().fillna(float(INITIAL))
        for col in ["oneway_turnover", "friction", "stock_value", "receivables"]:
            v[col] = v[col].fillna(0)
        v["arm"], v["horizon"], v["cost_multiple"] = arm, h, m
        v.index.name = "date"
        out.append(v.reset_index())
    full = pd.concat(out, ignore_index=True)
    summary = []
    for (arm, h, m), g in full.groupby(["arm", "horizon", "cost_multiple"]):
        for period, lo, hi in [
            ("all", 2021, 2026),
            ("early_extension", 2021, 2023),
            ("later_benchmark", 2024, 2026),
        ]:
            subset = yy[
                yy.arm.eq(arm)
                & yy.horizon.eq(h)
                & yy.cost_multiple.eq(m)
                & yy.year.between(lo, hi)
            ].sort_values("year")
            v = g[
                g.date.between(
                    subset.entry.iloc[0], subset.last_exit_or_payment.iloc[-1]
                )
            ]
            s0 = subset.initial_nav.iloc[0]
            yvalues = np.r_[s0, v.nav.to_numpy()]
            maxdd = float(np.min(yvalues / np.maximum.accumulate(yvalues) - 1))
            fills = od[
                od.arm.eq(arm)
                & od.horizon.eq(h)
                & od.cost_multiple.eq(m)
                & od.year.between(lo, hi)
            ]
            b = fills[fills.side.eq("buy")]
            summary.append(
                {
                    "arm": arm,
                    "horizon": h,
                    "cost_multiple": m,
                    "period": period,
                    "total_return": yvalues[-1] / s0 - 1,
                    "max_drawdown": maxdd,
                    "oneway_turnover": v.oneway_turnover.sum(),
                    "mean_invested_fraction": (v.stock_value / v.nav).mean(),
                    "fills": int(b.reason.eq("filled").sum()),
                    "eligible": len(b),
                    "fees": subset.fees.sum(),
                    "slippage": subset.slippage.sum(),
                    "fees_over_segment_start": subset.fees.sum() / s0,
                    "slippage_over_segment_start": subset.slippage.sum() / s0,
                }
            )
    sums = pd.DataFrame(summary)
    for slug, obj in [
        ("annual", yy),
        ("summary", sums),
        ("fundamentals", fundamentals()),
        ("orders", od[(od.horizon == 60) & (od.cost_multiple == 1)]),
        ("dividends", dd[(dd.horizon == 60) & (dd.cost_multiple == 1)]),
        ("daily", full[(full.horizon == 60) & (full.cost_multiple == 1)]),
    ]:
        obj.to_csv(
            DEST / ("03-deep-" + slug + ".csv"), index=False, float_format="%.10g"
        )
    (BASE / "all_orders.csv").write_text(od.to_csv(index=False))
    actions.to_csv(DEST / "03-deep-actions.csv", index=False)
    receipt = {
        "initial_cny": float(INITIAL),
        "pairs_sha256": hashlib.sha256(PAIRS.read_bytes()).hexdigest(),
        "quotes_sha256": quote_hash,
        "actions_sha256": hashlib.sha256(
            (BASE / "actions.csv").read_bytes()
        ).hexdigest(),
        "unexplained_reference_resets": sorted(audit),
        "action_sources_digest": hashlib.sha256(
            (BASE / "action_sources.json").read_bytes()
        ).hexdigest(),
        "entry_and_exit": "one next-open entry after May close, primary exit at open 60 sessions after entry; financing stays continuous with cash held between annual windows",
        "quote_source": "datasets/broad-common/quotes, pinned Git blobs, merged required decision, risk, settlement and exit windows",
        "code_sha256": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(Path(__file__).parent.glob("broad03_deep*.py"))
        },
        "output_sha256": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(DEST.glob("03-deep-*.csv"))
        },
    }
    (DEST / "03-deep-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(sums[sums.horizon.eq(60)].to_string(index=False))
    print("Unexplained resets", audit)


if __name__ == "__main__":
    main()
