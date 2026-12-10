from types import SimpleNamespace
import unittest

try:
    from experiments.broad01_earnings import official_table
    from experiments.broad01_pdf import transcribe
    from experiments.broad01_deep_replay import budget_lot, decimal, fees, market_session
    import pandas as pd
except ImportError:
    pd = None


@unittest.skipIf(pd is None, "market data dependencies are optional")
class NormalizedEarningsTests(unittest.TestCase):
    def test_three_reported_years_need_original_amounts(self):
        text = ("单位：万元\n2023年     2022年    增减    2021年\n"
                "归属于上市公司股东的净利润    120.00    100.00    20.00%    80.00")
        ref = [1_200_000, 1_000_000, 800_000]
        self.assertEqual(official_table(text, 2023, ref)[0], ref)
        self.assertIsNone(official_table(text, 2023, [*ref[:2], 500_000]))
        self.assertEqual(transcribe(text, 2023)[0], ref)
        self.assertIsNone(transcribe(text.replace("20.00%", "4.00%"), 2023))

    def test_earlier_rates_and_star_minimum(self):
        self.assertEqual(fees(pd.Timestamp("2023-08-25"), 1)["sell_tax_bps"], 10)
        self.assertEqual(fees(pd.Timestamp("2023-08-28"), 2)["sell_tax_bps"], 10)
        self.assertEqual(budget_lot("688099", decimal(1500), 10), 0)
        self.assertEqual(budget_lot("600000", decimal(1500), 10), 100)

    def test_open_session_only_uses_known_reference_price_and_status(self):
        fields = dict(open=10, preclose=10, trade_status=1, is_st=False)
        date = pd.Timestamp("2023-06-01")
        session = market_session("600001", date, SimpleNamespace(**fields))
        unobserved = SimpleNamespace(**fields, high=0, low=100, close=0)
        self.assertEqual(session, market_session("600001", date, unobserved))
        self.assertEqual(session.status, "trading")
