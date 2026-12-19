"""Offline timing, source isolation, schedule and provenance checks."""
import hashlib
import json
import tempfile
import tomllib
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from experiments import daily_radar as radar


CFG = tomllib.loads(radar.CONFIG.read_text(encoding="utf-8"))
CUTOFF = datetime(2026, 12, 19, 16, 0, tzinfo=UTC)
CAPTURE = CUTOFF + timedelta(minutes=1)
DAY = date(2026, 12, 22)


def filing_bytes(symbol, cik):
    # A late report accepted during download must not leak into the prior cut.
    stamps = [CUTOFF + timedelta(seconds=i) for i in (5, 0, -24 * 3600, -72 * 3600)]
    return json.dumps({"cik": str(cik).zfill(10), "tickers": [symbol], "filings": {"recent": {
        "form": ["8-K", "8-K", "8-K/A", "10-Q"], "items": ["2.02"] * 4,
        "accessionNumber": [f"0000001234-26-{i:06}" for i in range(4)],
        "acceptanceDateTime": [d.isoformat() for d in stamps], "primaryDocument": ["report.htm"] * 4,
    }}}).encode()


def calendar_bytes(label="Tue, Dec 22, 2026", timing="time-pre-market"):
    rows = [{"symbol": ticker, "name": "Company", "time": timing, "epsForecast": "($0.25)",
             "noOfEsts": "7", "fiscalQuarterEnding": "Nov/2026", "eps": "$9.99" if ticker == "PRINTED" else None}
            for ticker in ("PAYX", "MU", "UNKNOWN", "PRINTED")]
    return json.dumps({"status": {"rCode": 200}, "data": {"asOf": label, "rows": rows}}).encode()


class RadarTests(unittest.TestCase):
    def test_eastern_open_year_roll_holiday_half_day_and_expiry(self):
        def sessions(instant):
            return [str(d) for d in radar.sessions(datetime.fromisoformat(instant), CFG["closed"])]

        self.assertEqual(sessions("2026-12-24T14:29Z"),
                         ["2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"])
        self.assertEqual(sessions("2026-12-24T14:30Z")[-1], "2027-01-04")
        self.assertEqual(sessions("2026-04-02T13:30Z")[0], "2026-04-06")
        self.assertEqual(sessions("2027-12-30T21:30Z")[:2], ["2027-12-31", "2028-01-03"])
        with self.assertRaisesRegex(ValueError, "休市表"):
            sessions("2028-12-29T15:00Z")

    def test_calendar_validates_unpadded_us_date_and_omits_actuals(self):
        day = date(2027, 1, 4)
        rows = radar._calendar(calendar_bytes("Mon, Jan 4, 2027"), day, CFG["issuers"])
        self.assertNotIn("PRINTED", [row["symbol"] for row in rows])
        self.assertNotIn("eps", rows[0])
        self.assertIsNone(rows[0]["public_at"])
        self.assertEqual(rows[0]["eps_forecast"], "($0.25)")
        with self.assertRaisesRegex(ValueError, "交易日"):
            radar._calendar(calendar_bytes(), day, CFG["issuers"])

    def test_sec_rejects_identity_and_time_errors(self):
        body = filing_bytes("MU", 723125)
        with self.assertRaisesRegex(ValueError, "CIK"):
            radar.filings(body, "MU", 123, CUTOFF)
        with self.assertRaisesRegex(ValueError, "时刻"):
            radar.filings(body.replace(b"+00:00", b""), "MU", 723125, CUTOFF)

    def collect(self, *, verify=True, now=CAPTURE):
        # Serve exactly one Nasdaq day and a filing index. Failed sources stay visible.
        def download(url, raw_dir):
            if url == radar.NASDAQ + str(DAY):
                body = calendar_bytes()
            elif url == radar.SEC.format(723125):
                body = filing_bytes("MU", 723125)
            elif url == CFG["confirmations"][0]["url"]:
                body = ("PAYX " + CFG["confirmations"][0]["quote"]).encode() if verify else b"Withdrawn"
            elif url == CFG["feeds"]["客户 · AWS 机器学习"][1]:
                body = b"""<rss><channel><item><title>New service</title>
                <link>https://aws.amazon.com/test</link><pubDate>Fri, 18 Dec 2026 12:00:00 GMT</pubDate>
                </item></channel></rss>"""
            else:
                raise OSError("offline")
            return body, {"url": url, "sha256": hashlib.sha256(body).hexdigest(), "captured_at": now.isoformat()}

        with tempfile.TemporaryDirectory() as temp, patch.object(radar, "download", download), \
                patch.object(radar, "_now", return_value=now), patch.object(radar, "_throttle"):
            return radar.collect_radar(CUTOFF, CUTOFF - timedelta(days=3), Path(temp))

    def test_collection_window_amendments_archives_and_confirmation(self):
        coverage, observations, calendar = self.collect()
        json.dumps((coverage, observations, calendar))
        self.assertTrue(any(r["status"] == "error" and "offline" in r["reason"] for r in coverage))
        self.assertEqual(len(observations), 3)
        filings = [r for r in observations.values() if r["kind"] == "sec_index"]
        self.assertEqual([r["form"] for r in filings], ["8-K", "8-K/A"])
        self.assertEqual(filings[0]["accepted_at"], CUTOFF.isoformat())
        self.assertIsNone(filings[0]["public_at"])
        self.assertEqual(filings[0]["source"], "SEC 接收 MU")
        self.assertIn("0000001234-26-000001-index.htm", filings[0]["url"])
        self.assertTrue(any(r["kind"] == "rss_summary" for r in observations.values()))
        for record in [*observations.values(), *calendar]:
            self.assertTrue(record["lead_only"])
            self.assertEqual(record["captured_at"], CAPTURE.isoformat())
            self.assertEqual(record["archives"][0]["captured_at"], CAPTURE.isoformat())
            self.assertEqual(record["version"], CFG["version"])
        self.assertEqual([r["watchlist"] for r in calendar], [False, True, False])
        self.assertEqual([r["status"] for r in calendar], ["confirmed", "tentative", "tentative"])
        self.assertEqual(calendar[0]["confirmation"]["url"], CFG["confirmations"][0]["url"])
        self.assertEqual(len(calendar[0]["archives"]), 2)

    def test_missing_ir_does_not_upgrade_or_hide_vendor_row(self):
        reports, _, calendar = self.collect(verify=False)
        self.assertTrue(all(r["status"] == "tentative" for r in calendar))
        failed = next(r for r in reports if r["source"] == "IR 日程 PAYX")
        self.assertEqual(failed["status"], "error")
        self.assertEqual(len(failed["archives"]), 1)

    def test_current_calendar_cannot_be_backfilled(self):
        reports, _, calendar = self.collect(now=datetime(2026, 12, 23, 21, tzinfo=UTC))
        self.assertFalse(calendar)
        self.assertTrue(any("已开市" in r.get("reason", "") for r in reports))
