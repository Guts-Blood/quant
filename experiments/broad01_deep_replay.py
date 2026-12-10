"""Self-financing semiannual accounts for Broad 01, with point-in-time orders and dated A-share charges."""

from collections import Counter
from decimal import Decimal

import numpy as np
import pandas as pd

from factorlab.backtest.data import Day, Order
from factorlab.backtest.engine import Book, match, money

D = Decimal
ZERO = D("0")


def decimal(x):
    return D(str(x))


def fees(date, multiple):
    scale = decimal(multiple)
    return {
        "commission_bps": D("3") * scale,
        "min_commission": D("5") * scale,
        "transfer_bps": D("0.2" if date < pd.Timestamp("2022-04-29") else "0.1")
        * scale,
        "sell_tax_bps": D("10" if date < pd.Timestamp("2023-08-28") else "5") * scale,
        "slippage_bps": D("5") * scale,
        "participation": D(".01"),
    }


def market_session(code, date, row):
    if row is None or not (row.open > 0 and row.preclose > 0):
        return None
    width = (
        D(".20")
        if code.startswith(("30", "68"))
        else D(".05")
        if row.is_st and date < pd.Timestamp("2026-07-06")
        else D(".10")
    )
    previous = decimal(row.preclose)
    lower = money(previous * (1 - width))
    upper = money(previous * (1 + width))
    valid = row.trade_status == 1 and lower <= decimal(row.open) <= upper
    return Day(previous, lower, upper, "trading" if valid else "suspended", "none")


def budget_lot(code, budget, close):
    q = int(budget / decimal(close))
    if code.startswith("68"):
        return q if q >= 200 else 0
    return q // 100 * 100


