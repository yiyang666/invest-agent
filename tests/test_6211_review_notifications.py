import unittest
from unittest.mock import patch
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from scripts.check_daily_signals import check_daily_signals


class ReviewNotificationTests(unittest.TestCase):
    def test_observation_never_becomes_trade_instruction(self):
        today = date.today().isoformat()
        with patch("scripts.check_daily_signals.Dashboard") as dashboard:
            dashboard.return_value.trial_6211.return_value = {
                "strategy_id": "cashflow_6211", "version": "2.1.0",
                "mode": "research_only", "registered": True,
            }
            dashboard.return_value.satellite_industries.return_value = {
                "candidate_routes": [
                    {"fund_code": "007300", "fund_name": "fixture", "signal": {
                        "status": "ready", "stage": "stage2_entry_confirmed",
                        "nav_date": today, "odds_score": 71.5, "rsi_13": 28.0,
                    }},
                    {"fund_code": "014880", "fund_name": "fixture2", "signal": {
                        "status": "ready", "stage": "overbought_alert",
                        "nav_date": today, "odds_score": 35.0, "rsi_13": 75.0,
                    }},
                ]
            }
            result = check_daily_signals()
        self.assertTrue(result["review_required"])
        self.assertTrue(result["action_required"])
        self.assertEqual(result["action_type"], "manual_review")
        self.assertEqual(result["stage2_count"], 1)
        self.assertEqual(result["overbought_count"], 1)
        self.assertIn("🚨", result["markdown_message"])
        self.assertEqual(len(result["events"]), 2)
        self.assertNotIn("suggested_amount_cny", str(result))
        self.assertNotIn("建议操作", result["markdown_message"])
        self.assertEqual(result["signal_scope"], "observation_only_not_complete_v2_1_execution")
        self.assertIn("未逐项执行这些账户级规则", result["markdown_message"])
        self.assertIn("不能以“无观察事件”判断“无申赎信号”", result["markdown_message"])

    def test_stale_signal_does_not_trigger_notification(self):
        old_date = (date(2026, 10, 19) - timedelta(days=8)).isoformat()
        with patch("scripts.check_daily_signals.datetime") as clock, patch("scripts.check_daily_signals.Dashboard") as dashboard:
            clock.now.return_value = datetime(2026, 10, 19, 23, 35, tzinfo=ZoneInfo("Asia/Shanghai"))
            dashboard.return_value.trial_6211.return_value = {"strategy_id": "cashflow_6211", "version": "0.2.0"}
            dashboard.return_value.satellite_industries.return_value = {
                "candidate_routes": [{"fund_code": "007300", "fund_name": "fixture", "signal": {
                    "status": "ready", "stage": "stage2_entry_confirmed",
                    "nav_date": old_date, "odds_score": 71.5,
                }}]
            }
            result = check_daily_signals()
        self.assertFalse(result["action_required"])
        self.assertEqual(result["stage2_count"], 0)

    def test_month_end_uses_review_notification_without_fabricated_amount(self):
        with patch("scripts.check_daily_signals.datetime") as clock, patch("scripts.check_daily_signals.Dashboard") as dashboard:
            clock.now.return_value = datetime(2026, 10, 27, 23, 35, tzinfo=ZoneInfo("Asia/Shanghai"))
            dashboard.return_value.trial_6211.return_value = {"strategy_id": "cashflow_6211", "version": "0.2.0"}
            dashboard.return_value.satellite_industries.return_value = {"candidate_routes": []}
            result = check_daily_signals()
        self.assertTrue(result["action_required"])
        self.assertEqual(result["action_type"], "manual_review")
        self.assertEqual(result["stage1_count"], 0)
        self.assertIn("月末资金复核", result["markdown_message"])
        self.assertNotIn("1200", str(result))


if __name__ == "__main__":
    unittest.main()
