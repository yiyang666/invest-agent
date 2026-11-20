"""Research-only broker core DCA plus cash-constrained managed sleeves.

The broker budget is a scenario input, never a prediction of actual debits.
There are no broker clients or order submission capabilities here.
"""
from datetime import date
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import math
from typing import Mapping, Sequence

from invest_agent.metrics.fund import NavPoint
from invest_agent.metrics.rsi import simple_rsi
from .dca import MonthlyAllocationPlan, SleeveAllocation

CENT = Decimal('0.01')
ZERO = Decimal('0')


def satellite_rsi_targets(*, review_date: date, strategic_weights: Mapping[str, Decimal],
                          satellite_series: Mapping[str, Sequence[NavPoint]],
                          rsi_low: float = 30, average_period: int = 200,
                          maximum_staleness_days: int = 10) -> dict:
    """Use only NAV published under the next-observation visibility assumption.

    A low simple RSI AND a positive slow trend permit new money. No sale or
    retroactive change to existing positions occurs when eligibility is lost.
    Released targets remain wallet cash, not a secretly increased bond target.
    """
    if not 0 <= rsi_low <= 100 or average_period < 14 or maximum_staleness_days < 1:
        raise ValueError('invalid RSI signal parameters')
    weights = dict(strategic_weights)
    evaluations = []
    for sleeve, points in sorted(satellite_series.items()):
        if sleeve not in weights:
            raise ValueError('satellite sleeve is not in targets')
        # A NAV is only usable after the following NAV date, strictly before
        # review; same-day unpublished NAV must not participate in the signal.
        visible = [p for p, following in zip(points, points[1:])
                   if following.nav_date < review_date]
        eligible = False
        rsi = None
        reason = 'insufficient_or_stale_history'
        if (len(visible) >= average_period
                and (review_date - visible[-1].nav_date).days <= maximum_staleness_days):
            rsi = simple_rsi([float(p.nav) for p in visible[-14:]], 13)[-1]
            average = sum((p.nav for p in visible[-average_period:]), ZERO) / average_period
            eligible = rsi <= rsi_low and visible[-1].nav > average
            reason = 'low_rsi_positive_trend' if eligible else 'entry_condition_absent'
        weights[sleeve] = strategic_weights[sleeve] if eligible else ZERO
        evaluations.append({'sleeve': sleeve, 'eligible': eligible, 'reason': reason,
                            'rsi_13': rsi, 'effective_nav_date':
                            visible[-1].nav_date.isoformat() if visible else None,
                            'nav_batch_sha256': sorted({p.content_sha256 for p in visible[-average_period:]})})
    return {'review_date': review_date.isoformat(), 'evaluations': evaluations,
            'effective_target_weights': {k: str(v) for k, v in weights.items()},
            'released_weight_destination': 'wallet_cash', 'selling_allowed': False,
            'external_side_effects': False}


