"""Deterministic Realistic Settlement & Buffer Ablation Engine for cashflow_6211 v2.1.

Models realistic off-exchange public fund settlement mechanics under Chinese fund regulations:
- Short Bond (006932): Confirmed on T+1, cash arrives at 活期宝 on T+2
- Gold ETF Feeder (000216): Confirmed on T+1, cash arrives at 活期宝 on T+2
- Satellite ETF Feeders (20-fund pool): Confirmed on T+1, cash arrives at 活期宝 on T+3
- QDII Overseas Funds: Confirmed on T+2, cash arrives at 活期宝 on T+7
- Pending Settlement Queue strictly preserves asset conservation (receivables tracked as portfolio assets)
- Discretionary wallet cash acts as bridge financing (垫资) to buy on Day T immediately
- When buffer is insufficient, purchases must wait T+2 for bond redemption proceeds,
  suffering price slippage or missing overchased signals.
- Rigid Core DCA auto-debit failure is tracked when settled wallet cash is exhausted.
"""

from __future__ import annotations

import argparse
import calendar
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.compare_buffer_and_core_boost_6211 import (
    _get_precomputed,
    SAT_POOL_20,
    CORE_PLANS,
    Lot,
    purchase_fee_rate,
    redemption_fee_rate,
    calc_xirr,
)


@dataclass
class PendingSettlement:
    fund_code: str
    order_idx: int
    arrival_idx: int
    net_cny: float
    label: str


@dataclass
class PendingBuy:
    fund_code: str
    theme: str
    target_cny: float
    signal_idx: int
    signal_nav: float
    ready_idx: int  # trading day index when cash arrives and buy can execute


