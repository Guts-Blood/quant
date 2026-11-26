import unittest
from decimal import Decimal
from importlib.util import find_spec


@unittest.skipUnless(find_spec("duckdb"), "market extra required")
class FilingQualityTests(unittest.TestCase):
    def test_duplicate_report_and_merger_do_not_become_new_scores(self):
        from experiments.quality_filing_panel import filing_values
        import pandas as pd

        facts, scores = filing_values()
        values = scores.set_index("symbol")
        corrected = facts.query("symbol == '000937' and kind == '2022FY' and metric == 'profit'")
        self.assertEqual(len(corrected), 2)
        self.assertEqual(len(values), 30)
        self.assertEqual(values.strict_score.count(), 20)
        tunnel = values.loc["600820"]
        self.assertEqual(tunnel.cash_flow_ttm_as_reported, Decimal("4866071929.44"))
        self.assertEqual(tunnel.net_profit_ttm_as_reported, Decimal("3180290099.94"))
        self.assertTrue(pd.isna(tunnel.strict_score))
        glass = values.loc["000012"]
        self.assertEqual(glass.average_assets, Decimal("26870447947.5"))
        self.assertAlmostEqual(glass.strict_score, 122007250 / 26870447947.5)
