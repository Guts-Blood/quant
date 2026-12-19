"""Offline checks for rolling, item-based 8-K discovery."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from experiments import daily_exceptions as sec


CUT = datetime.fromisoformat("2026-12-18T17:30:00-05:00")
START = CUT - timedelta(hours=72)


def entry(cik, number, codes, stamp=CUT, form="8-K"):
    accession = f"{cik:010d}-26-{number:06d}"
    url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm"
    summary = "".join(f"&lt;br&gt;Item {code}: example" for code in codes)
    return f"""<entry><title>{form} - Issuer ({cik:010d}) (Filer)</title>
        <link href="{url}"/><summary type="html">{summary}</summary><updated>{stamp.isoformat()}</updated>
        <category term="{form}"/></entry>"""


class ExceptionsTests(unittest.TestCase):
    def collect(self, *entries, captured=CUT, generated=CUT, error=None):
        feed = (f'<feed xmlns="http://www.w3.org/2005/Atom"><updated>{generated.isoformat()}</updated>'
                + "".join(entries) + "</feed>").encode()
        receipt = dict(url=sec.FEED, sha256=hashlib.sha256(feed).hexdigest(), captured_at=captured.isoformat())
        with tempfile.TemporaryDirectory() as tmp, patch.object(sec, "_throttle") as throttle, \
                patch.object(sec, "download", return_value=(feed, receipt), side_effect=error) as get:
            coverage, records = sec.collect_exceptions(CUT, START, Path(tmp))
            get.assert_called_once_with(sec.FEED, Path(tmp))
            throttle.assert_called_once()
        json.dumps((coverage, records))
        return coverage[0], list(records.values())

    def test_item_filter_excludes_watchlist_and_never_asserts_publication(self):
        outside = entry(9999999, 1, ["2.06", "4.02", "9.01"], form="8-K/A")
        report, results = self.collect(outside, outside, entry(723125, 2, ["1.02"]),
                                       entry(8, 3, ["1.01", "2.02"]), entry(9, 4, ["1.02"], START))
        self.assertEqual((report["scanned"], report["count"]), (5, 1))
        self.assertFalse(report["window_truncated"])
        row, = results
        self.assertEqual(row["items"], ["2.06", "4.02"])
        self.assertEqual(row["updated_at"], CUT.isoformat())
        self.assertIsNone(row["public_at"])
        self.assertTrue(row["lead_only"])
        self.assertEqual(row["archives"], report["archives"])
        self.assertEqual(row["symbol"], "CIK 0009999999")

    def test_single_page_enforces_capture_and_cutoff(self):
        prior = CUT - timedelta(minutes=1)
        report, results = self.collect(entry(9, 1, ["1.02"], prior), entry(8, 2, ["4.02"]),
                                       captured=prior, generated=prior)
        self.assertEqual(len(results), 1)
        self.assertEqual(report["oldest"], prior.isoformat())
        self.assertTrue(report["window_truncated"])
        report, results = self.collect(entry(7, 1, ["2.06"], CUT + timedelta(seconds=1)),
                                       captured=CUT + timedelta(minutes=1))
        self.assertEqual(report["status"], "ok")
        self.assertEqual(results, [])

    def test_error_never_emits_partial_results(self):
        valid = entry(8, 1, ["1.02"])
        for entries, opts in [([valid], {"generated": START}), ([], {"error": OSError("offline")}),
                              ([entry(7, 2, [])], {}), ([valid, valid.replace("www.sec.gov", "invalid.test")], {}),
                              ([valid, entry(9, 2, ["4.02"], CUT.replace(tzinfo=None))], {})]:
            with self.subTest(opts=opts):
                report, records = self.collect(*entries, **opts)
                self.assertEqual(report["status"], "error")
                self.assertTrue(report["reason"])
                self.assertFalse(records)
