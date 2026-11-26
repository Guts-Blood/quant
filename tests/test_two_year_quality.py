import unittest

import pandas as pd

from experiments.two_year_quality import eligible_scores, snapshots, label


class StatementTimingTests(unittest.TestCase):
    def test_prior_year_revision_gates_current_ttm(self):
        rows = []
        for period, cfo, profit, assets in [
            ("2023-09-30", 5, 4, 100),
            ("2023-12-31", 10, 7, 105),
            ("2024-09-30", 7, 5, 120),
        ]:
            notice = pd.Timestamp(period) + pd.Timedelta(days=20)
            for field, value in [
                ("NETCASH_OPERATE", cfo),
                ("NETPROFIT", profit),
                ("TOTAL_ASSETS", assets),
            ]:
                updated = (
                    pd.Timestamp("2024-11-25")
                    if (field, period) == ("NETCASH_OPERATE", "2023-12-31")
                    else notice
                )
                rows.append(
                    dict(
                        stock_code="000001",
                        period=pd.Timestamp(period),
                        notice=notice,
                        updated=updated,
                        field=field,
                        value=value,
                        currency="CNY",
                    )
                )
        periods, notices = eligible_scores(pd.DataFrame(rows))
        self.assertEqual(len(periods), 1)
        self.assertAlmostEqual(periods.iloc[0].quality, (12 - 8) / 110)
        wave = snapshots(
            periods, notices, pd.date_range("2024-11-24", "2024-11-27"), ["000001"]
        )
        self.assertEqual(
            wave.index.get_level_values("date").min(), pd.Timestamp("2024-11-26")
        )
        self.assertTrue(wave.fresh.all())

    def test_forward_label_accounts_for_gap_and_reference(self):
        dates = pd.date_range("2024-01-01", periods=4)
        d = pd.DataFrame(
            dict(
                date=dates,
                stock_code=["A"] * 4,
                open=[90, 100, 50, 54],
                close=[95, 100, 52, 56],
                preclose=[90, 95, 50, 52],
                tradable=[True] * 4,
            )
        )
        d["adj_return"] = d.close / d.preclose - 1
        got = label(d.set_index(["date", "stock_code"]), 2)
        self.assertAlmostEqual(got.iloc[0], 0.08)
