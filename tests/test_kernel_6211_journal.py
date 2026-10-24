import tempfile
import json
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import patch

from invest_agent.web.checklist_6211_service import Kernel6211Journal
from invest_agent.web.read_model import Dashboard
from scripts.import_6211_daily_checklist import import_report


class Kernel6211JournalTests(unittest.TestCase):
    def sample(self):
        return {"date": "2026-10-22", "as_of": "2026-10-22T08:30:00+08:00",
                "kernel_version": "cashflow_6211@2.1.0",
                "account": {"snapshot_as_of": "2026-10-21T23:00:00+08:00"},
                "instructions": [{"rule_id": "r1", "action": "buy", "fund_code": "008401",
                                  "fund_name": "测试基金", "recommended_amount_cny": 100.0}],
                "stage2_selected_candidates": [{"fund_code": "008401", "nav_date": "2026-10-21"}]}

    def test_feedback_survives_reingest_and_is_not_channel_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Kernel6211Journal(Path(directory))
            first = journal.ingest(self.sample())
            action = first["actions"][0]
            self.assertEqual(action["status"], "pending")
            self.assertEqual(action["signal_nav_date"], "2026-10-21")
            saved = journal.update({"action_id": action["action_id"], "status": "partial",
                                    "actual_amount_cny": 60, "note": "余款暂缓"})
            self.assertEqual(saved["actions"][0]["actual_amount_cny"], 60)
            again = journal.ingest(self.sample())
            self.assertEqual(again["actions"][0]["status"], "partial")
            rerun = self.sample(); rerun["as_of"] = "2026-10-22T08:35:00+08:00"
            self.assertEqual(journal.ingest(rerun)["actions"][0]["status"], "partial")
            self.assertIn("渠道交易记录", again["notice"])
            self.assertEqual(journal.path.stat().st_mode & 0o777, 0o600)

    def test_rejects_unknown_action_and_invalid_status(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Kernel6211Journal(Path(directory))
            journal.ingest(self.sample())
            with self.assertRaises(ValueError):
                journal.update({"action_id": "x" * 20, "status": "confirmed"})

    def test_score_revision_creates_new_run_without_rewriting_old_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = Kernel6211Journal(Path(directory))
            original = journal.ingest(self.sample())
            action_id = original["actions"][0]["action_id"]
            journal.update({"action_id": action_id, "status": "skipped", "note": "旧清单暂缓"})
            revised = self.sample()
            revised["as_of"] = "2026-10-22T08:40:00+08:00"
            revised["satellite_scoring"] = {"enabled": True, "revision": "research_v1", "evidence_sha256": "abc"}
            latest = journal.ingest(revised)
            self.assertNotEqual(original["run"]["run_id"], latest["run"]["run_id"])
            self.assertEqual(latest["summary"]["satellite_scoring"]["evidence_sha256"], "abc")
            self.assertEqual(latest["actions"][0]["status"], "pending")
            with journal._connect() as connection:
                saved = connection.execute("SELECT status,note FROM action_feedback WHERE action_id=?", (action_id,)).fetchone()
            self.assertEqual(tuple(saved), ("skipped", "旧清单暂缓"))

    def test_import_and_web_read_do_not_execute_kernel(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "report.json"
            report.write_text(json.dumps(self.sample()))
            with patch('invest_agent.decision.kernel_6211.evaluate_daily_kernel_6211', side_effect=AssertionError('must not calculate')):
                self.assertIsNone(Dashboard(root).kernel_6211(datetime.now()))
                self.assertFalse(Kernel6211Journal(root).path.exists())
                imported = import_report(root, report)
                action = imported['actions'][0]
                Kernel6211Journal(root).update({'action_id': action['action_id'], 'status': 'skipped', 'note': '今日暂缓'})
                self.assertEqual(Dashboard(root).kernel_6211(datetime.now())['date'], '2026-10-22')
                self.assertEqual(import_report(root, report)['actions'][0]['status'], 'skipped')
                self.assertEqual(json.loads(report.read_text()), self.sample())


if __name__ == "__main__":
    unittest.main()
