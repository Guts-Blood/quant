import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from experiments import hypothesis_daily as daily
from experiments.daily_brief import calendar_changes, instant


def fixture(day, key, days=()):
    def at(hour):
        return f"{day}T{hour}:00:00+08:00"

    obs = dict(key=key, source="发行人", fact="公告正文", title="披露", url="https://example.org/" + key,
               public_at=at("06"), captured_at=at("08"), archives=[])
    scan = dict(day=day, scan_started_at=at("07"), captured_at=at("08"), cutoff=at("08"),
                deadline=at("09"), last_cutoff=days[-1]["cutoff"] if days else None,
                window_start=(instant(at("07")) - timedelta(days=3)).isoformat(),
                coverage=[], schema_version=2, observations={key: obs}, calendar=[], cases={})
    draft = daily.template(scan)
    draft["desk"]["outside"] = "查过名单外的合同终止公告。"
    return scan, draft


def issue(scan, draft, days=()):
    seal = scan["day"] + "T08:15:00+08:00"
    return dict(daily.prepare(scan, draft, [], days, sealed_at=instant(seal)), sealed_at=seal)


IDENTITY = dict(symbol="EX", period="FY27Q1", kpi="NAND 收入", unit="百万美元")
EVENT = dict(event_id="EX-FY27Q1", slot="反例", occurred_on="2026-12-17", stage="经营",
             symbol="EX", change="价格增长，销量下降", prior="收入和销量同步增长", counter="产品组合变化",
             next_source="下一季经营表", action="暂缓上调需求", check_at="2027-03-22T12:00:00+08:00",
             falsifier="销量连续两季上升再改判", refs=["release"])