def run_realistic_settlement_ablation(
    *,
    label: str,
    wallet_buffer_cny: float = 1200.0,
    core_mode: str = "managed_deep_value_boost",
    anti_zombie: bool = True,
    dedup_theme: bool = True,
    single_sat_cap_pct: float = 0.075,
    enable_three_in_one_exit: bool = True,
    enable_gold_harvest: bool = True,
    initial_bond_capital_cny: float = 0.0,
    sizing_mode: str = "fixed_1000",
    proportional_tranche_pct: float = 0.02,
    wallet_annual_yield: float = 0.016,
    delayed_buy_mode: Literal["execute_with_slippage", "strict_reject"] = "execute_with_slippage",
) -> dict:
    pre = _get_precomputed()
    fee_rules = pre["fee_rules"]
    all_codes = pre["all_codes"]
    all_trading_days = pre["all_trading_days"]
    nav_at = pre["nav_at"]
    stats_at = pre["stats_at"]
    erp_at = pre["erp_at"]

    sat_codes = [c for c, _, _ in SAT_POOL_20]
    sat_themes = {c: t for c, t, _ in SAT_POOL_20}

    lots: dict[str, list[Lot]] = {c: [] for c in all_codes}
    shares_sum: dict[str, float] = {c: 0.0 for c in all_codes}

    init_buffer = float(wallet_buffer_cny) if wallet_buffer_cny > 0 else 0.0
    wallet_cash = init_buffer
    cashflows: list[tuple[date, float]] = []
    if init_buffer + initial_bond_capital_cny > 0:
        cashflows.append((all_trading_days[0], -(init_buffer + initial_bond_capital_cny)))

    total_purchase_fees = 0.0
    if initial_bond_capital_cny > 0:
        init_d = all_trading_days[0]
        fee_r0 = purchase_fee_rate(fee_rules, "006932")
        fee0 = initial_bond_capital_cny * fee_r0
        net0 = initial_bond_capital_cny - fee0
        nav0 = nav_at["006932"][init_d]
        sh0 = math.floor((net0 / nav0) * 100.0) / 100.0
        total_purchase_fees += fee0
        lots["006932"].append(Lot(fund_code="006932", confirm_date=init_d + timedelta(days=1), shares=sh0, cost_nav=nav0))
        shares_sum["006932"] += sh0

    total_redemption_fees = 0.0
    intramonth_sat_triggers = 0
    core_boost_triggers = 0
    core_boost_total_cny = 0.0
    profit_lock_redemptions = 0
    tail_cleanup_exits = 0
    post_harvest_ma20_exits = 0
    zombie_regime_exits = 0
    gold_overheat_harvests = 0
    bond_switch_redemptions = 0

    # Settlement tracking metrics
    immediate_sat_buys = 0
    delayed_sat_buys = 0
    missed_sat_buys = 0
    slippage_cost_cny = 0.0
    core_dca_shortfall_count = 0
    core_dca_shortfall_cny = 0.0

    daily_totals: list[tuple[date, float]] = []
    sat_harvested_once: dict[str, bool] = {c: False for c in sat_codes}

    pending_settlements: list[PendingSettlement] = []
    pending_buys: list[PendingBuy] = []

    def buy_fund(code: str, d: date, gross_cny: float) -> float:
        nonlocal total_purchase_fees
        if gross_cny < 1.0:
            return 0.0
        fee_r = purchase_fee_rate(fee_rules, code)
        fee = gross_cny * fee_r
        net = gross_cny - fee
        nav = nav_at[code][d]
        shares = math.floor((net / nav) * 100.0) / 100.0
        total_purchase_fees += fee
        lots[code].append(Lot(fund_code=code, confirm_date=d + timedelta(days=1), shares=shares, cost_nav=nav))
        shares_sum[code] += shares
        return shares

    def redeem_fund(
        code: str,
        d: date,
        target_cny: float,
        *,
        max_fee_rate: float = 0.0005,
        min_hold_days: int = 7,
        min_net_gain_pct: float | None = None,
    ) -> float:
        nonlocal total_redemption_fees
        nav = nav_at[code][d]
        rem: list[Lot] = []
        net_proceeds = 0.0
        sh_total = 0.0
        for lot in lots[code]:
            hold_days = (d - lot.confirm_date).days
            fee_r = redemption_fee_rate(fee_rules, code, max(0, hold_days))
            gross_val = lot.shares * nav
            net_gain = (nav * (1.0 - fee_r)) / lot.cost_nav - 1.0
            eligible = (
                hold_days >= min_hold_days
                and fee_r <= max_fee_rate
                and (min_net_gain_pct is None or net_gain >= min_net_gain_pct)
            )
            if eligible and net_proceeds < target_cny and gross_val > 0:
                need_ratio = min(1.0, (target_cny - net_proceeds) / (gross_val * (1.0 - fee_r)))
                redeem_shares = round(lot.shares * need_ratio, 2)
                if redeem_shares > 0:
                    g = redeem_shares * nav
                    fee = g * fee_r
                    total_redemption_fees += fee
                    net_proceeds += g - fee
                    left_shares = round(lot.shares - redeem_shares, 2)
                    if left_shares > 0.001:
                        rem.append(Lot(fund_code=code, confirm_date=lot.confirm_date, shares=left_shares, cost_nav=lot.cost_nav))
                        sh_total += left_shares
                else:
                    rem.append(lot)
                    sh_total += lot.shares
            else:
                rem.append(lot)
                sh_total += lot.shares
        lots[code] = rem
        shares_sum[code] = sh_total
        return net_proceeds

    current_month: tuple[int, int] | None = None
    month_swept = False
    month_sat_triggered_codes: set[str] = set()
    month_sat_triggered_themes: set[str] = set()
    month_core_boost_done = False
    month_monthly_dca_done = False
    last_cn_boost_date: date | None = None
    last_us_boost_date: date | None = None

    for i, d in enumerate(all_trading_days):
        # 0) Settle incoming pending cash at start of Day d
        arrived = [p for p in pending_settlements if p.arrival_idx <= i]
        pending_settlements = [p for p in pending_settlements if p.arrival_idx > i]
        for p in arrived:
            wallet_cash += p.net_cny

        ym = (d.year, d.month)
        if ym != current_month:
            current_month = ym
            month_swept = False
            month_sat_triggered_codes = set()
            month_sat_triggered_themes = set()
            month_core_boost_done = False
            month_monthly_dca_done = False
            wallet_cash += 5000.0
            cashflows.append((d, -5000.0))

        if wallet_cash > 0:
            wallet_cash *= (1.0 + wallet_annual_yield / 252.0)

        # 0.5) Execute pending delayed buys whose bond funds have arrived on Day d
        ready_buys = [pb for pb in pending_buys if pb.ready_idx <= i]
        pending_buys = [pb for pb in pending_buys if pb.ready_idx > i]
        for pb in ready_buys:
            st = stats_at[pb.fund_code][d]
            overchased = (st["ready"] and (st["rebound"] > 0.18 or st["cur_rsi"] > 70.0))
            if delayed_buy_mode == "execute_with_slippage" and not overchased and wallet_cash >= pb.target_cny:
                # Execute buy at today's NAV
                wallet_cash -= pb.target_cny
                buy_fund(pb.fund_code, d, pb.target_cny)
                delayed_sat_buys += 1
                cur_nav = nav_at[pb.fund_code][d]
                slippage = (cur_nav / pb.signal_nav - 1.0) * pb.target_cny
                slippage_cost_cny += slippage
                month_sat_triggered_codes.add(pb.fund_code)
                month_sat_triggered_themes.add(pb.theme)
            else:
                missed_sat_buys += 1

        # 1) Core DCA execution from settled wallet cash
        for code, cadence, day_param, amt in CORE_PLANS:
            due = False
            if cadence == "daily":
                due = True
            elif cadence == "weekly" and d.weekday() == (day_param - 1):
                due = True
            elif cadence == "monthly" and not month_monthly_dca_done:
                due = True
                month_monthly_dca_done = True
            if due:
                if wallet_cash >= amt:
                    wallet_cash -= amt
                    buy_fund(code, d, amt)
                else:
                    # Insufficient cash in wallet! In reality, auto-debit fails.
                    spend = max(0.0, wallet_cash)
                    shortfall = amt - spend
                    if spend >= 1.0:
                        wallet_cash = 0.0
                        buy_fund(code, d, spend)
                    core_dca_shortfall_count += 1
                    core_dca_shortfall_cny += shortfall
                    # Emergency redemption of bond (takes T+2 to arrive, cannot save today's DCA)
                    if shares_sum["006932"] * nav_at["006932"][d] >= 200.0:
                        got = redeem_fund("006932", d, max(200.0, shortfall + 100.0), max_fee_rate=0.001, min_hold_days=7)
                        if got > 0:
                            bond_switch_redemptions += 1
                            pending_settlements.append(PendingSettlement("006932", i, i + 2, got, "dca_emergency_rescue"))

        pos_vals = {c: shares_sum[c] * nav_at[c][d] for c in all_codes}
        pending_cny_total = sum(p.net_cny for p in pending_settlements)
        total_val = wallet_cash + pending_cny_total + sum(pos_vals.values())

        # Exact calendar remaining reservation for core DCA
        last_day = calendar.monthrange(d.year, d.month)[1]
        rem_weekdays = sum(1 for d_num in range(d.day + 1, last_day + 1) if date(d.year, d.month, d_num).weekday() < 5)
        rem_thursdays = sum(1 for d_num in range(d.day + 1, last_day + 1) if date(d.year, d.month, d_num).weekday() == 3)
        reserved_for_core = rem_weekdays * 80.0 + rem_thursdays * 250.0
        discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)

        # 2) Satellite Exits: proceeds take T+3 trading days to settle into wallet
        min_pos_gate = 50.0 if enable_three_in_one_exit else 150.0
        for c in sat_codes:
            if pos_vals[c] <= min_pos_gate:
                continue
            st = stats_at[c][d]
            if not st["ready"]:
                continue
            if st["runup"] >= 0.18 and st["cur_rsi"] >= 70.0:
                is_tail = enable_three_in_one_exit and (pos_vals[c] * 0.50) < 150.0
                target_amt = pos_vals[c] + 10.0 if is_tail else pos_vals[c] * 0.50
                proceeds = redeem_fund(c, d, target_amt, max_fee_rate=0.0005, min_hold_days=30, min_net_gain_pct=0.10)
                if proceeds > 10.0:
                    profit_lock_redemptions += 1
                    if is_tail:
                        tail_cleanup_exits += 1
                    sat_harvested_once[c] = shares_sum[c] * nav_at[c][d] > 50.0
                    pending_settlements.append(PendingSettlement(c, i, i + 3, proceeds, "sat_profit_lock_18"))
                    pos_vals[c] = shares_sum[c] * nav_at[c][d]
                    continue
            if st["runup"] >= 0.25 and st["cur_rsi"] >= 75.0:
                is_tail = enable_three_in_one_exit and (pos_vals[c] * 0.50) < 150.0
                target_amt = pos_vals[c] + 10.0 if is_tail else pos_vals[c] * 0.50
                proceeds = redeem_fund(c, d, target_amt, max_fee_rate=0.005, min_hold_days=7, min_net_gain_pct=0.14)
                if proceeds > 10.0:
                    profit_lock_redemptions += 1
                    if is_tail:
                        tail_cleanup_exits += 1
                    sat_harvested_once[c] = shares_sum[c] * nav_at[c][d] > 50.0
                    pending_settlements.append(PendingSettlement(c, i, i + 3, proceeds, "sat_profit_lock_25"))
                    pos_vals[c] = shares_sum[c] * nav_at[c][d]

        if enable_three_in_one_exit:
            for c in sat_codes:
                if pos_vals[c] <= 50.0 or not sat_harvested_once[c]:
                    continue
                st = stats_at[c][d]
                if st["ready"] and st["cur"] < st["ma20"] and st["pullback_20"] >= 0.05:
                    proceeds = redeem_fund(c, d, pos_vals[c] + 10.0, max_fee_rate=0.0005, min_hold_days=30)
                    if proceeds > 10.0:
                        post_harvest_ma20_exits += 1
                        sat_harvested_once[c] = False
                        pending_settlements.append(PendingSettlement(c, i, i + 3, proceeds, "sat_ma20_exit"))
                        pos_vals[c] = shares_sum[c] * nav_at[c][d]

            if d.day >= 25 and not month_swept:
                for c in sat_codes:
                    if pos_vals[c] <= 50.0:
                        continue
                    st = stats_at[c][d]
                    if st["ready"] and (st["vol200"] < 0.28 or st["ret200"] < -0.15) and st["cur"] < st["ma20"]:
                        proceeds = redeem_fund(c, d, pos_vals[c] + 10.0, max_fee_rate=0.0005, min_hold_days=30)
                        if proceeds > 10.0:
                            zombie_regime_exits += 1
                            sat_harvested_once[c] = False
                            pending_settlements.append(PendingSettlement(c, i, i + 3, proceeds, "sat_zombie_exit"))
                            pos_vals[c] = shares_sum[c] * nav_at[c][d]

        # 3) Satellite Entry Selection
        erp_val = erp_at[d]
        effective_rebound_min = 0.02 if (erp_val is not None and erp_val >= 5.80) else (0.04 if (erp_val is not None and erp_val <= 5.25) else 0.03)

        candidates: list[tuple[float, str, str]] = []
        for c in sat_codes:
            if c in month_sat_triggered_codes:
                continue
            theme = sat_themes[c]
            if dedup_theme and theme in month_sat_triggered_themes:
                continue
            st = stats_at[c][d]
            if not st["ready"]:
                continue

            is_trough = (st["min_rsi"] <= 35.0) or (st["dd_from_peak"] >= 0.15)
            is_rebound = st["rebound"] >= effective_rebound_min
            trailing_lock = (st["rebound"] >= 0.18) or (st["rebound"] >= 0.14 and st["pullback_20"] >= 0.03)
            not_overchased = (st["rebound"] <= 0.18) and (st["cur_rsi"] <= 70.0) and not trailing_lock
            momentum_ok = (st["cur"] >= st["ma5"]) or (st["ma5"] >= st["ma10"]) or (st["cur_rsi"] >= st["min_rsi"] + 5.0)

            if not (is_trough and is_rebound and not_overchased and momentum_ok):
                continue

            if anti_zombie:
                if st["vol200"] < 0.28 or st["ret200"] < -0.15:
                    continue
                if pos_vals[c] >= total_val * single_sat_cap_pct:
                    continue
                if pos_vals[c] >= total_val * 0.05 and st["cur"] < st["ma20"]:
                    continue

            dd_score = min(100.0, (st["dd_from_peak"] / 0.35) * 100.0)
            exh_score = min(100.0, max(0.0, (40.0 - st["min_rsi"]) / 35.0 * 100.0)) * 0.85
            rec_score = min(100.0, max(0.0, (st["rebound"] / 0.10) * 100.0)) if st["rebound"] <= 0.12 else max(15.0, 100.0 - (st["rebound"] - 0.12) * 500.0)
            vol_score = min(100.0, max(0.0, (st["vol200"] - 0.18) / 0.22 * 100.0))
            rs_score = min(100.0, max(0.0, (st["ret200"] + 0.25) / 0.50 * 100.0))
            score = 0.25 * dd_score + 0.20 * exh_score + 0.15 * rec_score + 0.25 * vol_score + 0.15 * rs_score

            candidates.append((score, c, theme))

        if candidates and len(month_sat_triggered_codes) < 2:
            candidates.sort(key=lambda x: (-x[0], x[1]))
            selected: list[tuple[float, str, str]] = []
            for sc, c, th in candidates:
                if len(month_sat_triggered_codes) + len(selected) >= 2:
                    break
                if dedup_theme and (th in month_sat_triggered_themes or any(x[2] == th for x in selected)):
                    continue
                selected.append((sc, c, th))

            if selected:
                cur_sat_total = sum(pos_vals[c] for c in sat_codes)
                sat_cap_room = max(0.0, total_val * 0.15 - cur_sat_total)
                desired_total = min(sat_cap_room, 1000.0 * len(selected))
                target_per_fund = desired_total / len(selected) if selected else 0.0

                if desired_total >= 200.0:
                    intramonth_sat_triggers += 1
                    # Available liquid buffer in wallet
                    avail_liquid = min(discretionary_wallet, desired_total)
                    shortfall = desired_total - avail_liquid

                    # 1. Spend available liquid buffer immediately today
                    if avail_liquid >= 200.0:
                        funds_to_buy_now = len(selected) if avail_liquid >= desired_total else 1
                        immediate_per_fund = avail_liquid / funds_to_buy_now
                        for idx in range(funds_to_buy_now):
                            _, sc_code, sc_theme = selected[idx]
                            wallet_cash -= immediate_per_fund
                            buy_fund(sc_code, d, immediate_per_fund)
                            immediate_sat_buys += 1
                            month_sat_triggered_codes.add(sc_code)
                            month_sat_triggered_themes.add(sc_theme)
                            pos_vals[sc_code] = shares_sum[sc_code] * nav_at[sc_code][d]

                    # 2. If shortfall > 0, redeem bond 006932; cash arrives on T+2
                    if shortfall >= 100.0 and pos_vals["006932"] >= 200.0:
                        bond_proceeds = redeem_fund("006932", d, shortfall, max_fee_rate=0.0, min_hold_days=30)
                        if bond_proceeds > 0:
                            bond_switch_redemptions += 1
                            pending_settlements.append(PendingSettlement("006932", i, i + 2, bond_proceeds, "bond_to_sat_buffer"))
                            # If buffer was not enough to buy today, queue pending buy for T+2
                            unbought_funds = [s for s in selected if s[1] not in month_sat_triggered_codes]
                            for _, unb_code, unb_theme in unbought_funds:
                                pending_buys.append(
                                    PendingBuy(
                                        fund_code=unb_code,
                                        theme=unb_theme,
                                        target_cny=target_per_fund,
                                        signal_idx=i,
                                        signal_nav=nav_at[unb_code][d],
                                        ready_idx=i + 2,
                                    )
                                )

        # 4) Priority 1.5: Core Deep-Value Boost
        if core_mode == "managed_deep_value_boost" and not month_core_boost_done:
            csi_st = stats_at["110020"][d]
            sp_st = stats_at["017641"][d]
            boost_targets: list[tuple[str, float]] = []
            boost_market = ""
            if (
                (last_cn_boost_date is None or (d - last_cn_boost_date).days >= 60)
                and erp_val is not None
                and erp_val >= 6.15
                and csi_st["ready"]
                and csi_st["max_dd"] <= -0.075
                and csi_st["min_rsi"] <= 36.0
                and 0.02 <= csi_st["rebound_post"] <= 0.08
            ):
                boost_targets = [("110020", 600.0), ("009051", 400.0)]
                boost_market = "cn"
            elif (
                (last_us_boost_date is None or (d - last_us_boost_date).days >= 60)
                and sp_st["ready"]
                and sp_st["max_dd"] <= -0.095
                and sp_st["min_rsi"] <= 34.0
                and 0.02 <= sp_st["rebound_post"] <= 0.08
            ):
                boost_targets = [("017641", 500.0), ("019441", 500.0)]
                boost_market = "us"

            if boost_targets:
                need_boost = sum(amt for _, amt in boost_targets)
                avail_w = min(discretionary_wallet, need_boost)
                from_bond = 0.0
                if avail_w < need_boost and pos_vals["006932"] >= 200.0:
                    from_bond = redeem_fund("006932", d, need_boost - avail_w, max_fee_rate=0.0, min_hold_days=30)
                    if from_bond > 0:
                        bond_switch_redemptions += 1
                        pending_settlements.append(PendingSettlement("006932", i, i + 2, from_bond, "bond_to_core_boost"))
                if avail_w >= 200.0:
                    wallet_cash -= avail_w
                    month_core_boost_done = True
                    core_boost_triggers += 1
                    core_boost_total_cny += avail_w
                    if boost_market == "cn":
                        last_cn_boost_date = d
                    else:
                        last_us_boost_date = d
                    for c, amt in boost_targets:
                        buy_fund(c, d, avail_w * (amt / need_boost))
                        pos_vals[c] = shares_sum[c] * nav_at[c][d]

        # 5) Month-End Sweep on or after 25th
        if d.day >= 25 and not month_swept:
            month_swept = True
            g_st = stats_at["000216"][d]
            cur_sat_total = sum(pos_vals[c] for c in sat_codes)
            if not g_st["ready"] or g_st["cur_rsi"] >= 75.0 or g_st["cur"] < g_st["ma200"] or cur_sat_total >= total_val * 0.10:
                target_gold_w = 0.05
            elif g_st["cur"] >= g_st["ma200"] and g_st["cur_rsi"] <= 55.0:
                target_gold_w = 0.10
            else:
                target_gold_w = 0.10 if (erp_val is not None and erp_val <= 5.25) else 0.075

            if enable_gold_harvest and pos_vals["000216"] > total_val * 0.09 and g_st["ready"] and g_st["cur_rsi"] >= 75.0:
                excess_gold = pos_vals["000216"] - total_val * 0.075
                if excess_gold >= 200.0:
                    got = redeem_fund("000216", d, excess_gold, max_fee_rate=0.0005, min_hold_days=30)
                    if got > 0:
                        gold_overheat_harvests += 1
                        pending_settlements.append(PendingSettlement("000216", i, i + 2, got, "gold_overheat_harvest"))
                        pos_vals["000216"] = shares_sum["000216"] * nav_at["000216"][d]

            discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
            g_gap = max(0.0, total_val * target_gold_w - pos_vals["000216"])
            if g_gap >= 100.0 and discretionary_wallet > 200.0:
                g_amt = min(discretionary_wallet * 0.30, g_gap, 550.0)
                if g_amt >= 100.0:
                    wallet_cash -= g_amt
                    discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
                    buy_fund("000216", d, g_amt)
                    pos_vals["000216"] = shares_sum["000216"] * nav_at["000216"][d]

            effective_buffer = wallet_buffer_cny
            excess_for_bond = wallet_cash - reserved_for_core - effective_buffer
            if excess_for_bond >= 100.0:
                buy_fund("006932", d, excess_for_bond)
                wallet_cash -= excess_for_bond
                pos_vals["006932"] = shares_sum["006932"] * nav_at["006932"][d]

        pending_cny_total = sum(p.net_cny for p in pending_settlements)
        eod_val = wallet_cash + pending_cny_total + sum(pos_vals.values())
        daily_totals.append((d, eod_val))

    final_date, final_val = daily_totals[-1]
    xirr_flows = list(cashflows) + [(final_date, final_val)]
    xirr_val = calc_xirr(xirr_flows) * 100.0

    peak = 0.0
    max_dd = 0.0
    daily_rets = []
    flows_by_day: dict[date, float] = {}
    for d, amt in cashflows:
        flows_by_day[d] = flows_by_day.get(d, 0.0) + (-amt)

    twr = 1.0
    for idx, (d, val) in enumerate(daily_totals):
        if idx > 0:
            prev_val = daily_totals[idx - 1][1]
            ext = flows_by_day.get(d, 0.0)
            denom = prev_val + ext
            r = (val - denom) / denom if denom > 0 else 0.0
            daily_rets.append(r)
            twr *= (1.0 + r)
        peak = max(peak, twr)
        dd = (twr / peak - 1.0) * 100.0
        max_dd = min(max_dd, dd)

    mean_r = sum(daily_rets) / len(daily_rets)
    std_r = math.sqrt(sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1))
    vol_pct = std_r * math.sqrt(252) * 100.0
    sharpe = (mean_r / std_r) * math.sqrt(252) if std_r > 0 else 0.0
    ann_twr = (twr ** (252.0 / len(daily_rets)) - 1.0) * 100.0
    calmar = ann_twr / abs(max_dd) if max_dd < 0 else 0.0
    active_satellites_end = sum(1 for c in sat_codes if shares_sum[c] * nav_at[c][final_date] >= 50.0)

    return {
        "label": label,
        "wallet_buffer_cny": wallet_buffer_cny,
        "final_value_cny": round(final_val, 2),
        "total_contributions_cny": round(sum(-a for _, a in cashflows), 2),
        "xirr_pct": round(xirr_val, 3),
        "twr_cumulative_pct": round((twr - 1.0) * 100.0, 2),
        "annualized_vol_pct": round(vol_pct, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": round(sharpe, 3),
        "calmar": round(calmar, 3),
        "immediate_sat_buys": immediate_sat_buys,
        "delayed_sat_buys": delayed_sat_buys,
        "missed_sat_buys": missed_sat_buys,
        "slippage_cost_cny": round(slippage_cost_cny, 2),
        "core_dca_shortfall_count": core_dca_shortfall_count,
        "core_dca_shortfall_cny": round(core_dca_shortfall_cny, 2),
        "profit_lock_redemptions": profit_lock_redemptions,
        "tail_cleanup_exits": tail_cleanup_exits,
        "post_harvest_ma20_exits": post_harvest_ma20_exits,
        "zombie_regime_exits": zombie_regime_exits,
        "gold_overheat_harvests": gold_overheat_harvests,
        "active_satellites_end": active_satellites_end,
        "bond_switch_redemptions": bond_switch_redemptions,
        "core_boost_triggers": core_boost_triggers,
        "core_boost_total_cny": round(core_boost_total_cny, 2),
    }


def main():
    parser = argparse.ArgumentParser(description="Deterministic Realistic Settlement & Buffer Ablation Engine")
    parser.add_argument("--json", action="store_true", help="Output JSON results")
    parser.add_argument("--mode", choices=["execute_with_slippage", "strict_reject"], default="execute_with_slippage")
    parser.add_argument("--buffer", type=float, default=None, help="Test a specific buffer size (e.g. 1200, 2000, 2400)")
    args = parser.parse_args()

    buffer_levels = [0.0, 600.0, 1200.0, 1800.0, 2000.0, 2400.0, 3000.0] if args.buffer is None else [args.buffer]

    results = []
    for buf in buffer_levels:
        res = run_realistic_settlement_ablation(
            label=f"Buffer={int(buf)}元",
            wallet_buffer_cny=buf,
            delayed_buy_mode=args.mode,
        )
        results.append(res)

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return

    mode_desc = "延后T+2到账补买 (承担净值滑点)" if args.mode == "execute_with_slippage" else "严格不追高 (当天无垫资则放弃)"
    print(f"=== 真实结算回测 (模式: {mode_desc}) ===")
    print(f"{'缓冲垫规模':<16} | {'XIRR%':>7} | {'TWR%':>7} | {'MaxDD%':>7} | {'Sharpe':>6} | {'即时买入':>6} | {'延后/错失':>7} | {'滑点损失':>8} | {'定投断缴':>6} | {'期末资产':>10}")
    print("-" * 115)
    for res in results:
        delay_or_miss = res["delayed_sat_buys"] if args.mode == "execute_with_slippage" else res["missed_sat_buys"]
        print(
            f"{res['label']:<16} | {res['xirr_pct']:>7.3f} | {res['twr_cumulative_pct']:>7.2f} | "
            f"{res['max_drawdown_pct']:>7.2f} | {res['sharpe']:>6.3f} | {res['immediate_sat_buys']:>6d} | "
            f"{delay_or_miss:>7d} | {res['slippage_cost_cny']:>8.2f} | "
            f"{res['core_dca_shortfall_count']:>6d} | "
            f"{res['final_value_cny']:>10.2f}"
        )


if __name__ == "__main__":
    main()
