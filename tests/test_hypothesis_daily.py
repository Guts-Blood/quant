import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from experiments import hypothesis_daily as daily
from experiments.hypothesis_sources import SHANGHAI, gold_prices, news_key, parse_feed, relative_returns


class DailyResearchTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.day = self.now.astimezone(SHANGHAI).date()
        self.key = "event-1"
        self.obs = {"title": "发布", "fact": "来源披露事实", "key": self.key, "source": "原件",
                    "url": "https://example.org/news", "public_at": self.now.isoformat()}
        self.scan = {"day": str(self.day), "cutoff": self.now.isoformat(), "captured_at": self.now.isoformat(),
                     "window_start": (self.now - timedelta(days=3)).isoformat(), "last_cutoff": None,
                     "coverage": [], "observations": {self.key: self.obs}}
        self.card = {"id": "NEW-STUDY", "title": "试验", "route": "因子", "trigger": "新观测",
                     "claim": "预测", "measure": "指标", "control": "对照", "falsifier": "反向",
                     "review_on": str(self.day + timedelta(days=1)), "refs": [self.key]}
        self.draft = {"day": str(self.day), "new": [self.card], "reviews": []}

    def test_rollover_requires_due_review_and_does_not_recycle_news(self):
        first = daily.prepare(self.scan, self.draft, [], [])
        tomorrow = self.day + timedelta(days=1)
        later = dict(self.scan, day=str(tomorrow), last_cutoff=first["cutoff"])
        empty = {"day": str(tomorrow), "new": [], "reviews": []}
        with self.assertRaisesRegex(ValueError, "到期"):
            daily.prepare(later, empty, [], [first])
        update = {"id": self.card["id"], "status": "待数据", "finding": "报告延期", "next": "再核对",
                  "review_on": str(tomorrow + timedelta(days=1)), "refs": []}
        empty["reviews"] = [update]
        second = daily.prepare(later, empty, [], [first])
        case = daily.tracking([], [first, second])[self.card["id"]]
        self.assertEqual(case["status"], "待证")
        self.assertEqual(case["review_on"], update["review_on"])
        update.update(status="支持", refs=[self.key])
        with self.assertRaisesRegex(ValueError, "新证据"):
            daily.prepare(later, empty, [], [first])
        empty["new"] = [dict(self.card, id="REPEATED")]
        with self.assertRaisesRegex(ValueError, "新触发"):
            daily.prepare(later, empty, [], [first])

    def test_an_unknown_source_cannot_be_cited_and_zero_new_is_valid(self):
        bad = deepcopy(self.draft)
        bad["new"][0]["refs"] = ["uncollected"]
        with self.assertRaisesRegex(ValueError, "引文"):
            daily.prepare(self.scan, bad, [], [])
        no_signal = daily.prepare(self.scan, dict(self.draft, new=[]), [], [])
        self.assertEqual(no_signal["new"], [])
        self.assertIn("没有新增", daily.markdown(no_signal))

    def test_sealing_is_idempotent_and_never_replaces_a_different_decision(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(daily, "base_rows", return_value=[]):
            root = Path(temp)
            scan, draft, reports = root/"scan.json", root/"draft.json", root/"daily"
            scan.write_text(daily.encoded(self.scan))
            draft.write_text(daily.encoded(self.draft))
            daily.publish(scan, draft, reports)
            receipt = reports / f"{self.day}.json"
            first = receipt.read_bytes()
            daily.publish(scan, draft, reports)
            self.assertEqual(receipt.read_bytes(), first)
            self.draft["new"][0]["claim"] = "改写"
            draft.write_text(daily.encoded(self.draft))
            with self.assertRaisesRegex(ValueError, "已有不同日报"):
                daily.publish(scan, draft, reports)
            self.assertEqual(receipt.read_bytes(), first)


class DailySourceTimingTests(unittest.TestCase):
    def test_rss_future_dates_and_canonical_reprints(self):
        feed = b"""<rss><channel>
        <item><title>Past</title><link>https://example.org/a/</link><pubDate>Wed, 9 Dec 2026 09:00:00 GMT</pubDate></item>
        <item><title>Future</title><link>https://example.org/b</link><pubDate>Fri, 11 Dec 2026 09:00:00 GMT</pubDate></item>
        </channel></rss>"""
        records = parse_feed(feed, datetime.fromisoformat("2026-12-10T08:30:00+08:00"))
        self.assertEqual([r["title"] for r in records], ["Past"])
        self.assertEqual(records[0]["key"], news_key("https://example.org/a?utm_source=copy#post"))

    def test_vendor_intraday_rows_cannot_enter_either_market(self):
        cutoff = datetime.fromisoformat("2026-12-10T14:03:00+08:00")
        first = cutoff.date() - timedelta(days=23)
        pairs = []
        for symbol in ("sh000905", "sh000300"):
            rows = [[str(first+timedelta(days=i)), 0, 100+i] for i in range(24)]
            pairs.append((symbol, json.dumps({"data": {symbol: {"day": rows}}}).encode()))
        csi = relative_returns(pairs, cutoff)[0]
        self.assertEqual(csi["key"], "csi-relative-2026-12-09")
        self.assertNotIn("2026-12-10", csi["recent_closes_500_300"])
        times = [int(datetime.fromisoformat(f"2026-12-{i:02d}T09:30:00-05:00").timestamp()) for i in range(1,11)]
        body = json.dumps({"chart": {"result": [{"meta": {"symbol":"GLD","currency":"USD"},
                          "timestamp": times, "indicators": {"quote":[{"close":list(range(10,20))}]}}]}})
        self.assertEqual(gold_prices(body, cutoff)[0]["key"], "gld-2026-12-09")
