"""Checks for original filing extraction: units and missing-year ambiguities."""
import unittest

try:
    from experiments.broad04_filing_check import published_value, table_section
except ImportError:
    published_value = None


@unittest.skipIf(published_value is None, "research dependencies unavailable")
class OriginalFilingTests(unittest.TestCase):
    def test_requires_two_periods_and_explicit_unit(self):
        self.assertEqual(published_value(["单位：万元", "其中：营业收入    2.50  2.00"], "营业收入"), 25000)
        self.assertIsNone(published_value(["单位：元", "存货                          10.00"], "存货"))
        self.assertIsNone(published_value(["存货     20.00  10.00"], "存货"))

    def test_consolidated_rows_stop_before_parent(self):
        f = ["合并资产负债表", "单位：元", "项目 当年 上年", "存货  50.00  20.00",
             "", "", "", "", "", "母公司资产负债表", "项目", "存货  1.00  9.00"]
        t = table_section(f, "合并资产负债表", ["母公司资产负债表"])
        self.assertEqual(published_value(t, "存货"), 50)
        self.assertNotIn("母公司资产负债表", t)
