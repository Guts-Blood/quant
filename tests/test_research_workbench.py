import io
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from experiments import research_workbench


class EvidenceReplayTests(unittest.TestCase):
    def query(self, *arguments):
        evidence = io.StringIO(
            "study_id,step,public_on,recorded_on,finding,source\n"
            "NIST-PQC,标准,2024-08-13,2026-12-10,最初公告,source-1\n"
            "NIST-PQC,进展,2025-02-11,2026-12-10,后来进展,source-2\n"
            "NIST-PQC,修订,2026-12-11,2026-12-10,次日公开的修订,source-3\n"
            "GROWTH-CAPITAL,经营,2024-08-01,2024-08-01,其他课题,source-4\n"
            "NIST-PQC,观察,,2026-12-10,内部记录,source-5\n"
        )
        result = io.StringIO()
        argv = ["research_workbench", "--evidence", "NIST-PQC", *arguments]
        with (
            patch.object(research_workbench, "EVIDENCE") as path,
            patch.object(research_workbench.hypothesis_daily, "history", return_value=[]),
            patch.object(sys, "argv", argv),
            redirect_stdout(result),
        ):
            path.open.return_value = evidence
            research_workbench.main()
        return result.getvalue()

    def test_public_replay_includes_the_cutoff_without_later_evidence(self):
        public = self.query("--clock", "public", "--as-of", "2024-08-13")
        self.assertIn("1 条证据", public)
        self.assertIn("最初公告", public)
        self.assertNotIn("后来进展", public)

    def test_observed_replay_requires_both_recording_and_publication(self):
        self.assertIn("0 条证据", self.query("--as-of", "2024-08-13"))
        recorded = self.query("--as-of", "2026-12-10")
        self.assertIn("3 条证据", recorded)
        self.assertIn("后来进展", recorded)
        self.assertNotIn("次日公开的修订", recorded)
        self.assertIn("内部记录", recorded)

    def test_public_replay_omits_internal_notes_even_after_recording(self):
        public = self.query("--as-of", "2026-12-10", "--clock", "public")
        self.assertNotIn("内部记录", public)
