import json
from pathlib import Path
import unittest
from unittest.mock import patch

from experiments import build_research_html as build
from experiments import hypothesis_daily as daily


def embedded_data():
    page = build.render()[build.PAGE]
    return json.loads(page.split(build.START, 1)[1].split("</script>", 1)[0])


class DailyWorkbenchTests(unittest.TestCase):
    def test_sealed_archive_includes_review_only_days_and_original_text(self):
        data = embedded_data()
        reports = [d for d in reversed(daily.history()) if d.get("sealed_at")]
        issues = data["daily_archive"]
        self.assertEqual([i["day"] for i in issues], [d["day"] for d in reports])
        self.assertEqual(data["latest_daily"], issues[0]["path"])
        for issue, report in zip(issues, reports):
            path = f"research/hypotheses/daily/{report['day']}.md"
            self.assertEqual(issue["path"], path)
            self.assertEqual(issue["new"], len(report["new"]))
            self.assertEqual(issue["reviews"], len(report["reviews"]))
            self.assertEqual(data["docs"][path], (build.ROOT / path).read_text(encoding="utf-8"))
        self.assertIn("research/hypotheses/daily/README.md", data["docs"])
        self.assertEqual(build.DAILY_PILOT in data["docs"], (build.ROOT / build.DAILY_PILOT).is_file())

    def test_no_draft_or_invalid_path_in_date_picker(self):
        self.assertEqual(build.daily_archive([]), [])
        self.assertEqual(build.daily_archive([{"day": "2026-12-20"}]), [])
        with self.assertRaises(ValueError):
            build.daily_archive([{"day": "../elsewhere", "sealed_at": "2026-12-20T00:00:00Z"}])

    def test_markup_in_review_only_daily_cannot_end_dataset_script(self):
        read_text = Path.read_text
        path = "research/hypotheses/daily/2026-12-11.md"
        text = "# 复核\n</script><b>仅文本</b>"

        def read(p, *args, **kwargs):
            return text if p == build.ROOT / path else read_text(p, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            self.assertEqual(embedded_data()["docs"][path], text)
