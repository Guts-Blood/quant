import unittest

from experiments.agent_feedback import controls, dojo, livemacro


class ControlTests(unittest.TestCase):
    def test_abstention_can_reverse_both_paired_comparisons(self):
        result = controls.selection_probe()
        full, subset = result["full"], result["abstain"]
        self.assertEqual((full["paired"], subset["paired"], subset["cohort"]), (2, 1, 2))
        for key in ("A_minus_B", "baseline_minus_B"):
            self.assertLess(full[key], 0)
            self.assertGreater(subset[key], 0)

    def test_feedback_and_uninformative_signal_have_different_costs(self):
        result = controls.execution_probe()
        self.assertEqual(result["feedback"]["costs"], [2.75, 5.5])
        self.assertEqual(result["feedback"]["mean"], 4.125)
        self.assertEqual(result["split"]["mean"], 4.25)
        self.assertEqual(result["independent_signal"]["mean"], 4.375)
        with self.assertRaises(ValueError):
            controls.episode(1, lambda z: 3)

    def test_shared_outcome_can_reverse_the_policy_gradient(self):
        result = controls.gradient_probe()
        low, high = result["expected_vector_brier"]
        g = result["gradient_for_high_logit"]
        self.assertLess(low, high)
        self.assertAlmostEqual(g["centered"], (low - high) * 15 / 64)
        self.assertGreater(g["standardized"], 0)


class PublicSnapshotTests(unittest.TestCase):
    def test_deadline_probe_counts_events_separately_from_dates(self):
        q = {
            "id": "a", "title": "Open by January 10?", "beliefKind": "binary",
            "firstForecastDate": "2025-12-22", "closeDate": "2026-01-09",
            "forecastDates": ["2025-12-22", "2026-01-03"], "resolvedLabel": "YES",
        }
        other = {**q, "id": "b", "title": "Open by January 10, 2026?", "closeDate": "2026-01-10"}
        result = dojo.probe([q, other, {**q, "id": "c", "beliefKind": "multi_neg_risk"}])
        self.assertEqual(result["event_counts"], {"early_YES": 1, "other_YES": 1})
        self.assertEqual(result["step_counts"]["early_YES"], 2)
        self.assertEqual(result["date_correct"], 1)

    def test_an_outlier_filter_using_later_rows_can_change_the_prefix(self):
        before = [("t1", 4.1), ("t2", 4.2), ("t3", 4100)]
        after = [("t4", 4100), ("t5", 4100)]
        self.assertEqual(livemacro._filter(before, before)[1], [True, True, False])
        self.assertEqual(livemacro._filter(before + after, before)[1], [False, False, True])
