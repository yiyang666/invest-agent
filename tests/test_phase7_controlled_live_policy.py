from pathlib import Path
import unittest

from invest_agent.execution.aijijin import load_controlled_live_policy


ROOT = Path(__file__).resolve().parents[1]


class Phase7ControlledLivePolicyTests(unittest.TestCase):
    def test_authoritative_policy_is_controlled_purchase_only(self) -> None:
        policy = load_controlled_live_policy(
            ROOT / "config/phase7_controlled_live_policy_draft_v1.json"
        )
        self.assertEqual(policy.status, "active_controlled_live")
        self.assertEqual(policy.allowed_mutations, ("purchase",))
        self.assertTrue(policy.real_trading_enabled)


if __name__ == "__main__":
    unittest.main()
