import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class StrategySpecTests(unittest.TestCase):
    def test_dca_baseline_spec_has_safe_reproducible_invariants(self) -> None:
        spec = json.loads(
            (ROOT / "strategies/specs/dca_baseline_v1_5.json").read_text(encoding="utf-8")
        )

        self.assertEqual(spec["strategy_id"], "dca_baseline")
        self.assertEqual(spec["strategy_version"], "1.5.0")
        self.assertEqual(spec["status"], "implemented")
        self.assertEqual(spec["mode"], "research_only")
        self.assertFalse(spec["rules"]["signal"]["depends_on_nav_or_return"])
        self.assertFalse(spec["rules"]["buy_only_allocation"]["selling_allowed"])
        self.assertFalse(spec["rules"]["instrument_routing"]["automatic_fund_substitution"])
        self.assertIn("submit_real_orders", spec["prohibitions"])

    def test_registry_cannot_enable_unvalidated_strategy(self) -> None:
        registry = json.loads(
            (ROOT / "strategies/registry.json").read_text(encoding="utf-8")
        )
        item = registry["strategies"][0]

        self.assertEqual(item["lifecycle_status"], "implemented")
        self.assertFalse(item["gates"]["production_approved"])
        self.assertFalse(item["gates"]["execution_enabled"])
        self.assertNotEqual(item["gates"]["backtest"], "passed")

    def test_dca_v1_5_uses_executable_route_pool_and_019861(self) -> None:
        spec = json.loads(
            (ROOT / "strategies/specs/dca_baseline_v1_5.json").read_text(encoding="utf-8")
        )

        self.assertEqual(spec["strategy_version"], "1.5.0")
        self.assertEqual(spec["inputs"]["allocation"], "20/10/10/10/10/30/10")
        self.assertEqual(spec["inputs"]["domestic_growth_long_history_proxy"], "019861")
        self.assertEqual(
            spec["inputs"]["allocation_role"],
            "research_benchmark_and_personal_target",
        )
        self.assertTrue(spec["rules"]["instrument_routing"]["multiple_routes_per_sleeve"])
        self.assertTrue(
            spec["rules"]["risk_boundary"]["baseline_remains_valid_when_stress_requires_review"]
        )
        self.assertIn("submit_real_orders", spec["prohibitions"])

if __name__ == "__main__":
    unittest.main()
