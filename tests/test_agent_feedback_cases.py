import json
import unittest

from experiments.agent_feedback import cases
from experiments.legacy_pilot.risk_expectations import forward_dcf


class FeedbackCasesTest(unittest.TestCase):
    def test_matched_lots_coverage_and_clocks(self):
        result = cases.run()
        json.dumps(result, allow_nan=False)
        h = result["haixing"]
        june, dec = h["batches"].values()
        self.assertEqual((june["eligible"], dec["eligible"]), (9, 4))
        self.assertEqual((june["last_public_lead_days"], dec["last_public_lead_days"]), (15, 6))
        t = h["total"]
        self.assertEqual((t["matched"], t["missing_fee"], t["outside_band"]), (31, 14, 4))
        self.assertEqual((t["within_2pct"], t["public_leads"], t["observed_leads"]), (13, 13, 0))
        self.assertAlmostEqual(t["amount_coverage"], 31596.84 / 51838.56)
        self.assertEqual(t["estimated_wan"], 31596.8465)
        self.assertEqual(t["max_abs_error_wan"], 0.01)

    def test_attachment_must_be_available_by_cutoff(self):
        daily = json.loads((cases.ROOT / cases.DAILY).read_bytes())
        doc = daily["new"][0]["audit"]["hc"]["results"][-1]
        doc["pdf"]["checked_at"] = daily["sealed_at"]
        with self.assertRaisesRegex(ValueError, "cutoff"):
            cases._haixing(daily)

    def test_margin_thresholds_reprice_ev_without_annual_results(self):
        receipt = json.loads((cases.ROOT / cases.DCF).read_bytes())
        receipt.pop("ex_post_annual_margin")
        receipt.pop("ex_post_annual_revenue")
        dcf = cases._tunnel(receipt)
        self.assertLess(dcf["available_day"], dcf["signal"][:10])
        self.assertGreater(dcf["ingested_at"][:10], dcf["signal"][:10])
        target = dcf["target_ev_yuan"]
        for frozen, row in zip(receipt["margin_grid"], dcf["grid"], strict=True):
            self.assertAlmostEqual(row["uniform_required"], frozen["required_margin"])
            self.assertAlmostEqual(row["terminal_share"], frozen["terminal_share"])
            for scenario in row["scenarios"].values():
                value = forward_dcf(row["growth"], {
                    **dcf["original_model"], "discount_rate": row["discount_rate"],
                    "operating_margins": [scenario["explicit_required"]] * 5,
                    "terminal_margin": scenario["terminal_margin"],
                })
                self.assertAlmostEqual(value["enterprise_value"], target, delta=0.01)
        base = next(r for r in dcf["grid"] if r["growth"] == 0 and r["discount_rate"] == 0.09)
        self.assertLess(base["scenarios"]["prior"]["ev_at_test_yuan"], target)
        self.assertGreater(base["scenarios"]["same_as_explicit"]["ev_at_test_yuan"], target)
        self.assertAlmostEqual(base["terminal_required_at_test"], 0.06484364)
