import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from experiments.forecasting import ledger
from factorlab.evaluation.forecast import paired_brier

DATE = "2020-01-01T"
ZONE = "+08:00"


def stamp(hour):
    return DATE + f"{hour:02d}:00:00" + ZONE


class ForecastLedgerTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.protocol = {
            "batch": "TEST-1",
            "study": "TEST",
            "model": "test-model",
            "prompt_sha256": "0" * 64,
            "question": "event?",
            "trigger": "always",
            "cutoff": stamp(10),
            "lock": stamp(16),
            "resolve_by": stamp(22),
            "baseline_rule": "fixed",
            "missing_rule": "report separately",
            "baseline": {"X": 0.5, "Y": 0.4},
        }
        self.numbers = {
            "public_at": stamp(7),
            "available_at": stamp(8),
            "captured_at": stamp(9),
            "source": "synthetic",
            "sha256": "1" * 64,
        }
        self.a = {
            "batch": "TEST-1",
            "arm": "A",
            "model": "test-model",
            "prompt_sha256": "0" * 64,
            "rows": [
                {
                    "subject": "X",
                    "probability": 0.6,
                    "version": 1,
                    "numbers": self.numbers,
                }
            ],
        }
        self.b = deepcopy(self.a)
        self.b["arm"] = "B"
        self.b["rows"][0].update(
            probability=0.8, notes=dict(self.numbers, sha256="2" * 64)
        )
        self.resolution = {
            "batch": "TEST-1",
            "rows": [
                {
                    "subject": "X",
                    "status": "observed",
                    "outcome": 1,
                    "source_record": dict(
                        self.numbers,
                        public_at=stamp(17),
                        available_at=stamp(17),
                        captured_at=stamp(18),
                    ),
                }
            ],
        }
        mocked = patch.object(ledger, "datetime", wraps=datetime)
        self.clock = mocked.start()
        self.addCleanup(mocked.stop)
        self.at(9)
        self.original = ledger.register(self.root, self.protocol)
        self.at(11)

    def at(self, hour):
        self.clock.now.return_value = datetime.fromisoformat(stamp(hour))

    def score(self):
        return ledger.replay(*ledger.load(self.root, "TEST-1"))

    def test_complete_replay_keeps_first_and_latest_separate(self):
        ledger.append(self.root, "predict", self.a)
        self.at(12)
        ledger.append(self.root, "predict", self.b)
        self.b["rows"][0].update(version=2, probability=0.3)
        self.at(13)
        ledger.append(self.root, "predict", self.b)
        self.assertIsNone(self.score()["first"]["brier"]["A"])
        self.at(19)
        ledger.append(self.root, "resolve", self.resolution)
        result = self.score()
        self.assertEqual(result["first"]["paired"], 1)
        self.assertEqual(result["first"]["counts"]["pending"], 1)
        self.assertAlmostEqual(result["first"]["A_minus_B"], 0.12)
        self.assertAlmostEqual(result["first"]["baseline_minus_B"], 0.21)
        self.assertAlmostEqual(result["latest"]["brier"]["B"], 0.49)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            ledger.append(self.root, "resolve", self.resolution)

    def test_duplicate_first_and_protocol_replacement_are_rejected(self):
        self.at(9)
        with self.assertRaises(FileExistsError):
            ledger.register(self.root, self.protocol)
        self.at(11)
        ledger.append(self.root, "predict", self.a)
        self.at(13)
        with self.assertRaisesRegex(ValueError, "version"):
            ledger.append(self.root, "predict", self.a)
        content = json.loads(self.original.read_text())
        content["baseline"]["X"] = 0.7
        self.original.write_text(json.dumps(content))
        with self.assertRaisesRegex(ValueError, "protocol"):
            self.score()

    def test_cannot_backfill_or_use_future_data(self):
        self.a["sealed_at"] = stamp(11)
        self.at(16)
        with self.assertRaisesRegex(ValueError, "window"):
            ledger.append(self.root, "predict", self.a)
        self.at(13)
        for field in ["public_at", "captured_at", "available_at"]:
            dirty = deepcopy(self.a)
            dirty["rows"][0]["numbers"][field] = stamp(11)
            with self.assertRaises(ValueError):
                ledger.append(self.root, "predict", dirty)
        with self.assertRaisesRegex(ValueError, "timezone"):
            ledger.clock(DATE + "13:00:00")

    def test_noncomparable_inputs_and_tampering_rejected(self):
        path = ledger.append(self.root, "predict", self.a)
        self.b["rows"][0]["numbers"]["sha256"] = "3" * 64
        with self.assertRaisesRegex(ValueError, "unequal"):
            ledger.append(self.root, "predict", self.b)
        self.b["model"] = "different"
        with self.assertRaisesRegex(ValueError, "changed"):
            ledger.append(self.root, "predict", self.b)
        path.write_text(path.read_text().replace("0.6", "0.7"))
        with self.assertRaisesRegex(ValueError, "altered"):
            self.score()

    def test_leaks_and_late_answers_do_not_score(self):
        with self.assertRaisesRegex(ValueError, "before lock"):
            ledger.append(self.root, "resolve", self.resolution)
        self.at(20)
        early = deepcopy(self.resolution)
        early["rows"][0]["source_record"]["public_at"] = stamp(15)
        with self.assertRaisesRegex(ValueError, "leaked"):
            ledger.append(self.root, "resolve", early)
        self.at(23)
        ledger.append(self.root, "resolve", self.resolution)
        self.assertEqual(self.score()["first"]["counts"]["late"], 1)

    def test_missing_and_not_triggered_are_not_wrong_answers(self):
        values = paired_brier(
            {"X": 0, "Y": 1},
            {"A": {"X": None}, "B": {"Y": 0}},
            {"X": {"status": "missing"}, "Y": {"status": "not_triggered"}},
        )
        self.assertEqual(values["paired"], 0)
        self.assertEqual(values["counts"]["abstain_A"], 1)
        self.assertEqual(values["counts"]["absent_A"], 1)
        self.assertIsNone(values["A_minus_B"])
        for p in [True, -1, 1.01, float("nan"), "0"]:
            with self.assertRaises(ValueError):
                paired_brier({"X": p}, {"A": {}, "B": {}}, {})

    def test_lock_and_terminal_missing(self):
        lock = self.root / "protocols/TEST-1.lock"
        lock.touch()
        with self.assertRaises(FileExistsError):
            ledger.append(self.root, "predict", self.a)
        lock.unlink()
        missing = {
            "batch": "TEST-1",
            "rows": [{"subject": "X", "status": "missing", "reason": "no filing"}],
        }
        self.at(20)
        with self.assertRaisesRegex(ValueError, "terminal"):
            ledger.append(self.root, "resolve", missing)
        self.at(22)
        ledger.append(self.root, "resolve", missing)
        self.assertEqual(self.score()["first"]["counts"]["missing"], 1)
