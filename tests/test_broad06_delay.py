"""Regression checks for the industry-delay experiment's disjoint timing windows."""

import json
import unittest

try:
    import numpy as np
    from experiments.broad06_delay import PROTOCOL, outcome, sorted_scores
except ImportError:
    np = None


@unittest.skipIf(np is None, "requires market dependencies")
class IndustryDelayProbeTests(unittest.TestCase):
    def test_model_is_frozen_before_industry_impulse_and_labels(self):
        rules = json.loads(PROTOCOL.read_text())
        rng = np.random.default_rng(123)
        n = 290
        market = rng.normal(0, 0.012, (n, 1))
        sector = rng.normal(0, 0.014, (n, 1))
        y = 0.6 * market + 0.4 * sector + 0.85 * np.roll(sector, 1, axis=0)
        y += rng.normal(0, 0.003, (n, 1))
        p = {
            "raw": y.copy(), "peer": market + sector, "market": market, "z": sector,
            "eligible": np.ones_like(y, bool), "member": np.ones_like(y, bool),
            "sector": np.ones_like(y, int), "amount": np.full_like(y, 1e7),
        }
        t = 275
        first = sorted_scores(t, p, rules, ["code"]).iloc[0]
        self.assertGreater(first.delay, .35)
        self.assertAlmostEqual(first.lag_sum, .85, delta=.08)
        # Even changes to the observed five-session shock must not refit the historical model.
        for key in ["peer", "z", "market", "raw"]:
            p[key][t-4:] = rng.normal(0, .03, (n-(t-4), 1))
        second = sorted_scores(t, p, rules, ["code"]).iloc[0]
        self.assertAlmostEqual(second.delay, first.delay)
        self.assertAlmostEqual(second.market_beta, first.market_beta)
        self.assertNotAlmostEqual(second.shock, first.shock)

    def test_price_label_starts_at_next_open_and_respects_locked_and_st_legs(self):
        n = 6
        p = {k: np.ones((n, 1)) for k in ("raw", "traded", "in_band", "open", "close", "up", "down", "is_st")}
        p["is_st"][:] = 0
        p["open"][:] = 10
        p["close"][:] = 11
        p["up"][:] = 13
        p["down"][:] = 9
        p["raw"][:] = .02
        self.assertAlmostEqual(outcome(p, 0, 0, 5), 1.1 * 1.02**4 - 1)
        p["is_st"][4] = 1
        self.assertTrue(np.isnan(outcome(p, 0, 0, 5)))
        p["is_st"][4] = 0
        p["up"][1] = 10
        self.assertTrue(np.isnan(outcome(p, 0, 0, 5)))