def satellite_trough_recovery_targets(
    *, review_date: date, strategic_weights: Mapping[str, Decimal],
    satellite_series: Mapping[str, Sequence[NavPoint]],
    trough_window_days: int = 60, trough_rsi_low: float = 35.0,
    trough_drawdown_min: float = 0.15, recovery_rebound_min: float = 0.03,
    momentum_confirm: bool = True, overbought_cutoff: float = 0.25,
    tranche_weight: Decimal = Decimal('0.05'),
    max_satellite_weight: Decimal = Decimal('0.10'),
    baseline_satellite_weight: Decimal = Decimal('0'),
    maximum_staleness_days: int = 10,
    released_weight_destination: str = 'wallet_cash',
    bond_sleeve: str = 'bond',
    gold_sleeve: str = 'gold',
    industry_crowding_by_sleeve: Mapping[str, float] | None = None,
    max_crowding_percentile: float = 75.0,
    conviction_ranking: bool = False,
    top_k_satellites: int = 2,
    enable_erp_gate: bool = False,
    erp_pct: float | None = None,
    enable_gold_regime: bool = False,
    gold_series: Sequence[NavPoint] | None = None,
    gold_min_weight: Decimal | None = None,
    gold_max_weight: Decimal | None = None,
    enable_trailing_profit_lock: bool = False,
    profit_lock_runup_threshold: float = 0.18,
    profit_lock_pullback_threshold: float = 0.03,
    min_annualized_volatility: float | None = None,
    min_200d_return: float | None = None,
    theme_by_sleeve: Mapping[str, str] | None = None,
    deduplicate_themes: bool = False,
) -> dict:
    """Two-stage satellite signal with optional stepwise optimizations (v0.4):

    - Opt 1 (conviction_ranking): Computes deterministic composite odds_score (0..100)
      from drawdown depth (40%), RSI/crowding exhaustion (35%), and right-side recovery
      quality (25%), concentrating up to tranche_weight / max_satellite_weight on Top-K
      highest-conviction sleeves instead of clamping to static per-sleeve shares.
    - Opt 2 (enable_erp_gate & enable_gold_regime): Adjusts Stage-2 rebound threshold
      and satellite ceiling using point-in-time CSI 300 Equity Risk Premium (ERP), and
      modulates Gold target weight using its 200-day moving average trend & RSI13.
    - Opt 3 (enable_trailing_profit_lock): Blocks late-stage chasing when a sleeve has
      already rallied >= profit_lock_runup_threshold or started pulling back from a
      surge, locking released weight into the short-bond reservoir ('以债养战').
    """
    tranche_weight = Decimal(str(tranche_weight))
    max_satellite_weight = Decimal(str(max_satellite_weight))
    baseline_satellite_weight = Decimal(str(baseline_satellite_weight))
    if trough_window_days < 20 or not 0 <= trough_rsi_low <= 100 or recovery_rebound_min < 0:
        raise ValueError('invalid trough recovery parameters')
    if tranche_weight < 0 or max_satellite_weight < 0 or baseline_satellite_weight < 0:
        raise ValueError('weights must be non-negative')
    if max_satellite_weight > Decimal('0.20'):
        raise ValueError('satellite cap cannot exceed 0.20')
    if released_weight_destination not in {'wallet_cash', 'bond'}:
        raise ValueError('released_weight_destination must be wallet_cash or bond')

    effective_rebound_min = float(recovery_rebound_min)
    effective_max_sat = max_satellite_weight
    erp_regime = 'neutral'
    if enable_erp_gate and erp_pct is not None:
        if erp_pct >= 5.80:
            erp_regime = 'high_odds_equity_cheap'
            effective_rebound_min = max(0.02, float(recovery_rebound_min) - 0.01)
            effective_max_sat = min(Decimal('0.15'), max_satellite_weight + Decimal('0.02'))
        elif erp_pct <= 5.25:
            erp_regime = 'low_odds_equity_expensive'
            effective_rebound_min = float(recovery_rebound_min) + 0.01
            effective_max_sat = max(Decimal('0.05'), max_satellite_weight - Decimal('0.02'))

    weights = dict(strategic_weights)
    evaluations = []
    for sleeve, points in sorted(satellite_series.items()):
        if sleeve not in weights:
            raise ValueError('satellite sleeve is not in targets')
        # Only use strictly visible NAV before review date
        visible = [p for p, following in zip(points, points[1:])
                   if following.nav_date < review_date]
        eligible = False
        stage1_trough = False
        trailing_profit_lock = False
        reason = 'insufficient_or_stale_history'
        min_rsi = None
        current_rsi = None
        rebound_pct = None
        dd_from_peak = None
        vol_200d = None
        ret_200d = None
        odds_score = 0.0
        theme = str(theme_by_sleeve[sleeve]) if theme_by_sleeve and sleeve in theme_by_sleeve else str(sleeve)
        crowding_pct = (
            float(industry_crowding_by_sleeve[sleeve])
            if industry_crowding_by_sleeve and sleeve in industry_crowding_by_sleeve
            and industry_crowding_by_sleeve[sleeve] is not None
            else None
        )
        if (len(visible) >= trough_window_days + 14
                and (review_date - visible[-1].nav_date).days <= maximum_staleness_days):
            window = visible[-trough_window_days:]
            navs = [float(p.nav) for p in window]
            trough_nav = min(navs)
            peak_nav = max(navs)
            current_nav = float(visible[-1].nav)
            dd_from_peak = (peak_nav - trough_nav) / peak_nav if peak_nav > 0 else 0.0
            rebound_pct = (current_nav - trough_nav) / trough_nav if trough_nav > 0 else 0.0

            vis_200 = [float(p.nav) for p in visible[-200:]]
            if len(vis_200) >= 20:
                rets_200 = [vis_200[k] / vis_200[k - 1] - 1.0 for k in range(1, len(vis_200)) if vis_200[k - 1] > 0]
                if len(rets_200) > 1:
                    m_r = sum(rets_200) / len(rets_200)
                    vol_200d = math.sqrt(sum((x - m_r) ** 2 for x in rets_200) / (len(rets_200) - 1)) * math.sqrt(252)
                ret_200d = (current_nav / vis_200[0] - 1.0) if vis_200[0] > 0 else 0.0

            rsi_vals = simple_rsi([float(p.nav) for p in visible[-(trough_window_days + 14):]], 13)
            valid_rsis = [r for r in rsi_vals[-trough_window_days:] if r is not None]
            min_rsi = min(valid_rsis) if valid_rsis else 50.0
            current_rsi = valid_rsis[-1] if valid_rsis else 50.0

            # Deterministic composite odds & exhaustion score (0..100)
            dd_score = min(100.0, (dd_from_peak / 0.35) * 100.0)
            crowd_penalty = 0.30 * ((crowding_pct if crowding_pct is not None else 50.0) / 100.0)
            exh_score = min(100.0, max(0.0, (40.0 - min_rsi) / 35.0 * 100.0)) * (1.0 - crowd_penalty)
            if rebound_pct <= 0.12:
                rec_score = min(100.0, max(0.0, (rebound_pct / 0.10) * 100.0))
            else:
                rec_score = max(15.0, 100.0 - (rebound_pct - 0.12) * 500.0)
            if min_annualized_volatility is not None or min_200d_return is not None:
                v_val = vol_200d if vol_200d is not None else 0.0
                r_val = ret_200d if ret_200d is not None else 0.0
                vol_score = min(100.0, max(0.0, (v_val - 0.18) / 0.22 * 100.0))
                rs_score = min(100.0, max(0.0, (r_val + 0.25) / 0.50 * 100.0))
                odds_score = round(
                    0.25 * dd_score + 0.20 * exh_score + 0.15 * rec_score + 0.25 * vol_score + 0.15 * rs_score,
                    2,
                )
            else:
                odds_score = round(0.40 * dd_score + 0.35 * exh_score + 0.25 * rec_score, 2)

            is_trough = (min_rsi <= trough_rsi_low) or (dd_from_peak >= trough_drawdown_min)
            stage1_trough = bool(is_trough)
            is_rebound = rebound_pct >= effective_rebound_min
            effective_cutoff = min(overbought_cutoff, profit_lock_runup_threshold) if enable_trailing_profit_lock else overbought_cutoff
            not_overchased = (rebound_pct <= effective_cutoff) and (current_rsi <= 70.0)
            crowding_ok = crowding_pct is None or crowding_pct <= max_crowding_percentile
            if momentum_confirm and len(visible) >= 10:
                ma5 = sum(float(p.nav) for p in visible[-5:]) / 5.0
                ma10 = sum(float(p.nav) for p in visible[-10:]) / 10.0
                momentum_ok = (current_nav >= ma5) or (ma5 >= ma10) or (current_rsi >= min_rsi + 5.0)
            else:
                momentum_ok = True

            anti_zombie_ok = True
            if min_annualized_volatility is not None and (vol_200d is None or vol_200d < float(min_annualized_volatility)):
                anti_zombie_ok = False
            if min_200d_return is not None and (ret_200d is None or ret_200d < float(min_200d_return)):
                anti_zombie_ok = False

            if enable_trailing_profit_lock and len(visible) >= 20:
                recent_20_high = max(float(p.nav) for p in visible[-20:])
                pullback_20 = (recent_20_high - current_nav) / recent_20_high if recent_20_high > 0 else 0.0
                if (rebound_pct >= profit_lock_runup_threshold) or (
                    rebound_pct >= 0.14 and pullback_20 >= profit_lock_pullback_threshold
                ):
                    trailing_profit_lock = True
                    not_overchased = False

            eligible = bool(is_trough and is_rebound and not_overchased and momentum_ok and crowding_ok and anti_zombie_ok)
            if eligible:
                reason = 'trough_recovery_confirmed'
            elif not anti_zombie_ok:
                reason = 'anti_zombie_gate_blocked'
            elif trailing_profit_lock:
                reason = 'trailing_profit_lock_active'
            elif not is_trough:
                reason = 'no_recent_trough_or_oversold'
            elif not is_rebound:
                reason = 'rebound_insufficient_or_falling'
            elif not not_overchased:
                reason = 'overbought_or_excessive_runup'
            elif not crowding_ok:
                reason = 'industry_crowding_too_high'
            else:
                reason = 'momentum_unconfirmed'

        evaluations.append({
            'sleeve': sleeve, 'theme': theme, 'eligible': eligible, 'stage1_trough': stage1_trough,
            'trailing_profit_lock': trailing_profit_lock,
            'odds_score': odds_score,
            'reason': reason, 'min_rsi': min_rsi, 'current_rsi': current_rsi,
            'rebound_pct': rebound_pct, 'dd_from_peak': dd_from_peak,
            'vol_200d': round(vol_200d, 4) if vol_200d is not None else None,
            'ret_200d': round(ret_200d, 4) if ret_200d is not None else None,
            'crowding_pct': crowding_pct,
            'effective_nav_date': visible[-1].nav_date.isoformat() if visible else None,
            'nav_batch_sha256': sorted({p.content_sha256 for p in visible[-trough_window_days:]}),
        })

    eligible_evals = [e for e in evaluations if e['eligible']]
    sat_count = len(satellite_series)
    strategic_sat_total = sum((strategic_weights[s] for s in satellite_series), ZERO)
    if eligible_evals:
        if conviction_ranking:
            ranked = sorted(eligible_evals, key=lambda item: (-float(item['odds_score']), str(item['sleeve'])))
            if deduplicate_themes:
                winners = []
                seen_themes = set()
                for item in ranked:
                    th = str(item.get('theme') or item['sleeve'])
                    if th in seen_themes:
                        continue
                    seen_themes.add(th)
                    winners.append(item)
                    if len(winners) >= max(1, int(top_k_satellites)):
                        break
            else:
                winners = ranked[:max(1, int(top_k_satellites))]
            score_sum = sum(max(10.0, float(w['odds_score'])) for w in winners)
            desired_total = min(effective_max_sat, tranche_weight * Decimal(len(winners)))
            allocated = {
                str(w['sleeve']): (
                    desired_total * Decimal(str(max(10.0, float(w['odds_score'])) / score_sum))
                ).quantize(Decimal('0.0001'))
                for w in winners
            }
        else:
            allocated = {str(e['sleeve']): min(strategic_weights[str(e['sleeve'])], tranche_weight) for e in eligible_evals}
            total_alloc = sum(allocated.values())
            if total_alloc > effective_max_sat and total_alloc > 0:
                scale = effective_max_sat / total_alloc
                allocated = {s: (w * scale).quantize(Decimal('0.0001')) for s, w in allocated.items()}
        for s in satellite_series:
            weights[s] = allocated.get(s, ZERO)
    else:
        base_per_sleeve = (baseline_satellite_weight / sat_count).quantize(Decimal('0.0001')) if sat_count else ZERO
        for s in satellite_series:
            weights[s] = base_per_sleeve

    effective_sat_total = sum((weights[s] for s in satellite_series), ZERO)
    released_weight = max(ZERO, strategic_sat_total - effective_sat_total)
    extra_sat_weight = max(ZERO, effective_sat_total - strategic_sat_total)
    if released_weight_destination == 'bond' and bond_sleeve in weights:
        weights[bond_sleeve] = max(ZERO, weights[bond_sleeve] + released_weight - extra_sat_weight)

    gold_regime_state = 'static'
    if enable_gold_regime and gold_series and gold_sleeve in weights and bond_sleeve in weights:
        vis_gold = [p for p, following in zip(gold_series, gold_series[1:]) if following.nav_date < review_date]
        if len(vis_gold) >= 200:
            g_navs = [float(p.nav) for p in vis_gold[-220:]]
            g_cur = g_navs[-1]
            g_ma200 = sum(g_navs[-200:]) / 200.0
            g_rsis = [r for r in simple_rsi(g_navs[-30:], 13) if r is not None]
            g_rsi = g_rsis[-1] if g_rsis else 50.0
            base_gold = strategic_weights[gold_sleeve]
            if gold_min_weight is not None and gold_max_weight is not None:
                g_min = Decimal(str(gold_min_weight)).quantize(Decimal('0.0001'))
                g_max = Decimal(str(gold_max_weight)).quantize(Decimal('0.0001'))
                g_mid = ((g_min + g_max) / Decimal('2')).quantize(Decimal('0.0001'))
                if g_rsi >= 75.0:
                    gold_regime_state = 'overbought_pause'
                    target_gold = g_min
                elif g_cur < g_ma200:
                    gold_regime_state = 'below_ma200_cautious'
                    target_gold = g_min
                elif effective_sat_total >= Decimal('0.1000'):
                    gold_regime_state = 'satellite_priority_yield'
                    target_gold = g_min
                elif g_cur >= g_ma200 and g_rsi <= 55.0:
                    gold_regime_state = 'uptrend_dip_accumulate'
                    target_gold = g_max
                else:
                    gold_regime_state = 'uptrend_hold'
                    target_gold = g_max if erp_regime == 'low_odds_equity_expensive' else g_mid
                delta_gold = target_gold - base_gold
                if delta_gold > ZERO:
                    actual_boost = min(delta_gold, weights[bond_sleeve])
                    weights[gold_sleeve] = (base_gold + actual_boost).quantize(Decimal('0.0001'))
                    weights[bond_sleeve] = (weights[bond_sleeve] - actual_boost).quantize(Decimal('0.0001'))
                elif delta_gold < ZERO:
                    release = (-delta_gold).quantize(Decimal('0.0001'))
                    weights[gold_sleeve] = max(ZERO, base_gold - release).quantize(Decimal('0.0001'))
                    weights[bond_sleeve] = (weights[bond_sleeve] + release).quantize(Decimal('0.0001'))
            else:
                if g_rsi >= 75.0:
                    gold_regime_state = 'overbought_pause'
                    delta = base_gold * Decimal('0.50')
                    weights[gold_sleeve] = (base_gold - delta).quantize(Decimal('0.0001'))
                    weights[bond_sleeve] = (weights[bond_sleeve] + delta).quantize(Decimal('0.0001'))
                elif g_cur >= g_ma200 and g_rsi <= 55.0:
                    gold_regime_state = 'uptrend_dip_accumulate'
                    boost = min(Decimal('0.0200'), weights[bond_sleeve])
                    weights[gold_sleeve] = (base_gold + boost).quantize(Decimal('0.0001'))
                    weights[bond_sleeve] = (weights[bond_sleeve] - boost).quantize(Decimal('0.0001'))
                elif g_cur < g_ma200:
                    gold_regime_state = 'below_ma200_cautious'
                    trim = (base_gold * Decimal('0.25')).quantize(Decimal('0.0001'))
                    weights[gold_sleeve] = base_gold - trim
                    weights[bond_sleeve] = weights[bond_sleeve] + trim
                else:
                    gold_regime_state = 'uptrend_hold'

    return {
        'review_date': review_date.isoformat(),
        'evaluations': evaluations,
        'erp_regime': erp_regime,
        'erp_pct': round(erp_pct, 3) if erp_pct is not None else None,
        'gold_regime': gold_regime_state,
        'effective_target_weights': {k: str(v) for k, v in weights.items()},
        'released_weight_destination': released_weight_destination,
        'released_satellite_weight': str(released_weight),
        'selling_allowed': False,
        'external_side_effects': False,
    }


