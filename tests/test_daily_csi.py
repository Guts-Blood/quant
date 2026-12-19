"""Parity and timing of the official CSI price-index fallback."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from experiments import hypothesis_sources as sources


class DailyCsiTests(unittest.TestCase):
    def test_second_download_failure_switches_both_indexes_and_keeps_16h_gate(self):
        cutoff = datetime.fromisoformat("2026-12-18T15:59:00+08:00")

        def download(url, raw_dir):
            receipt = {"url": url, "sha256": "a" * 64, "captured_at": cutoff.isoformat()}
            if url == sources.TENCENT.format(symbol="sh000905"):
                return b"unused partial response", receipt
            if not url.startswith("https://www.csindex.com.cn/"):
                raise OSError("HTTP Error 501")
            code = parse_qs(urlsplit(url).query)["indexCode"][0]
            rows = [{"tradeDate": (cutoff.date() - timedelta(days=i)).strftime("%Y%m%d"),
                     "indexCode": code, "close": int(code) + i} for i in range(25)]
            return json.dumps({"success": True, "data": rows}).encode(), receipt

        with tempfile.TemporaryDirectory() as temp, patch.object(sources, "download", download):
            coverage, items = sources.collect_sources(cutoff, cutoff - timedelta(days=3), Path(temp))
        result = items["csi-relative-2026-12-17"]
        self.assertEqual(result["recent_closes_500_300"]["2026-12-17"], [906, 301])
        self.assertNotIn("2026-12-18", result["recent_closes_500_300"])
        self.assertIn("indexCode=000905", result["url"])
        self.assertIn("indexCode=000300", result["other_urls"][0])
        self.assertIn("endDate=20261217", result["url"])
        self.assertTrue(all(r.get("captured_at") for r in result["archives"]))
        report = next(r for r in coverage if r["source"] == "中证500与沪深300")
        self.assertIn("501", report["fallback_reason"])
        self.assertEqual(report["status"], "ok")

    def test_total_return_or_wrong_code_must_fail(self):
        def wrong_index(url):
            return '{"success":true,"data":[{"tradeDate":"20261217","indexCode":"H00905","close":500}]}'

        with self.assertRaisesRegex(ValueError, "代码"):
            sources._official_index_returns(wrong_index, datetime.fromisoformat("2026-12-18T16:00:00+08:00"))
