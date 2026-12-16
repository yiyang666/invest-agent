import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from invest_agent.decision.kernel_6211 import (
    _collect_pending_and_active_satellites,
    _evaluate_satellite_exit,
    _estimate_matured_bond_cny,
    _month_end_sweep_status,
    _satellite_purchase_evidence,
    evaluate_daily_kernel_6211,
)


class Kernel6211Tests(unittest.TestCase):
    def test_new_month_distinguishes_held_funded_proposals_and_unfunded_candidates(self):
        from copy import deepcopy
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        from invest_agent.web.core_dca_service import CoreDcaService
        root = Path(__file__).resolve().parents[1]
        satellite_data = Dashboard(root).satellite_industries()
        order = {'022184': 80.0, '017654': 75.0, '014002': 70.0}
        for route in satellite_data['candidate_routes']:
            code = route['fund_code']
            route['signal'] = {**route.get('signal', {}), 'status': 'ready',
                               'stage': 'stage2_entry_confirmed' if code in order else 'neutral',
                               'odds_score': order.get(code, 0), 'anti_zombie_pass': True,
                               'above_ma20': True}
            route['advisory_signal_allowed'] = True
            route['channel_verification'] = {
                'maximum_single_purchase_cny': 10000,
                'observed_remaining_daily_capacity_cny': 250,
                'current': True,
            }
        cases = [
            (0, None, False), (912.42, None, False), (1412.32, None, False),
            (2200, None, False), (2200, 'fixture refresh failed', False), (2200, None, True),
        ]
        for cash, refresh_error, block_final in cases:
            with self.subTest(cash=cash, refresh_error=refresh_error, block_final=block_final):
                identity_calls = {}

                def check_identity(code, name):
                    identity_calls[code] = identity_calls.get(code, 0) + 1
                    if block_final and code == '022184' and identity_calls[code] > 1:
                        return {'status': 'blocked', 'reason': 'fixture final gate'}
                    return {'status': 'verified'}

                snapshot = {'as_of': '2026-11-02T08:29:00+08:00', 'quality_status': 'pass',
                    'cash': str(cash), 'total_fund_value': '9000',
                    'positions': [{'fund_code': c, 'market_value': str(v)}
                                  for c, v in [('110020', 8000), ('020893', 500), ('016665', 500)]],
                    'trade_reconciliation': {'month': '2026-11', 'source': 'thsfund_trade_list_read_only',
                                             'by_fund': [], 'recent_orders': []}}
                with (
                    patch.object(Dashboard, 'portfolios', return_value=[snapshot]),
                    patch.object(Dashboard, 'satellite_industries', return_value=deepcopy(satellite_data)),
                    patch.object(CoreDcaService, 'current', return_value={'plans': [], 'locked': True}),
                    patch('invest_agent.decision.kernel_6211.FundIdentityRegistry.check',
                          side_effect=check_identity),
                ):
                    summary = evaluate_daily_kernel_6211(root, persist=False,
                        now=datetime(2026, 11, 2, 8, 30, tzinfo=ZoneInfo('Asia/Shanghai')),
                        require_current_account_snapshot=True, account_refresh_error=refresh_error)
                state = summary['monthly_state']
                self.assertEqual(state['sat_buys_used'], 0)
                self.assertEqual(state['active_sat_positions_count'], 2)
                self.assertEqual(state['active_sat_codes'], ['016665', '020893'])
                reasons = [r['filter_reason'] for r in summary['stage2_eliminated_candidates']]
                if block_final:
                    self.assertEqual(summary['instructions'], [])
                    self.assertEqual(state['proposed_new_sat_codes'], [])
                    self.assertEqual(summary['account']['total_recommended_buys_cny'], 0)
                    self.assertEqual(summary['account']['post_trade_wallet_cash_cny'], cash)
                elif cash <= 1200 or refresh_error:
                    self.assertEqual(summary['stage2_selected_candidates'], [])
                    self.assertEqual(state['proposed_new_sat_codes'], [])
                    self.assertFalse(any('并发上限' in reason for reason in reasons))
                    self.assertFalse(any(i['action'] == 'buy' for i in summary['instructions']))
                else:
                    self.assertEqual(state['proposed_new_sat_codes'], ['022184'])
                    self.assertEqual(summary['account']['total_recommended_buys_cny'],
                                     min(250, round(cash - 1200, 2)))
                    self.assertTrue(any('今日已有资金支持的拟新增 1 只' in reason for reason in reasons))

    def test_exit_uses_only_verified_fifo_units_and_cost(self):
        market = dict(
            position_value_cny=1000, runup_60d_pct=20, current_rsi_13=60,
            current_nav=1.1422, ma20_nav=1.2, pullback_20d_pct=7,
            enable_ma20_trailing_lock_from_15pct=True,
            tier1_runup_min_pct=28, tier1_rsi_min=74, tier1_min_net_gain_pct=12,
            tier1_max_fee_rate=0.0005, tier2_runup_min_pct=35, tier2_rsi_min=78,
            tier2_min_net_gain_pct=18, tier2_max_fee_rate=0.005,
        )
        today = date(2026, 12, 8)
        old = dict(units="437.41", holding_days="48", rate_fraction="0")
        new = dict(units="437.75", holding_days="2", rate_fraction="0.015")
        preview = dict(nav="1.1422", nav_date="20261207", minimum_remaining_units="1",
                       minimum_redemption_units="1", maximum_redemption_units="999999")
        for lots, total, expected in (
            ([old], "437.41", "437.41"),
            ([new, old], "875.16", "437.41"),
            ([new, {**old, "units": "20"}], "457.75", "20"),
            ([new], "437.75", None),
        ):
            with self.subTest(total=total):
                position = dict(shares=total, nav_date="2026-12-07")
                facts = dict(preview, confirmed_available_units=total, holding_lots=lots)
                signal, estimate, reason = _evaluate_satellite_exit(position, facts, today, market=market, signal_nav_date="2026-12-07")
                self.assertTrue(signal["should_redeem"])
                if expected is None:
                    self.assertTrue(reason)
                    self.assertFalse(estimate)
                else:
                    self.assertIsNone(reason)
                    self.assertEqual(float(estimate["units"]), float(expected))
                    self.assertEqual(float(estimate["fee_cny"]), 0)
        position = dict(shares="875.16", nav_date="2026-12-07")
        facts = dict(preview, confirmed_available_units="875.16", holding_lots=[old, new])
        harvest = dict(market, runup_60d_pct=40, current_rsi_13=85, ma20_nav=1.0)
        signal, estimate, reason = _evaluate_satellite_exit(position, facts, today, market=harvest, signal_nav_date="2026-12-07")
        self.assertFalse(estimate)
        self.assertIn("批次成本", reason)
        facts["holding_lots"] = [{**old, "unit_cost": "0.8"}, new]
        signal, estimate, reason = _evaluate_satellite_exit(position, facts, today, market=harvest, signal_nav_date="2026-12-07")
        self.assertTrue(signal["should_redeem"])
        self.assertEqual(float(estimate["units"]), 437.41)
        self.assertIsNone(reason)
        signal, estimate, reason = _evaluate_satellite_exit(position, {}, today, market=market, signal_nav_date="2026-12-07")
        self.assertTrue(signal["should_redeem"])
        self.assertFalse(estimate)
        self.assertIn("缺少", reason)
        newer = dict(facts, nav="1.1926", nav_date="20261208")
        signal, estimate, reason = _evaluate_satellite_exit(
            dict(position, nav_date=None), newer, today, market=market, signal_nav_date="2026-12-07",
        )
        self.assertFalse(signal["should_redeem"])
        self.assertFalse(estimate)
        self.assertIn("2026-12-08", reason)

    def test_older_order_without_id_cannot_override_current_trade_query(self):
        current_order = dict(fund_code="020893", trade_type="buy", amount_cny="500",
                             accept_date="2026-12-07", status="confirmed")
        current = dict(source="thsfund_trade_list_read_only", start_date="2026-12-01",
                       end_date="2026-12-09", by_fund=[], recent_orders=[current_order])
        prior = dict(recent_orders=[
            dict(current_order, status="pending_confirmation"),
            dict(current_order, fund_code="016665", accept_date="2026-11-30",
                 status="pending_confirmation"),
        ])
        pending, _ = _collect_pending_and_active_satellites(
            [{"trade_reconciliation": current}, {"trade_reconciliation": prior}],
            current, date(2026, 12, 9), {"020893": "robotics", "016665": "other"}, [],
        )
        self.assertEqual(pending, {"016665"})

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
        self.assertEqual(summary["kernel_version"], "cashflow_6211@2.3.4")
        self.assertIn("account", summary)
        self.assertIn("dca_schedule", summary)
        self.assertIn("sleeves", summary)
        self.assertIn("instructions", summary)
        self.assertIn("markdown_brief", summary)
        self.assertEqual(summary["monthly_state"]["max_concurrent_sat_positions"], 3)
        # Verify same-theme deduplication on selected candidates
        themes = [c["theme_key"] for c in summary["stage2_selected_candidates"]]
        self.assertEqual(len(themes), len(set(themes)))
        self.assertLessEqual(len(summary["stage2_selected_candidates"]), 2)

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
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        root = Path(__file__).resolve().parents[1]
        snapshot = next(p for p in Dashboard(root).portfolios() if p["as_of"].startswith("2026-10-23"))
        satellite_data = Dashboard(root).satellite_industries()
        satellite_data["valuation_highlights"] = {"csi300_erp_pct": 6.15, "effective_rebound_min_pct": 2.0}
        with (
            patch.object(Dashboard, "portfolios", return_value=[snapshot]),
            patch.object(Dashboard, "satellite_industries", return_value=satellite_data),
        ):
            summary = evaluate_daily_kernel_6211(
                root, persist=False, now=datetime(2026, 10, 26, 8, 30, tzinfo=ZoneInfo("Asia/Shanghai")))
        mr = summary["market_regime"]
        self.assertEqual(mr["csi300_erp_pct"], 6.15)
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

    def test_underfunded_new_month_reports_shortfall_without_spending_expected_proceeds(self):
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        from invest_agent.web.core_dca_service import CoreDcaService
        root = Path(__file__).resolve().parents[1]
        for bond_value in (0, 1000):
            with self.subTest(bond_value=bond_value):
                snapshot = {
                    "as_of": "2026-11-01T23:00:00+08:00",
                    "cash": "318.04", "total_fund_value": str(bond_value),
                    "positions": ([{"fund_code": "006932", "market_value": str(bond_value),
                                   "fund_name": "平安0-3年政策性金融债A"}] if bond_value else []),
                    "trade_reconciliation": {"month": "2026-11", "source": "thsfund_trade_list_read_only",
                                             "by_fund": [], "recent_orders": []},
                }
                with (
                    patch.object(Dashboard, "portfolios", return_value=[snapshot]),
                    patch("invest_agent.decision.kernel_6211.FundIdentityRegistry.check",
                          return_value={"status": "verified"}),
                    patch.object(CoreDcaService, "current", return_value={
                        "plans": [{"fund_code": "110020", "cadence": "daily", "amount_cny": 100}],
                        "locked": True,
                    }),
                ):
                    summary = evaluate_daily_kernel_6211(
                        root, now=datetime(2026, 11, 2, 8, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
                        persist=False,
                    )
                account = summary["account"]
                self.assertGreater(account["reserved_for_remaining_dca_cny"], 318.04)
                self.assertEqual(account["total_recommended_buys_cny"], 0)
                self.assertEqual(account["post_trade_wallet_cash_cny"], 318.04)
                self.assertEqual(account["pending_topup_cny"], 0)
                self.assertTrue(any(w["code"] == "wallet_below_dca_reserve" for w in summary["warnings"]))
                self.assertFalse(any(i["action"] == "buy" for i in summary["instructions"]))
                if bond_value:
                    self.assertTrue(any(i["rule_id"] == "rule1_wallet_replenish" for i in summary["instructions"]))

    def test_new_C_share_monthly_purchase_evidence_is_not_lost(self):
        tr={'status':'connected','month':'2026-10','source':'thsfund_trade_list_read_only',
            'by_fund':[{'fund_code':'020894','buy_cny':'500'}], 'recent_orders':[]}
        bought,error=_satellite_purchase_evidence(tr,date(2026,10,23),'2026-10-22T23:00:00+08:00',
                                                 {'020894':'robotics_cni'})
        self.assertIsNone(error)
        self.assertEqual(bought,{'020894'})

    def test_fifo_matured_bond_only_subtracts_recent_30d_buys(self):
        portfolios = [
            {
                "as_of": "2026-10-26T23:00:00+08:00",
                "trade_reconciliation": {
                    "recent_orders": [
                        {"order_id": "ord-old", "fund_code": "006932", "trade_type": "buy",
                         "accept_date": "2026-09-10", "confirm_date": "2026-09-11", "amount_cny": 5000.0, "status": "已确认"},
                        {"order_id": "ord-new", "fund_code": "006932", "trade_type": "buy",
                         "accept_date": "2026-10-25", "confirm_date": "2026-10-26", "amount_cny": 600.0, "status": "已确认"},
                    ]
                },
            }
        ]
        matured = _estimate_matured_bond_cny("006932", 18000.0, portfolios, date(2026, 10, 26))
        self.assertEqual(matured, 17400.0)

    def test_month_end_sweep_idempotency_guard_detects_submitted_orders(self):
        tr = {
            "recent_orders": [
                {"order_id": "g1", "fund_code": "000216", "trade_type": "buy", "accept_date": "2026-10-25", "status": "待确认"},
                {"order_id": "b1", "fund_code": "006932", "trade_type": "buy", "accept_date": "2026-10-12", "status": "已确认"},
            ]
        }
        status = _month_end_sweep_status(tr, date(2026, 10, 26))
        self.assertTrue(status["gold_swept"])
        self.assertFalse(status["bond_swept"])

    def test_issue1_held_non_candidate_share_uses_own_nav_and_warns_when_missing(self):
        root = Path(__file__).resolve().parents[1]
        summary = evaluate_daily_kernel_6211(root, persist=False)
        tracked = {item["fund_code"]: item for item in summary["held_satellite_tracking"]}
        self.assertIn("020893", tracked)
        # 020893 is an A-share held position not in the 19 C-share candidate pool;
        # it must be evaluated using 020893's own NAV series, not 50.0 / 0.0 defaults.
        # Compare against an independent evaluation of the same local series instead of
        # hard-coding market levels, so the test does not drift with daily NAV updates.
        from unittest.mock import patch
        from invest_agent.strategies.cashflow_6211 import evaluate_satellite_fund_signal
        from invest_agent.web.read_model import Dashboard
        today = date.fromisoformat(summary["date"])
        own_points = [p for p in Dashboard(root).series("020893")
                      if str(p.get("nav_date") or "") <= today.isoformat()]
        self.assertGreaterEqual(len(own_points), 60)
        expected = evaluate_satellite_fund_signal(
            own_points, fund_code="020893", erp_pct=summary.get("erp_pct"),
            is_defensive=False, allow_bootstrap_anti_zombie=True, minimum_observations=60,
        )
        self.assertEqual(expected.get("status"), "ready")
        self.assertIsNotNone(tracked["020893"]["rsi_13"])
        self.assertIsNotNone(tracked["020893"]["runup_60d_pct"])
        self.assertAlmostEqual(tracked["020893"]["rsi_13"], round(float(expected["rsi_13"]), 2), places=1)
        self.assertAlmostEqual(tracked["020893"]["runup_60d_pct"],
                               round(float(expected["rebound_from_trough_pct"]), 2), places=1)

        # If a held satellite has missing/insufficient NAV history, kernel must emit a warning and not fake defaults.
        orig_series = Dashboard.series

        def completeness_series(self_dash, code):
            if code == "020893":
                return []
            return orig_series(self_dash, code)

        with patch.object(Dashboard, "series", completeness_series):
            degraded = evaluate_daily_kernel_6211(root, persist=False)
        self.assertTrue(any(w["code"] == "held_satellite_monitoring_degraded" for w in degraded["warnings"]))
        tracked_deg = {item["fund_code"]: item for item in degraded["held_satellite_tracking"]}
        self.assertIsNone(tracked_deg["020893"]["rsi_13"])

    def test_issue2_intraday_cash_conservation_never_double_spends_across_satellite_and_month_end_gold(self):
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        from invest_agent.web.core_dca_service import CoreDcaService
        root = Path(__file__).resolve().parents[1]
        fake_snap = {
            "as_of": "2026-10-25T23:00:00+08:00",
            "cash": "3000.00",
            "total_fund_value": "97000.00",
            "total_assets": "100000.00",
            "positions": [
                {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "market_value": "97000.00", "shares": "50000", "weight": "0.97"},
            ],
            "trade_reconciliation": {
                "status": "connected",
                "month": "2026-10",
                "source": "thsfund_trade_list_read_only",
                "by_fund": [],
                "recent_orders": [],
            },
        }
        orig_sat = Dashboard.satellite_industries

        def fake_sat(self_dash):
            data = orig_sat(self_dash)
            for r in data["candidate_routes"]:
                if r["fund_code"] == "007818":
                    r["advisory_signal_allowed"] = True
                    r["channel_verification"] = {"maximum_single_purchase_cny": 100000.0, "current": True, "status": "open"}
                    r["signal"] = {
                        **r.get("signal", {}),
                        "status": "ready",
                        "stage": "stage2_entry_confirmed",
                        "odds_score": 78.0,
                        "anti_zombie_pass": True,
                        "above_ma20": True,
                        "rsi_13": 32.0,
                        "min_rsi_60d": 22.0,
                        "dd_60d_pct": -18.5,
                        "rebound_from_trough_pct": 3.5,
                        "vol_200d_pct": 35.0,
                        "ret_200d_pct": 12.0,
                        "nav_date": "2026-10-24",
                    }
                else:
                    r["signal"] = {**r.get("signal", {}), "stage": "neutral"}
            data["defensive_signals"]["gold_000216"] = {"rsi_13": 55.0, "above_ma200": True}
            return data

        with (
            patch.object(Dashboard, "portfolios", return_value=[fake_snap]),
            patch.object(Dashboard, "satellite_industries", fake_sat),
            patch.object(CoreDcaService, "current", return_value={"plans": [], "locked": True}),
        ):
            summary = evaluate_daily_kernel_6211(
                root,
                now=datetime(2026, 10, 26, 8, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
                persist=False,
            )
        buy_insts = [i for i in summary["instructions"] if i["action"] == "buy"]
        total_buy = round(sum(i["recommended_amount_cny"] for i in buy_insts), 2)
        self.assertLessEqual(total_buy, 3000.0)
        # Satellite takes only the cash above the buffer, leaving no budget for gold.
        self.assertEqual(len(buy_insts), 1)
        self.assertEqual(buy_insts[0]["fund_code"], "007818")
        self.assertEqual(buy_insts[0]["recommended_amount_cny"], 1800.0)
        self.assertEqual(summary["account"]["remaining_discretionary_cash_cny"], 1200.0)

    def test_issue3_pending_confirmation_buy_occupies_concurrent_slot_and_theme(self):
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        from invest_agent.web.core_dca_service import CoreDcaService
        root = Path(__file__).resolve().parents[1]
        # 2 confirmed held satellites (007301, 020894) + 1 pending_confirmation buy (016665 in by_fund / recent_orders)
        fake_snap = {
            "as_of": "2026-10-25T23:00:00+08:00",
            "cash": "5000.00",
            "total_fund_value": "95000.00",
            "total_assets": "100000.00",
            "positions": [
                {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "market_value": "91000.00", "shares": "50000", "weight": "0.91"},
                {"fund_code": "007301", "fund_name": "国联安中证全指半导体产品与设备ETF联接C", "market_value": "2000.00", "shares": "1000", "weight": "0.02", "holding_income": "100.00"},
                {"fund_code": "020894", "fund_name": "天弘国证机器人产业ETF发起联接C", "market_value": "2000.00", "shares": "1000", "weight": "0.02", "holding_income": "100.00"},
            ],
            "trade_reconciliation": {
                "status": "connected",
                "month": "2026-10",
                "source": "thsfund_trade_list_read_only",
                "by_fund": [
                    {"fund_code": "016665", "buy_cny": "1500.00", "pending_cny": "1500.00", "sell_cny": "0.00", "latest_status": "pending_confirmation"},
                ],
                "recent_orders": [
                    {"accept_date": "2026-10-24", "fund_code": "016665", "trade_type": "buy", "amount_cny": "1500.00", "status": "pending_confirmation"},
                ],
            },
        }
        orig_sat = Dashboard.satellite_industries

        def fake_sat(self_dash):
            data = orig_sat(self_dash)
            for r in data["candidate_routes"]:
                if r["fund_code"] == "007818":
                    r["advisory_signal_allowed"] = True
                    r["channel_verification"] = {"maximum_single_purchase_cny": 100000.0, "current": True, "status": "open"}
                    r["signal"] = {
                        **r.get("signal", {}),
                        "status": "ready",
                        "stage": "stage2_entry_confirmed",
                        "odds_score": 79.0,
                        "anti_zombie_pass": True,
                        "above_ma20": True,
                        "rsi_13": 30.0,
                        "min_rsi_60d": 20.0,
                        "dd_60d_pct": -20.0,
                        "rebound_from_trough_pct": 3.2,
                        "vol_200d_pct": 36.0,
                        "ret_200d_pct": 10.0,
                        "nav_date": "2026-10-24",
                    }
                else:
                    r["signal"] = {**r.get("signal", {}), "stage": "neutral"}
            return data

        with (
            patch.object(Dashboard, "portfolios", return_value=[fake_snap]),
            patch.object(Dashboard, "satellite_industries", fake_sat),
            patch.object(CoreDcaService, "current", return_value={"plans": [], "locked": True}),
        ):
            summary = evaluate_daily_kernel_6211(
                root,
                now=datetime(2026, 10, 25, 8, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
                persist=False,
            )
        self.assertEqual(summary["monthly_state"]["active_sat_positions_count"], 3)
        self.assertEqual(summary["stage2_selected_candidates"], [])
        self.assertFalse(any(i["fund_code"] == "007818" for i in summary["instructions"]))

    def test_issue4_per_fund_allocation_respects_individual_single_cap_and_channel_cap(self):
        from unittest.mock import patch
        from invest_agent.web.read_model import Dashboard
        from invest_agent.web.core_dca_service import CoreDcaService
        root = Path(__file__).resolve().parents[1]
        # Total assets = 100,000, single cap (9%) = 9,000.
        # 007301 has ¥500 of single-fund room. The channel limits 007818 to ¥2,400.
        fake_snap = {
            "as_of": "2026-10-24T23:00:00+08:00",
            "cash": "6000.00",
            "total_fund_value": "94000.00",
            "total_assets": "100000.00",
            "positions": [
                {"fund_code": "110020", "fund_name": "易方达沪深300ETF联接A", "market_value": "85500.00", "shares": "50000", "weight": "0.855"},
                {"fund_code": "007301", "fund_name": "国联安中证全指半导体产品与设备ETF联接C", "market_value": "8500.00", "shares": "4000", "weight": "0.085", "holding_income": "400.00"},
            ],
            "trade_reconciliation": {
                "status": "connected",
                "month": "2026-10",
                "source": "thsfund_trade_list_read_only",
                "by_fund": [],
                "recent_orders": [],
            },
        }
        orig_sat = Dashboard.satellite_industries

        def fake_sat(self_dash):
            data = orig_sat(self_dash)
            data["valuation_highlights"] = {"csi300_erp_pct": 6.15, "effective_rebound_min_pct": 2.0}
            for r in data["candidate_routes"]:
                if r["fund_code"] in {"007301", "007818"}:
                    r["advisory_signal_allowed"] = True
                    r["channel_verification"] = {
                        "maximum_single_purchase_cny": 100000.0,
                        "observed_remaining_daily_capacity_cny": 2400.0 if r["fund_code"] == "007818" else 100000.0,
                        "current": True,
                        "status": "open",
                    }
                    r["signal"] = {
                        **r.get("signal", {}),
                        "status": "ready",
                        "stage": "stage2_entry_confirmed",
                        "odds_score": 76.0 if r["fund_code"] == "007301" else 75.0,
                        "anti_zombie_pass": True,
                        "above_ma20": True,
                        "rsi_13": 32.0,
                        "min_rsi_60d": 22.0,
                        "dd_60d_pct": -18.5,
                        "rebound_from_trough_pct": 3.5,
                        "vol_200d_pct": 35.0,
                        "ret_200d_pct": 12.0,
                        "nav_date": "2026-10-24",
                    }
                else:
                    r["signal"] = {**r.get("signal", {}), "stage": "neutral"}
            return data

        with (
            patch.object(Dashboard, "portfolios", return_value=[fake_snap]),
            patch.object(Dashboard, "satellite_industries", fake_sat),
            patch.object(CoreDcaService, "current", return_value={"plans": [], "locked": True}),
        ):
            summary = evaluate_daily_kernel_6211(
                root,
                now=datetime(2026, 10, 25, 8, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
                persist=False,
            )
        buys = {i["fund_code"]: i["recommended_amount_cny"] for i in summary["instructions"] if i["action"] == "buy"}
        self.assertEqual(buys.get("007301"), 500.0)
        self.assertEqual(buys.get("007818"), 2400.0)

    def test_issue5_exit_thresholds_match_v233_spec_and_require_real_net_gain(self):
        from invest_agent.strategies.cashflow_6211 import evaluate_satellite_position_lifecycle
        # 5A: Holding 10d, runup 30%, RSI 76 -> below v2.3.3 extreme threshold (35% / RSI 78 / net gain 18%)
        res_5a = evaluate_satellite_position_lifecycle(
            holding_days=10,
            position_value_cny=2000.0,
            runup_60d_pct=30.0,
            current_rsi_13=76.0,
            current_nav=1.30,
            ma20_nav=1.15,
            tier1_runup_min_pct=28.0,
            tier1_rsi_min=74.0,
            tier1_min_net_gain_pct=12.0,
            tier2_runup_min_pct=35.0,
            tier2_rsi_min=78.0,
            tier2_min_net_gain_pct=18.0,
            net_gain_pct=20.0,
            enable_ma20_trailing_lock_from_15pct=True,
            enable_unharvested_30d_breakdown_stop=True,
        )
        self.assertFalse(res_5a["should_redeem"])

        # 5B: Holding 45d, runup 30% from 60d trough & RSI 75, BUT account position is at a loss (-3.5% net gain)
        res_5b = evaluate_satellite_position_lifecycle(
            holding_days=45,
            position_value_cny=2000.0,
            runup_60d_pct=30.0,
            current_rsi_13=75.0,
            current_nav=1.30,
            ma20_nav=1.15,
            tier1_runup_min_pct=28.0,
            tier1_rsi_min=74.0,
            tier1_min_net_gain_pct=12.0,
            tier2_runup_min_pct=35.0,
            tier2_rsi_min=78.0,
            tier2_min_net_gain_pct=18.0,
            net_gain_pct=-3.5,
            enable_ma20_trailing_lock_from_15pct=True,
            enable_unharvested_30d_breakdown_stop=True,
        )
        self.assertFalse(res_5b["should_redeem"])
        self.assertEqual(res_5b["action"], "hold_insufficient_net_gain")


if __name__ == "__main__":
    unittest.main()
