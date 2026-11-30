"""Synthetic end-to-end and unit checks for the V-LOWVOL stage-1 replay."""
import json
import tempfile
import unittest
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from experiments.two_year_lowvol import (
    PROTOCOL,
    arm_specs,
    choose,
    forward_labels,
    load_protocol,
    risk_measures,
    market_series,
    run,
    target_books,
)
from experiments.lowvol_report import build as build_report
from experiments.two_year_rankings import EXECUTION, prepare


def write_parquet(frame, path):
    with duckdb.connect() as db:
        db.register("frame", frame)
        db.execute(f"COPY frame TO '{path}' (FORMAT PARQUET)")


def synthetic_market(n_stocks=500, n_days=45, seed=11):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2030-01-02", periods=n_days)
    codes = [f"{600000 + i:06d}" for i in range(n_stocks)]
    vol = rng.uniform(0.005, 0.03, n_stocks)
    market = rng.normal(0, 0.01, n_days)
    rows, close = [], np.round(rng.uniform(8, 40, n_stocks), 2)
    for t, day in enumerate(dates):
        preclose = close.copy()
        move = np.clip(market[t] + rng.normal(0, vol), -0.09, 0.09)
        close = np.maximum(np.round(preclose * (1 + move), 2), 0.01)
        opening = np.round(preclose * (1 + np.clip(rng.normal(0, 0.003, n_stocks), -.02, .02)), 2)
        rows.append(pd.DataFrame({
            "date": day, "stock_code": codes, "open": opening, "close": close,
            "preclose": preclose, "adj_return": close / preclose - 1,
            "volume": 10_000_000, "amount": 1e8, "tradable": True, "is_st": False,
            "member": True, "industry": [f"I{i % 5}" for i in range(n_stocks)],
            "market_cap": 1e10, "pe_ttm": np.where(np.arange(n_stocks) % 17 == 0, -5.0,
                                                   8 + np.arange(n_stocks) % 40),
            "limit_down": np.round(preclose * 0.9, 2), "limit_up": np.round(preclose * 1.1, 2),
            "action": "none", "cash_per_share": 0.0, "share_ratio": 0.0,
            "pay_date": pd.NaT, "share_listing_date": pd.NaT,
        }))
    panel = pd.concat(rows, ignore_index=True)
    benchmark = (panel.groupby("date").adj_return.mean().rename("return").reset_index())
    benchmark["close"] = 1000 * (1 + benchmark["return"]).cumprod()
    return dates, panel, benchmark


def small_protocol(dates, folder):
    protocol = json.loads(PROTOCOL.read_text())
    protocol.update(evaluation_start=str(dates[12].date()), evaluation_end=str(dates[-1].date()),
                    selection_end=str(dates[28].date()))
    for key, spec in protocol["measures"].items():
        spec["parameters"] = {"window": 5} if key == "vol20" else {"window": 8}
    protocol["measures"]["max20"]["parameters"]["top"] = 2
    protocol["risk_prediction"].update(horizon=5)
    protocol["risk_prediction"]["bootstrap"].update(block_sessions=5, draws=200)
    cfg = json.loads(EXECUTION.read_text())
    cfg.update(min_history=10, liquidity_window=5, volatility_window=5)
    paths = folder / "protocol.json", folder / "execution.json"
    paths[0].write_text(json.dumps(protocol))
    paths[1].write_text(json.dumps(cfg))
    return paths, protocol, cfg


class LowVolReplayTests(unittest.TestCase):
    def test_synthetic_replay_writes_every_arm_and_obeys_the_rule(self):
        dates, panel, benchmark = synthetic_market()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_parquet(panel, folder / "panel.parquet")
            write_parquet(benchmark, folder / "benchmark.parquet")
            (protocol_path, execution_path), protocol, cfg = small_protocol(dates, folder)
            receipt = run(folder / "panel.parquet", folder / "benchmark.parquet",
                          folder / "out", "strict", protocol_path=protocol_path,
                          execution_path=execution_path)
            out = folder / "out"
            summary = pd.read_csv(out / "summary.csv")
            selection = json.loads((out / "selection.json").read_text())
            ic = json.loads((out / "risk-ic.json").read_text())
            page = build_report(out, None, None, folder / "report.html").read_text()
        self.assertIn('id="payload"', page)
        self.assertIn(selection["chosen"].split("_")[-1], page)
        self.assertNotIn("nan%", page)
        self.assertEqual(len(receipt["arms"]), 1 + 3 * len(protocol["measures"]))
        self.assertEqual(set(summary.period), {"all", "selection", "holdout"})
        self.assertEqual(len(summary), 3 * len(receipt["arms"]))
        self.assertEqual(set(ic["estimates"]), set(protocol["measures"]))
        base = summary[summary.period.eq("selection")].set_index("arm").loc["blend_vol20"]
        chosen = selection["chosen"]
        if chosen != "blend_vol20":
            row = summary[summary.period.eq("selection")].set_index("arm").loc[chosen]
            self.assertGreater(row.max_drawdown, base.max_drawdown)
            self.assertGreater(row.sharpe, base.sharpe)
            self.assertGreaterEqual(row.net_return, base.net_return - 0.02)
        qualified = [c["arm"] for c in selection["checks"] if c["qualified"]]
        self.assertEqual(chosen == "blend_vol20", not qualified)

    def test_twenty_session_measure_reproduces_the_base_replay_lowvol(self):
        dates, panel, benchmark = synthetic_market(n_days=30)
        cfg = json.loads(EXECUTION.read_text())
        cfg.update(min_history=10, liquidity_window=5, volatility_window=5)
        days, frame, _, _ = prepare(panel.set_index(["date", "stock_code"]).reset_index(),
                                    dates[12], dates[-1], cfg)
        measures = risk_measures(frame, market_series(benchmark, days), days,
                                 {"vol20": {"factor": "lowvol", "parameters": {"window": 5}}})
        np.testing.assert_allclose(measures.vol20.to_numpy(), frame.lowvol.to_numpy(),
                                   rtol=1e-12, equal_nan=True)