def evaluate_satellite_profit_taking(
    *, holding_days: int, cumulative_return_pct: float, current_rsi_13: float,
    crowding_percentile: float | None = None,
    min_free_redemption_days: int = 90,
    profit_trigger_pct: float = 20.0,
    rsi_overbought_threshold: float = 70.0,
    crowding_extreme_threshold: float = 85.0,
) -> dict:
    """Deterministic profit-harvesting rule for high-beta satellite positions.

    Requires holding >= min_free_redemption_days (0% redemption fee gate) AND
    cumulative return >= profit_trigger_pct AND (RSI13 >= overbought OR crowding >= extreme).
    Recommends harvesting 50% back into the 006932 short-bond reservoir.
    """
    fee_free_eligible = holding_days >= min_free_redemption_days
    profit_met = cumulative_return_pct >= profit_trigger_pct
    overheated = (current_rsi_13 >= rsi_overbought_threshold) or (
        crowding_percentile is not None and crowding_percentile >= crowding_extreme_threshold
    )
    should_harvest = bool(fee_free_eligible and profit_met and overheated)
    if should_harvest:
        action = 'harvest_half_to_bond_reservoir'
        fraction = Decimal('0.50')
    elif not fee_free_eligible:
        action = 'hold_within_fee_lock_period'
        fraction = ZERO
    elif not profit_met:
        action = 'hold_below_profit_target'
        fraction = ZERO
    else:
        action = 'hold_trend_not_overheated'
        fraction = ZERO
    return {
        'should_harvest': should_harvest,
        'action': action,
        'recommended_redeem_fraction': str(fraction),
        'destination_fund_code': '006932',
        'holding_days': holding_days,
        'cumulative_return_pct': round(cumulative_return_pct, 2),
        'current_rsi_13': round(current_rsi_13, 2),
        'crowding_percentile': crowding_percentile,
    }


