import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from invest_agent.decision.kernel_6211 import _satellite_purchase_evidence, evaluate_daily_kernel_6211
from scripts.run_6211_daily_kernel import build_kernel_feishu_card


class Kernel6211Tests(unittest.TestCase):
    def test_pending_buy_in_full_monthly_aggregate_uses_a_slot(self):
        tr = {"status": "connected", "month": "2026-10", "source": "thsfund_trade_list_read_only",
              "by_fund": [{"fund_code": "020893", "buy_cny": "600.00", "pending_cny": "600.00"}],
              "recent_orders": []}
        codes, error = _satellite_purchase_evidence(tr, date(2026, 10, 22), "2026-10-21T23:00:00+08:00")
        self.assertIsNone(error)
        self.assertEqual(codes, {"020893"})

    def test_missing_or_old_trade_evidence_blocks_actions(self):
        codes, error = _satellite_purchase_evidence({}, date(2026, 10, 22), "2026-10-21T23:00:00+08:00")
        self.assertEqual(codes, set())
        self.assertIn("流水", error)
        codes, error = _satellite_purchase_evidence({}, date(2026, 10, 22), "2026-10-17T23:00:00+08:00")
        self.assertEqual(codes, set())
        self.assertIn("过期", error)

    def test_kernel_evaluates_real_workspace_and_deduplicates_themes(self):
        root = Path(__file__).resolve().parents[1]
        summary = evaluate_daily_kernel_6211(root, persist=False)
        self.assertEqual(summary["kernel_version"], "cashflow_6211@2.3.1")
        self.assertIn("account", summary)
        self.assertIn("dca_schedule", summary)
        self.assertIn("sleeves", summary)
        self.assertIn("instructions", summary)
        self.assertIn("markdown_brief", summary)
        # Verify same-theme deduplication on selected candidates
        themes = [c["theme_key"] for c in summary["stage2_selected_candidates"]]
        self.assertEqual(len(themes), len(set(themes)))
        self.assertLessEqual(len(summary["stage2_selected_candidates"]), 2)
        card = build_kernel_feishu_card(summary)
        self.assertEqual(card["schema"], "2.0")

    def test_stale_snapshot_cannot_emit_active_instructions(self):
        root = Path(__file__).resolve().parents[1]
        from invest_agent.web.read_model import Dashboard
        latest = Dashboard(root).portfolios()[0]
        stale_day = date.fromisoformat(latest["as_of"][:10]) + timedelta(days=5)
        summary = evaluate_daily_kernel_6211(
            root, now=datetime.combine(stale_day, datetime.min.time(), ZoneInfo("Asia/Shanghai")),
            persist=False,
        )
        self.assertEqual(summary["instructions"], [])
        self.assertTrue(any(w["code"] == "trade_evidence_unavailable" for w in summary["warnings"]))

    def test_dynamic_rebound_gate_alignment_with_backtest(self):
        root = Path(__file__).resolve().parents[1]
        summary = evaluate_daily_kernel_6211(root, persist=False)
        mr = summary["market_regime"]
        # Under current local market data (ERP=6.15%), dynamic rebound gate must be 2.0%
        self.assertGreaterEqual(mr["csi300_erp_pct"], 5.80)
        self.assertEqual(mr["effective_satellite_rebound_min_pct"], 2.0)
        self.assertEqual(mr["backtest_dynamic_rebound_min_pct"], 2.0)
        # Warning rebound_gate_mismatch must be completely resolved
        self.assertFalse(any(w.get("code") == "rebound_gate_mismatch" for w in summary["warnings"]))
        # Research scores and trade advice are enabled under the unlocked runtime policy.
        self.assertTrue(summary['satellite_scoring']['enabled'])
        self.assertTrue(summary['satellite_scoring']['trade_advice_allowed'])
        self.assertEqual(summary['satellite_scoring']['pool_size'],19)
        self.assertEqual(summary['satellite_scoring']['scored_count'],19)
        self.assertEqual(len(summary['top5_watchlist']),5)
        self.assertTrue(all(r['score'] is not None for r in summary['top5_watchlist']))
        # Verify v2.3.0 ERP-coupled dynamic non-core parameters (ERP >= 5.80% -> 20% total cap, 9% single cap)
        ms = summary["monthly_state"]
        self.assertEqual(ms["sat_total_cap_pct"], 20.0)
        self.assertEqual(ms["sat_single_cap_pct"], 9.0)
        self.assertEqual(mr["bond_floor_weight_pct"], 10.0)
        self.assertEqual(mr["v23_dynamic_non_core_regime"]["erp_regime"], "high_odds_equity_cheap")
        # Under the 2026-10-23 snapshot, both October slots (016665 and 020893) have been used (2/2)
        self.assertEqual(ms["sat_buys_used"], 2)
        self.assertEqual(sorted(ms["sat_triggered_codes"]), ["016665", "020893"])
        self.assertEqual(summary["stage2_selected_candidates"], [])

    def test_new_C_share_monthly_purchase_evidence_is_not_lost(self):
        tr={'status':'connected','month':'2026-10','source':'thsfund_trade_list_read_only',
            'by_fund':[{'fund_code':'020894','buy_cny':'500'}], 'recent_orders':[]}
        bought,error=_satellite_purchase_evidence(tr,date(2026,10,23),'2026-10-22T23:00:00+08:00',
                                                 {'020894':'robotics_cni'})
        self.assertIsNone(error)
        self.assertEqual(bought,{'020894'})


if __name__ == "__main__":
    unittest.main()
