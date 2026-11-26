import json
import unittest

import pandas as pd

from experiments.two_year_rankings import (
    EXECUTION,
    MarketTape,
    allocate,
    pair_control,
    replay,
)


class IndustryTrialTests(unittest.TestCase):
    def test_fixed_seats_and_same_industry_unique_controls(self):
        day = pd.DataFrame(
            {
                "industry": ["A", "A", "A", "A", "B", "B"],
                "size_rank": [0.1, 0.2, 0.7, 0.9, 0.1, 0.6],
                "liquid_rank": [0.2, 0.25, 0.6, 0.7, 0.1, 0.6],
            },
            index=list("abcdef"),
        )
        self.assertEqual(allocate(day.industry, 3).to_dict(), {"A": 2, "B": 1})
        chosen, details = pair_control(
            day, ["a", "c", "e"], {"c": "d"}, 1, "2030-01-01"
        )
        self.assertEqual(chosen, {"a": "b", "c": "d", "e": "f"})
        self.assertFalse(next(row for row in details if row[3] == "c")[5])

    def test_dividend_and_pending_share_listing_never_enter_cash_together(self):
        dates = pd.bdate_range("2024-03-01", periods=5)
        rows = []
        for i, day in enumerate(dates):
            rows.append(
                {
                    "date": day,
                    "stock_code": "600000",
                    "open": 10 if i < 2 else 8,
                    "close": 10 if i < 2 else 8,
                    "preclose": 10 if i < 2 else 8,
                    "volume": 1000000,
                    "tradable": True,
                    "limit_down": 5,
                    "limit_up": 15,
                    "industry": "A",
                    "action": "cash_stock" if i == 2 else "none",
                    "cash_per_share": 0.4 if i == 2 else 0,
                    "share_ratio": 0.2 if i == 2 else 0,
                    "pay_date": dates[3] if i == 2 else None,
                    "share_listing_date": dates[4] if i == 2 else None,
                }
            )
        tape = MarketTape(pd.DataFrame(rows).set_index(["date", "stock_code"]))
        targets = dict(zip(dates[1:], [["600000"], [], [], []]))
        cfg = json.loads(EXECUTION.read_bytes())
        daily, orders, _, _, events = replay(
            "fixture", targets, tape, dates, cfg, "reference_proxy"
        )
        self.assertEqual(daily[1][5], 400)
        self.assertEqual(daily[2][5], 0)
        self.assertEqual(daily[1][6], 1600)
        self.assertEqual(daily[2][6], 1600)
        self.assertEqual(daily[3][6], 0)
        self.assertEqual(orders[-2][5], "t_plus_one")
        self.assertEqual(
            [event[3] for event in events], ["cash_receivable", "share_allocation"]
        )
