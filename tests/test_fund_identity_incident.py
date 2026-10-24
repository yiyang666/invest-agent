import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from invest_agent.data.identity import FundIdentityRegistry
from invest_agent.web.checklist_6211_service import Kernel6211Journal
from invest_agent.web.read_model import Dashboard


INCIDENT = {"revision": "identity-r1", "incidents": [{
    "fund_code": "012321", "confirmed_name": "东财云计算指数增强A", "quarantined": True,
    "reason": "错误医疗身份，隔离复核", "invalidated_report_paths": ["data/reports/old.json"]}]}


class FundIdentityIncidentTests(unittest.TestCase):
    def config(self, root):
        (root / "config").mkdir(exist_ok=True)
        (root / "config/fund_identity_incidents_v1.json").write_text(json.dumps(INCIDENT))

    def test_only_published_metadata_and_explicit_full_names_are_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "data/private/invest_agent.sqlite3"
            db.parent.mkdir(parents=True)
            with sqlite3.connect(db) as con:
                con.executescript("""
                    CREATE TABLE data_batches(batch_id TEXT, quality_status TEXT);
                    CREATE TABLE fund_metadata_observations(
                        fund_code TEXT, fund_name TEXT, raw_fields_json TEXT,
                        source_observed_at TEXT, batch_id TEXT);
                    INSERT INTO data_batches VALUES ('good','pass'),('bad','fail');
                """)
                con.executemany("INSERT INTO fund_metadata_observations VALUES (?,?,?,?,?)", [
                    ("160646", "科技LOF", json.dumps({"基金全称": "鹏华中证沪港深科技龙头指数(LOF)A"}), "2026-10-21", "good"),
                    ("160646", "错误的基金A", "{}", "2026-10-22", "bad"),
                ])
            registry = FundIdentityRegistry(root)
            self.assertEqual(registry.check("160646", "鹏华中证沪港深科技龙头指数（LOF）A")["status"], "verified")
            self.assertEqual(registry.check("160646", "错误的基金A")["status"], "mismatch")
            self.assertEqual(registry.check("012321", "东财云计算指数增强A")["status"], "unverified")

    def test_correcting_name_does_not_automatically_release_quarantine(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.config(root)
            registry = FundIdentityRegistry(root)
            for name in ("华宝中证医疗ETF联接A", "东财云计算指数增强A"):
                self.assertEqual(registry.check("012321", name)["status"], "quarantined")
            self.assertIsNotNone(registry.summary_issue({"identity_revision": "identity-r1", "instructions": [
                {"fund_code": "012321", "fund_name": "东财云计算指数增强A"}]}))

    def test_old_checklist_reimport_remains_invalid_and_feedback_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = Kernel6211Journal(root)
            old = {"date": "2026-10-22", "as_of": "2026-10-22T08:30:00+08:00",
                   "kernel_version": "cashflow_6211@2.1.0", "account": {},
                   "instructions": [{"fund_code": "012321", "fund_name": "华宝中证医疗ETF联接A"}]}
            first = journal.ingest(old)
            journal.update({"action_id": first["actions"][0]["action_id"], "status": "skipped", "note": "未提交"})
            self.config(root)
            invalid = journal.ingest(old)
            self.assertEqual(invalid["run"]["validity_status"], "invalidated")
            self.assertEqual(invalid["actions"], [])
            self.assertEqual(invalid["summary"]["instructions"], [])
            self.assertEqual(invalid["invalidated_actions"][0]["status"], "skipped")
            self.assertEqual(invalid["invalidated_actions"][0]["note"], "未提交")
            corrected = {**old, "as_of": "2026-10-22T18:00:00+08:00", "instructions": [],
                         "identity_revision": "identity-r1"}
            new = journal.ingest(corrected)
            self.assertNotEqual(first["run"]["run_id"], new["run"]["run_id"])
            self.assertEqual(new["run"]["validity_status"], "current")
            with journal._connect() as con:
                self.assertEqual(con.execute("SELECT status FROM action_feedback").fetchone()[0], "skipped")

    def test_quarantined_fund_cannot_be_scored_by_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.config(root)
            (root / "config/satellite_industry_watchlist_v1.json").write_text(json.dumps({
                "industries": [], "candidate_routes": [{"fund_code": "012321",
                "fund_name": "东财云计算指数增强A", "theme": "云计算", "evidence_status": "隔离", "limitation": "复核"}]}))
            dashboard = Dashboard(root)
            with patch.object(dashboard, "series", return_value=[]) as series:
                route = dashboard.satellite_industries()["candidate_routes"][0]
            self.assertEqual(route["signal"]["status"], "blocked_identity")
            self.assertNotIn("012321", [call.args[0] for call in series.call_args_list])

    def test_affected_backtest_metrics_are_not_presented_as_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); self.config(root)
            (root / "data/reports").mkdir(parents=True)
            (root / "data/reports/old.json").write_text(json.dumps({"variants": [{"metrics": {"xirr_pct": 99}}]}))
            (root / "config/web_backtest_catalog_v1.json").write_text(json.dumps({"results": [{
                "strategy_id": "cashflow_6211", "strategy_version": "2.1.0", "report_path": "data/reports/old.json"}]}))
            report = Dashboard(root).backtests()[("cashflow_6211", "2.1.0")]
            self.assertEqual(report["classification"], "invalidated_fund_identity")
            self.assertEqual(report["metrics"], {})
            self.assertEqual(report["gate"]["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