class LowVolUnitTests(unittest.TestCase):
    def test_filter_arm_never_selects_the_riskiest_quarter(self):
        dates = pd.bdate_range("2030-01-02", periods=3)
        codes = [f"{i:06d}" for i in range(8)]
        index = pd.MultiIndex.from_product([dates, codes], names=["date", "stock_code"])
        # In each industry the cheapest name is also the riskiest.
        pool = pd.DataFrame({
            "industry": (["A"] * 4 + ["B"] * 4) * 3,
            "ep_pct": [1.0, .75, .5, .25] * 6, "safe_x": [.25, .5, .75, 1.0] * 6,
        }, index=index)
        frame = pd.DataFrame({"member": True}, index=index)
        cfg = {"max_positions": 2}
        specs = {"ep": ("ep_pct", None), "filter_x": ("ep_pct", "safe_x")}
        seats, books = target_books(dates, frame, pool, dates[1], cfg, specs, 0.25)
        self.assertEqual(seats.to_dict(), {"A": 1, "B": 1})
        self.assertEqual(books["ep"][dates[1]], ["000000", "000004"])
        self.assertEqual(books["filter_x"][dates[1]], ["000001", "000005"])

    def test_arm_specs_cover_three_arms_per_measure(self):
        specs = arm_specs(["vol20", "beta60"])
        self.assertEqual(list(specs), ["ep", "risk_vol20", "blend_vol20", "filter_vol20",
                                       "risk_beta60", "blend_beta60", "filter_beta60"])
        self.assertEqual(specs["filter_beta60"], ("ep_pct", "safe_beta60"))

    def test_drawdown_label_tracks_the_worst_forward_path(self):
        dates = pd.bdate_range("2030-01-02", periods=6)
        index = pd.MultiIndex.from_product([dates, ["000001"]], names=["date", "stock_code"])
        frame = pd.DataFrame({"adj_return": [0, .10, -.20, .05, 0, 0], "open": 1.0,
                              "preclose": 1.0, "tradable": True}, index=index)
        labels = forward_labels(frame, 3, [1])
        path = np.cumprod([1.10, 0.80, 1.05])
        expected = (path / np.maximum.accumulate(np.r_[1.0, path])[1:] - 1).min()
        self.assertAlmostEqual(labels.future_drawdown.iloc[0], expected)
        self.assertTrue(np.isnan(labels.future_drawdown.iloc[-1]))

    def test_rule_keeps_incumbent_without_a_qualified_candidate(self):
        protocol = load_protocol(PROTOCOL)
        rows = []
        for arm, net, dd, sharpe in [("blend_vol20", .10, -.10, 1.0), ("blend_beta60", .20, -.12, 1.5),
                                     ("filter_idio60", .05, -.05, 1.2), ("risk_max20", .5, -.01, 3.0)]:
            for period in ("selection", "holdout"):
                rows.append({"period": period, "arm": arm, "net_return": net,
                             "max_drawdown": dd, "sharpe": sharpe, "loss_share": .4})
        rows.append({"period": "holdout", "arm": "ep", "net_return": 0, "max_drawdown": 0,
                     "sharpe": 0, "loss_share": 0})
        summary = pd.DataFrame(rows)
        self.assertEqual(choose(summary, protocol)["chosen"], "blend_vol20")
        summary.loc[summary.arm.eq("filter_idio60"), "net_return"] = .085
        decision = choose(summary, protocol)
        self.assertEqual(decision["chosen"], "filter_idio60")
        self.assertNotIn("risk_max20", [c["arm"] for c in decision["checks"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