def simulate(
    arm,
    targets,
    tape,
    action_map,
    days,
    multiple,
    cfg,
    era,
    *,
    seat_counts=None,
    unsubscribed_rights=(),
    round_partial_lots=False,
):
    book = Book(decimal(cfg["initial_cash"]))
    last_marks = {}
    locked = Counter()
    daily = []
    orders = []
    details = []
    holdings = []
    pending = set()
    prev_nav = book.cash
    start = min(targets)
    end = max(targets)
    sessions = days[(days >= start) & (days <= end)]
    for date in sessions:
        day_idx = days.get_loc(date)
        previous = days[day_idx - 1]
        before = dict(book.holdings)
        for key in list(locked):
            if key[1] <= date:
                del locked[key]
        book.sellable = Counter(book.holdings)
        for (c, _), amount in locked.items():
            book.sellable[c] -= amount
        values = tape.get(date, {})
        prior = tape.get(previous, {})
        for code, qty in before.items():
            row = values.get(code)
            if row is None or not row.close > 0:
                continue
            share_event = action_map.get((date, code))
            if share_event and (
                share_event.cash_per_share > 0 or share_event.bonus_ratio > 0
            ):
                if share_event.cash_per_share > 0:
                    amount = money(qty * decimal(share_event.cash_per_share))
                    pay = (
                        share_event.pay_date
                        if pd.notna(share_event.pay_date)
                        else pd.Timestamp("2099-12-31")
                    )
                    book.receivables[pay] += amount
                    details.append((date, code, "dividend_receivable", float(amount)))
                if share_event.bonus_ratio > 0:
                    entitlement = decimal(share_event.bonus_ratio) * qty
                    whole = int(entitlement)
                    book.holdings[code] += whole
                    listing = (
                        share_event.share_listing_date
                        if pd.notna(share_event.share_listing_date)
                        else pd.Timestamp("2099-12-31")
                    )
                    if listing <= date:
                        book.sellable[code] += whole
                    else:
                        locked[(code, listing)] += whole
                    fractional_cash = money(
                        (entitlement - whole) * decimal(row.preclose)
                    )
                    book.cash += fractional_cash
                    if fractional_cash:
                        details.append(
                            (
                                date,
                                code,
                                "fractional_share_proxy",
                                float(fractional_cash),
                            )
                        )
                    details.append((date, code, "share_allocation", float(entitlement)))
            elif (date, code) in unsubscribed_rights:
                details.append((date, code, "rights_not_subscribed", 0.0))
            elif (
                row.preclose > 0 and abs(float(last_marks[code]) - row.preclose) > 0.005
            ):
                mark = row.open if row.open > 0 else row.close
                amount = money(
                    qty * (last_marks[code] / decimal(row.preclose) - 1) * decimal(mark)
                )
                book.cash += amount
                details.append((date, code, "reference_reset_proxy", float(amount)))
        for pay in list(book.receivables):
            if pay <= date:
                book.cash += book.receivables.pop(pay)
        ticket = []
        if date in targets:
            names = set(targets[date])
            pending = set(book.holdings) - names
            seats = cfg["positions"] if seat_counts is None else seat_counts[date]
            budget = prev_nav * decimal(cfg["target_investment"]) / max(1, seats)
            for code in sorted(names):
                ref = prior.get(code)
                if ref is None or not ref.close > 0:
                    continue
                target = budget_lot(code, budget, ref.close)
                diff = target - before.get(code, 0)
                quantity = abs(diff)
                if (
                    round_partial_lots
                    and not code.startswith("68")
                    and (diff > 0 or target > 0)
                ):
                    quantity = (quantity // 100) * 100
                if quantity:
                    ticket.append((code, "buy" if diff > 0 else "sell", quantity))
        for code in sorted(pending):
            ticket.append((code, "sell", book.holdings[code]))
        traded = ZERO
        charges = ZERO
        slippage = ZERO
        for code, side, qty in sorted(ticket, key=lambda x: (x[1] != "sell", x[0])):
            if not qty:
                continue
            row = values.get(code)
            ref = prior.get(code)
            info = market_session(code, date, row)
            price = (
                (decimal(row.open), int(ref.volume))
                if row is not None
                and ref is not None
                and row.open > 0
                and np.isfinite(ref.volume)
                else None
            )
            if (
                code.startswith("68")
                and qty < 200
                and not (side == "sell" and qty == book.holdings[code])
            ):
                fill = {"reason": "below_star_minimum"}
            elif (
                side == "buy"
                and code not in book.holdings
                and len(book.holdings) >= seats
            ):
                fill = {"reason": "position_cap"}
            elif side == "buy" and row is not None and row.is_st:
                fill = {"reason": "st_entry"}
            else:
                fill = match(
                    book,
                    Order(code, side, qty, str(previous.date())),
                    info,
                    price,
                    fees(date, multiple),
                    day_idx,
                )
            ok = fill["reason"] == "filled"
            orders.append(
                (
                    date,
                    code,
                    side,
                    qty,
                    fill["reason"],
                    float(fill.get("gross", 0)),
                    float(fill.get("fees", 0)),
                    float(fill.get("slippage_cost", 0)),
                )
            )
            if ok:
                traded += decimal(fill["gross"])
                charges += decimal(fill["fees"])
                slippage += decimal(fill["slippage_cost"])
                if code in pending and code not in book.holdings:
                    pending.remove(code)
        invested = ZERO
        stale = ZERO
        for code, qty in book.holdings.items():
            row = values.get(code)
            if row is not None and row.close > 0:
                last_marks[code] = decimal(row.close)
            mark = last_marks[code] * qty
            invested += mark
            if row is None or not row.trade_status:
                stale += mark
            holdings.append((date, code, qty, float(mark)))
        receivables = sum(book.receivables.values(), ZERO)
        nav = book.cash + invested + receivables
        daily.append(
            (
                date,
                float(nav),
                float(book.cash),
                float(invested),
                float(receivables),
                float(stale),
                len(book.holdings),
                float(charges),
                float(slippage),
                float(traded / (2 * prev_nav)),
            )
        )
        prev_nav = nav
    outputs = {}
    for name, rows, fields in [
        (
            "nav",
            daily,
            "date nav cash equity receivables stale_value positions fees slippage half_turnover",
        ),
        ("orders", orders, "date code side qty reason gross fees slippage"),
        ("actions", details, "date code method amount"),
        ("holdings", holdings, "date code quantity market_value"),
    ]:
        result = pd.DataFrame(rows, columns=fields.split())
        result.insert(0, "era", era)
        result.insert(1, "arm", arm)
        result.insert(2, "cost_multiplier", multiple)
        outputs[name] = result
    return outputs
