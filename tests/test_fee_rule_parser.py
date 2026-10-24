import unittest

from scripts.sync_fund_fee_rules import _parse_pct, _parse_redemption_tier


class FeeRuleParserTests(unittest.TestCase):
    def test_unknown_rate_never_becomes_free(self):
        for raw in (None, "", "--", "nan", "inf", "-1%", "200%", "按公告"):
            with self.subTest(raw=raw):
                self.assertIsNone(_parse_pct(raw))
                with self.assertRaises(ValueError):
                    _parse_redemption_tier({"time": "7天以上(包含)", "rate": raw})

    def test_unknown_or_empty_period_never_becomes_zero_days(self):
        for label in ("", "未知", "0天以下", "30天(包含)-7天", "7天以下另议", "7天以上(不包含)"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                _parse_redemption_tier({"time": label, "rate": "0%"})

    def test_reviewed_periods_and_explicit_zero_are_preserved(self):
        for label, start, end in (("7天以下", 0, 7), ("7天(包含)-30天", 7, 30),
                                  ("1年(包含)-2年", 365, 730), ("30天以上(包含)", 30, None)):
            row = _parse_redemption_tier({"time": label, "rate": "0%"})
            self.assertEqual((row["rate"], row["minimum_holding_days_inclusive"],
                              row["maximum_holding_days_exclusive"]), (0, start, end))
