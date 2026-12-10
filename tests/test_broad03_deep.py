"""Regressions for cash-persistence annual cohort accounting."""

import unittest
from decimal import Decimal
from types import SimpleNamespace

try:
    import duckdb  # noqa: F401
    import exchange_calendars  # noqa: F401
    import pandas as pd
    import scipy  # noqa: F401

    from experiments.broad03_deep import INITIAL, run_book, trading_costs
except ImportError:
    pd = None


@unittest.skipIf(pd is None, "requires market dependencies")
class CashPersistenceLedgerTest(unittest.TestCase):
    def test_dividend_receivable_after_sale_settles_without_changing_nav(self):
        code = "600004"
        dates = pd.bdate_range("2024-05-31", periods=83)
        tape = pd.DataFrame(
            {
                "date": dates,
                "symbol": code,
                "open": [10, 10, *([9] * 81)],
                "close": [10, 10, *([9] * 81)],
                "preclose": [10, 10, *([9] * 81)],
                "volume": 100_000_000,
                "amount": 800_000_000,
                "is_st": 0,
                "trade_status": 1,
            }
        ).set_index(["date", "symbol"])
        event = SimpleNamespace(cash_per_share=1, bonus_ratio=0, pay_date=dates[4])
        pairs = pd.DataFrame(
            {"persistent": [code], "one_year": [code], "decision": [dates[0]]}
        )
        daily, orders, events, years = run_book(
            "persistent",
            1,
            1,
            {2024: (0, pairs)},
            dates,
            tape,
            {(dates[2], code): event},
            set(),
        )
        self.assertEqual([order[8] for order in orders], ["filled", "filled"])
        self.assertEqual(daily[1][8], 95_000)
        self.assertEqual(daily[1][7], 0)
        self.assertEqual(daily[-1][8], 0)
        self.assertEqual(daily[1][5], daily[-1][5])
        self.assertEqual(daily[-1][5], daily[-1][6])
        self.assertEqual(len(events), 1)
        self.assertAlmostEqual(
            float(INITIAL) - years[0][8], years[0][-2] + years[0][-1], places=6
        )

    def test_historical_tax_rate_change_and_stress(self):
        self.assertEqual(
            trading_costs(pd.Timestamp("2023-08-25"), 1)["sell_tax_bps"], Decimal(10)
        )
        self.assertEqual(
            trading_costs(pd.Timestamp("2023-08-28"), 1)["sell_tax_bps"], Decimal(5)
        )
        self.assertEqual(
            trading_costs(pd.Timestamp("2022-04-28"), 1)["transfer_bps"], Decimal(".2")
        )
        self.assertEqual(
            trading_costs(pd.Timestamp("2022-04-29"), 2)["transfer_bps"], Decimal(".2")
        )
