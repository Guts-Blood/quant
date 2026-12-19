"""Synthetic, local-only tests. No clocks or trial records outside the temporary directory."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from experiments import daily_trial as trial


def proof(at):
    return dict(fact="合成原件", url="https://example.org/fact", sha256="1" * 64,
                public_at="2026-12-22T02:00:00+08:00", captured_at=at)


class TrialTests(unittest.TestCase):
    day = "2026-12-21"
    pool = [dict(id=k, kind="calendar", question=k, benchmark="仅额外分项", conflict=k == "z")
            for k in ("a", "b", "c", "d", "z")]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        clock = patch.object(trial, "now")
        self.now = clock.start()
        self.addCleanup(clock.stop)
        files = patch.object(trial, "OUT", self.root)
        files.start()
        self.addCleanup(files.stop)
        self.at("2026-12-20T09:00:00+08:00")
        self.plan = dict(id="test", rule="固定名单及到期卡", seed="fixed", first_session=self.day,
                         budget_minutes=30)
        trial.register(self.plan)
        self.dates = trial.read(self.root / "test/plan.json")["sessions"]

    def at(self, stamp):
        self.now.return_value = datetime.fromisoformat(stamp)

    def draft(self, arm, minute=10):
        return dict(arm=arm, day=self.day, research_minutes=19, reading_minutes=3, rows=[
            dict(id=k, status="reported", reason="改变判断", call=k != "b",
                 evidence=proof(f"2026-12-22T08:{minute:02d}:00+08:00")) if k in ("a", "b", "c")
            else dict(id=k, status="missing", reason="断档") for k in ("a", "b", "c", "d", "z")
        ])

    def test_registration_and_daily_freeze(self):
        self.assertEqual(20, len(self.dates))
        self.assertNotIn("2026-12-25", self.dates)
        self.assertNotIn("2027-01-01", self.dates)
        self.assertEqual(self.dates[self.day]["cutoff"], "2026-12-22T08:30:00+08:00")
        for bad in (dict(id="../escape"), dict(first_session="2026-12-25"),
                    dict(first_session="2026-12-18"), dict(budget_minutes=-1), {}):
            with self.assertRaises(ValueError):
                trial.register(self.plan | bad)
        trial.freeze("test", self.day, self.pool)
        with self.assertRaises(ValueError):
            trial.freeze("test", self.day, [])
        with self.assertRaises(ValueError):
            trial.freeze("test", "2026-12-22", self.pool)
        self.at("2026-12-22T09:30:00-05:00")
        with self.assertRaises(ValueError):
            trial.freeze("test", "2026-12-22", [])

    def test_isolation_random_control_and_budget(self):
        trial.freeze("test", self.day, self.pool)
        a, b, c = [trial.brief("test", self.day, arm) for arm in trial.ARMS]
        self.assertEqual(a["events"], [])
        self.assertNotIn("仅额外分项", str(a))
        self.assertNotIn("conflict", str(b))
        self.assertNotIn("audit_sample", str(b))
        self.assertEqual(c, trial.brief("test", self.day, "C"))
        self.assertEqual(c["events"][0]["id"], "z")
        self.assertIn(c["audit_sample"], "abcd")
        self.at("2026-12-22T08:45:00+08:00")
        draft = self.draft("C")
        draft["rows"] = [dict(id=r["id"], status="skipped", reason="略过") if r["id"] == c["audit_sample"]
                         else r for r in draft["rows"]]
        with self.assertRaisesRegex(ValueError, "抽中"):
            trial.seal("test", self.day, "C", draft)
        for change in [dict(day="2026-12-22"), dict(arm="B"), dict(reading_minutes=15),
                       dict(rows=self.draft("A")["rows"][:-1])]:
            with self.assertRaises(ValueError):
                trial.seal("test", self.day, "A", self.draft("A") | change)
        four = self.draft("A")
        four["rows"][-1] = dict(four["rows"][0], id="z")
        with self.assertRaisesRegex(ValueError, "三条"):
            trial.seal("test", self.day, "A", four)
        trial.seal("test", self.day, "C", self.draft("C"))
        self.assertEqual(a, trial.brief("test", self.day, "A"))

    def test_clocks_reject_backfill_and_replacement(self):
        trial.freeze("test", self.day, self.pool)
        with self.assertRaises(ValueError):
            trial.seal("test", self.day, "A", self.draft("A"))
        self.at("2026-12-22T08:40:00+08:00")
        for bad in ("2026-12-22T08:31:00+08:00", "2026-12-22T01:19:00+08:00", "2026-12-22T04:30:00"):
            draft = self.draft("A")
            draft["rows"][0]["evidence"] = proof(bad)
            with self.assertRaises(ValueError):
                trial.seal("test", self.day, "A", draft)
        trial.seal("test", self.day, "A", self.draft("A"))
        with self.assertRaisesRegex(ValueError, "不可覆盖"):
            trial.seal("test", self.day, "A", self.draft("A", 5))
        fact = dict(id="a", actual=True, material=True, proof=proof("2026-12-22T08:10:00+08:00"))
        with self.assertRaises(ValueError):
            trial.resolve("test", self.day, "a", fact)
        self.at("2026-12-22T09:00:00+08:00")
        with self.assertRaises(ValueError):
            trial.seal("test", self.day, "B", self.draft("B"))
        with self.assertRaisesRegex(ValueError, "独立取证"):
            trial.resolve("test", self.day, "a", fact)
        fact["proof"]["captured_at"] = "2026-12-22T09:00:00+08:00"
        trial.resolve("test", self.day, "a", fact)
        with self.assertRaises(ValueError):
            trial.resolve("test", self.day, "a", dict(fact, actual=False))
        with self.assertRaises(ValueError):
            trial.score("test")

    def test_pairing_empty_missing_unresolved_and_outcomes(self):
        trial.freeze("test", self.day, self.pool)
        trial.freeze("test", "2026-12-22", [])
        self.at("2026-12-22T08:45:00+08:00")
        trial.seal("test", self.day, "A", self.draft("A", 20))
        b = self.draft("B", 10)
        for r in b["rows"][:2]:
            r["call"] = not r["call"]
        trial.seal("test", self.day, "B", b)
        self.at("2026-12-23T08:36:00+08:00")
        trial.seal("test", "2026-12-22", "A",
                   dict(arm="A", day="2026-12-22", research_minutes=2, reading_minutes=0, rows=[]))
        for k in "abcd":
            fact = dict(id=k, material=k != "c", actual=True, proof=proof("2026-12-22T10:00:00+08:00"))
            trial.resolve("test", self.day, k, fact)
        self.at("2027-02-01T09:00:00+08:00")
        results = trial.score("test")
        self.assertEqual(len(results["unfrozen"]), 18)
        self.assertEqual(results["empty"], ["2026-12-22"])
        self.assertEqual(results["pending"], ["z"])
        a, b, c = results["arms"].values()
        self.assertEqual((a["missed"], a["false_alert"], a["wrong"], a["useful"]), (1, 1, 1, 1))
        self.assertFalse(results["complete"])
        self.assertIsNone(a["useful_per_hour"])
        self.assertEqual(b["missing_sessions"], 1)
        self.assertEqual(results["random_audit"]["drawn"], 1)
        self.assertEqual(a["evidence_coverage"], 3 / 5)
        self.assertIsNone(c["useful_per_hour"])
        self.assertEqual(c["unsubmitted_events"], 5)
        pair = results["pairs"]["A_to_B"]
        self.assertEqual((pair["corrected"], pair["spoiled"]), (1, 1))
        self.assertEqual(pair["first_capture_lead_minutes"], 10)
        self.assertIsNone(results["pairs"]["B_to_C"]["first_capture_lead_minutes"])

    def test_full_trial_excludes_different_versions_from_first_capture(self):
        trial.freeze("test", self.day, [dict(self.pool[0], kind="due")])
        self.assertEqual(trial.brief("test", self.day, "A")["events"][0]["id"], "a")
        for day in list(self.dates)[1:]:
            trial.freeze("test", day, [])
        for day, window in self.dates.items():
            self.at(window["cutoff"])
            for arm in trial.ARMS:
                draft = self.draft(arm)
                draft.update(day=day, rows=draft["rows"][:1] if day == self.day else [])
                if day == self.day and arm == "B":
                    draft["rows"][0]["evidence"]["sha256"] = "2" * 64
                trial.seal("test", day, arm, draft)
        self.at("2027-02-01T09:00:00+08:00")
        self.assertFalse(trial.score("test")["complete"])
        fact = dict(id="a", material=True, actual=True, proof=proof("2026-12-23T00:01:00+08:00"))
        trial.resolve("test", self.day, "a", fact)
        result = trial.score("test")
        self.assertTrue(result["complete"])
        self.assertAlmostEqual(result["arms"]["A"]["useful_per_hour"], 60 / 440)
        self.assertEqual(result["pairs"]["A_to_B"]["different_version"], 1)
        self.assertIsNone(result["pairs"]["A_to_B"]["first_capture_lead_minutes"])

    def test_document_examples_and_outcome_publication_boundaries(self):
        import json
        import re

        path = trial.ROOT / "research/hypotheses/daily/trial.md"
        _, pool, draft, fact = [json.loads(s) for s in re.findall(
            r"```json\n(.*?)\n```", path.read_text(encoding="utf-8"), re.DOTALL)]
        trial.freeze("test", self.day, pool)
        brief = trial.brief("test", self.day, "A")
        self.assertEqual([r["id"] for r in brief["events"]], ["EX-pilot"])
        self.at("2026-12-22T08:50:00+08:00")
        trial.seal("test", self.day, "C", draft)
        self.at("2026-12-22T10:30:00+08:00")
        for when in ["2026-12-19T05:00:00+08:00", "2026-12-22T09:30:00+08:00"]:
            bad = dict(fact, proof=dict(fact["proof"], public_at=when))
            with self.assertRaises(ValueError):
                trial.resolve("test", self.day, fact["id"], bad)
        trial.resolve("test", self.day, fact["id"], fact)
