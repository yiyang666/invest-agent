import importlib.util
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location(
    "data_maintenance_digest", Path(__file__).parents[1] / "scripts/send_data_maintenance_digest.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
import sys
sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
SPEC.loader.exec_module(MODULE)


class DataMaintenanceDigestTests(unittest.TestCase):
    def setUp(self):
        self.report = {
            "run_at": "2026-10-21T23:50:00+08:00", "status": "complete",
            "completed_job_count": 3, "failed_job_count": 0,
            "jobs": [
                {"job_id": name, "due_period": "2026-10-21", "status": "complete",
                 "commands": 1, "failures": 0}
                for name in ("portfolio_daily", "fund_data_daily", "market_daily_series")
            ],
        }
        self.state = {"jobs": {"portfolio_daily": {"last_success_period": "2026-10-21"}}}
        self.snapshot = {
            "as_of": "2026-10-21T23:50:00+08:00", "quality_status": "pass",
            "total_assets": "110.00", "total_fund_value": "100.00", "cash": "10.00",
            "positions": [{"fund_code": "000001", "fund_name": "测试基金",
                           "market_value": "100.00", "holding_income": "5.00",
                           "latest_income": "1.00", "income_date": "2026-10-20"}],
        }

    def test_combines_maintenance_and_portfolio_without_relabeling_income(self):
        card = MODULE.build_digest(self.report, self.state, self.snapshot)
        self.assertEqual(card["header"]["title"]["content"], "数据维护与持仓日报")
        body = str(card["body"])
        self.assertIn("基金净值", body)
        self.assertIn("测试基金", body)
        self.assertIn("2026-10-20", body)

    def test_stale_portfolio_state_hides_snapshot(self):
        self.state["jobs"]["portfolio_daily"]["last_success_period"] = "2026-10-20"
        card = MODULE.build_digest(self.report, self.state, self.snapshot)
        self.assertEqual(card["header"]["template"], "red")
        self.assertNotIn("测试基金", str(card))
        self.assertIn("不展示旧持仓", str(card))

    def test_partial_maintenance_reports_failure_with_current_portfolio(self):
        self.report["status"] = "partial"
        self.report["failed_job_count"] = 1
        self.report["completed_job_count"] = 2
        self.report["jobs"][2].update(status="failed", failures=1)
        card = MODULE.build_digest(self.report, self.state, self.snapshot)
        self.assertEqual(card["header"]["template"], "red")
        self.assertIn("每日市场", str(card))
        self.assertIn("测试基金", str(card))


if __name__ == "__main__":
    unittest.main()
