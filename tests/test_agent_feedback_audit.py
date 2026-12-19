import unittest

from experiments.agent_feedback.audit import advantage, decision, freeze, run


class QueryAuditTests(unittest.TestCase):
    def test_binary_width_and_strict_decision(self):
        for p, q in [(0.2, 0.7), (0.7, 0.2), (0.5, 0.5)]:
            endpoints = [advantage(p, q, y) for y in (0, 1)]
            self.assertAlmostEqual(max(endpoints) - min(endpoints), 2 * abs(p - q))
        self.assertGreater(advantage(0.2, 0.7, 1), 0)
        for target in (0, 0.01, 0.02):
            self.assertEqual(decision([0, 0.02], target), "unresolved")

    def test_only_earlier_consecutive_pairs_train(self):
        original = {("a", 2020): 0, ("a", 2021): 1, ("a", 2022): 1, ("b", 2021): 0}
        rates, forecasts = freeze(original)
        self.assertEqual(rates["2022"]["train"], 1)
        self.assertEqual(forecasts["a", 2022], (2 / 3, 1 / 2))
        self.assertEqual(forecasts["b", 2022], (2 / 3, 2 / 3))
        self.assertNotIn(("b", 2023), forecasts)
        _, changed = freeze(original | {("a", 2022): 0})
        self.assertEqual(forecasts["a", 2022], changed["a", 2022])

    def test_frozen_replay_keeps_unscorable_case_in_the_bounds(self):
        result = run()
        full = result["full"]
        self.assertEqual((full["n"], full["pending"]), (444, 138))
        self.assertEqual(full["scores"]["all"]["paired"], 443)
        self.assertAlmostEqual(full["scores"]["all"]["difference"], 0.0244073084)
        self.assertAlmostEqual(full["initial"][0], -0.0496766426)
        self.assertAlmostEqual(full["final"][0], 0.0240484442)
        self.assertAlmostEqual(full["final"][1], 0.0245206732)
        zero = full["thresholds"]["0"]
        self.assertEqual(zero["width"]["mean"], 66.5557)
        self.assertEqual(zero["random"]["mean"], 93.3973)
        exclusions = result["leave_one_year_out"]
        lo, hi = exclusions["2024"]["final"]
        self.assertEqual(lo, hi)
        self.assertEqual(exclusions["2025"]["thresholds"]["0.02"]["decision"], "below")
