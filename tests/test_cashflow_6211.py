from datetime import date, timedelta
from decimal import Decimal as D
import math
import unittest

from invest_agent.metrics.fund import NavPoint
from invest_agent.strategies.cashflow_6211 import (
    build_broker_core_allocation, evaluate_regime_gated_satellite_sizing,
    evaluate_satellite_fund_signal,
    evaluate_satellite_position_lifecycle, evaluate_satellite_profit_taking,
    evaluate_v23_dynamic_non_core_regime,
    satellite_rsi_targets, satellite_theme_group_v233, satellite_trough_recovery_targets,
)


class Cashflow6211Tests(unittest.TestCase):
    def plan(self, **overrides):
        weights = {'core': D('.6'), 'bond': D('.2'), 'gold': D('.1'), 'satellite': D('.1')}
        args = dict(planned_date=date(2026, 1, 1), pre_contribution_portfolio_value_cny=D(0),
                    monthly_contribution_cny=D(5000), current_position_values_cny={k: D(0) for k in weights},
                    prior_available_cash_cny=D(0), nondeployable_cash_cny=D(0),
                    effective_target_weights=weights, strategic_weights=weights,
                    core_sleeves=['core'], broker_core_amount_cny=D(3000), strategy_spec_sha256='a'*64)
        args.update(overrides)
        return build_broker_core_allocation(**args)

    def test_budget_is_split_between_exogenous_core_and_managed_pool(self):
        p = self.plan()
        amounts = {a.sleeve: a.allocated_cny for a in p.allocations}
        self.assertEqual(amounts, {'core': D(3000), 'bond': D(1000), 'gold': D(500), 'satellite': D(500)})
        self.assertEqual(p.unallocated_cash_cny, 0)

    def test_old_cash_does_not_expand_management_budget(self):
        p = self.plan(pre_contribution_portfolio_value_cny=D(5000), prior_available_cash_cny=D(2000),
                      current_position_values_cny={'core': D(3000), 'bond': D(0), 'gold': D(0), 'satellite': D(0)})
        amounts = {a.sleeve: a.allocated_cny for a in p.allocations}
        self.assertEqual(amounts, {'core': D(3000), 'bond': D(1000), 'gold': D(500), 'satellite': D(500)})
        self.assertEqual(p.unallocated_cash_cny, 2000)

    def test_pending_is_not_spendable_and_core_actual_may_vary(self):
        p = self.plan(pre_contribution_portfolio_value_cny=D(5000), prior_available_cash_cny=D(500),
                      nondeployable_cash_cny=D(1500), broker_core_amount_cny=D(3500),
                      current_position_values_cny={'core': D(3000), 'bond': D(0), 'gold': D(0), 'satellite': D(0)})
        a = {a.sleeve: a.allocated_cny for a in p.allocations}
        self.assertEqual(a['core'], 3500)
        self.assertEqual(sum(a.values()), 5000)
        self.assertEqual(p.unallocated_cash_cny, 500)

    def test_managed_pool_does_not_add_to_underweight_core(self):
        p = self.plan(pre_contribution_portfolio_value_cny=D(10000), prior_available_cash_cny=D(2000),
                      current_position_values_cny={'core': D(1000), 'bond': D(4000), 'gold': D(2000), 'satellite': D(1000)})
        self.assertEqual(next(a.allocated_cny for a in p.allocations if a.sleeve == 'core'), 3000)

    def test_inactive_satellite_budget_remains_wallet_cash(self):
        targets = {'core': D('.6'), 'bond': D('.2'), 'gold': D('.1'), 'satellite': D(0)}
        p = self.plan(pre_contribution_portfolio_value_cny=D(5000), prior_available_cash_cny=D(2000),
                      current_position_values_cny={'core': D(3000), 'bond': D(0), 'gold': D(0), 'satellite': D(0)},
                      effective_target_weights=targets)
        self.assertEqual(next(a.allocated_cny for a in p.allocations if a.sleeve == 'satellite'), 0)
        self.assertGreaterEqual(p.unallocated_cash_cny, 2000)

    def test_rejects_invalid_money_and_double_budgets(self):
        for overrides in ({'broker_core_amount_cny': D(5001)}, {'monthly_contribution_cny': D(6000)},
                          {'prior_available_cash_cny': D('NaN')}, {'pre_contribution_portfolio_value_cny': D(1)}):
            with self.assertRaises(ValueError):
                self.plan(**overrides)

    def test_zero_management_budget_never_uses_carry_cash(self):
        p = self.plan(monthly_contribution_cny=D(3000))
        self.assertEqual(sum(a.allocated_cny for a in p.allocations if a.sleeve != 'core'), 0)

    def points(self):
        # Long positive trend with a short pullback: low RSI above MA200.
        values = [1 + n*.01 for n in range(210)] + [3.09 - n*.005 for n in range(1, 15)]
        return [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(v)),
                         batch_id='fixture', content_sha256='a'*64,
                         visibility_status='historical_visibility_assumed') for n, v in enumerate(values)]

    def test_rsi_signal_uses_no_same_day_or_future_nav(self):
        points = self.points()
        review = points[-2].nav_date
        kwargs = dict(review_date=review, strategic_weights={'core': D('.9'), 'satellite': D('.1')})
        baseline = satellite_rsi_targets(**kwargs, satellite_series={'satellite': points})
        changed = list(points)
        changed[-2:] = [NavPoint(nav_date=p.nav_date, nav=D(1000), batch_id=p.batch_id,
                                content_sha256=p.content_sha256, visibility_status=p.visibility_status)
                        for p in points[-2:]]
        self.assertEqual(baseline, satellite_rsi_targets(**kwargs, satellite_series={'satellite': changed}))
        self.assertTrue(baseline['evaluations'][0]['eligible'])
        self.assertLess(date.fromisoformat(baseline['evaluations'][0]['effective_nav_date']), review)

    def test_missing_or_stale_signals_fail_closed(self):
        p = self.points()
        for series in (p[:10], p):
            result = satellite_rsi_targets(review_date=date(2026, 1, 1),
                                          strategic_weights={'core': D('.9'), 'satellite': D('.1')},
                                          satellite_series={'satellite': series})
            self.assertEqual(D(result['effective_target_weights']['satellite']), 0)

    def test_trough_recovery_triggers_on_rebound_from_oversold_trough(self):
        # 40 baseline + fall to 1.50 (-25% drawdown) + rebound to 1.56 (+4% rebound) + padding
        values = [2.0] * 40 + [2.0 - n * 0.02 for n in range(26)] + [1.50 + n * 0.012 for n in range(1, 6)] + [1.56] * 5
        series = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                           batch_id='fixture', content_sha256='b'*64,
                           visibility_status='historical_visibility_assumed') for n, v in enumerate(values)]
        review = series[-2].nav_date
        res = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights={'core': D('.9'), 'satellite': D('.1')},
            satellite_series={'satellite': series},
            trough_window_days=40,
            tranche_weight=D('.05'),
        )
        self.assertTrue(res['evaluations'][0]['eligible'])
        self.assertEqual(res['evaluations'][0]['reason'], 'trough_recovery_confirmed')
        self.assertEqual(D(res['effective_target_weights']['satellite']), D('.05'))

        # Future mutation does not leak back
        mutated = list(series)
        mutated[-2:] = [NavPoint(nav_date=p.nav_date, nav=D(999), batch_id=p.batch_id,
                                 content_sha256=p.content_sha256, visibility_status=p.visibility_status)
                        for p in series[-2:]]
        res_mut = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights={'core': D('.9'), 'satellite': D('.1')},
            satellite_series={'satellite': mutated},
            trough_window_days=40,
            tranche_weight=D('.05'),
        )
        self.assertEqual(res, res_mut)

    def test_trough_recovery_rejects_falling_knife_and_overchased_runup(self):
        # Monotonically falling: 30 baseline + peak 2.0 to 1.10 (current is at 1.10, rebound = 0)
        falling = [2.0] * 30 + [2.0 - n * 0.015 for n in range(60)]
        s_falling = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                              batch_id='fixture', content_sha256='c'*64,
                              visibility_status='historical_visibility_assumed') for n, v in enumerate(falling)]
        review_f = s_falling[-1].nav_date + timedelta(days=2)
        res_f = satellite_trough_recovery_targets(
            review_date=review_f,
            strategic_weights={'core': D('.9'), 'satellite': D('.1')},
            satellite_series={'satellite': s_falling},
            trough_window_days=40,
        )
        self.assertFalse(res_f['evaluations'][0]['eligible'])
        self.assertEqual(res_f['evaluations'][0]['reason'], 'rebound_insufficient_or_falling')
        self.assertEqual(D(res_f['effective_target_weights']['satellite']), 0)

        # Huge runup (> 25% rebound): 30 baseline + trough 1.0, rebounded to 1.30 (+30%)
        runup = [1.5] * 35 + [1.5 - n * 0.05 for n in range(11)] + [1.0 + n * 0.02 for n in range(1, 16)]
        s_runup = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                            batch_id='fixture', content_sha256='d'*64,
                            visibility_status='historical_visibility_assumed') for n, v in enumerate(runup)]
        review_r = s_runup[-1].nav_date + timedelta(days=2)
        res_r = satellite_trough_recovery_targets(
            review_date=review_r,
            strategic_weights={'core': D('.9'), 'satellite': D('.1')},
            satellite_series={'satellite': s_runup},
            trough_window_days=40,
        )
        self.assertFalse(res_r['evaluations'][0]['eligible'])
        self.assertEqual(res_r['evaluations'][0]['reason'], 'overbought_or_excessive_runup')
        self.assertEqual(D(res_r['effective_target_weights']['satellite']), 0)

    def test_bond_reservoir_parks_unused_satellite_weight_and_eliminates_cash_drag(self):
        falling = [2.0] * 30 + [2.0 - n * 0.015 for n in range(60)]
        s_falling = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                              batch_id='fixture', content_sha256='e'*64,
                              visibility_status='historical_visibility_assumed') for n, v in enumerate(falling)]
        review = s_falling[-1].nav_date + timedelta(days=2)
        strategic = {'core': D('.6'), 'bond': D('.2'), 'gold': D('.1'), 'satellite': D('.1')}
        res = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights=strategic,
            satellite_series={'satellite': s_falling},
            trough_window_days=40,
            released_weight_destination='bond',
        )
        eff = {k: D(v) for k, v in res['effective_target_weights'].items()}
        self.assertEqual(eff['satellite'], D(0))
        self.assertEqual(eff['bond'], D('.3'))
        self.assertEqual(sum(eff.values()), D('1.0'))

        # With waterfall allocation and zero satellite target, budget fills gold first then bond reservoir
        plan = self.plan(
            pre_contribution_portfolio_value_cny=D(5000),
            current_position_values_cny={'core': D(5000), 'bond': D(0), 'gold': D(0), 'satellite': D(0)},
            effective_target_weights=eff,
            allocation_priority='waterfall',
        )
        amounts = {a.sleeve: a.allocated_cny for a in plan.allocations}
        self.assertEqual(amounts['satellite'], D(0))
        self.assertEqual(amounts['gold'], D(1000))
        self.assertEqual(amounts['bond'], D(1000))
        self.assertEqual(plan.unallocated_cash_cny, D(0))

    def test_waterfall_priority_concentrates_budget_into_triggered_satellite(self):
        # Post value = 10000 + 5000 = 15000. Satellite target 10% = 1500.
        # Managed budget = 2000. Waterfall puts 1500 into satellite first, then 500 into gold!
        p = self.plan(
            pre_contribution_portfolio_value_cny=D(10000),
            current_position_values_cny={'core': D(10000), 'bond': D(0), 'gold': D(0), 'satellite': D(0)},
            allocation_priority='waterfall',
        )
        amounts = {a.sleeve: a.allocated_cny for a in p.allocations}
        self.assertEqual(amounts['core'], D(3000))
        self.assertEqual(amounts['satellite'], D(1500))
        self.assertEqual(amounts['gold'], D(500))
        self.assertEqual(amounts['bond'], D(0))

    def test_satellite_profit_taking_respects_90_day_fee_gate_and_overheating(self):
        locked = evaluate_satellite_profit_taking(holding_days=45, cumulative_return_pct=35.0, current_rsi_13=78.0)
        self.assertFalse(locked['should_harvest'])
        self.assertEqual(locked['action'], 'hold_within_fee_lock_period')

        ready = evaluate_satellite_profit_taking(holding_days=120, cumulative_return_pct=26.5, current_rsi_13=74.2)
        self.assertTrue(ready['should_harvest'])
        self.assertEqual(ready['action'], 'harvest_half_to_bond_reservoir')
        self.assertEqual(ready['recommended_redeem_fraction'], '0.50')
        self.assertEqual(ready['destination_fund_code'], '006932')

    def test_stepwise_optimizations_odds_ranking_erp_gold_and_trailing_lock(self):
        # Single triggered satellite sleeve with small static weight (0.0333) gets boosted up to tranche_weight (0.06)
        # when conviction_ranking=True, funded out of the bond reservoir.
        vals = [1.5] * 35 + [1.5 - n * 0.04 for n in range(1, 11)] + [1.10, 1.12, 1.14, 1.15, 1.16]
        s_rec = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                          batch_id='fixture', content_sha256='f'*64,
                          visibility_status='historical_visibility_assumed') for n, v in enumerate(vals)]
        review = s_rec[-1].nav_date + timedelta(days=2)
        strategic = {'core': D('.6'), 'bond': D('.2'), 'gold': D('.1'), 'sat_a': D('.05'), 'sat_b': D('.05')}
        falling = [2.0] * 30 + [2.0 - n * 0.015 for n in range(25)]
        s_fall = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                           batch_id='fixture', content_sha256='e'*64,
                           visibility_status='historical_visibility_assumed') for n, v in enumerate(falling)]
        res = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights=strategic,
            satellite_series={'sat_a': s_rec, 'sat_b': s_fall},
            trough_window_days=35,
            tranche_weight=D('0.08'),
            max_satellite_weight=D('0.10'),
            released_weight_destination='bond',
            conviction_ranking=True,
            top_k_satellites=1,
            enable_erp_gate=True,
            erp_pct=6.15,
        )
        eff = {k: D(v) for k, v in res['effective_target_weights'].items()}
        self.assertEqual(res['erp_regime'], 'high_odds_equity_cheap')
        self.assertEqual(eff['sat_a'], D('0.0800'))
        self.assertEqual(eff['sat_b'], D('0'))
        self.assertEqual(eff['bond'], D('0.2200'))
        self.assertEqual(sum(eff.values()), D('1.0000'))

    def test_dynamic_gold_5_to_10_and_satellite_15_band(self):
        vals = [1.5] * 35 + [1.5 - n * 0.04 for n in range(1, 11)] + [1.10, 1.12, 1.14, 1.15, 1.16]
        s_rec = [NavPoint(nav_date=date(2025, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                          batch_id='fixture', content_sha256='f'*64,
                          visibility_status='historical_visibility_assumed') for n, v in enumerate(vals)]
        g_vals = [1.0 + n * 0.002 for n in range(210)] + [1.42 - n * 0.003 for n in range(1, 15)]
        g_series = [NavPoint(nav_date=date(2024, 6, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                             batch_id='fixture', content_sha256='g'*64,
                             visibility_status='historical_visibility_assumed') for n, v in enumerate(g_vals)]
        review = s_rec[-1].nav_date + timedelta(days=2)
        strategic = {'core': D('.60'), 'bond': D('.20'), 'gold': D('.05'), 'sat_a': D('.075'), 'sat_b': D('.075')}
        res = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights=strategic,
            satellite_series={'sat_a': s_rec, 'sat_b': s_rec},
            gold_series=g_series,
            trough_window_days=35,
            tranche_weight=D('0.075'),
            max_satellite_weight=D('0.15'),
            released_weight_destination='bond',
            conviction_ranking=True,
            top_k_satellites=2,
            enable_erp_gate=True,
            erp_pct=6.15,
            enable_gold_regime=True,
            gold_min_weight=D('0.05'),
            gold_max_weight=D('0.10'),
        )
        eff = {k: D(v) for k, v in res['effective_target_weights'].items()}
        self.assertEqual(eff['sat_a'] + eff['sat_b'], D('0.1500'))
        self.assertEqual(res['gold_regime'], 'satellite_priority_yield')
        self.assertEqual(eff['gold'], D('0.0500'))
        self.assertEqual(eff['bond'], D('0.2000'))
        self.assertEqual(sum(eff.values()), D('1.0000'))

    def test_v2_anti_zombie_gate_and_same_theme_deduplication(self):
        # Low-vol slow-bleed fund vs high-vol elastic rebound fund + duplicate theme fund
        low_vol_vals = [1.2 - n * 0.0005 for n in range(180)] + [1.11 - n * 0.008 for n in range(25)] + [0.91, 0.92, 0.93, 0.94, 0.945]
        s_zombie = [NavPoint(nav_date=date(2024, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                             batch_id='fixture', content_sha256='z'*64,
                             visibility_status='historical_visibility_assumed') for n, v in enumerate(low_vol_vals)]

        high_vol_vals = [1.0 + (0.03 if n % 2 == 0 else -0.025) for n in range(180)]
        cur = 1.40
        for n in range(180):
            cur = cur * (1.028 if n % 2 == 0 else 0.974)
            high_vol_vals[n] = cur
        # Add 60d trough and rebound
        trough_seq = [cur * (1.0 - n * 0.012) for n in range(1, 21)]
        low_pt = trough_seq[-1]
        reb_seq = [low_pt * 1.01, low_pt * 1.025, low_pt * 1.045, low_pt * 1.055, low_pt * 1.06]
        full_elastic = high_vol_vals + trough_seq + reb_seq
        s_elastic_1 = [NavPoint(nav_date=date(2024, 1, 1) + timedelta(days=n), nav=D(str(round(v, 4))),
                                batch_id='fixture', content_sha256='h'*64,
                                visibility_status='historical_visibility_assumed') for n, v in enumerate(full_elastic)]
        s_elastic_2 = [NavPoint(nav_date=date(2024, 1, 1) + timedelta(days=n), nav=D(str(round(v * 0.99, 4))),
                                batch_id='fixture', content_sha256='i'*64,
                                visibility_status='historical_visibility_assumed') for n, v in enumerate(full_elastic)]

        review = s_elastic_1[-1].nav_date + timedelta(days=2)
        strategic = {
            'core': D('.60'), 'bond': D('.20'), 'gold': D('.05'),
            'sat_zombie': D('.05'), 'sat_robo_1': D('.05'), 'sat_robo_2': D('.05'),
        }
        res = satellite_trough_recovery_targets(
            review_date=review,
            strategic_weights=strategic,
            satellite_series={'sat_zombie': s_zombie, 'sat_robo_1': s_elastic_1, 'sat_robo_2': s_elastic_2},
            trough_window_days=35,
            tranche_weight=D('0.075'),
            max_satellite_weight=D('0.15'),
            released_weight_destination='bond',
            conviction_ranking=True,
            top_k_satellites=2,
            min_annualized_volatility=0.28,
            min_200d_return=-0.15,
            theme_by_sleeve={'sat_zombie': 'consumption', 'sat_robo_1': 'robotics', 'sat_robo_2': 'robotics'},
            deduplicate_themes=True,
        )
        eval_by_sleeve = {e['sleeve']: e for e in res['evaluations']}
        self.assertFalse(eval_by_sleeve['sat_zombie']['eligible'])
        self.assertEqual(eval_by_sleeve['sat_zombie']['reason'], 'anti_zombie_gate_blocked')
        self.assertTrue(eval_by_sleeve['sat_robo_1']['eligible'])
        self.assertTrue(eval_by_sleeve['sat_robo_2']['eligible'])
        eff = {k: D(v) for k, v in res['effective_target_weights'].items()}
        # Deduplication ensures only 1 robotics fund gets allocated!
        robo_nonzero = [s for s in ('sat_robo_1', 'sat_robo_2') if eff[s] > D('0')]
        self.assertEqual(len(robo_nonzero), 1)
        self.assertEqual(eff['sat_zombie'], D('0'))
        self.assertEqual(eff[robo_nonzero[0]], D('0.0750'))

    def test_v2_1_three_in_one_satellite_lifecycle_exits(self):
        # 1) Tail cleanup (< 150 CNY remaining after 50% harvest -> 100% full redeem)
        tail = evaluate_satellite_position_lifecycle(
            holding_days=45,
            position_value_cny=240.0,
            runup_60d_pct=21.5,
            current_rsi_13=72.0,
            current_nav=1.25,
            ma20_nav=1.18,
        )
        self.assertTrue(tail['should_redeem'])
        self.assertEqual(tail['action'], 'tail_cleanup_full_redeem')
        self.assertEqual(tail['recommended_redeem_fraction'], '1.00')

        # 2) Post-harvest MA20 breakdown exit
        ma20_exit = evaluate_satellite_position_lifecycle(
            holding_days=60,
            position_value_cny=850.0,
            runup_60d_pct=9.0,
            current_rsi_13=46.0,
            current_nav=1.12,
            ma20_nav=1.18,
            pullback_20d_pct=6.2,
            has_harvested_before=True,
        )
        self.assertTrue(ma20_exit['should_redeem'])
        self.assertEqual(ma20_exit['action'], 'post_harvest_ma20_breakdown_exit')
        self.assertEqual(ma20_exit['recommended_redeem_fraction'], '1.00')

        # 3) Month-end zombie regime invalidation exit
        zombie_exit = evaluate_satellite_position_lifecycle(
            holding_days=50,
            position_value_cny=900.0,
            runup_60d_pct=2.0,
            current_rsi_13=42.0,
            current_nav=0.88,
            ma20_nav=0.93,
            vol_200d=0.245,
            ret_200d=-0.18,
            is_month_end_review=True,
        )
        self.assertTrue(zombie_exit['should_redeem'])
        self.assertEqual(zombie_exit['action'], 'zombie_regime_invalidation_exit')
        self.assertEqual(zombie_exit['recommended_redeem_fraction'], '1.00')

    def test_v2_2_regime_gated_satellite_sizing_for_100k_plus_portfolios(self):
        # Below 100k CNY -> always keeps base 1,000 CNY and 1,200 CNY buffer
        low_asset = evaluate_regime_gated_satellite_sizing(
            portfolio_value_cny=65000.0,
            sniper_score=68.0,
            erp_pct=6.10,
            bond_weight_pct=30.0,
        )
        self.assertFalse(low_asset['scaling_active'])
        self.assertEqual(low_asset['recommended_tranche_cny'], 1000.0)
        self.assertEqual(low_asset['recommended_wallet_buffer_cny'], 1200.0)

        # Above 100k CNY + High ERP & High Conviction -> scales up to 1.75% of portfolio (2,625 CNY)
        high_erp = evaluate_regime_gated_satellite_sizing(
            portfolio_value_cny=150000.0,
            sniper_score=58.5,
            erp_pct=5.80,
            bond_weight_pct=22.0,
        )
        self.assertTrue(high_erp['scaling_active'])
        self.assertEqual(high_erp['reason'], 'high_erp_conviction_gate')
        self.assertEqual(high_erp['recommended_tranche_cny'], 2625.0)
        self.assertEqual(high_erp['recommended_wallet_buffer_cny'], 1500.0)

        # Above 100k CNY but Neutral/Low ERP & Moderate Score -> stays conservative at 1,000 CNY
        neutral = evaluate_regime_gated_satellite_sizing(
            portfolio_value_cny=160000.0,
            sniper_score=52.0,
            erp_pct=5.40,
            bond_weight_pct=22.0,
        )
        self.assertFalse(neutral['scaling_active'])
        self.assertEqual(neutral['recommended_tranche_cny'], 1000.0)
        self.assertEqual(neutral['recommended_wallet_buffer_cny'], 1600.0)

    def test_evaluate_satellite_fund_signal_erp_boundaries_and_rebound_thresholds(self):
        # Build an elastic volatile base fixture of 180 days (vol >= 28%) + 25-day drop (-20%) + 10-day rebound
        cur = 1.0
        base_navs = []
        for n in range(180):
            cur = cur * (1.028 if n % 2 == 0 else 0.974)
            base_navs.append(cur)
        peak = base_navs[-1]
        drop_navs = [peak * (1.0 - n * 0.008) for n in range(1, 26)]
        trough = drop_navs[-1]

        def make_series(rebound_ratio: float):
            # Rebound sequence ending exactly at trough * (1.0 + rebound_ratio)
            reb_navs = [trough * (1.0 + rebound_ratio * (k / 10.0)) for k in range(1, 11)]
            full = base_navs + drop_navs + reb_navs
            return [
                NavPoint(
                    nav_date=date(2025, 1, 1) + timedelta(days=i),
                    nav=D(str(round(v, 4))),
                    batch_id="test",
                    content_sha256="0" * 64,
                    visibility_status="historical_visibility_assumed",
                )
                for i, v in enumerate(full)
            ]

        # 1) ERP >= 5.80% -> minimum rebound is 2.0%
        for erp in (5.80, 6.15, 7.50):
            res_pass = evaluate_satellite_fund_signal(make_series(0.021), erp_pct=erp)
            self.assertEqual(res_pass["effective_rebound_min_pct"], 2.0)
            self.assertEqual(res_pass["erp_regime"], "high_odds_equity_cheap")
            self.assertTrue(res_pass["is_rebound"])
            self.assertEqual(res_pass["stage"], "stage2_entry_confirmed")

            res_fail = evaluate_satellite_fund_signal(make_series(0.019), erp_pct=erp)
            self.assertEqual(res_fail["effective_rebound_min_pct"], 2.0)
            self.assertFalse(res_fail["is_rebound"])
            self.assertEqual(res_fail["stage"], "stage1_trough_watch")

        # 2) ERP <= 5.25% -> minimum rebound is 4.0%
        for erp in (5.25, 5.00, 4.50):
            res_pass = evaluate_satellite_fund_signal(make_series(0.041), erp_pct=erp)
            self.assertEqual(res_pass["effective_rebound_min_pct"], 4.0)
            self.assertEqual(res_pass["erp_regime"], "low_odds_equity_expensive")
            self.assertTrue(res_pass["is_rebound"])
            self.assertEqual(res_pass["stage"], "stage2_entry_confirmed")

            res_fail = evaluate_satellite_fund_signal(make_series(0.038), erp_pct=erp)
            self.assertEqual(res_fail["effective_rebound_min_pct"], 4.0)
            self.assertFalse(res_fail["is_rebound"])
            self.assertEqual(res_fail["stage"], "stage1_trough_watch")

        # 3) Neutral ERP (5.25% < ERP < 5.80%) -> minimum rebound is 3.0%
        for erp in (5.26, 5.50, 5.79):
            res_pass = evaluate_satellite_fund_signal(make_series(0.031), erp_pct=erp)
            self.assertEqual(res_pass["effective_rebound_min_pct"], 3.0)
            self.assertEqual(res_pass["erp_regime"], "neutral")
            self.assertTrue(res_pass["is_rebound"])
            self.assertEqual(res_pass["stage"], "stage2_entry_confirmed")

            res_fail = evaluate_satellite_fund_signal(make_series(0.029), erp_pct=erp)
            self.assertEqual(res_fail["effective_rebound_min_pct"], 3.0)
            self.assertFalse(res_fail["is_rebound"])
            self.assertEqual(res_fail["stage"], "stage1_trough_watch")

        # 4) Missing ERP (None) -> minimum rebound defaults to 3.0%
        res_none_pass = evaluate_satellite_fund_signal(make_series(0.031), erp_pct=None)
        self.assertEqual(res_none_pass["effective_rebound_min_pct"], 3.0)
        self.assertEqual(res_none_pass["erp_regime"], "neutral")
        self.assertTrue(res_none_pass["is_rebound"])
        self.assertEqual(res_none_pass["stage"], "stage2_entry_confirmed")

        res_none_fail = evaluate_satellite_fund_signal(make_series(0.029), erp_pct=None)
        self.assertEqual(res_none_fail["effective_rebound_min_pct"], 3.0)
        self.assertFalse(res_none_fail["is_rebound"])
        self.assertEqual(res_none_fail["stage"], "stage1_trough_watch")

    def test_satellite_fund_signal_trough_before_peak_path_and_backtest_consistency(self):
        """Verify that when trough precedes peak in the 60-day window, rebound is calculated

        from the true window minimum rather than post-peak, strictly enforcing overchased protection.
        """
        # Create a 200-day series where the last 60 days has:
        # Day 0..9: 1.00 dropping to 0.80 (absolute window minimum / trough)
        # Day 10..39: rally up to 1.30 (peak)
        # Day 40..59: slight pullback to 1.25 (current price)
        history_prefix = [1.00 + 0.05 * math.sin(i / 10.0) for i in range(140)]
        window_navs = []
        for i in range(10):
            window_navs.append(1.00 - (0.20 / 9.0) * i)  # 1.00 -> 0.80
        for i in range(1, 31):
            window_navs.append(0.80 + (0.50 / 30.0) * i)  # 0.80 -> 1.30
        for i in range(1, 21):
            window_navs.append(1.30 - (0.05 / 20.0) * i)  # 1.30 -> 1.25

        all_navs = history_prefix + window_navs
        series = [
            NavPoint(
                nav_date=date(2025, 1, 1) + timedelta(days=i),
                nav=D(str(round(v, 4))),
                batch_id="test",
                content_sha256="0" * 64,
                visibility_status="historical_visibility_assumed",
            )
            for i, v in enumerate(all_navs)
        ]

        res = evaluate_satellite_fund_signal(series, erp_pct=6.0)

        # 1. Rebound from trough should be (1.25 - 0.80) / 0.80 = 56.25%, NOT (1.25 - 1.25) / 1.25 = 0%
        self.assertAlmostEqual(res["rebound_from_trough_pct"], 56.2, delta=0.5)

        # 2. The 1.30 peak occurs AFTER the 0.80 trough. It cannot be used
        # retroactively to create a 38.5% drawdown. The chronological maximum
        # is the earlier 1.00 -> 0.80 decline: 20%, as in the new research ledger.
        self.assertAlmostEqual(abs(res["dd_60d_pct"]), 20.0, delta=0.05)

        # 3. Trailing profit lock must be True and not_overchased must be False
        self.assertTrue(res["trailing_profit_lock"])
        self.assertFalse(res["not_overchased"])

        # 4. Must NOT confirm Stage 2 entry (blocks late-stage chasing)
        self.assertNotEqual(res["stage"], "stage2_entry_confirmed")

    def test_v2_3_right_side_protection_ma20_trailing_and_dynamic_coupled_regime(self):
        # 1) Module 2: MA20 trailing profit lock (+15% runup + below MA20 & pullback >= 4.5%)
        ma20_trail = evaluate_satellite_position_lifecycle(
            holding_days=42,
            position_value_cny=1400.0,
            runup_60d_pct=18.2,
            current_rsi_13=51.0,
            current_nav=1.18,
            ma20_nav=1.23,
            pullback_20d_pct=5.2,
            tier1_runup_min_pct=28.0,
            tier1_rsi_min=74.0,
            enable_ma20_trailing_lock_from_15pct=True,
            enable_unharvested_30d_breakdown_stop=True,
        )
        self.assertTrue(ma20_trail["should_redeem"])
        self.assertEqual(ma20_trail["action"], "ma20_trailing_profit_lock_exit")
        self.assertEqual(ma20_trail["recommended_redeem_fraction"], "1.00")

        # 2) Module 2: Unharvested >= 30d breakdown stop (ret_200d < 0 & below MA20 & pullback >= 8.0%)
        stop_30d = evaluate_satellite_position_lifecycle(
            holding_days=34,
            position_value_cny=1100.0,
            runup_60d_pct=4.5,
            current_rsi_13=41.0,
            current_nav=0.92,
            ma20_nav=0.98,
            pullback_20d_pct=8.6,
            ret_200d=-0.06,
            tier1_runup_min_pct=28.0,
            tier1_rsi_min=74.0,
            enable_ma20_trailing_lock_from_15pct=True,
            enable_unharvested_30d_breakdown_stop=True,
        )
        self.assertTrue(stop_30d["should_redeem"])
        self.assertEqual(stop_30d["action"], "unharvested_30d_ma20_breakdown_stop")

        # 3) Module 3 + 4: ERP-coupled dynamic non-core regime + Stage-1 proactive ammo preload (v2.3.3 Focused 2800/2000/1500 & v2.3.2 2200/1600/1200)
        reg_cheap = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=6.15,
            gold_rsi_13=55.0,
            gold_above_ma200=False,
            current_satellite_value_cny=3500.0,
            current_bond_value_cny=18000.0,
            matured_free_bond_cny=18000.0,
            discretionary_wallet_cny=1300.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=3,
            month_sat_buys_used=0,
            sniper_score=74.0,
            channel_daily_cap_cny=2800.0,
            active_satellite_positions_count=2,
            max_concurrent_satellite_positions=3,
        )
        self.assertEqual(reg_cheap["erp_regime"], "high_odds_equity_cheap")
        self.assertEqual(reg_cheap["sat_total_cap_pct"], 20.0)
        self.assertEqual(reg_cheap["sat_single_cap_pct"], 9.0)
        self.assertEqual(reg_cheap["target_gold_pct"], 5.0)
        self.assertEqual(reg_cheap["effective_bond_target_pct"], 15.0)
        self.assertEqual(reg_cheap["effective_tranche_cny"], 2800.0)
        self.assertTrue(reg_cheap["new_satellite_slot_available"])
        self.assertTrue(reg_cheap["should_preload_ammo"])
        self.assertGreater(reg_cheap["recommended_preload_redeem_cny"], 0.0)

        # When 3 concurrent satellite slots are already full, Stage-1 preload is paused in v2.3.3
        reg_slots_full = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=6.15,
            gold_rsi_13=55.0,
            gold_above_ma200=False,
            current_satellite_value_cny=3500.0,
            current_bond_value_cny=18000.0,
            matured_free_bond_cny=18000.0,
            discretionary_wallet_cny=1300.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=3,
            month_sat_buys_used=0,
            sniper_score=74.0,
            channel_daily_cap_cny=2800.0,
            active_satellite_positions_count=3,
            max_concurrent_satellite_positions=3,
        )
        self.assertFalse(reg_slots_full["new_satellite_slot_available"])
        self.assertFalse(reg_slots_full["should_preload_ammo"])

        # Backward compatibility check for v2.3.2 (2200 tranche)
        reg_cheap_v232 = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=6.15,
            gold_rsi_13=55.0,
            gold_above_ma200=False,
            current_satellite_value_cny=3500.0,
            current_bond_value_cny=18000.0,
            matured_free_bond_cny=18000.0,
            discretionary_wallet_cny=1300.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=3,
            month_sat_buys_used=0,
            sniper_score=74.0,
            channel_daily_cap_cny=2500.0,
            strategy_version="2.3.2",
        )
        self.assertEqual(reg_cheap_v232["effective_tranche_cny"], 2200.0)

        reg_exp = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=5.10,
            gold_rsi_13=48.0,
            gold_above_ma200=True,
            current_satellite_value_cny=2100.0,
            current_bond_value_cny=14000.0,
            matured_free_bond_cny=14000.0,
            discretionary_wallet_cny=1500.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=0,
            month_sat_buys_used=0,
            sniper_score=64.0,
            channel_daily_cap_cny=1000.0,
        )
        self.assertEqual(reg_exp["erp_regime"], "low_odds_equity_expensive")
        self.assertEqual(reg_exp["sat_total_cap_pct"], 12.0)
        self.assertEqual(reg_exp["sat_single_cap_pct"], 6.0)
        self.assertEqual(reg_exp["target_gold_pct"], 7.5)
        self.assertEqual(reg_exp["effective_bond_target_pct"], 29.5)
        self.assertFalse(reg_exp["should_preload_ammo"])

        # 4) v2.3.2 Scheme 3 Decoupled Gold: Gold target is 100% invariant to both satellite weight and ERP
        for test_erp in (5.00, 5.50, 6.20):
            for test_sat_val in (0.0, 10000.0):
                reg_decoupled = evaluate_v23_dynamic_non_core_regime(
                    total_assets_cny=70000.0,
                    erp_pct=test_erp,
                    gold_rsi_13=60.0,
                    gold_above_ma200=True,
                    current_satellite_value_cny=test_sat_val,
                    current_bond_value_cny=12000.0,
                    matured_free_bond_cny=12000.0,
                    discretionary_wallet_cny=1500.0,
                    wallet_buffer_target_cny=1200.0,
                    stage1_pit_count=0,
                    month_sat_buys_used=1,
                    sniper_score=68.0,
                    channel_daily_cap_cny=1000.0,
                    strategy_version="2.3.2",
                )
                self.assertEqual(reg_decoupled["target_gold_pct"], 7.5)

        # 4b) v2.3.1 Historical Comparison: Gold was coupled to low ERP (jumped to 10.0%)
        reg_v231_exp = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=5.10,
            gold_rsi_13=60.0,
            gold_above_ma200=True,
            current_satellite_value_cny=2000.0,
            current_bond_value_cny=12000.0,
            matured_free_bond_cny=12000.0,
            discretionary_wallet_cny=1500.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=0,
            month_sat_buys_used=1,
            sniper_score=68.0,
            channel_daily_cap_cny=1000.0,
            strategy_version="2.3.1",
        )
        self.assertEqual(reg_v231_exp["target_gold_pct"], 10.0)

        # 5) Post-sweep window (day >= 25) suppresses Stage-1 ammo preload to prevent ping-pong bond redemptions
        reg_post_sweep = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=70000.0,
            erp_pct=6.15,
            gold_rsi_13=55.0,
            gold_above_ma200=True,
            current_satellite_value_cny=3500.0,
            current_bond_value_cny=18000.0,
            matured_free_bond_cny=18000.0,
            discretionary_wallet_cny=1300.0,
            wallet_buffer_target_cny=1200.0,
            stage1_pit_count=3,
            month_sat_buys_used=0,
            sniper_score=74.0,
            channel_daily_cap_cny=2500.0,
            is_post_sweep_window=True,
        )
        self.assertFalse(reg_post_sweep["should_preload_ammo"])
        self.assertEqual(reg_post_sweep["recommended_preload_redeem_cny"], 0.0)

        # 6) v2.3.3 Twin-group deduplication merges >0.92 correlated pairs into 15 orthogonal groups
        self.assertEqual(satellite_theme_group_v233("014881", "robotics"), "robotics")
        self.assertEqual(satellite_theme_group_v233("020894", "robotics"), "robotics")
        self.assertEqual(satellite_theme_group_v233("012863", "new_energy"), "new_energy")
        self.assertEqual(satellite_theme_group_v233("009068", "new_energy"), "new_energy")
        self.assertEqual(satellite_theme_group_v233("007301", "semiconductor"), "semiconductor")
        self.assertEqual(satellite_theme_group_v233("018897", "consumer_electronics"), "semiconductor")
        self.assertEqual(satellite_theme_group_v233("011036", "rare_metals"), "rare_metals")
        self.assertEqual(satellite_theme_group_v233("019088", "rare_metals"), "rare_metals")
        self.assertEqual(satellite_theme_group_v233("007818", "telecom"), "telecom")


if __name__ == '__main__':
    unittest.main()