def evaluate_satellite_position_lifecycle(
    *,
    holding_days: int,
    position_value_cny: float,
    runup_60d_pct: float,
    current_rsi_13: float,
    current_nav: float,
    ma20_nav: float,
    pullback_20d_pct: float = 0.0,
    vol_200d: float = 0.30,
    ret_200d: float = 0.0,
    has_harvested_before: bool = False,
    is_month_end_review: bool = False,
    tail_cleanup_threshold_cny: float = 150.0,
    tier1_runup_min_pct: float = 18.0,
    tier1_rsi_min: float = 70.0,
    tier1_min_net_gain_pct: float | None = None,
    tier1_max_fee_rate: float = 0.0005,
    tier2_runup_min_pct: float = 25.0,
    tier2_rsi_min: float = 75.0,
    tier2_min_net_gain_pct: float | None = None,
    tier2_max_fee_rate: float = 0.005,
    net_gain_pct: float | None = None,
    redemption_fee_rate: float | None = None,
    require_net_gain_evidence_for_harvest: bool = False,
    enable_ma20_trailing_lock_from_15pct: bool = False,
    enable_unharvested_30d_breakdown_stop: bool = False,
    unharvested_breakdown_pullback_min_pct: float = 8.0,
) -> dict:
    """v2.1 / v2.3 Satellite Exit & Profit-Lock State Machine:
    1) Two-Tier Half-Position Profit Lock:
       - Tier 1 (Fee-Free >= 30d): 60d runup >= tier1_runup_min_pct (18% in v2.1, 28% in v2.3),
         RSI13 >= tier1_rsi_min (70 in v2.1, 74 in v2.3), fee <= tier1_max_fee_rate (0.05%),
         and net_gain_pct >= tier1_min_net_gain_pct (12% in v2.3 when specified).
       - Tier 2 (Extreme Surge >= 7d, <= 0.50% fee): 60d runup >= tier2_runup_min_pct (25% in v2.1, 35% in v2.3),
         RSI13 >= tier2_rsi_min (75 in v2.1, 78 in v2.3), fee <= tier2_max_fee_rate (0.50%),
         and net_gain_pct >= tier2_min_net_gain_pct (18% in v2.3 when specified).
    2) Three-in-One / Four-in-One Exit:
       - Exit 1 (Tail Clean-up): if 50% harvest leaves < ¥150, redeem 100%
       - Exit 2 (MA20 Trailing Profit Lock): if (has_harvested_before or (v2.3 and runup_60d_pct >= 15%))
         and holding_days >= 30 and current_nav < ma20_nav and pullback_20d_pct >= 5%, redeem 100%
       - Exit 2b (v2.3 Unharvested 30d Breakdown Stop): if enable_unharvested_30d_breakdown_stop
         and holding_days >= 30 and ret_200d < 0 and current_nav < ma20_nav
         and pullback_20d_pct >= unharvested_breakdown_pullback_min_pct, redeem 100%
       - Exit 3 (Month-End Zombie Regime Invalidation): if is_month_end_review and holding_days >= 30
         and (vol_200d < 0.28 or ret_200d < -0.15) and current_nav < ma20_nav, redeem 100%
    """
    tier1_signal = holding_days >= 30 and runup_60d_pct >= tier1_runup_min_pct and current_rsi_13 >= tier1_rsi_min
    tier2_signal = holding_days >= 7 and runup_60d_pct >= tier2_runup_min_pct and current_rsi_13 >= tier2_rsi_min
    tier1_fee_ok = redemption_fee_rate is None or float(redemption_fee_rate) <= float(tier1_max_fee_rate)
    tier2_fee_ok = redemption_fee_rate is None or float(redemption_fee_rate) <= float(tier2_max_fee_rate)

    if require_net_gain_evidence_for_harvest and net_gain_pct is None:
        tier1_gain_ok = False
        tier2_gain_ok = False
    else:
        tier1_gain_ok = (
            tier1_min_net_gain_pct is None
            or net_gain_pct is None
            or float(net_gain_pct) >= float(tier1_min_net_gain_pct)
        )
        tier2_gain_ok = (
            tier2_min_net_gain_pct is None
            or net_gain_pct is None
            or float(net_gain_pct) >= float(tier2_min_net_gain_pct)
        )

    tier1_ok = tier1_signal and tier1_fee_ok and tier1_gain_ok
    tier2_ok = tier2_signal and tier2_fee_ok and tier2_gain_ok
    if tier1_ok or tier2_ok:
        is_tail = (position_value_cny * 0.50) < tail_cleanup_threshold_cny
        fraction = Decimal('1.00') if is_tail else Decimal('0.50')
        action = 'tail_cleanup_full_redeem' if is_tail else (
            'tier1_fee_free_half_harvest' if tier1_ok else 'tier2_extreme_surge_half_harvest'
        )
        return {
            'should_redeem': True,
            'action': action,
            'recommended_redeem_fraction': str(fraction),
            'destination_fund_code': '006932',
        }
    ma20_lock_armed = has_harvested_before or (enable_ma20_trailing_lock_from_15pct and runup_60d_pct >= 15.0)
    if ma20_lock_armed and holding_days >= 30 and current_nav < ma20_nav and pullback_20d_pct >= 5.0:
        return {
            'should_redeem': True,
            'action': 'post_harvest_ma20_breakdown_exit' if has_harvested_before else 'ma20_trailing_profit_lock_exit',
            'recommended_redeem_fraction': '1.00',
            'destination_fund_code': '006932',
        }
    if (
        enable_unharvested_30d_breakdown_stop
        and holding_days >= 30
        and ret_200d < 0.0
        and current_nav < ma20_nav
        and pullback_20d_pct >= unharvested_breakdown_pullback_min_pct
    ):
        return {
            'should_redeem': True,
            'action': 'unharvested_30d_ma20_breakdown_stop',
            'recommended_redeem_fraction': '1.00',
            'destination_fund_code': '006932',
        }
    if is_month_end_review and holding_days >= 30 and (vol_200d < 0.28 or ret_200d < -0.15) and current_nav < ma20_nav:
        return {
            'should_redeem': True,
            'action': 'zombie_regime_invalidation_exit',
            'recommended_redeem_fraction': '1.00',
            'destination_fund_code': '006932',
        }
    hold_action = 'hold'
    if (tier1_signal or tier2_signal) and require_net_gain_evidence_for_harvest and net_gain_pct is None:
        hold_action = 'hold_missing_net_gain_evidence'
    elif (tier1_signal and tier1_fee_ok and not tier1_gain_ok) or (tier2_signal and tier2_fee_ok and not tier2_gain_ok):
        hold_action = 'hold_insufficient_net_gain'
    elif (tier1_signal and not tier1_fee_ok) or (tier2_signal and not tier2_fee_ok):
        hold_action = 'hold_within_fee_lock_period'
    return {
        'should_redeem': False,
        'action': hold_action,
        'recommended_redeem_fraction': '0',
        'destination_fund_code': '006932',
    }


