"""Regression checks for disclosure clocks and T+1 execution in the peer-news pilot."""

import unittest

try:
    import duckdb  # noqa: F401
    import exchange_calendars  # noqa: F401
    import pandas as pd

    from experiments.peer_news_execution import trade_outcomes
    from experiments.peer_news_first_reporters import compare
    from experiments.peer_news_pilot import change
except ImportError:
    pd = None


@unittest.skipIf(pd is None, "requires market research dependencies")
class PeerNewsPilotTests(unittest.TestCase):
    def test_profit_to_loss_has_bounded_negative_change(self):
        scores = change(pd.Series([-5.0, 4, 0]), pd.Series([2.0, 2, 0]))
        self.assertEqual(scores[0], -1)
        self.assertAlmostEqual(scores[1], 1 / 3)
        self.assertTrue(pd.isna(scores[2]))

    def test_first_reporters_require_every_issuer_tied_on_second_day(self):
        codes = ["000001", "000002", "000003"]
        quarter = pd.Timestamp("2024-03-31")
        targets = pd.DataFrame([{
            "quarter": "2024Q1", "l2": "IT", "lead_codes": "/".join(codes[:2]),
            "all_up": True, "industry_history": 0.2, "actual": -0.1, "blend": 0.5,
        }])
        sectors = pd.DataFrame({
            "snapshot_date": pd.Timestamp("2024-02-29"), "l2": "IT", "code": codes,
        })
        notices = pd.DataFrame({
            "period": quarter, "code": codes,
            "available": pd.to_datetime(["2024-04-01 18:00", "2024-04-03 16:00", "2024-04-03 19:00"]),
        })
        self.assertFalse(compare(targets, notices, sectors).iloc[0].exact_match)
        notices.loc[2, "available"] += pd.Timedelta(days=1)
        self.assertTrue(compare(targets, notices, sectors).iloc[0].exact_match)

    def test_early_publication_triggers_next_open_then_lower_limit_delays_sale(self):
        dates = list(pd.bdate_range("2024-07-01", periods=10))
        code = "600000"

        def bar():
            return pd.DataFrame(
                {
                    "open": [10.0],
                    "close": [10.0],
                    "preclose": [10.0],
                    "trade_status": [1],
                    "is_st": [0],
                    "amount": [1e8],
                    "volume": [1e6],
                    "adv": [1e8],
                    "count_adv": [20],
                },
                index=[code],
            )

        tape = {d: bar() for d in dates}
        tape[dates[2]].at[code, "open"] = 9.0
        news = pd.Series({code: dates[1] + pd.Timedelta(hours=18)})
        trades, orders = trade_outcomes(news, dates, 1, tape, 5)
        self.assertEqual(orders["bought"], 1)
        self.assertEqual(trades.loc[code, "first_due"], 1)
        self.assertEqual(trades.loc[code, "sell_session"], 2)
        self.assertLess(trades.loc[code, "net"], 0)

    def test_absent_disclosure_holds_to_expiry(self):
        dates = list(pd.bdate_range("2024-07-01", periods=8))
        ticker = "600000"
        daily = pd.DataFrame(
            {
                "open": [10.0],
                "close": [10.0],
                "preclose": [10.0],
                "trade_status": [1],
                "is_st": [0],
                "adv": [1e8],
                "count_adv": [20],
                "volume": [1e6],
            },
            index=[ticker],
        )
        trades, _ = trade_outcomes(
            pd.Series({ticker: pd.NaT}), dates, 1, dict.fromkeys(dates, daily), 3
        )
        self.assertEqual(trades.loc[ticker, "sell_session"], 3)
