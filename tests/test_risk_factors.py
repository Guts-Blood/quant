"""Risk-measure formulas checked against independent reference calculations."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from factorlab.factors import (
    CATALOG,
    compute,
    low_beta,
    low_downside_volatility,
    low_idiosyncratic_volatility,
    low_max_return,
)


def sample(n=40, seed=7):
    rng = np.random.default_rng(seed)
    market = pd.Series(rng.normal(0, 0.012, n))
    stock = 0.0002 + 1.3 * market + pd.Series(rng.normal(0, 0.008, n))
    return stock, market


class RiskFormulaTests(unittest.TestCase):
    def test_beta_matches_least_squares_slope(self):
        stock, market = sample()
        window = 25
        result = low_beta(stock, market, window=window)
        self.assertTrue(result.iloc[: window - 1].isna().all())
        x, y = market.iloc[-window:].to_numpy(), stock.iloc[-window:].to_numpy()
        slope = np.polyfit(x, y, 1)[0]
        self.assertAlmostEqual(result.iloc[-1], -slope, places=10)

    def test_idiosyncratic_volatility_matches_residual_standard_error(self):
        stock, market = sample()
        window = 30
        result = low_idiosyncratic_volatility(stock, market, window=window)
        x, y = market.iloc[-window:].to_numpy(), stock.iloc[-window:].to_numpy()
        design = np.column_stack([np.ones(window), x])
        coef, *_ = np.linalg.lstsq(design, y, rcond=None)
        residual = y - design @ coef
        expected = math.sqrt(residual @ residual / (window - 2))
        self.assertAlmostEqual(result.iloc[-1], -expected, places=10)

    def test_downside_volatility_ignores_gains(self):
        returns = pd.Series([0.05, -0.02, 0.10, -0.04])
        result = low_downside_volatility(returns, window=4)
        self.assertAlmostEqual(result.iloc[-1], -math.sqrt((0.02**2 + 0.04**2) / 4))
        gains_only = low_downside_volatility(pd.Series([0.01, 0.2, 0.03]), window=3)
        self.assertEqual(gains_only.iloc[-1], 0.0)

    def test_max_return_averages_largest_days(self):
        returns = pd.Series([0.01, 0.09, -0.03, 0.05, 0.02, 0.07])
        result = low_max_return(returns, window=5, top=2)
        self.assertTrue(result.iloc[:4].isna().all())
        self.assertAlmostEqual(result.iloc[4], -(0.09 + 0.05) / 2)
        self.assertAlmostEqual(result.iloc[5], -(0.09 + 0.07) / 2)

    def test_missing_session_in_either_input_breaks_the_window(self):
        stock, market = sample(n=12)
        market.iloc[5] = np.nan
        for result in (low_beta(stock, market, window=4),
                       low_idiosyncratic_volatility(stock, market, window=4)):
            self.assertTrue(result.iloc[5:9].isna().all())
            self.assertTrue(result.iloc[9:].notna().all())
        returns = pd.Series([0.01, np.nan, 0.02, 0.03, 0.04])
        self.assertTrue(low_max_return(returns, window=2, top=1).iloc[1:3].isna().all())
        self.assertTrue(low_downside_volatility(returns, window=2).iloc[1:3].isna().all())

    def test_future_sessions_do_not_change_past_scores(self):
        stock, market = sample(n=30)
        before = low_idiosyncratic_volatility(stock.iloc[:20], market.iloc[:20], window=10)
        stock.iloc[25] = 0.5
        after = low_idiosyncratic_volatility(stock, market, window=10)
        pd.testing.assert_series_equal(before, after.iloc[:20])

    def test_invalid_inputs_are_rejected(self):
        stock, market = sample(n=10)
        with self.assertRaises(ValueError):
            low_beta(stock, market.iloc[:-1], window=3)
        with self.assertRaises(ValueError):
            low_max_return(stock, window=3, top=4)
        with self.assertRaises(ValueError):
            low_downside_volatility(pd.Series([0.1, -1.5]), window=2)
        with self.assertRaises(ValueError):
            low_idiosyncratic_volatility(stock, market, window=3)


class MultiColumnCatalogTests(unittest.TestCase):
    def setUp(self):
        stock, market = sample(n=8)
        self.calendar = pd.bdate_range("2025-01-02", periods=8)
        self.panel = pd.DataFrame({
            "date": list(self.calendar) * 2,
            "symbol": ["A"] * 8 + ["B"] * 8,
            "return": list(stock) + list(stock * 0.5),
            "market_return": list(market) * 2,
        })

    def test_every_entry_declares_input_columns(self):
        for name, spec in CATALOG.items():
            with self.subTest(name=name):
                self.assertIsInstance(spec["columns"], tuple)
                self.assertTrue(spec["columns"])
                self.assertTrue(spec["hypothesis"])

    def test_two_input_factor_matches_direct_formula(self):
        result = compute(self.panel, "lowbeta", calendar=self.calendar,
                         parameters={"window": 5})
        a = result[result.symbol.eq("A")].set_index("date").value
        direct = low_beta(self.panel["return"].iloc[:8], self.panel.market_return.iloc[:8],
                          window=5)
        np.testing.assert_allclose(a.to_numpy(), direct.to_numpy(), equal_nan=True)
        b = result[result.symbol.eq("B")].set_index("date").value
        self.assertAlmostEqual(b.iloc[-1], a.iloc[-1] * 0.5)

    def test_missing_second_input_is_reported(self):
        panel = self.panel.copy()
        panel.loc[3, "market_return"] = np.nan
        result = compute(panel, "lowbeta", calendar=self.calendar, parameters={"window": 3})
        a = result[result.symbol.eq("A")].set_index("date")
        self.assertEqual(a.loc[self.calendar[3], "missing_reason"], "missing_input")
        self.assertTrue(a.value.iloc[3:6].isna().all())
        self.assertTrue(math.isfinite(a.value.iloc[6]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
