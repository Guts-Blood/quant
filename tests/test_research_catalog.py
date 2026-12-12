import json
import re
import unittest
from datetime import datetime
from pathlib import Path

from experiments import build_research_html as build
from experiments import hypothesis_daily as daily
from experiments import hypothesis_sources as sources
from experiments import research_catalog as catalog


class ResearchCatalogTests(unittest.TestCase):
    def test_explicit_tracking_is_independent_of_path(self):
        case = next(r for r in daily.base_rows() if r["编号"] == "NIST-PQC")
        path = "依据（仓库相对路径）"
        rows = [{**case, path: "elsewhere.md"}, {**case, "编号": "TEST-MEMO"}]
        self.assertEqual(list(daily.tracking(rows, [])), ["NIST-PQC"])

    def test_published_facts_replay_even_if_reports_move(self):
        before = sources.local_receipts(
            datetime.fromisoformat("2026-12-10T14:16:45+08:00")
        )
        after = sources.local_receipts(
            datetime.fromisoformat("2026-12-10T14:16:46+08:00")
        )
        self.assertNotIn("repo-B-03-EP-5d037d26bb41", {r["key"] for r in before})
        first = next(r for r in after if r["key"] == "repo-B-03-EP-5d037d26bb41")
        self.assertIn("/5d037d26bb415da96877ca791516789ad88619ec/", first["url"])
        self.assertIn("+77.27%", first["fact"])

    def test_historical_tracking_snapshot(self):
        days = [d for d in daily.history() if d["day"] <= "2026-12-11"]
        cases = daily.tracking(daily.base_rows(), days)
        expected = {
            "GROWTH-CAPITAL": ("削弱", "2027-01-11"),
            "NIST-PQC": ("观察", "2027-01-11"),
            "MAZDA-CAE-20261210": ("待证", "2027-01-11"),
            "CSI-REL-20261210": ("待证", "2026-12-18"),
            "GOLD-REAL-20261210": ("待证", "2026-12-17"),
        }
        for key, value in expected.items():
            self.assertEqual((cases[key]["status"], cases[key]["review_on"]), value)

    def test_render_embeds_same_register_and_routing(self):
        files = build.render()
        html = files[build.PAGE]
        data = json.loads(html.split(build.START)[1].split("</script>")[0])
        base, days = daily.base_rows(), daily.history()
        self.assertEqual(data["rows"], daily.register_view(base, days))
        self.assertEqual(data["tracked"], list(daily.tracking(base, days)))
        self.assertEqual(
            data["docs"]["research/README.md"], files[build.PAGE.parent / "README.md"]
        )
        for code, route in data["directions"].items():
            for key in ("page", "pilot"):
                self.assertIn("research/" + route[key], data["docs"])
            self.assertIn(
                code + " · " + route["title"], data["docs"]["research/README.md"]
            )
        for study in re.findall(r'data-study="([^"]+)"', html):
            self.assertIn(study, {row["编号"] for row in data["rows"]})

    def test_unknown_mapping_is_rejected(self):
        cfg = catalog.catalog()
        cfg["directions"]["SC"]["studies"].append("NOT-A-CARD")
        with self.assertRaisesRegex(ValueError, "SC"):
            catalog.agenda(daily.register_view(daily.base_rows(), daily.history()), cfg)

    def test_local_markdown_links_resolve(self):
        root = catalog.ROOT
        files = [root / "README.md", root / "AGENTS.md"]
        for area in ["research", "docs", "experiments"]:
            files.extend((root / area).rglob("*.md"))
        for path in files:
            for url in re.findall(r"\]\(([^ )]+)\)", path.read_text(encoding="utf-8")):
                if not url.startswith(("https:", "http:", "#", "mailto:")):
                    target = path.parent / Path(url.split("#")[0])
                    self.assertTrue(target.exists(), f"{path} -> {url}")
