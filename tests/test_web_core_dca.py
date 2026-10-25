import json
from pathlib import Path
import tempfile
import unittest

from invest_agent.web.core_dca_service import CoreDcaService
from invest_agent.web.read_model import Dashboard
from invest_agent.web.server import make_handler
from tests.test_local_web import FakeAijijinOnboarding, FakeCredentialStore, FakeSocket


class CoreDcaServiceTests(unittest.TestCase):
    def test_current_6211_uses_converged_trial_backtest(self):
        root = Path(__file__).resolve().parents[1]
        trial = Dashboard(root).trial_6211()
        self.assertEqual(trial["version"], "2.3.3")
        self.assertTrue(trial["registered"])
        versions = [item["version"] for item in Dashboard(root).strategies()["items"]
                    if item["strategy_id"] == "cashflow_6211"]
        self.assertEqual(versions, ["2.3.3", "2.3.2", "2.3.1", "2.3.0", "2.2.0", "2.1.0", "2.0.0", "1.1.0", "0.2.0"])
        bound_v233 = Dashboard(root).backtests()[("cashflow_6211", "2.3.3")]
        self.assertEqual(bound_v233["profile_id"], "v2_3_3_focused_satellite")
        self.assertAlmostEqual(bound_v233["metrics"]["xirr_pct"], 11.317, places=2)
        bound_v232 = Dashboard(root).backtests()[("cashflow_6211", "2.3.2")]
        self.assertEqual(bound_v232["profile_id"], "v2_3_2_dynamic_coupled")
        self.assertAlmostEqual(bound_v232["metrics"]["xirr_pct"], 11.115, places=2)
        bound_v231 = Dashboard(root).backtests()[("cashflow_6211", "2.3.1")]
        self.assertEqual(bound_v231["profile_id"], "v2_3_1_dynamic_coupled")
        self.assertAlmostEqual(bound_v231["metrics"]["xirr_pct"], 10.897, places=2)
        bound_v23 = Dashboard(root).backtests()[("cashflow_6211", "2.3.0")]
        self.assertEqual(bound_v23["profile_id"], "v2_3_dynamic_coupled")
        self.assertAlmostEqual(bound_v23["metrics"]["xirr_pct"], 10.856, places=2)
        bound = Dashboard(root).backtests()[("cashflow_6211", "2.1.0")]
        self.assertEqual(bound["classification"], "invalidated_fund_identity")
        self.assertEqual(bound["metrics"], {})
        self.assertEqual(bound["gate"]["status"], "blocked")
        bound_v22 = Dashboard(root).backtests()[("cashflow_6211", "2.2.0")]
        self.assertEqual(bound_v22["classification"], "invalidated_fund_identity")
        self.assertEqual(bound_v22["metrics"], {})
        self.assertEqual(bound_v22["gate"]["status"], "blocked")
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            catalog = fixture / "config/web_backtest_catalog_v1.json"
            catalog.parent.mkdir(parents=True)
            catalog.write_text(json.dumps({"results": [{
                "strategy_id": "cashflow_6211", "strategy_version": "1.1.0",
                "label": "6211 v1.1 收敛试运行回测", "report_path": "data/reports/result.json",
            }]}))
            report = fixture / "data/reports/result.json"
            report.parent.mkdir(parents=True)
            report.write_text(json.dumps({
                "report_type": "cashflow_6211_converged_trial",
                "strategy_id": "cashflow_6211", "strategy_version": "1.1.0",
                "mode": "research_only", "classification": "converged_manual_trial_backtest",
                "selected_variant_id": "converged_v1_1", "period": {"start_date": "2024-01-01", "end_date": "2026-09-30"},
                "monthly_cashflow_cny": 5000, "gate": {"status": "blocked"},
                "variants": [{"variant_id": "converged_v1_1", "label": "收敛试运行", "metrics": {
                    "xirr_pct": 9.629, "max_drawdown_pct": -8.02, "final_value_cny": 188333,
                }}],
            }))
            result = Dashboard(fixture).backtests()[("cashflow_6211", "1.1.0")]
            self.assertEqual(result["profile_id"], "converged_v1_1")
            self.assertAlmostEqual(result["metrics"]["xirr_pct"], 9.629)
            self.assertEqual(result["gate"]["status"], "blocked")

    def test_strategy_library_binds_nested_6211_research_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = root / "config/web_backtest_catalog_v1.json"
            catalog.parent.mkdir(parents=True)
            report = root / "data/reports/6211/C.json"
            report.parent.mkdir(parents=True)
            catalog.write_text(json.dumps({"results": [{
                "strategy_id": "cashflow_6211", "strategy_version": "0.2.0",
                "label": "6211 买入研究 C", "report_path": "data/reports/6211/C.json",
            }]}))
            report.write_text(json.dumps({"result": {
                "strategy": {"strategy_id": "cashflow_6211", "strategy_version": "0.2.0"},
                "scenario_id": "6211-C", "mode": "research_only",
                "official_rule_gate": {"status": "blocked"},
                "profile_results": [{"allocation_profile_id": "C", "metrics": {
                    "xirr_pct": 9.03, "maximum_drawdown_pct": -8.36,
                }}],
            }}))
            bound = Dashboard(root).backtests()
            self.assertEqual(bound[("cashflow_6211", "0.2.0")]["profile_id"], "C")
            self.assertEqual(bound[("cashflow_6211", "0.2.0")]["metrics"]["xirr_pct"], 9.03)
            self.assertEqual(bound[("cashflow_6211", "0.2.0")]["gate"]["status"], "blocked")
            payload = json.loads(report.read_text())
            payload["result"]["strategy"]["strategy_version"] = "0.3.0"
            report.write_text(json.dumps(payload))
            self.assertNotIn(("cashflow_6211", "0.2.0"), Dashboard(root).backtests())

    def test_current_6211_registration_is_research_only(self):
        status = Dashboard(Path(__file__).resolve().parents[1]).trial_6211()
        self.assertTrue(status["registered"])
        self.assertEqual(status["mode"], "research_only")
        self.assertFalse(status["selling_allowed"])

    def test_rule_card_reads_updated_spec_without_copying_strategy_parameters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_path = root / "strategies/specs/cashflow_6211_v2_1_0.json"
            spec_path.parent.mkdir(parents=True)
            spec = {"strategy_id": "cashflow_6211", "strategy_version": "2.1.0",
                    "inputs": {"capital": {"wallet_buffer_target_cny": 1200}},
                    "rules": {"satellite_entry": {"single_fund_cap_pct": 7.5}}}
            spec_path.write_text(json.dumps(spec))
            model = Dashboard(root)
            self.assertEqual(model.trial_6211()["rules"], spec["rules"])
            spec["rules"]["satellite_entry"]["single_fund_cap_pct"] = 6
            spec_path.write_text(json.dumps(spec))
            self.assertEqual(model.trial_6211()["rules"]["satellite_entry"]["single_fund_cap_pct"], 6)
            self.assertEqual(model.trial_6211()["capital"]["wallet_buffer_target_cny"], 1200)

    def test_trial_status_comes_from_spec_and_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            spec_path = root / "strategies/specs/cashflow_6211_v1_1_0.json"
            spec_path.parent.mkdir(parents=True)
            spec_path.write_text(json.dumps({
                "strategy_id": "cashflow_6211", "strategy_version": "1.1.0",
                "mode": "research_only", "status": "implemented_exploratory",
                "inputs": {"capital": {"monthly_discretionary_max_cny": 2000},
                           "comparison_benchmark": "dca_baseline@1.5.0"},
                "rules": {"execution": {"selling_allowed": False}},
            }))
            (root / "strategies/registry.json").write_text('{"strategies": []}')
            status = Dashboard(root).trial_6211()
            self.assertEqual(status["version"], "1.1.0")
            self.assertEqual(status["discretionary_max_cny"], 2000)
            self.assertFalse(status["registered"])
            self.assertFalse(status["selling_allowed"])

    def test_plan_revisions_and_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CoreDcaService(Path(directory))
            self.assertEqual(service.current()["plans"], [])
            self.assertEqual(service.current()["revision"], 0)
            first = service.save({"revision": 0, "plans": [
                {"fund_code": "110020", "cadence": "monthly", "day": 5, "amount_cny": 600},
                {"fund_code": "008401", "cadence": "daily", "day": None, "amount_cny": 10},
            ]})
            self.assertEqual(first["revision"], 1)
            self.assertEqual(service.current()["plans"], first["plans"])
            self.assertFalse(service.current()["locked"])
            locked = service.set_lock({"revision": 1, "locked": True})
            self.assertTrue(locked["locked"])
            self.assertEqual(locked["plans"], first["plans"])
            self.assertTrue(CoreDcaService(Path(directory)).current()["locked"])
            with self.assertRaisesRegex(ValueError, "已锁定"):
                service.save({"revision": 2, "plans": []})
            with self.assertRaisesRegex(ValueError, "刷新"):
                service.set_lock({"revision": 1, "locked": False})
            unlocked = service.set_lock({"revision": 2, "locked": False})
            self.assertFalse(unlocked["locked"])
            self.assertEqual(unlocked["revision"], 3)
            with self.assertRaisesRegex(ValueError, "刷新"):
                service.save({"revision": 0, "plans": []})
            for bad in [
                {"fund_code": "bad", "cadence": "monthly", "day": 5, "amount_cny": 600},
                {"fund_code": "110020", "cadence": "monthly", "day": 29, "amount_cny": 600},
                {"fund_code": "110020", "cadence": "weekly", "day": 6, "amount_cny": 600},
                {"fund_code": "110020", "cadence": "daily", "day": None, "amount_cny": 0},
                {"fund_code": "110020", "cadence": "daily", "day": None, "amount_cny": float("nan")},
            ]:
                with self.assertRaises(ValueError):
                    service.save({"revision": 3, "plans": [bad]})
            self.assertEqual(service.current()["revision"], 3)

    def test_http_is_local_and_cannot_submit_trades(self):
        with tempfile.TemporaryDirectory() as directory:
            handler = make_handler(Path(directory), FakeCredentialStore(), FakeAijijinOnboarding())

            def request(path, method="GET", body=b"", origin=None):
                head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:8765\r\n"
                if origin:
                    head += f"Origin: {origin}\r\n"
                if body:
                    head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                sock = FakeSocket((head + "Connection: close\r\n\r\n").encode() + body)
                handler(sock, ("127.0.0.1", 1234), None)
                return bytes(sock.response)

            self.assertIn(b"200 OK", request("/core-dca.js"))
            self.assertIn(b'"revision": 0', request("/api/core-dca"))
            payload = json.dumps({"revision": 0, "plans": [
                {"fund_code": "110020", "cadence": "monthly", "day": 5, "amount_cny": 600}
            ]}).encode()
            self.assertIn(b"403", request("/api/core-dca", "POST", payload, "https://elsewhere.invalid"))
            self.assertIn(b"200 OK", request("/api/core-dca", "POST", payload))
            self.assertIn(b'"revision": 1', request("/api/core-dca"))
            lock = json.dumps({"revision": 1, "locked": True}).encode()
            self.assertIn(b"403", request("/api/core-dca/lock", "POST", lock, "https://elsewhere.invalid"))
            self.assertIn(b'"locked": true', request("/api/core-dca/lock", "POST", lock))
            self.assertIn(b"400", request("/api/core-dca", "POST", json.dumps({"revision": 2, "plans": []}).encode()))
            self.assertIn(b"400", request("/api/core-dca", "POST", payload))
            self.assertIn(b"404", request("/api/core-dca/buy", "POST", payload))


if __name__ == "__main__":
    unittest.main()
