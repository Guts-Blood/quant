"""Regressions for matched long-only industry-delay books and reference resets."""

import json
import unittest

try:
    import numpy as np
    import pandas as pd

    from experiments.broad06_deep import CONFIG
    from experiments.broad06_deep_books import fees, simulate, trade_quote
except ImportError:
    np = None


@unittest.skipIf(np is None, "requires market dependencies")
class HistoricalMatchedBooksTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(CONFIG.read_text())
        self.cfg.update(initial_cash_cny=100000, horizon=2)
        self.days = pd.bdate_range("2022-01-07", periods=7)
        self.p = {
            k: np.full((len(self.days), 1), v)
            for k, v in {
                "open": 10.0,
                "close": 10.0,
                "preclose": 10.0,
                "volume": 1e8,
                "trade_status": 1,
                "is_st": 0,
                "down": 9.0,
                "up": 11.0,
            }.items()
        }
        self.p["close"][3, 0] = 9.0
        self.p["preclose"][4:, 0] = 9.0
        self.p["up"][4:, 0] = 9.9
        self.p["down"][4:, 0] = 8.1
        self.p["open"][4:, 0] = 9.0
        self.p["close"][4:, 0] = 9.0
        self.scans = pd.DataFrame({"index": [1]})
        self.plan = pd.DataFrame(
            [
                {
                    "index": 1,
                    "slow": "000001",
                    "slow_j": 0,
                    "pair_id": "p",
                    "date": str(self.days[1].date()),
                    "sector": 1,
                }
            ]
        )

    def test_t1_and_lower_limit_retries_sell_before_sequence_ends(self):
        daily, orders = simulate(self.days, self.p, self.plan, self.scans, "slow", 1, self.cfg)
        o = orders.iloc[0]
        self.assertEqual(o.entry, 2)
        self.assertEqual(o.due, 3)
        self.assertEqual(o.exit, 4)
        self.assertEqual(o.retries, 1)
        self.assertEqual(o.resets, 0)
        self.assertLess(daily.nav.iloc[-1], self.cfg["initial_cash_cny"])
        self.assertEqual(daily.close_exposure.iloc[-1], 0)

    def test_reference_cash_proxy_is_recognized_once_and_not_immediately_spendable(self):
        self.p["close"][3:, 0] = 9.0
        self.p["preclose"][3:, 0] = 9.0
        self.p["open"][3:, 0] = 9.0
        self.p["up"][3:, 0] = 9.9
        self.p["down"][3:, 0] = 8.1
        daily, orders = simulate(self.days, self.p, self.plan, self.scans, "slow", 1, self.cfg)
        o = orders.iloc[0]
        self.assertEqual(o.resets, 1)
        self.assertAlmostEqual(o.corp_proxy, o.qty)
        self.assertAlmostEqual(daily.accrual.iloc[-1], o.qty)
        self.assertLess(abs(daily.nav.iloc[-1] - 100000), 500)
        self.assertAlmostEqual(daily.cash.iloc[-1] + daily.accrual.iloc[-1], daily.nav.iloc[-1])
        self.assertEqual(o.exit, 3)

    def test_swap_into_out_of_index_successor_preserves_entitlement_and_forced_exit(self):
        panel = {key: np.column_stack((values, values)) for key, values in self.p.items()}
        for key in ("open", "close", "preclose", "up", "down"):
            panel[key][:, 1] /= 2
        panel["volume"][2, 1] = 0
        daily, orders = simulate(
            self.days,
            panel,
            self.plan,
            self.scans,
            "slow",
            1,
            self.cfg,
            {3: [(0, 1, 2.0, "600002")]},
        )
        o = orders.iloc[0]
        self.assertEqual(o.exit_security, "600002")
        self.assertEqual(o.qty, 2 * o.qty_before_conversion)
        self.assertEqual(o.exit, 4)
        self.assertNotEqual(o.status, "holding")
        self.assertEqual(daily.close_exposure.iloc[-1], 0)

    def test_capacity_uses_prior_session_and_commission_handles_tax_change(self):
        self.p["volume"][1, 0] = 100
        self.assertEqual(trade_quote(self.p, 2, 0, 500, False, 1, self.cfg)[1], "past_volume_cap")
        self.assertAlmostEqual(
            fees(100000, pd.Timestamp("2023-08-25"), True, 1, self.cfg)
            - fees(100000, pd.Timestamp("2023-08-28"), True, 1, self.cfg),
            50.0,
        )
