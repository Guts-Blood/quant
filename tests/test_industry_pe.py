"""Monthly industry seats, point-in-time membership and the trading-list CLI."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from factorlab.cli import main
from factorlab.data.inputs import ResearchData
from factorlab.experiments.config import load_config
from factorlab.industry_pe import target_history

CONFIG = ROOT / "configs/market-data/industry-pe-monthly.toml"


class IndustryPETests(unittest.TestCase):
    def setUp(self):
        self.config, _, _ = load_config(CONFIG)
        self.policy = dict(self.config["strategy"], min_history=2, liquidity_window=2, return_window=2)
        self.industries = self.policy["industries"]
        self.calendar = pd.to_datetime(["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30",
                                        "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"])
        self.symbols = [f"{i:06}" for i in range(1, 502)]
        index = pd.MultiIndex.from_product([self.calendar[:-1], self.symbols], names=["date", "symbol"])
        panel = index.to_frame(index=False)
        sector = {symbol: self.industries[i // 3] for i, symbol in enumerate(self.symbols[:30])}
        panel["industry"] = panel.symbol.map(sector).fillna("传媒")
        panel["pe_ttm"] = panel.symbol.map(dict(zip(self.symbols[:30], [5., 7., 10.] * 10))).fillna(1.)
        panel["return"] = 0.0
        panel["market_cap"] = 1e9
        panel["close"] = panel["adj_close"] = 10.
        panel["amount"] = 30e6
        panel["is_st"] = False
        panel["tradable"] = True
        panel["available_at"] = panel.date.dt.strftime("%Y-%m-%d") + "T15:15:00+08:00"
        panel["ingested_at"] = panel.date.dt.strftime("%Y-%m-%d") + "T15:20:00+08:00"
        self.panel = panel
        self.events = pd.DataFrame({"symbol": self.symbols[:500], "effective_date": "2026-11-25",
                                    "available_at": "2026-11-24T15:00:00+08:00",
                                    "ingested_at": "2026-11-24T15:05:00+08:00",
                                    "source_id": "fixture", "is_member": True})

    def history(self, end="2026-12-03"):
        provenance = {"signal_time": "16:00", "availability_mode": "observed"}
        data = ResearchData(self.panel, self.calendar, self.events, provenance)
        return {s["signal_date"]: s for s in target_history(
            data, start="2026-11-26", as_of=end, policy=self.policy)}

    def test_ranks_positive_pe_then_missing_and_nonpositive_with_code_tiebreak(self):
        pe = {"000001":-5., "000002":np.nan, "000003":8.,
              "000004":np.nan, "000005":-1., "000006":0.,
              "000007":10., "000008":5., "000009":5.}
        mask = self.panel.symbol.isin(pe)
        self.panel.loc[mask, "pe_ttm"] = self.panel.loc[mask, "symbol"].map(pe)
        first = self.history("2026-11-26")["2026-11-26"]
        self.assertEqual([seat["symbol"] for seat in first["seats"][:3]], ["000003", "000004", "000008"])
        self.assertIsNone(first["seats"][1]["pe_ttm"])

    def test_first_signal_monthly_retention_and_cash_after_midmonth_exit(self):
        pe = {"000001":6., "000002":4., "000004":15., "000005":3.}
        mask = self.panel.date.ge("2026-11-27") & self.panel.symbol.isin(pe)
        self.panel.loc[mask, "pe_ttm"] = self.panel.loc[mask, "symbol"].map(pe)
        self.panel.loc[self.panel.date.eq("2026-11-27") & self.panel.symbol.eq("000007"), "is_st"] = True
        sheets = self.history()
        self.assertEqual([day for day, s in sheets.items() if s["monthly_refresh"]], ["2026-11-26", "2026-12-01"])
        self.assertEqual(sheets["2026-11-27"]["trade_date"], "2026-11-30")
        self.assertEqual(sheets["2026-11-30"]["seats"][1]["symbol"], "000004")
        for day in ("2026-11-27", "2026-11-30"):
            self.assertIsNone(sheets[day]["seats"][2]["symbol"])
            self.assertEqual(sheets[day]["cash_weight"], .1)
        december = sheets["2026-12-01"]
        self.assertEqual([r["symbol"] for r in december["seats"][:3]], ["000001", "000005", "000007"])
        for s in sheets.values():
            self.assertAlmostEqual(sum(row["target_weight"] for row in s["seats"]) + s["cash_weight"], 1.)

    def test_open_day_removal_uses_only_announcements_known_and_ingested_at_signal(self):
        baseline = self.events
        for announced, ingested, known in [("15:00", "15:05", True), ("16:01", "16:02", False),
                                           ("15:00", "16:01", False)]:
            with self.subTest(announced=announced, ingested=ingested):
                changes = pd.DataFrame({"symbol": ["000001", "000501"], "effective_date": "2026-12-02",
                                        "available_at": f"2026-12-01T{announced}:00+08:00",
                                        "ingested_at": f"2026-12-01T{ingested}:00+08:00",
                                        "is_member": [False, True], "source_id": "dated change"})
                self.events = pd.concat([baseline, changes], ignore_index=True)
                sheets = self.history()
                self.assertEqual(sheets["2026-11-30"]["seats"][0]["symbol"], "000001")
                self.assertEqual(sheets["2026-12-01"]["seats"][0]["symbol"], None if known else "000001")
                self.assertIsNone(sheets["2026-12-02"]["seats"][0]["symbol"])

    def test_incomplete_close_and_incomplete_roster_fail(self):
        full = self.panel
        self.panel = full.loc[~(full.date.eq("2026-11-26") & full.symbol.eq("000020"))]
        with self.assertRaisesRegex(ValueError, "missing CSI 500 member row"):
            self.history("2026-11-26")
        self.panel = full
        self.events = self.events.iloc[:-1]
        with self.assertRaisesRegex(ValueError, "incomplete CSI 500 roster"):
            self.history("2026-11-26")

    def test_cli_needs_next_session_calendar_but_no_future_bars(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            spec = dict(self.config["data"], panel="panel.csv", calendar="calendar.csv", membership="members.csv")
            policy = dict(self.policy, first_signal="2026-11-26")
            config = base / "strategy.json"
            config.write_text(json.dumps({"data": spec, "strategy": policy}), encoding="utf-8")
            self.panel.loc[self.panel.date.le("2026-11-26")].to_csv(base / "panel.csv", index=False)
            self.events.to_csv(base / "members.csv", index=False)
            pd.DataFrame({"date": self.calendar}).to_csv(base / "calendar.csv", index=False)
            out = base / "signals" / "november.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["industry-pe", str(config), "--as-of", "2026-11-26", "--out", str(out)]), 0)
            sheet = json.loads(out.read_text())
            self.assertEqual((sheet["signal_cutoff"], sheet["trade_date"]), ("2026-11-26T16:00:00+08:00", "2026-11-27"))
            self.assertEqual([s["industry"] for s in sheet["seats"]], self.industries)
            self.assertEqual(sheet["seats"][0]["symbol"], "000001")
            self.assertEqual(sheet["seats"][0]["reference_close"], 10.)
            self.assertFalse(sheet["historical_reconstruction"])
            self.assertEqual(len(sheet["inputs"]), 3)
            self.assertEqual(len(sheet["config_sha256"]), 64)
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main(["industry-pe", str(config), "--as-of", "2026-11-27"]), 1)
            self.assertIn("missing CSI 500 member row", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
