import unittest
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from unittest.mock import patch

from experiments import ep_forward_report as report


class ForwardReportTest(unittest.TestCase):
    def test_monthly_composite_preserves_prior_nav_and_reports_pending_marks(self):
        arms = ["value", "peer1", "peer2", "peer3", "peer4", "peer5"]
        protocol = {
            "arms": arms,
            "initial_cash": 100,
            "first_signal_date": "2026-10-29",
        }
        history = [("signal", "2026-10-29", {"trade_date": "2026-10-30"})]
        for day, navs, pnls in [
            ("2026-10-30", [110, 200, 100, 100, 100, 100], [10, 100, 0, 0, 0, 0]),
            ("2026-11-02", [121, 220, 100, 100, 100, 100], [11, 20, 0, 0, 0, 0]),
        ]:
            history.append(
                (
                    "settlement",
                    day,
                    {
                        "date": day,
                        "signal_hash": None,
                        "official_observation": False,
                        "daily": [
                            {
                                "date": day,
                                "arm": arm,
                                "nav": n,
                                "equity": n / 2,
                                "fees": 0,
                                "slippage": 0,
                            }
                            for arm, n in zip(arms, navs)
                        ],
                        "pnl": [
                            {"date": day, "arm": arm, "industry": "行业A", "net_pnl": p}
                            for arm, p in zip(arms, pnls)
                        ],
                    },
                )
            )
        with (
            patch.object(report, "verify_protocol", return_value=protocol),
            patch.object(report, "ledger", return_value=nullcontext(None)),
            patch.object(report, "events", return_value=(history, "tip")),
        ):
            result = report.summarize(Path("."), date(2026, 11, 3))
        november = result["performance"]["2026-11"]
        self.assertAlmostEqual(november["composite_return"], 20 / 600)
        self.assertAlmostEqual(november["net_spread"], 0.1 - 20 / 600)
        self.assertAlmostEqual(november["spread_ex_largest_no_reallocation"], 0)
        self.assertAlmostEqual(november["mean_exposure_difference"], 0)
        self.assertEqual(result["unsettled_dates"], ["2026-11-03"])