def evaluate_regime_gated_satellite_sizing(
    *,
    portfolio_value_cny: float,
    sniper_score: float,
    erp_pct: float | None = None,
    bond_weight_pct: float = 20.0,
    min_scale_portfolio_cny: float = 100000.0,
    base_tranche_cny: float = 1000.0,
    scaled_tranche_pct: float = 0.0175,
    max_single_tranche_cny: float = 3000.0,
    base_buffer_cny: float = 1200.0,
    scaled_buffer_pct: float = 0.010,
    max_buffer_cny: float = 2400.0,
) -> dict:
    """v2.2 Regime-Gated Dynamic Scaling for >=100k CNY portfolios:
    - Below 100,000 CNY portfolio size, retains v2.1 fixed sizing (1,000 CNY/tranche, 1,200 CNY buffer).
    - At or above 100,000 CNY, scales satellite tranche up to `min(3000, max(1000, 1.75% * portfolio_value))`
      ONLY when macro/conviction gates pass:
      Gate A: CSI300 ERP >= 5.65% AND Sniper Score >= 55.0
      Gate B: Short Bond weight > 25.0% AND Sniper Score >= 60.0 AND (ERP is None or ERP >= 5.35%)
    - Wallet buffer scales smoothly as `min(2400, max(1200, 1.0% * portfolio_value))`.
    """
    if portfolio_value_cny < min_scale_portfolio_cny:
        return {
            'scaling_active': False,
            'reason': 'portfolio_below_100k_threshold',
            'recommended_tranche_cny': round(base_tranche_cny, 2),
            'recommended_wallet_buffer_cny': round(base_buffer_cny, 2),
        }
    effective_buffer = min(max_buffer_cny, max(base_buffer_cny, portfolio_value_cny * scaled_buffer_pct))
    gate_a = erp_pct is not None and erp_pct >= 5.65 and sniper_score >= 55.0
    gate_b = bond_weight_pct > 25.0 and sniper_score >= 60.0 and (erp_pct is None or erp_pct >= 5.35)
    if gate_a or gate_b:
        scaled = min(max_single_tranche_cny, max(base_tranche_cny, portfolio_value_cny * scaled_tranche_pct))
        return {
            'scaling_active': True,
            'reason': 'high_erp_conviction_gate' if gate_a else 'bond_reservoir_surplus_conviction_gate',
            'recommended_tranche_cny': round(scaled, 2),
            'recommended_wallet_buffer_cny': round(effective_buffer, 2),
        }
    return {
        'scaling_active': False,
        'reason': 'regime_or_score_below_scale_gate_keep_base_1000',
        'recommended_tranche_cny': round(base_tranche_cny, 2),
        'recommended_wallet_buffer_cny': round(effective_buffer, 2),
    }


def build_broker_core_allocation(*, planned_date: date,
                                pre_contribution_portfolio_value_cny: Decimal,
                                monthly_contribution_cny: Decimal,
                                current_position_values_cny: Mapping[str, Decimal],
                                prior_available_cash_cny: Decimal,
                                nondeployable_cash_cny: Decimal,
                                effective_target_weights: Mapping[str, Decimal],
                                strategic_weights: Mapping[str, Decimal],
                                core_sleeves: Sequence[str], broker_core_amount_cny: Decimal,
                                strategy_spec_sha256: str,
                                allocation_priority: str = 'proportional_gap',
                                satellite_sleeves: Sequence[str] = (),
                                gold_sleeves: Sequence[str] = ('gold',),
                                bond_sleeves: Sequence[str] = ('bond',)) -> MonthlyAllocationPlan:
    """Protect broker core budget; only allocate remaining cash to managed gaps.

    Core purchases are exogenous fixed proportions in this mechanism study.
    Managed purchases never become additional core buys, even if core is low.
    Supports 'proportional_gap' (legacy) and 'waterfall' (Satellite -> Gold -> Bond reservoir).
    """
    values = dict(current_position_values_cny)
    targets = dict(effective_target_weights)
    core = set(core_sleeves)
    numbers = [*values.values(), *targets.values(), *strategic_weights.values(),
               pre_contribution_portfolio_value_cny, monthly_contribution_cny,
               prior_available_cash_cny, nondeployable_cash_cny, broker_core_amount_cny]
    if any(not v.is_finite() or v < 0 for v in numbers):
        raise ValueError('amounts and weights must be finite and non-negative')
    if not core or not core <= values.keys() or values.keys() != targets.keys() or targets.keys() != strategic_weights.keys():
        raise ValueError('core and target sleeves must match positions')
    if abs(sum(strategic_weights.values()) - 1) > Decimal('0.00000001') or sum(targets.values()) > Decimal('1.00000001'):
        raise ValueError('strategic weights must sum to one; effective targets at most one')
    if monthly_contribution_cny <= 0 or monthly_contribution_cny > 5000:
        raise ValueError('monthly wallet contribution must be in (0, 5000]')
    if broker_core_amount_cny > monthly_contribution_cny:
        raise ValueError('scenario core budget cannot exceed monthly wallet contribution')
    managed_budget = monthly_contribution_cny - broker_core_amount_cny
    if managed_budget > 2000:
        raise ValueError('managed monthly budget cannot exceed 2000')
    if any(targets[k] != strategic_weights[k] for k in core):
        raise ValueError('managed signals cannot change broker core targets')
    if abs(sum(values.values()) + prior_available_cash_cny + nondeployable_cash_cny
           - pre_contribution_portfolio_value_cny) > CENT:
        raise ValueError('positions and cash do not reconcile')
    if len(strategy_spec_sha256) != 64 or any(c not in '0123456789abcdef' for c in strategy_spec_sha256):
        raise ValueError('invalid strategy spec hash')
    if allocation_priority not in {'proportional_gap', 'waterfall'}:
        raise ValueError('allocation_priority must be proportional_gap or waterfall')
    money = lambda value: value.quantize(CENT, rounding=ROUND_HALF_UP)
    floor = lambda value: value.quantize(CENT, rounding=ROUND_DOWN)
    post = pre_contribution_portfolio_value_cny + monthly_contribution_cny
    core_weight = sum(strategic_weights[k] for k in core)
    if core_weight <= 0:
        raise ValueError('core target must be positive')
    amounts = {k: ZERO for k in targets}
    for k in sorted(core):
        amounts[k] = floor(broker_core_amount_cny * strategic_weights[k] / core_weight)
    # Reconcile cents without leaking extra purchases into the core bucket.
    amounts[sorted(core)[0]] += broker_core_amount_cny - sum(amounts.values())
    gaps = {k: max(ZERO, money(post * targets[k]) - values[k]) for k in targets}
    cash_target = money(post * max(ZERO, 1 - sum(targets.values())))
    reserve = max(ZERO, cash_target - nondeployable_cash_cny)
    remaining = min(managed_budget, max(ZERO, prior_available_cash_cny
                    + monthly_contribution_cny - broker_core_amount_cny - reserve))
    managed = sorted(targets.keys() - core)
    total_gap = sum(gaps[k] for k in managed)
    purchase = min(remaining, total_gap)
    if total_gap:
        if allocation_priority == 'waterfall':
            sat_set = set(satellite_sleeves) if satellite_sleeves else (set(managed) - set(gold_sleeves) - set(bond_sleeves))
            gold_set = set(gold_sleeves) & set(managed)
            bond_set = set(bond_sleeves) & set(managed)
            other_set = set(managed) - sat_set - gold_set - bond_set
            budget_left = purchase
            for tier in (sorted(sat_set), sorted(gold_set), sorted(bond_set), sorted(other_set)):
                tier_gap = sum((gaps[k] for k in tier), ZERO)
                if tier_gap <= 0 or budget_left <= 0:
                    continue
                tier_buy = min(budget_left, tier_gap)
                for k in tier:
                    amounts[k] = floor(tier_buy * gaps[k] / tier_gap)
                budget_left -= sum((amounts[k] for k in tier), ZERO)
        else:
            for k in managed:
                amounts[k] = floor(purchase * gaps[k] / total_gap)
    allocated = sum(amounts.values())
    if allocated > prior_available_cash_cny + monthly_contribution_cny:
        raise AssertionError('purchases exceed available cash')
    return MonthlyAllocationPlan(
        strategy_id='cashflow_6211', strategy_version='0.3.0',
        strategy_spec_sha256=strategy_spec_sha256, planned_date=planned_date,
        pre_contribution_portfolio_value_cny=pre_contribution_portfolio_value_cny,
        monthly_contribution_cny=monthly_contribution_cny,
        allocations=tuple(SleeveAllocation(k, values[k], targets[k], money(post * targets[k]),
                                          gaps[k], amounts[k]) for k in sorted(targets)),
        unallocated_cash_cny=prior_available_cash_cny + monthly_contribution_cny - allocated,
        prior_available_cash_cny=prior_available_cash_cny,
        nondeployable_cash_cny=nondeployable_cash_cny)


