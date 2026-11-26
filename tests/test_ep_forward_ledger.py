import json
import sqlite3
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import duckdb
import numpy as np
import pandas as pd

from experiments.ep_forward_ledger import (
    calendar,
    checksum,
    events,
    ledger,
    status,
    verify_protocol,
)
from experiments.ep_forward_ledger import (
    seal as live_seal,
)
from experiments.ep_forward_ledger import (
    settle as live_settle,
)


def seal(*args, clock, **kwargs):
    with patch("experiments.ep_forward_ledger.system_time", side_effect=clock):
        return live_seal(*args, **kwargs)


def settle(*args, clock, **kwargs):
    with patch("experiments.ep_forward_ledger.system_time", side_effect=clock):
        return live_settle(*args, **kwargs)


class ForwardBookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "paper.sqlite"
        self.day = "2026-11-27"
        self.labels = list(verify_protocol()["seats"])
        self.symbols = [f"{600000 + i}" for i in range(500)]
        days = calendar().sessions_window(self.day, -61)
        indices = np.tile(np.arange(500), len(days))
        self.panel = pd.DataFrame(
            {
                "date": days.repeat(500),
                "stock_code": self.symbols * len(days),
                "close": 10.0,
                "amount": 5e7 + indices * 1e5,
                "tradable": True,
                "adj_return": 0.001,
                "pe_ttm": 10.0 + indices,
                "volume": 1e7,
                "member": True,
                "industry": np.array(self.labels)[indices % 10],
                "market_cap": 1e9 + indices * 1e6,
                "is_st": False,
            }
        )

    def bundle(self, name, kind, day, frame, **diff):
        folder = self.root / name
        folder.mkdir()
        filename = "panel.parquet" if kind == "signal" else "execution.parquet"
        path = folder / filename
        with duckdb.connect() as db:
            db.from_df(frame).write_parquet(str(path))
        stamp = day + "T15:20:00+08:00"
        manifest = {
            "kind": kind,
            "date": day,
            "available_at": stamp,
            "ingested_at": stamp,
            "complete": True,
            "strict_cutoff_ok": True,
            "files": {filename: checksum(path)},
            **diff,
        }
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return folder

    def marks(self, day, price=10.0):
        return pd.DataFrame(
            {
                "date": pd.Timestamp(day),
                "stock_code": self.symbols,
                "member": True,
                "open": price,
                "close": price,
                "volume": 1e6,
                "preclose": 10.0,
                "tradable": True,
                "limit_down": 9.0,
                "limit_up": 11.0,
                "limit_exempt": False,
                "cash_per_share": 0.0,
                "pay_date": None,
                "share_ratio": 0.0,
                "share_listing_date": None,
                "action": "none",
            }
        )

    def clock(self, day, hour="15:50"):
        return lambda: datetime.fromisoformat(day + "T" + hour + ":00+08:00")

    def test_seal_replay_missed_signal_and_losses(self):
        snapshot = self.bundle("signal", "signal", self.day, self.panel)
        preview = seal(self.db, snapshot, preview=True, clock=self.clock(self.day))
        self.assertFalse(self.db.exists())
        self.assertEqual(len(preview["record"]["targets"]["industry_value"]), 10)
        self.assertEqual(
            seal(self.db, snapshot, clock=self.clock(self.day))["status"], "sealed"
        )
        self.assertEqual(
            seal(self.db, snapshot, clock=self.clock("2026-12-01"))["status"],
            "already_sealed",
        )
        changed = self.bundle(
            "changed", "signal", self.day, self.panel.assign(pe_ttm=1000)
        )
        with self.assertRaisesRegex(ValueError, "different input"):
            seal(self.db, changed, clock=self.clock(self.day))
        day = "2026-11-30"
        marks = self.bundle("trade", "execution", day, self.marks(day))
        booked = settle(self.db, marks, clock=self.clock(day))
        self.assertTrue(booked["official_observation"])
        self.assertEqual(len(booked["daily"]), 6)
        self.assertEqual(
            settle(self.db, marks, clock=self.clock(day))["status"], "already_settled"
        )
        gap = self.bundle("gap", "execution", "2026-12-02", self.marks("2026-12-02"))
        with self.assertRaisesRegex(ValueError, "Next unsettled"):
            settle(self.db, gap, clock=self.clock("2026-12-02"))
        day = "2026-12-01"
        down = self.bundle("decline", "execution", day, self.marks(day, 9.5))
        marked = settle(self.db, down, clock=self.clock(day))
        self.assertFalse(marked["official_observation"])
        self.assertTrue(
            all(r["return"] < 0 and r["equity"] > 0 for r in marked["daily"])
        )
        self.assertEqual(status(self.db)["official_observations"], 1)
        with ledger(self.db, verify_protocol(), False) as db:
            history, _ = events(db, verify_protocol())
            self.assertEqual(history[-1][2]["orders"], [])
            self.assertEqual(history[-1][2]["signal_hash"], None)
        with (
            sqlite3.connect(self.db) as conn,
            self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"),
        ):
            conn.execute("DELETE FROM events")

    def test_late_future_empty_and_warmup(self):
        snapshot = self.bundle("signal", "signal", self.day, self.panel)
        with self.assertRaisesRegex(ValueError, "late"):
            seal(self.db, snapshot, clock=self.clock(self.day, "16:01"))
        self.assertEqual(status(self.db)["sealed_signals"], 0)
        future = self.bundle(
            "future",
            "signal",
            self.day,
            self.panel,
            ingested_at="2026-11-27T16:20:00+08:00",
        )
        with self.assertRaisesRegex(ValueError, "future"):
            seal(self.db, future, clock=self.clock(self.day))
        short = self.bundle("short", "signal", self.day, self.panel.iloc[500:])
        with self.assertRaisesRegex(ValueError, "61 consecutive"):
            seal(self.db, short, clock=self.clock(self.day))
        empty = self.bundle("empty", "signal", self.day, self.panel.assign(amount=0.0))
        seal(self.db, empty, clock=self.clock(self.day))
        day = "2026-11-30"
        marked = settle(
            self.db,
            self.bundle("trade", "execution", day, self.marks(day)),
            clock=self.clock(day),
        )
        self.assertFalse(marked["official_observation"])
        self.assertTrue(
            all(r["cash"] == 100000 and r["equity"] == 0 for r in marked["daily"])
        )

    def test_cutoff_crossed_while_computing_cannot_seal(self):
        snapshot = self.bundle("signal", "signal", self.day, self.panel)
        timestamps = iter(
            [self.clock(self.day, "15:59")(), self.clock(self.day, "16:01")()]
        )
        with self.assertRaisesRegex(ValueError, "Cutoff elapsed"):
            seal(self.db, snapshot, clock=lambda: next(timestamps))
        self.assertEqual(status(self.db)["sealed_signals"], 0)

    def test_concurrent_seals_and_atomic_fixable_settlement_failure(self):
        from concurrent.futures import ThreadPoolExecutor

        snapshot = self.bundle("signal", "signal", self.day, self.panel)
        with (
            patch(
                "experiments.ep_forward_ledger.system_time",
                side_effect=self.clock(self.day),
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            replies = list(
                pool.map(
                    lambda _: live_seal(self.db, snapshot),
                    (1, 2),
                )
            )
        self.assertEqual(
            sorted(r["status"] for r in replies), ["already_sealed", "sealed"]
        )
        day = "2026-11-30"
        bad = self.marks(day)
        bad.loc[bad.stock_code.eq("600000"), "action"] = "unknown"
        with self.assertRaisesRegex(ValueError, "Unverified corporate action"):
            settle(
                self.db,
                self.bundle("bad", "execution", day, bad),
                clock=self.clock(day),
            )
        self.assertEqual(status(self.db)["settled_sessions"], 0)
        corrected = self.marks(day)
        replacement = corrected.iloc[[0]].copy()
        replacement["stock_code"] = "600999"
        corrected.loc[corrected.stock_code.eq("600000"), "member"] = False
        bundle = self.bundle(
            "good", "execution", day, pd.concat([corrected, replacement])
        )
        settle(self.db, bundle, clock=self.clock(day))
        with ledger(self.db, verify_protocol(), False) as conn:
            history, _ = events(conn, verify_protocol())
        first, booked = history[0][2], history[1][2]
        for arm in verify_protocol()["arms"]:
            blocked = (
                "600000" if arm == "industry_value" else first["pairs"][arm]["600000"]
            )
            self.assertNotIn(
                blocked, [r["code"] for r in booked["holdings"] if r["arm"] == arm]
            )
        changed = self.bundle("reprice", "execution", day, self.marks(day, 10.2))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            settle(self.db, changed, clock=self.clock(day))
