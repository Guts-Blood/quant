import subprocess
import sys
import unittest
from importlib import import_module
from pathlib import Path


class ResearchEntrypoints(unittest.TestCase):
    def test_old_imports_share_the_same_implementation(self):
        aliases = {
            "pilot_dcf": "expectations.pilot",
            "six_studies.grid": "supply_chain.grid",
        }
        for name in [
            "actions",
            "attribution",
            "diagnostics",
            "figure",
            "filings",
            "panel",
            "replay",
        ]:
            aliases["cash_value_" + name] = "cash_flow." + name
        for name in ["preann", "preann_report", "sue", "sue_report"]:
            aliases["tech_" + name] = "technology." + name
        for old, new in aliases.items():
            with self.subTest(old=old):
                self.assertIs(
                    import_module("experiments." + old),
                    import_module("experiments." + new),
                )

    def test_original_roots_and_configuration_files(self):
        from experiments.cash_flow import actions, panel
        from experiments.expectations import pilot
        from experiments.technology import preann, sue

        repo = Path(__file__).resolve().parents[1]
        self.assertEqual(actions.ROOT, repo)
        self.assertEqual(panel.DEST, repo / "research/cash-value")
        for path in [sue.CONFIG, preann.CONFIG, pilot.DEFAULT]:
            self.assertTrue(path.is_file())
            self.assertEqual(path.parent, repo / "configs/market-data")

    def test_grid_cli_is_backward_compatible(self):
        def run(module):
            return subprocess.check_output(
                [sys.executable, "-m", "experiments." + module], text=True
            )

        old = run("six_studies.grid")
        self.assertIn("-18.30%", old)
        self.assertEqual(old, run("supply_chain.grid"))