def evaluate_satellite_fund_signal(
    series: Sequence[Mapping[str, object] | NavPoint],
    *,
    fund_code: str = "",
    erp_pct: float | None = None,
    recovery_rebound_min: float = 0.03,
    enable_erp_gate: bool = True,
    trough_window_days: int = 60,
    trough_rsi_low: float = 35.0,
    trough_drawdown_min: float = 0.15,
    profit_lock_runup_threshold: float = 0.18,
    profit_lock_pullback_threshold: float = 0.03,
    min_annualized_volatility: float = 0.28,
    min_200d_return: float = -0.15,
    crowding_pct: float | None = None,
    is_defensive: bool = False,
    allow_bootstrap_anti_zombie: bool = False,
    minimum_observations: int = 20,
    require_ma20_when_200d_negative: bool = False,
    max_entry_rebound: float | None = None,
    max_entry_rsi_13: float = 70.0,
) -> dict:
    """Deterministic single-fund satellite signal evaluation shared by Web and Kernel.

    Implements 6211 v2.1.0 / v2.3.0 Stage-2 Entry Rules:
    - Point-in-time CSI 300 ERP dynamic rebound gate:
        ERP >= 5.80% -> minimum rebound = 2.0%
        ERP <= 5.25% -> minimum rebound = 4.0%
        otherwise    -> minimum rebound = 3.0%
    - Trough: min_rsi <= 35.0 OR 60d max drawdown >= 15.0%
    - Momentum: cur_nav >= ma5 OR ma5 >= ma10 OR cur_rsi >= min_rsi + 5.0
    - Anti-zombie: 200d vol >= 28% and 200d return >= -15%
    - v2.3 Module 1 Right-Side Trend Protection (when enabled):
        * If 200d return < 0%, requires cur_nav >= ma20 before entry
        * Tighter entry ceiling: rebound <= max_entry_rebound (12%) and RSI13 <= max_entry_rsi_13 (55)
    """
    if len(series) < minimum_observations:
        return {
            "fund_code": fund_code,
            "status": "pending_bootstrap",
            "observations": len(series),
            "required_observations": minimum_observations,
            "stage": "pending_bootstrap",
        }

    all_navs = [
        float(p["display_nav"] if "display_nav" in p else (p.get("nav") or 0.0))
        if isinstance(p, Mapping)
        else float(getattr(p, "nav", 0.0))
        for p in series
    ]
    cur_nav = all_navs[-1]

    win_start = max(0, len(all_navs) - trough_window_days)
    navs = all_navs[win_start:]

    nav_date = (
        str(series[-1]["nav_date"])
        if isinstance(series[-1], Mapping)
        else (series[-1].nav_date.isoformat() if hasattr(series[-1].nav_date, "isoformat") else str(series[-1].nav_date))
    )

    raw_rsis = [
        float(p["rsi_13"])
        for p in series
        if (isinstance(p, Mapping) and p.get("rsi_13") is not None)
        or (not isinstance(p, Mapping) and getattr(p, "rsi_13", None) is not None)
    ]
    if len(raw_rsis) == len(series):
        rsis = [r for r in raw_rsis[win_start:] if r is not None]
    else:
        computed = simple_rsi(all_navs, 13)
        rsis = [r for r in computed[win_start:] if r is not None]

    effective_rebound_min = (
        0.02 if (enable_erp_gate and erp_pct is not None and erp_pct >= 5.80)
        else (0.04 if (enable_erp_gate and erp_pct is not None and erp_pct <= 5.25) else recovery_rebound_min)
    )
    effective_rebound_min_pct = effective_rebound_min * 100.0
    erp_regime = (
        "high_odds_equity_cheap" if (enable_erp_gate and erp_pct is not None and erp_pct >= 5.80)
        else ("low_odds_equity_expensive" if (enable_erp_gate and erp_pct is not None and erp_pct <= 5.25) else "neutral")
    )

    peak = max(navs)
    trough = min(navs)
    all_peak = max(all_navs)

    # Drawdown must run from an earlier peak to a later trough. An unordered
    # max/min spread also counts pure rallies as drawdowns.
    running_peak, dd_from_peak = navs[0], 0.0
    for value in navs:
        running_peak = max(running_peak, value)
        dd_from_peak = max(dd_from_peak, 1.0 - value / running_peak)
    total_dd = (cur_nav / all_peak - 1.0) * 100.0 if all_peak > 0 else 0.0
    rebound = (cur_nav - trough) / trough if trough > 0 else 0.0

    cur_rsi = float(rsis[-1]) if rsis else 50.0
    min_rsi = float(min(rsis)) if rsis else 50.0

    ma5 = sum(all_navs[-5:]) / min(5, len(all_navs))
    ma10 = sum(all_navs[-10:]) / min(10, len(all_navs))
    ma20 = sum(all_navs[-20:]) / min(20, len(all_navs))
    ma200 = sum(all_navs[-200:]) / min(200, len(all_navs))
    above_ma20 = cur_nav >= ma20
    above_ma200 = cur_nav >= ma200

    # 200 returns require 201 observed NAVs, matching the frozen-pool research.
    vis_200 = all_navs[-201:]
    rets_200 = [vis_200[k] / vis_200[k - 1] - 1.0 for k in range(1, len(vis_200)) if vis_200[k - 1] > 0]
    if len(rets_200) > 20:
        m_r = sum(rets_200) / len(rets_200)
        vol_200 = math.sqrt(sum((x - m_r) ** 2 for x in rets_200) / (len(rets_200) - 1)) * math.sqrt(252)
    else:
        vol_200 = 0.25
    ret_200 = (cur_nav / vis_200[0] - 1.0) if vis_200 and vis_200[0] > 0 else 0.0

    recent_20_high = max(all_navs[-20:]) if len(all_navs) >= 20 else peak
    pullback_20 = (recent_20_high - cur_nav) / recent_20_high if recent_20_high > 0 else 0.0

    trailing_profit_lock = bool(
        rebound >= profit_lock_runup_threshold
        or (rebound >= 0.14 and pullback_20 >= profit_lock_pullback_threshold)
    )
    entry_rebound_cap = float(max_entry_rebound) if max_entry_rebound is not None else float(profit_lock_runup_threshold)
    not_overchased = bool(
        rebound <= entry_rebound_cap
        and cur_rsi <= float(max_entry_rsi_13)
        and not trailing_profit_lock
    )
    momentum_ok = bool((cur_nav >= ma5) or (ma5 >= ma10) or (cur_rsi >= min_rsi + 5.0))
    right_side_trend_ok = True
    if require_ma20_when_200d_negative and not is_defensive and ret_200 < 0.0 and not above_ma20:
        right_side_trend_ok = False
    anti_zombie_pass = (
        True
        if (is_defensive or (allow_bootstrap_anti_zombie and len(vis_200) < 60))
        else bool(vol_200 >= min_annualized_volatility and ret_200 >= min_200d_return)
    )

    dd_score = min(100.0, (dd_from_peak / 0.35) * 100.0)
    crowd_penalty = 0.30 * ((crowding_pct if crowding_pct is not None else 50.0) / 100.0)
    exh_score = min(100.0, max(0.0, (40.0 - min_rsi) / 35.0 * 100.0)) * (1.0 - crowd_penalty)
    if rebound <= 0.12:
        rec_score = min(100.0, max(0.0, (rebound / 0.10) * 100.0))
    else:
        rec_score = max(15.0, 100.0 - (rebound - 0.12) * 500.0)
    vol_score = min(100.0, max(0.0, (vol_200 - 0.18) / 0.22 * 100.0))
    rs_score = min(100.0, max(0.0, (ret_200 + 0.25) / 0.50 * 100.0))
    odds_score = round(
        0.25 * dd_score + 0.20 * exh_score + 0.15 * rec_score + 0.25 * vol_score + 0.15 * rs_score,
        2,
    )

    is_trough = bool((min_rsi <= trough_rsi_low) or (dd_from_peak >= trough_drawdown_min))
    is_rebound = bool(rebound >= effective_rebound_min)

    eligible = bool(is_trough and is_rebound and not_overchased and momentum_ok and right_side_trend_ok and anti_zombie_pass)
    if eligible:
        stage = "stage2_entry_confirmed"
    elif is_trough and not anti_zombie_pass:
        stage = "zombie_filtered_watch"
    elif is_trough:
        stage = "stage1_trough_watch"
    elif trailing_profit_lock or cur_rsi >= 70.0:
        stage = "overbought_alert"
    else:
        stage = "neutral"

    return {
        "fund_code": fund_code,
        "status": "ready",
        "observations": len(series),
        "nav_date": nav_date,
        "nav": round(cur_nav, 4),
        "ma_20": round(ma20, 4),
        "above_ma20": above_ma20,
        "ma_200": round(ma200, 4),
        "above_ma200": above_ma200,
        "vol_200d_pct": round(vol_200 * 100.0, 1),
        "ret_200d_pct": round(ret_200 * 100.0, 1),
        "pullback_20d_pct": round(pullback_20 * 100.0, 2),
        "anti_zombie_pass": anti_zombie_pass,
        "right_side_trend_ok": right_side_trend_ok,
        "rsi_13": round(cur_rsi, 1),
        "min_rsi_60d": round(min_rsi, 1),
        "dd_60d_pct": round(-dd_from_peak * 100.0, 1),
        "total_dd_pct": round(total_dd, 1),
        "rebound_from_trough_pct": round(rebound * 100.0, 1),
        "effective_rebound_min_pct": round(effective_rebound_min_pct, 1),
        "erp_regime": erp_regime,
        "odds_score": odds_score,
        "trailing_profit_lock": trailing_profit_lock,
        "momentum_ok": momentum_ok,
        "is_trough": is_trough,
        "is_rebound": is_rebound,
        "not_overchased": not_overchased,
        "stage": stage,
    }


