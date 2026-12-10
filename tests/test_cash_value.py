import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from factorlab.factors.broad import cash_value_rank_blend, two_year_cash_floor

try:
    from experiments.broad01_deep_replay import simulate
    from experiments.cash_value_panel import open_return, select_books
    from experiments.cash_value_replay import correlations, portfolio_metrics
except ImportError:
    simulate = None


class ScoreTests(unittest.TestCase):
    def test_floor_requires_two_profitable_years_and_preserves_signs(self):
        values = [
            pd.Series(x)
            for x in (
                [20, 0, 10, 10],
                [10, 1, 0, 2],
                [10, 10, 20, np.nan],
                [5, 2, 5, 1],
            )
        ]
        np.testing.assert_allclose(
            two_year_cash_floor(*values), [1 / 3, -1, np.nan, np.nan], equal_nan=True
        )
        np.testing.assert_allclose(
            cash_value_rank_blend(pd.Series([0.5, -0.1]), pd.Series([1, 0.5])),
            [0.75, np.nan],
            equal_nan=True,
        )


@unittest.skipIf(simulate is None, "optional research dependencies")
class ResearchTests(unittest.TestCase):
    def test_score_selection_only_uses_declared_inputs_and_leaves_cash(self):
        df = pd.DataFrame(
            {
                "industry": ["I", "I", "J", "J"],
                "code": ["A", "B", "C", "D"],
                "ep": [1, 2, 3, 4],
                "cash_quality": [0.1, -0.1, -0.2, -0.3],
                "blend": [0.2, 0.4, 0.6, 0.8],
                "screen": [0.25, 0, 0, 0],
                "r60": [99, -99, 99, -99],
            }
        )
        x = select_books(df, 2)
        self.assertEqual(x["ep"], ["B", "D"])
        self.assertEqual(x["screen"], ["A"])
        self.assertEqual(x, select_books(df.assign(r60=df.r60 * -1), 2))

    def test_ic_uses_ties_and_only_names_with_available_outcomes(self):
        g = pd.DataFrame(
            {
                "date": pd.Timestamp("2024-05-31"),
                "industry": ["I"] * 4,
                "ep": [1, 2, 3, 4],
                "cash_quality": [1, 2, 3, 4],
                "blend": [1, 2, 3, 4],
                "screen": [0, 0, 2, 3],
                "r20": [-1, 1, 0, np.nan],
                "r60": [1, 2, 3, 4],
            }
        )
        result = correlations(g).set_index(["factor", "horizon"])
        self.assertEqual(result.at[("ep", 20), "labelled"], 3)
        self.assertAlmostEqual(result.at[("screen", 20), "rank_ic"], 0.0)
        self.assertAlmostEqual(result.at[("ep", 60), "rank_ic"], 1.0)

    def test_open_label_and_unsubscribed_rights(self):
        days = pd.to_datetime(["2022-02-22", "2022-02-23", "2022-02-24", "2022-02-25"])

        def bars(values):
            return pd.DataFrame({"000970": values, "000001": values}, index=days)

        fields = {
            "open": bars([9, 10, 8, 10]),
            "close": bars([10, 10, 9, 10]),
            "preclose": bars([9, 10, 8, 9]),
            "trade_status": bars([1, 1, 1, 1]),
        }
        result = open_return(fields, 0, 2)
        self.assertAlmostEqual(result["000970"], 0.0)
        self.assertAlmostEqual(result["000001"], 0.25)

    def test_sharpe_uses_daily_arithmetic_returns_and_includes_idle_days(self):
        dates = pd.to_datetime(
            [
                "2024-05-28",
                "2024-05-29",
                "2024-05-30",
                "2024-05-31",
                "2024-06-03",
                "2024-06-04",
            ]
        )
        nav = [1000000, 1010000, 1010000, 999900, 1009899, 1009899]
        book = pd.DataFrame(
            {
                "date": dates,
                "nav": nav,
                "equity": 0,
                "half_turnover": 0,
                "fees": 0,
                "slippage": 0,
            }
        )
        r = np.array([0.01, 0, -0.01, 0.01, 0])
        totals = portfolio_metrics(book, dates)[0]
        self.assertAlmostEqual(
            totals["sharpe"], np.sqrt(252) * r.mean() / r.std(ddof=1)
        )
        self.assertAlmostEqual(totals["total_return"], nav[-1] / nav[0] - 1)

    def test_seat_counts_and_partial_lots(self):
        days = pd.bdate_range("2024-01-02", periods=5)
        tick = SimpleNamespace(
            open=10, preclose=10, close=10, trade_status=1, is_st=0, volume=10000000
        )
        ex = SimpleNamespace(
            open=8, preclose=8, close=8, trade_status=1, is_st=0, volume=10000000
        )
        tape = {d: {"000001": tick if i < 2 else ex} for i, d in enumerate(days)}
        event = SimpleNamespace(
            cash_per_share=0, bonus_ratio=0.25, share_listing_date=days[2]
        )
        targets = {days[1]: ["000001"], days[3]: ["000001"], days[4]: []}
        ledgers = simulate(
            "ew",
            targets,
            tape,
            {(days[2], "000001"): event},
            days,
            0,
            {"initial_cash": 3500, "target_investment": 0.9, "positions": 12},
            "study",
            seat_counts={k: 1 for k in targets},
            round_partial_lots=True,
        )
        orders = ledgers["orders"]
        self.assertEqual(list(orders.qty), [300, 375])
        self.assertEqual(ledgers["nav"].iloc[-1].cash, 3500)


if __name__ == "__main__":
    unittest.main()