class DailyBriefTests(unittest.TestCase):
    def setUp(self):
        self.scan, self.draft = fixture("2026-12-18", "release")
        self.desk = self.draft["desk"]
        self.desk["focus"].append(deepcopy(EVENT))

    def test_brief_and_empty_dates_do_not_change_the_ledger(self):
        report = issue(self.scan, self.draft)
        brief = daily.markdown(report, brief=True)
        self.assertIn("2026-12-18", brief)
        self.assertIn("EX-FY27Q1 v1", brief)
        self.assertNotIn("来源覆盖", brief)
        self.assertEqual(daily.tracking([], [report]), {})
        self.desk["focus"].clear()
        self.desk["skipped"] = [{"refs": ["release"], "reason": "没有增量"}]
        empty = issue(self.scan, self.draft)
        self.assertEqual(empty["evidence"], {})
        self.assertNotIn("fact", empty["inbox"]["release"])
        self.assertIn("未选入", daily.markdown(empty))

    def test_template_only_includes_due_reviews_and_requires_an_outside_check(self):
        self.scan["cases"] = {k: dict(status=s, review_on=d) for k, s, d in [
            ("A", "待证", "2026-12-18"), ("B", "支持", "2027-01-01"), ("C", "结项", None)]}
        blank = daily.template(self.scan)
        self.assertEqual([r["id"] for r in blank["reviews"]], ["A"])
        self.desk["outside"] = ""
        with self.assertRaisesRegex(ValueError, "outside"):
            issue(self.scan, self.draft)

    def test_public_capture_deadline_and_review_are_separate_clocks(self):
        for key, hour in [("public_at", "07:01"), ("captured_at", "08:01"), ("public_at", "06:00")]:
            scan = deepcopy(self.scan)
            suffix = "" if hour == "06:00" else "+08:00"
            scan["observations"]["release"][key] = "2026-12-18T" + hour + suffix
            with self.assertRaises(ValueError):
                issue(scan, self.draft)
        with self.assertRaisesRegex(ValueError, "预设"):
            issue(dict(self.scan, deadline="2026-12-18T07:59+08:00"), self.draft)
        self.desk["focus"][0]["check_at"] = "2026-12-18T08:10+08:00"
        with self.assertRaisesRegex(ValueError, "晚于封存"):
            issue(self.scan, self.draft)

    def test_sec_acceptance_and_calendar_leads_cannot_trigger_or_adjudicate(self):
        self.scan["observations"]["release"].update(lead_only=True, public_at=None)
        with self.assertRaisesRegex(ValueError, "attach"):
            issue(self.scan, self.draft)
        self.desk["focus"].clear()
        self.draft["new"] = [dict(id="NEW", refs=["release"])]
        with self.assertRaisesRegex(ValueError, "attach"):
            issue(self.scan, self.draft)
        self.draft["new"].clear()
        self.desk["baselines"] = [dict(IDENTITY, basis="共识", value=99, ref="release")]
        with self.assertRaisesRegex(ValueError, "attach"):
            issue(self.scan, self.draft)

    def test_one_event_per_slot_and_no_recycling_across_ids(self):
        self.desk["focus"].append(dict(EVENT, event_id="SECOND"))
        with self.assertRaisesRegex(ValueError, "限一条"):
            issue(self.scan, self.draft)
        self.desk["focus"].pop()
        first = issue(self.scan, self.draft)
        scan, draft = fixture("2026-12-19", "release", [first])
        draft["desk"]["focus"] = [dict(EVENT, event_id="RENAMED")]
        with self.assertRaisesRegex(ValueError, "未在首页"):
            issue(scan, draft, [first])
        scan, draft = fixture("2026-12-19", "call", [first])
        draft["desk"]["focus"] = [dict(EVENT, refs=["call"])]
        self.assertIn("EX-FY27Q1 v2", daily.markdown(issue(scan, draft, [first])))

    def test_same_period_unit_and_latest_sealed_vintage_only(self):
        days = []
        for day, value in [("2026-12-15", 93), ("2026-12-16", 95), ("2026-12-17", 103)]:
            scan, draft = fixture(day, "estimate", days)
            draft["desk"]["baselines"] = [dict(IDENTITY, basis="共识", value=value, ref="estimate"),
                                           dict(IDENTITY, basis="公司指引", value=98, ref="estimate", unit="亿美元")]
            days.append(issue(scan, draft, days))
        self.scan["last_cutoff"] = days[-1]["cutoff"]
        actual = dict(IDENTITY, ref="release", actual=100, released_at="2026-12-17T07:00+08:00")
        self.desk["focus"][0]["metrics"] = [actual]
        report = issue(self.scan, self.draft, days)
        result = daily.markdown(report)
        self.assertIn("共识 95（2026-12-16 封存）", result)
        self.assertIn("差 +5", result)
        self.assertIn("公司指引缺同口径前值", result)
        days.append(report)
        scan, draft = fixture("2026-12-19", "filing", days)
        late = dict(actual, released_at="2026-12-19T05:00+08:00", ref="filing")
        draft["desk"]["focus"] = [dict(EVENT, refs=["filing"], metrics=[late])]
        with self.assertRaisesRegex(ValueError, "不可后移"):
            issue(scan, draft, days)

    def test_calendar_vintages_do_not_promote_estimates_to_evidence(self):
        event = dict(symbol="EX", date="2026-12-22", eps_forecast="$1.29", time="time-pre-market",
                     role="名单外", watchlist=False, status="tentative", fiscal_period="Nov/2026",
                     estimate_count="7", url="https://example.org/cal", captured_at=self.scan["cutoff"],
                     archives=[], public_at=None, lead_only=True)
        self.scan["calendar"] = [event]
        calendar_changes([event], [{"calendar": [dict(event, eps_forecast="$1.28")]}])
        report = issue(self.scan, self.draft)
        self.assertIn("$1.28 → $1.29", daily.markdown(report))
        self.assertEqual(set(report["evidence"]), {"release"})

    def test_new_format_cannot_replace_sealed_front_page(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(daily, "base_rows", return_value=[]), \
                patch.object(daily, "datetime", wraps=datetime) as clock, redirect_stdout(StringIO()):
            clock.now.return_value = instant("2026-12-18T08:30+08:00")
            root = Path(temp)
            files = root/"scan.json", root/"draft.json", root/"daily"
            files[0].write_text(daily.encoded(self.scan))
            files[1].write_text(daily.encoded(self.draft))
            daily.publish(*files)
            daily.publish(*files)
            self.desk["focus"][0]["counter"] = "修改"
            files[1].write_text(daily.encoded(self.draft))
            with self.assertRaisesRegex(ValueError, "已有不同日报"):
                daily.publish(*files)

    def test_duplicate_bytes_cannot_be_relabelled_a_revision(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(daily, "RAW", Path(temp)):
            url = "https://example.org/release"
            old = dict(self.scan["observations"]["release"], archives=[dict(sha256="0"*64)])
            old["public_at"] = "2026-12-15T06:00+08:00"
            path = Path(temp) / "draft.json"
            path.write_text(json.dumps(self.scan))
            args = SimpleNamespace(public_at="2026-12-18T06:00+08:00", url=url, revision=True)
            with patch.object(daily, "history", return_value=[{"evidence": {"old": old}}]), \
                    patch.object(daily, "download", return_value=(b"", {"sha256": "0"*64})), \
                    self.assertRaisesRegex(ValueError, "修订"):
                daily.attach(path, args)

    def test_reminder_returns_until_verified_or_replaced(self):
        self.desk["focus"][0]["check_at"] = "2026-12-19T06:00+08:00"
        first = issue(self.scan, self.draft)
        scan, draft = fixture("2026-12-19", "delay", [first])
        scan["due_events"] = daily.due_events([first], instant(scan["scan_started_at"]))
        with self.assertRaisesRegex(ValueError, "到期未核查"):
            issue(scan, draft, [first])
        followups = daily.template(scan)["desk"]["followups"]
        followups[0].update(finding="原表未出", check_at="2026-12-20T07:00+08:00")
        draft["desk"].update(followups=followups)
        second = issue(scan, draft, [first])
        self.assertIn("原表未出", daily.markdown(second))
        days = [first, second]
        self.assertFalse(daily.due_events(days, instant("2026-12-20T06:59+08:00")))
        scan, draft = fixture("2026-12-20", "answer", days)
        draft["desk"]["followups"] = [dict(event_id=EVENT["event_id"], refs=[], finding="已核", check_at=None)]
        with self.assertRaisesRegex(ValueError, "完成核查"):
            issue(scan, draft, days)
        draft["desk"]["followups"][0]["refs"] = ["answer"]
        days.append(issue(scan, draft, days))
        self.assertFalse(daily.due_events(days, instant("2027-01-01T08:30+08:00")))

    def test_all_sealed_reports_replay_verbatim(self):
        for report in daily.history():
            with self.subTest(day=report["day"]):
                original = (daily.DAILY / (report["day"] + ".md")).read_text(encoding="utf-8")
                self.assertEqual(daily.markdown(report), original)
