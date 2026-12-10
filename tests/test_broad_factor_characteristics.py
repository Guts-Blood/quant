import unittest

import numpy as np
import pandas as pd

from factorlab.factors import CATALOG, compute


class BroadCharacteristicsTests(unittest.TestCase):
    def test_lagged_trend_excludes_recent_observations_and_missing_sessions(self):
        dates = pd.bdate_range("2025-01-02", periods=7)
        panel = pd.DataFrame(
            {
                "date": dates,
                "symbol": "A",
                "industry_excess_return": [1, np.nan, -1, 1, -1, -1, 1],
            }
        )
        out = compute(
            panel,
            "trend_continuity",
            calendar=dates,
            parameters={"window": 3, "skip": 1, "min_observations": 2},
        )
        self.assertEqual(out.value.iloc[3], 0.5)
        self.assertEqual(out.value.iloc[4], 0.5)
        self.assertAlmostEqual(out.value.iloc[6], 1 / 3)

    def test_complete_years_and_comparable_profit_are_required(self):
        score = CATALOG["normalized_earnings_yield"]["function"]
        val = score(
            *map(pd.Series, [[2, 2, 2], [9, np.nan, 9], [3, 3, 3], [100, 100, 0]])
        )
        np.testing.assert_allclose(val, [0.03, np.nan, np.nan], equal_nan=True)
        persist = CATALOG["cash_conversion_persistence"]["function"]
        res = persist(
            pd.Series([0.1, 0.1, 0, 0.2]), pd.Series([0.1, -0.1, 0.2, np.nan])
        )
        np.testing.assert_allclose(res, [1, 0, np.nan, np.nan], equal_nan=True)

    def test_operating_changes_and_nested_model_direction(self):
        margin = CATALOG["operating_margin_improvement"]["function"]
        val = margin(*map(pd.Series, [[20, 10], [100, 0], [10, 5], [100, 100]]))
        np.testing.assert_allclose(val, [0.1, np.nan], equal_nan=True)
        capital = CATALOG["capital_efficiency_change"]["function"]
        self.assertAlmostEqual(
            capital(*map(pd.Series, [[26], [100], [30], [75]])).iloc[0], 0.14
        )
        delay = CATALOG["industry_price_delay"]["function"]
        val = delay(pd.Series([0.3, 0.3, 0]), pd.Series([0.4, 0.1, 0.0]))
        np.testing.assert_allclose(val, [0.25, np.nan, np.nan], equal_nan=True)
