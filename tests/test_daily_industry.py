"""Offline source receipts and clock separation for unverified industry leads."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from experiments import daily_industry as industry


URL = "https://www.trendforce.com/news/2026/12/16/insights-memory-spot-price-update-ddr5/"
INDEX = f'<a href="{URL}">image</a><a href="{URL}">headline</a>'.encode()
CUT = datetime.fromisoformat("2026-12-17T01:04:08+08:00")
ENERGY = b"""<rss><channel><item><title>Diesel exports recover</title>
<link>https://www.eia.gov/todayinenergy/detail.php?id=68624</link>
<pubDate>Wed, 16 Dec 2026 09:00:00 EST</pubDate><description>Private placeholder</description>
</item><item><title>Broken</title><link>https://www.eia.gov/todayinenergy/detail.php?id=</link>
<pubDate>Wed, 16 Dec 2026 09:00:00 EST</pubDate></item></channel></rss>"""


def page(**overrides):
    data = {"@type": "NewsArticle", "headline": "[Insights] Memory Spot Price Update: DDR5",
            "mainEntityOfPage": {"@id": URL}, "datePublished": "2026-12-16T17:04:08+00:00", **overrides}
    return f'<script type="application/ld+json">{json.dumps(data)}</script>Private placeholder'.encode()


class IndustryTests(unittest.TestCase):
    def collect(self, *, index=INDEX, article=None, energy=ENERGY, end=CUT,
                start=CUT - timedelta(days=3), capture=CUT + timedelta(minutes=1)):
        def download(url, raw_dir):
            body = {industry.MEMORY: index, industry.ENERGY: energy, URL: article or page()}[url]
            if body is None:
                raise OSError("offline")
            receipt = {"url": url, "sha256": hashlib.sha256(body).hexdigest(),
                       "captured_at": capture.isoformat()}
            return body, receipt

        with tempfile.TemporaryDirectory() as d, patch.object(industry, "download", side_effect=download):
            return industry.collect_industry(end, start, Path(d))

    def test_duplicate_links_timezones_and_redaction(self):
        coverage, records = self.collect()
        self.assertEqual([r["count"] for r in coverage], [1, 1])
        self.assertNotIn("Private placeholder", json.dumps((coverage, records)))
        lead = records[industry.news_key(URL)]
        self.assertEqual(datetime.fromisoformat(lead["public_at"]), CUT)
        self.assertEqual([a["url"] for a in lead["archives"]], [industry.MEMORY, URL])
        self.assertEqual(lead["archives"][-1]["sha256"], hashlib.sha256(page()).hexdigest())
        for key, row in records.items():
            self.assertEqual(key, row["key"])
            self.assertTrue(row["lead_only"])
            self.assertEqual((row["kind"], row["role"]), ("industry", "行业价格"))
            self.assertEqual(row["captured_at"], row["archives"][-1]["captured_at"])

    def test_cutoff_capture_start_and_revision(self):
        early = CUT - timedelta(seconds=1)
        for opts in (dict(end=early), dict(capture=early), dict(start=CUT, end=CUT + timedelta(hours=1)),
                     dict(article=page(dateModified="2026-12-17T01:04:09+08:00"))):
            with self.subTest(opts=opts):
                coverage, records = self.collect(**opts)
                self.assertEqual(coverage[0]["count"], 0)
                self.assertNotIn(industry.news_key(URL), records)
        with self.assertRaises(ValueError):
            self.collect(start=CUT.replace(tzinfo=None))

    def test_mismatched_titles_for_one_url_in_window_fail_closed(self):
        coverage, records = self.collect(energy=ENERGY.replace(b"id=</link>", b"id=68624</link>"))
        self.assertEqual(coverage[1]["status"], "error")
        self.assertIn("同一原文链接", coverage[1]["reason"])
        self.assertEqual([r["symbol"] for r in records.values()], ["DRAM"])

    def test_failed_source_isolated_and_missing_zone_never_inferred(self):
        for opts in (dict(index=None), dict(index=INDEX.replace(b"www.trendforce.com", b"other.example")),
                     dict(article=page(datePublished="2026-12-16")),
                     dict(article=page(mainEntityOfPage={"@id": "https://other.example"}))):
            with self.subTest(opts=opts):
                coverage, records = self.collect(**opts)
                self.assertEqual(coverage[0]["status"], "error")
                self.assertTrue(coverage[0]["reason"])
                self.assertEqual([r["symbol"] for r in records.values()], ["ENERGY"])
        coverage, records = self.collect(index=None, energy=b"<rss/>")
        self.assertEqual(records, {})
        self.assertTrue(all(r["status"] == "error" for r in coverage))
