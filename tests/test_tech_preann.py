import unittest

import numpy as np
import pandas as pd

from experiments.tech_preann import availability, build_events, forecast_value


def forecast_rows(**columns):
    base = {"predict_amt_lower": np.nan, "predict_amt_upper": np.nan, "add_amp_lower": np.nan,
            "add_amp_upper": np.nan, "preyear_same_period": np.nan}
    base.update(columns)
    return pd.DataFrame(base)


class ForecastValueTest(unittest.TestCase):
    def test_amount_midpoint_one_bound_and_growth(self):
        rows = forecast_rows(predict_amt_lower=[100.0, 80.0, np.nan, np.nan],
                             predict_amt_upper=[140.0, np.nan, np.nan, np.nan],
                             add_amp_lower=[np.nan, np.nan, 10.0, 50.0],
                             add_amp_upper=[np.nan, np.nan, 30.0, np.nan],
                             preyear_same_period=[np.nan, np.nan, 200.0, -10.0])
        values = forecast_value(rows).tolist()
        self.assertEqual(values[:3], [120.0, 80.0, 240.0])
        self.assertTrue(np.isnan(values[3]))


class AvailabilityTest(unittest.TestCase):
    def test_matched_release_time_else_notice_close(self):
        records = pd.DataFrame({"code": ["000001", "000002"],
                                "notice_date": pd.to_datetime(["2026-01-21", "2026-01-21"])})
        ann = pd.DataFrame({"code": ["000001", "000001"], "notice_date": pd.to_datetime(["2026-01-21"] * 2),
                            "display_time": pd.to_datetime(["2026-01-20 17:01:05", "2026-01-20 19:00:00"]),
                            "entry_time": pd.to_datetime(["2026-01-20 17:02:00", "2026-01-20 18:00:00"]),
                            "kind": ["forecast", "forecast"]})
        out = availability(records, ann, "forecast")
        self.assertEqual(out.available.tolist(), [pd.Timestamp("2026-01-20 17:02:00"),
                                                  pd.Timestamp("2026-01-21 15:00:00")])
        self.assertEqual(out.timing.tolist(), ["matched", "notice_close"])


class EventTest(unittest.TestCase):
    def test_first_disclosure_before_formal_uses_visible_history(self):
        sessions = pd.bdate_range("2025-12-01", "2026-05-29")
        periods = pd.period_range("2023Q1", "2025Q4", freq="Q-DEC").end_time.normalize()
        flows = [10.0] * 4 + [11.0, 12.0, 11.0, 12.0] + [12.0, 11.0, 12.0, 13.0]
        ytd = pd.Series(flows, index=periods).groupby(lambda d: d.year).cumsum()
        released = [p + pd.Timedelta(days=30) for p in periods]
        filings = pd.DataFrame({"code": "300001", "period": periods, "parent_netprofit_ytd": ytd.to_numpy(),
                                "notice_date": [r.normalize() for r in released],
                                "release_time": [r - pd.Timedelta(hours=5) for r in released]})
        formal_q4 = pd.Timestamp("2026-03-20")
        filings.loc[filings.period.eq(periods[-1]), ["notice_date", "release_time"]] = [formal_q4, formal_q4 - pd.Timedelta(hours=5)]
        forecasts = forecast_rows(predict_amt_lower=[60.0], predict_amt_upper=[64.0]).assign(
            code="300001", period=periods[-1], notice_date=pd.Timestamp("2026-01-20"), predict_type="预增")
        express = pd.DataFrame({"code": ["300001"], "period": [periods[-1]], "notice_date": [pd.Timestamp("2026-02-25")],
                                "parent_netprofit": [61.0]})
        ann = pd.DataFrame({"code": ["300001"], "notice_date": [pd.Timestamp("2026-01-20")],
                            "display_time": [pd.Timestamp("2026-01-19 18:00")], "entry_time": [pd.Timestamp("2026-01-19 18:01")],
                            "kind": ["forecast"], "title": ["2025年度业绩预告"]})
        cfg = {"signals": {"sue": {"window": 8, "min_periods": 4}}, "events": {"first_entry": "2025-12-01"}}
        events, disclosures, _ = build_events(filings, forecasts, express, ann, sessions, cfg)
        self.assertEqual(len(events), 1)
        event = events.iloc[0]
        self.assertEqual(event.family, "forecast")
        self.assertEqual(sessions[event.day0], pd.Timestamp("2026-01-20"))
        # Q4 flow implied by the forecast: 62 - (12 + 11 + 12) = 27 against 12 a year earlier.
        changes = pd.Series([1.0, 2.0, 1.0, 2.0, 1.0, -1.0, 1.0])  # 2024Q1 to 2025Q3
        self.assertAlmostEqual(event.seasonal_change, 27 - 12)
        self.assertAlmostEqual(event.sue, 15 / changes.std())
        self.assertEqual(set(disclosures.kind), {"formal", "forecast", "express"})


if __name__ == "__main__":
    unittest.main()