SATELLITE_TWIN_GROUP_OVERRIDES_V233: dict[str, str] = {
    "007300": "semiconductor",
    "007301": "semiconductor",
    "018896": "semiconductor",
    "018897": "semiconductor",
    "014880": "robotics",
    "014881": "robotics",
    "020893": "robotics",
    "020894": "robotics",
    "012862": "new_energy",
    "012863": "new_energy",
    "009067": "new_energy",
    "009068": "new_energy",
    "011035": "rare_metals",
    "011036": "rare_metals",
    "019087": "rare_metals",
    "019088": "rare_metals",
}


def satellite_theme_group_v233(fund_code: str, group_id: str | None = None) -> str:
    """Return the orthogonal theme group for v2.3.3 twin-group deduplication (corr > 0.92 merged)."""
    code = str(fund_code).strip()
    if code in SATELLITE_TWIN_GROUP_OVERRIDES_V233:
        return SATELLITE_TWIN_GROUP_OVERRIDES_V233[code]
    if group_id and str(group_id).strip() == "consumer_electronics":
        return "semiconductor"
    return str(group_id).strip() if group_id else code


def evaluate_v23_dynamic_non_core_regime(
    *,
    total_assets_cny: float,
    erp_pct: float | None = None,
    gold_rsi_13: float = 50.0,
    gold_above_ma200: bool = True,
    current_satellite_value_cny: float = 0.0,
    current_bond_value_cny: float = 0.0,
    matured_free_bond_cny: float = 0.0,
    discretionary_wallet_cny: float = 0.0,
    wallet_buffer_target_cny: float = 1200.0,
    stage1_pit_count: int = 0,
    month_sat_buys_used: int = 0,
    sniper_score: float = 0.0,
    channel_daily_cap_cny: float = 1000.0,
    is_post_sweep_window: bool = False,
    active_satellite_positions_count: int = 0,
    max_concurrent_satellite_positions: int = 3,
    strategy_version: str = "2.3.3",
) -> dict:
    """v2.3.3 Focused Satellite & Scheme 3 Non-Core Closed-Loop Regime:

    1) ERP-Linked Satellite Cap & Single-Position Cap:
       - Expensive / Low-Odds (ERP <= 5.25%): Sat total cap = 12.0%, single cap = 6.0%
       - Neutral (5.25% < ERP < 5.80% or None): Sat total cap = 15.0%, single cap = 7.5%
       - Cheap / High-Odds (ERP >= 5.80%): Sat total cap = 20.0%, single cap = 9.0%
    2) Scheme 3 Pure Strategic Gold Center (7.5% Anchor) & Coupled Short Bond (10.0% ~ 35.0%):
       - Gold target is 100% determined by its own trend (MA200) and RSI13, completely decoupled
         from A-share ERP and satellite weight:
         * 7.5% solid center when `gold_above_ma200 and gold_rsi_13 < 75.0`
         * 5.0% defensive floor when `not gold_above_ma200 or gold_rsi_13 >= 75.0`
         * Month-end cashflow priority fills the 7.5% gap up to `min(available * 60%, ¥1,200, gap)`
           without redeeming short bonds; overheat (>9.0% & RSI>=75) harvests back to 7.5% into short bond.
       - Bond target: max(10.0%, 40.0% - Gold target - Sat actual/target), hard floor = 10.0%
    3) Focused Satellite Concentration & Score-Tiered Tranche Sizing (v2.3.3 Plan A + Plan B):
       - At most `max_concurrent_satellite_positions = 3` concurrent active satellite positions (> ¥50 or pending).
       - Orthogonal twin-group deduplication (`corr > 0.92` merged across robotics, new_energy, rare_metals, semiconductor/consumer_electronics).
       - v2.3.3 Score-tiered tranches (bounded by route channel daily cap):
         * ERP >= 5.80% and sniper_score >= 72.0 -> desired ¥2,800 (v2.3.2: ¥2,200)
         * sniper_score >= 66.0                  -> desired ¥2,000 (v2.3.2: ¥1,600)
         * otherwise                             -> desired ¥1,500 (v2.3.2: ¥1,200)
    4) Stage-1 Proactive Ammo Pre-load (T+2 Bond Redemption Bridge, paused during/after month-end sweep or when 3 slots full):
       - When `not is_post_sweep_window`, `stage1_pit_count >= 2`, `month_sat_buys_used < 2`, and `< 3` active satellite positions,
         target tactical cash is `min(2800, sat_remaining_room_cny)` (v2.3.2: `2500`).
       - If discretionary_wallet_cny falls short by >= ¥300, proactively redeem matured (0-fee)
         006932 short bond down to the 10.0% bond floor before Stage-2 triggers.
    """
    denom = max(1.0, float(total_assets_cny))
    sat_weight_pct = (current_satellite_value_cny / denom) * 100.0
    is_v233 = strategy_version not in {"2.3.0", "2.3.1", "2.3.2"}

    if erp_pct is not None and erp_pct >= 5.80:
        erp_regime = "high_odds_equity_cheap"
        erp_regime_label = "高赔率低估态 (ERP≥5.80% · 卫星上限20%/单只9%)"
        sat_total_cap_pct = 20.0
        sat_single_cap_pct = 9.0
        extra_sweep_ammo_cny = 1300.0
    elif erp_pct is not None and erp_pct <= 5.25:
        erp_regime = "low_odds_equity_expensive"
        erp_regime_label = "低赔率高估防守态 (ERP≤5.25% · 卫星上限12%/单只6%)"
        sat_total_cap_pct = 12.0
        sat_single_cap_pct = 6.0
        extra_sweep_ammo_cny = 0.0
    else:
        erp_regime = "neutral"
        erp_regime_label = "估值中性均衡态 (卫星上限15%/单只7.5%)"
        sat_total_cap_pct = 15.0
        sat_single_cap_pct = 7.5
        extra_sweep_ammo_cny = 1300.0 if stage1_pit_count >= 2 else 600.0

    if strategy_version == "2.3.1":
        # v2.3.1 Historical Gold: decoupled from satellite, but still jumped to 10% under low ERP
        if gold_rsi_13 >= 75.0 or not gold_above_ma200:
            target_gold_pct = 5.0
            gold_regime_label = "防守底仓态 (目标 5.0%)"
        elif gold_above_ma200 and (gold_rsi_13 <= 55.0 or erp_regime == "low_odds_equity_expensive"):
            target_gold_pct = 10.0
            gold_regime_label = "上升趋势吸筹/避险态 (目标 10.0%)"
        else:
            target_gold_pct = 7.5
            gold_regime_label = "趋势持有态 (目标 7.5%)"
    else:
        # v2.3.2 / v2.3.3 Scheme 3 Decoupled Gold: Gold target is 100% determined by its own trend (MA200) and RSI13,
        # completely independent of A-share ERP and satellite allocations.
        if gold_rsi_13 >= 75.0 or not gold_above_ma200:
            target_gold_pct = 5.0
            gold_regime_label = "防守底仓态 (目标 5.0%)"
        else:
            target_gold_pct = 7.5
            gold_regime_label = "固态中枢持有态 (目标 7.5%)"

    bond_floor_pct = 10.0
    bond_ceiling_pct = round(max(bond_floor_pct, 40.0 - target_gold_pct - sat_weight_pct), 2)
    bond_regime_target_pct = round(max(bond_floor_pct, 40.0 - target_gold_pct - sat_total_cap_pct), 2)
    # In low-odds/neutral regimes without active satellite pits, let bond ceiling expand up to 40% - Gold - Sat
    effective_bond_target_pct = (
        bond_regime_target_pct
        if (erp_regime == "high_odds_equity_cheap" or stage1_pit_count >= 2)
        else bond_ceiling_pct
    )

    sat_total_cap_cny = round(total_assets_cny * (sat_total_cap_pct / 100.0), 2)
    sat_single_cap_cny = round(total_assets_cny * (sat_single_cap_pct / 100.0), 2)
    sat_remaining_room_cny = round(max(0.0, sat_total_cap_cny - current_satellite_value_cny), 2)

    if is_v233:
        if erp_pct is not None and erp_pct >= 5.80 and sniper_score >= 72.0:
            desired_tranche_cny = 2800.0
            tranche_tier_label = "高赔率重锤档 (¥2,800)"
        elif sniper_score >= 66.0:
            desired_tranche_cny = 2000.0
            tranche_tier_label = "中高分增强档 (¥2,000)"
        else:
            desired_tranche_cny = 1500.0
            tranche_tier_label = "标准基础档 (¥1,500)"
        preload_cap_cny = 2800.0
    else:
        if erp_pct is not None and erp_pct >= 5.80 and sniper_score >= 72.0:
            desired_tranche_cny = 2200.0
            tranche_tier_label = "高赔率重锤档 (¥2,200)"
        elif sniper_score >= 66.0:
            desired_tranche_cny = 1600.0
            tranche_tier_label = "中高分增强档 (¥1,600)"
        else:
            desired_tranche_cny = 1200.0
            tranche_tier_label = "标准基础档 (¥1,200)"
        preload_cap_cny = 2500.0

    effective_tranche_cny = round(min(desired_tranche_cny, float(channel_daily_cap_cny)), 2)

    bond_floor_cny = round(total_assets_cny * (bond_floor_pct / 100.0), 2)
    redeemable_bond_above_floor_cny = round(
        min(float(matured_free_bond_cny), max(0.0, float(current_bond_value_cny) - bond_floor_cny)),
        2,
    )
    new_satellite_slot_available = int(active_satellite_positions_count) < int(max_concurrent_satellite_positions)
    slot_ok_for_preload = new_satellite_slot_available if is_v233 else True
    should_preload_ammo = False
    recommended_preload_redeem_cny = 0.0
    if (
        not is_post_sweep_window
        and slot_ok_for_preload
        and stage1_pit_count >= 2
        and month_sat_buys_used < 2
        and sat_remaining_room_cny >= 200.0
    ):
        target_ammo_cny = min(preload_cap_cny, sat_remaining_room_cny)
        available_tactical_ammo = max(0.0, float(discretionary_wallet_cny))
        shortfall_ammo = round(max(0.0, target_ammo_cny - available_tactical_ammo), 2)
        if shortfall_ammo >= 300.0 and redeemable_bond_above_floor_cny >= 200.0:
            should_preload_ammo = True
            recommended_preload_redeem_cny = round(min(shortfall_ammo, redeemable_bond_above_floor_cny), 2)

    return {
        "erp_regime": erp_regime,
        "erp_regime_label": erp_regime_label,
        "sat_total_cap_pct": sat_total_cap_pct,
        "sat_single_cap_pct": sat_single_cap_pct,
        "sat_total_cap_cny": sat_total_cap_cny,
        "sat_single_cap_cny": sat_single_cap_cny,
        "sat_remaining_room_cny": sat_remaining_room_cny,
        "target_gold_pct": target_gold_pct,
        "gold_regime_label": gold_regime_label,
        "gold_monthly_buy_cap_cny": 1200.0,
        "gold_cashflow_share_cap": 0.60,
        "bond_floor_pct": bond_floor_pct,
        "bond_ceiling_pct": bond_ceiling_pct,
        "effective_bond_target_pct": effective_bond_target_pct,
        "extra_sweep_ammo_cny": extra_sweep_ammo_cny,
        "desired_tranche_cny": desired_tranche_cny,
        "channel_daily_cap_cny": round(float(channel_daily_cap_cny), 2),
        "effective_tranche_cny": effective_tranche_cny,
        "tranche_tier_label": tranche_tier_label,
        "stage1_pit_count": int(stage1_pit_count),
        "active_satellite_positions_count": int(active_satellite_positions_count),
        "max_concurrent_satellite_positions": int(max_concurrent_satellite_positions),
        "new_satellite_slot_available": new_satellite_slot_available,
        "should_preload_ammo": should_preload_ammo,
        "recommended_preload_redeem_cny": recommended_preload_redeem_cny,
        "redeemable_bond_above_floor_cny": redeemable_bond_above_floor_cny,
        "strategy_version": strategy_version,
    }


