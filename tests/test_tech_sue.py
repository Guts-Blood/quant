import unittest

import numpy as np
import pandas as pd

from experiments.tech_sue import first_tradable_session
from factorlab.factors.earnings import (
    announcement_return,
    seasonal_change,
    single_quarter,
    standardized_unexpected_earnings,
)


def quarters(start, values):
    index = pd.period_range(start, periods=len(values), freq="Q-DEC").end_time.normalize()
    return pd.Series(values, index=index, dtype=float)


class EarningsFactorTest(unittest.TestCase):
    def test_single_quarter_differences_year_to_date_within_each_year(self):
        ytd = quarters("2023Q1", [10, 25, 45, 70, 12, 30])
        self.assertEqual(single_quarter(ytd).tolist(), [10, 15, 20, 25, 12, 18])

    def test_missing_prior_quarter_leaves_flow_missing(self):
        ytd = quarters("2023Q1", [10, 25, 45, 70]).drop(pd.Timestamp("2023-06-30"))
        flows = single_quarter(ytd)
        self.assertEqual(flows.loc["2023-03-31"], 10)
        self.assertTrue(np.isnan(flows.loc["2023-09-30"]))

    def test_seasonal_change_uses_same_quarter_last_year(self):
        ytd = quarters("2023Q1", [10, 25, 45, 70, 12, 30])
        change = seasonal_change(ytd)
        self.assertTrue(change.iloc[:4].isna().all())
        self.assertEqual(change.iloc[4:].tolist(), [2, 3])

    def test_sue_scale_excludes_current_change(self):
        flows = [10, 10, 10, 10, 11, 12, 11, 12, 20]
        ytd = pd.Series(flows, index=quarters("2023Q1", flows).index).groupby(
            lambda d: d.year).cumsum()
        sue = standardized_unexpected_earnings(ytd, window=4, min_periods=4)
        earlier = pd.Series([1, 2, 1, 2]).std()
        self.assertAlmostEqual(sue.iloc[-1], (20 - 11) / earlier)
        self.assertTrue(sue.iloc[:-1].isna().all())
        bumped = ytd.copy()
        bumped.iloc[-1] += 1000
        self.assertEqual(standardized_unexpected_earnings(bumped, window=4, min_periods=4).iloc[:-1].isna().sum(), 8)

    def test_rejects_non_quarter_end_index(self):
        with self.assertRaises(ValueError):
            single_quarter(pd.Series([1.0], index=[pd.Timestamp("2024-02-15")]))

    def test_announcement_return_is_placed_when_window_closes(self):
        index = pd.RangeIndex(6)
        excess = pd.Series([0.01, 0.02, 0.03, -0.01, 0.0, 0.05], index=index)
        events = pd.Series([False, False, True, False, False, False], index=index)
        score = announcement_return(excess, events, before=1, after=1)
        self.assertAlmostEqual(score.iloc[3], 0.02 + 0.03 - 0.01)
        self.assertEqual(int(score.notna().sum()), 1)

    def test_announcement_return_missing_inside_window_stays_missing(self):
        index = pd.RangeIndex(4)
        excess = pd.Series([0.01, np.nan, 0.03, 0.0], index=index)
        events = pd.Series([False, True, False, False], index=index)
        self.assertTrue(announcement_return(excess, events).isna().all())


class EntryTimingTest(unittest.TestCase):
    def test_first_open_after_release(self):
        sessions = pd.DatetimeIndex(["2026-10-20", "2026-10-21", "2026-10-22"])
        released = pd.Series(pd.to_datetime([
            "2026-10-20 19:57", "2026-10-21 00:00", "2026-10-21 09:30", "2026-10-21 11:30", "2026-10-22 18:00"]))
        self.assertEqual(first_tradable_session(released, sessions).tolist(), [1, 1, 2, 2, 3])


class EventCatalogTest(unittest.TestCase):
    def test_event_factors_are_registered_but_not_session_computed(self):
        from factorlab.factors import CATALOG, compute

        self.assertEqual(CATALOG["sue"]["basis"], "fiscal_quarter")
        self.assertIs(CATALOG["sue"]["function"], standardized_unexpected_earnings)
        with self.assertRaisesRegex(ValueError, "fiscal_quarter"):
            compute(pd.DataFrame(), "sue", calendar=[])


if __name__ == "__main__":
    unittest.main()
