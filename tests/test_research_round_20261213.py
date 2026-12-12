import json
import unittest

from experiments.six_studies.round_20261213 import ROUND, run


class ResearchRoundTests(unittest.TestCase):
    def test_followup_is_outcome_only_and_preserves_original_cohort(self):
        result = run()
        self.assertEqual(result, json.loads((ROUND / "results.json").read_bytes()))
        self.assertEqual(result["original"]["paired"], 382)
        self.assertEqual(result["supplemented"]["paired"], 418)
        self.assertEqual(result["supplemented"]["yearly"]["2025"]["paired"], 113)
        self.assertAlmostEqual(
            result["supplemented"]["lower_difference"], 190 / 328 - 129 / 227
        )
        self.assertIsNone(result["meters"]["603556-2025-1"]["fixed_price_change"])
        self.assertAlmostEqual(
            result["meters"]["300360-2026-2"]["fixed_price_change"], 0.22821745
        )
