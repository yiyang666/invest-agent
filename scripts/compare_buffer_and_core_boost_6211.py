"""Backtest ablation study for cashflow_6211 v2.0:
1) Authoritative 11-Fund Locked Core DCA Schedule (8 Daily + 2 Weekly Thu + 1 Monthly 1st Trading Day)
2) Initial & Ongoing Wallet Liquidity Buffer (活期宝常设机动缓冲垫 ¥1,200)
3) Managed-Pool Core Deep-Value Boost (定投底座不动 + 机动盘承担核心大底暴击增强)
4) 20-Fund Multi-Industry Satellite Universe + Anti-Zombie Gate (200d Vol >= 28%, 200d Ret >= -15%, No Underwater Doubling Below MA20) + Same-Theme Deduplication (同赛道去重)
5) Dynamic Risk Budgeting (Gold 5%~10% Dynamic, Satellite 0%~15% Dynamic, Short Bond 15%~35% Adaptive Reservoir)
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, timedelta
import json
import math
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from invest_agent.metrics.fund import load_nav_series
from invest_agent.metrics.rsi import simple_rsi
from invest_agent.data.identity import FundIdentityRegistry


# Authoritative 11-Fund Core DCA Schedule (locked in web_core_dca.sqlite3 Revision 12)
CORE_PLANS: tuple[tuple[str, str, int | None, float], ...] = (
    ("017641", "daily", None, 10.0),    # 摩根标普500指数(QDII)A
    ("019305", "daily", None, 10.0),    # 摩根标普500指数(QDII)C
    ("096001", "daily", None, 10.0),    # 大成标普500等权重指数(QDII)A
    ("008401", "daily", None, 10.0),    # 易方达标普500指数(QDII-LOF)C
    ("019441", "daily", None, 10.0),    # 摩根纳斯达克100指数(QDII)A
    ("016452", "daily", None, 10.0),    # 南方纳斯达克100指数(QDII)A
    ("019172", "daily", None, 10.0),    # 摩根纳斯达克100指数(QDII)C
    ("539003", "daily", None, 10.0),    # 建信富时100指数(QDII)A
    ("110020", "weekly", 4, 150.0),     # 易方达沪深300ETF联接A (周四)
    ("519981", "weekly", 4, 100.0),     # 长信标普100等权重指数(QDII) (周四)
    ("009051", "monthly", 1, 300.0),    # 易方达中证红利低波动ETF联接A (每月1日/首交易日)
)

# Authoritative 20-Fund Multi-Industry Satellite Pool (from config/satellite_industry_watchlist_v1.json)
SAT_POOL_20: tuple[tuple[str, str, str], ...] = (
    ("007300", "semiconductor", "半导体"),
    ("018896", "consumer_electronics", "消费电子"),
    ("020893", "robotics", "国证机器人"),
    ("014880", "robotics", "中证机器人"),
    ("019861", "sci_tech_broad", "科创100"),
    ("011035", "rare_metals", "稀土产业"),
    ("019087", "rare_metals", "稀有金属"),
    ("160646", "tech_platform", "沪港深科技"),
    ("100055", "tech_platform", "全球科技互联"),
    ("012636", "software", "全指软件"),
    ("016077", "agriculture", "中证农业"),
    ("017894", "healthcare", "纳指生科"),
    ("004069", "securities", "证券公司"),
    ("007817", "telecom", "通信设备"),
    ("012862", "new_energy", "电池主题"),
    ("012321", "software", "云计算指数增强"),  # quarantined; no replacement asset
    ("003017", "defense", "中证军工"),
    ("009067", "new_energy", "新能源汽车"),
    ("005063", "consumption", "家用电器"),
    ("001631", "consumption", "食品饮料"),
)


def calc_xirr(flows: list[tuple[date, float]]) -> float:
    t0 = flows[0][0]
    days = [(d - t0).days / 365.0 for d, _ in flows]
    amts = [a for _, a in flows]
    r = 0.10
    for _ in range(100):
        f_val = sum(a / ((1.0 + r) ** t) for a, t in zip(amts, days))
        df_val = sum(-t * a / ((1.0 + r) ** (t + 1.0)) for a, t in zip(amts, days))
        if abs(df_val) < 1e-12:
            break
        nr = max(-0.95, r - f_val / df_val)
        if abs(nr - r) < 1e-9:
            return nr
        r = nr
    return r


@dataclass
class Lot:
    fund_code: str
    confirm_date: date
    shares: float
    cost_nav: float


def load_fee_rules() -> dict[str, dict]:
    p = ROOT / "config/fund_fee_rules_v1.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    return {item["fund_code"]: item for item in data["funds"]}


def redemption_fee_rate(fee_rules: dict[str, dict], fund_code: str, holding_days: int) -> float:
    rule = fee_rules.get(fund_code)
    if not rule or not rule.get("redemption_fee_tiers"):
        return 0.015 if holding_days < 7 else (0.005 if holding_days < 30 else 0.0)
    for tier in rule["redemption_fee_tiers"]:
        lo = int(tier["minimum_holding_days_inclusive"])
        hi = tier["maximum_holding_days_exclusive"]
        if holding_days >= lo and (hi is None or holding_days < int(hi)):
            return float(tier["rate"])
    return float(rule["redemption_fee_tiers"][-1]["rate"])


def purchase_fee_rate(fee_rules: dict[str, dict], fund_code: str) -> float:
    rule = fee_rules.get(fund_code)
    if rule and rule.get("discounted_first_tier_purchase_fee_rate") is not None:
        return float(rule["discounted_first_tier_purchase_fee_rate"])
    return 0.0012


_PRECOMPUTED_CACHE: dict | None = None


def _get_precomputed() -> dict:
    identities = FundIdentityRegistry(ROOT)
    for code, _, _ in SAT_POOL_20:
        incident = next((i for i in identities.incidents if i["fund_code"] == code and i.get("quarantined")), None)
        if incident:
            raise ValueError("候选池身份事故尚未完成复核，禁止生成新的回测证据：" + incident["reason"])
    global _PRECOMPUTED_CACHE
    if _PRECOMPUTED_CACHE is not None:
        return _PRECOMPUTED_CACHE

    db = ROOT / "data/private/invest_agent.sqlite3"
    fee_rules = load_fee_rules()
    start_date = date(2024, 1, 1)
    end_date = date(2026, 9, 30)

    core_codes = [c for c, _, _, _ in CORE_PLANS]
    sat_codes = [c for c, _, _ in SAT_POOL_20]
    all_codes = sorted(set(core_codes + sat_codes + ["006932", "000216"]))

    unit_series = {}
    acc_with_rsi = {}
    for code in all_codes:
        u_pts = load_nav_series(db, fund_code=code, provider_id="akshare_eastmoney", as_of=end_date, nav_field="unit_nav")
        a_pts = load_nav_series(db, fund_code=code, provider_id="akshare_eastmoney", as_of=end_date, nav_field="accumulated_nav")
        unit_series[code] = u_pts
        vals = [float(p.nav) for p in a_pts]
        rsis = simple_rsi(vals, period=13)
        acc_with_rsi[code] = [(p.nav_date, float(p.nav), r) for p, r in zip(a_pts, rsis)]

    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        erp_pe_history = [
            (str(d), float(v))
            for d, v in conn.execute(
                "SELECT observation_date, value FROM market_numeric_observations "
                "WHERE series_id='index_valuation:000300:pe_ttm' ORDER BY observation_date"
            ).fetchall()
        ]
        erp_y10_history = [
            (str(d), float(v))
            for d, v in conn.execute(
                "SELECT observation_date, value FROM market_numeric_observations "
                "WHERE series_id='market_series:bond_yield:CN_10Y' ORDER BY observation_date"
            ).fetchall()
        ]

    all_trading_days = sorted(
        {
            p.nav_date
            for pts in unit_series.values()
            for p in pts
            if start_date <= p.nav_date <= end_date
        }
    )

    nav_at: dict[str, dict[date, float]] = {}
    for code, pts in unit_series.items():
        dates = [p.nav_date for p in pts]
        vals = [float(p.nav) for p in pts]
        m = {}
        for d in all_trading_days:
            idx = bisect_left(dates, d)
            if idx < len(dates) and dates[idx] == d:
                m[d] = vals[idx]
            elif idx > 0:
                m[d] = vals[idx - 1]
            else:
                m[d] = vals[0]
        nav_at[code] = m

    stats_at: dict[str, dict[date, dict]] = {c: {} for c in all_codes}
    for code in all_codes:
        pts = acc_with_rsi[code]
        p_dates = [x[0] for x in pts]
        p_navs = [x[1] for x in pts]
        p_rsis = [x[2] for x in pts]
        for d in all_trading_days:
            idx = bisect_left(p_dates, d)
            if idx < 25:
                stats_at[code][d] = {"ready": False}
                continue
            win_start = max(0, idx - 60)
            navs = p_navs[win_start:idx]
            rsis = [r for r in p_rsis[win_start:idx] if r is not None]
            cur = navs[-1]
            peak = max(navs)
            trough = min(navs)
            peak_idx = navs.index(peak)
            post_peak = navs[peak_idx:]
            trough_after_peak = min(post_peak)
            dd_from_peak = (peak - trough) / peak if peak > 0 else 0.0
            max_dd = (trough_after_peak / peak - 1.0) if peak > 0 else 0.0
            rebound = (cur - trough) / trough if trough > 0 else 0.0
            rebound_post = (cur / trough_after_peak - 1.0) if trough_after_peak > 0 else 0.0
            runup = (cur / trough - 1.0) if trough > 0 else 0.0
            cur_rsi = float(rsis[-1]) if rsis else 50.0
            min_rsi = float(min(rsis)) if rsis else 50.0

            ma5 = sum(p_navs[max(0, idx - 5):idx]) / min(5, idx)
            ma10 = sum(p_navs[max(0, idx - 10):idx]) / min(10, idx)
            ma20 = sum(p_navs[max(0, idx - 20):idx]) / min(20, idx)
            ma200 = sum(p_navs[max(0, idx - 200):idx]) / min(200, idx)

            vis200 = p_navs[max(0, idx - 200):idx]
            rets200 = [vis200[k] / vis200[k - 1] - 1.0 for k in range(1, len(vis200)) if vis200[k - 1] > 0]
            if len(rets200) > 20:
                m_r = sum(rets200) / len(rets200)
                vol200 = math.sqrt(sum((x - m_r) ** 2 for x in rets200) / (len(rets200) - 1)) * math.sqrt(252)
            else:
                vol200 = 0.25
            ret200 = (cur / vis200[0] - 1.0) if vis200 and vis200[0] > 0 else 0.0
            recent_20_high = max(p_navs[max(0, idx - 20):idx])
            pullback_20 = (recent_20_high - cur) / recent_20_high if recent_20_high > 0 else 0.0

            stats_at[code][d] = {
                "ready": True,
                "cur": cur,
                "dd_from_peak": dd_from_peak,
                "max_dd": max_dd,
                "rebound": rebound,
                "rebound_post": rebound_post,
                "runup": runup,
                "cur_rsi": cur_rsi,
                "min_rsi": min_rsi,
                "ma5": ma5,
                "ma10": ma10,
                "ma20": ma20,
                "ma200": ma200,
                "vol200": vol200,
                "ret200": ret200,
                "pullback_20": pullback_20,
            }

    erp_at: dict[date, float | None] = {}
    for d in all_trading_days:
        ds = d.isoformat()
        vis_pe = [v for dt_str, v in erp_pe_history if dt_str < ds]
        if not vis_pe or vis_pe[-1] <= 0:
            erp_at[d] = None
            continue
        pe = vis_pe[-1]
        vis_y10 = [v for dt_str, v in erp_y10_history if dt_str < ds]
        y10 = vis_y10[-1] if vis_y10 else 2.35
        erp_at[d] = 100.0 / pe - y10

    _PRECOMPUTED_CACHE = {
        "fee_rules": fee_rules,
        "all_codes": all_codes,
        "all_trading_days": all_trading_days,
        "nav_at": nav_at,
        "stats_at": stats_at,
        "erp_at": erp_at,
    }
    return _PRECOMPUTED_CACHE


def run_ablation(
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
    manual_plan_edits = 0
    daily_totals: list[tuple[date, float]] = []
    sat_harvested_once: dict[str, bool] = {c: False for c in sat_codes}

    def buy_fund(code: str, d: date, gross_cny: float) -> None:
        nonlocal total_purchase_fees
        if gross_cny < 1.0:
            return
        fee_r = purchase_fee_rate(fee_rules, code)
        fee = gross_cny * fee_r
        net = gross_cny - fee
        nav = nav_at[code][d]
        shares = math.floor((net / nav) * 100.0) / 100.0
        total_purchase_fees += fee
        lots[code].append(Lot(fund_code=code, confirm_date=d + timedelta(days=1), shares=shares, cost_nav=nav))
        shares_sum[code] += shares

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

    for d in all_trading_days:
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

        # 1) Authoritative 11-Fund Core DCA execution (Daily / Weekly Thu / Monthly 1st trading day)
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
                if wallet_cash < amt and shares_sum["006932"] * nav_at["006932"][d] >= 100.0:
                    got = redeem_fund("006932", d, max(200.0, amt - wallet_cash + 100.0), max_fee_rate=0.001, min_hold_days=7)
                    if got > 0:
                        bond_switch_redemptions += 1
                        wallet_cash += got
                spend = min(wallet_cash, amt)
                if spend >= 1.0:
                    wallet_cash -= spend
                    buy_fund(code, d, spend)

        pos_vals = {c: shares_sum[c] * nav_at[c][d] for c in all_codes}
        total_val = wallet_cash + sum(pos_vals.values())

        # Reserve wallet cash for remaining Core DCA debits in the current month
        rem_days_in_month = max(0, (28 - d.day) * 5 // 7)
        rem_weeks_in_month = max(0, (28 - d.day) // 7)
        reserved_for_core = rem_days_in_month * 80.0 + rem_weeks_in_month * 250.0
        discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)

        # 2) Satellite Two-Tier Profit Lock + Three-in-One Exit (Option A)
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
                    wallet_cash += proceeds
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
                    wallet_cash += proceeds
                    pos_vals[c] = shares_sum[c] * nav_at[c][d]

        if enable_three_in_one_exit:
            # Exit 2: Post-Harvest MA20 Breakdown Exit (winners that already harvested at least once and break below MA20)
            for c in sat_codes:
                if pos_vals[c] <= 50.0 or not sat_harvested_once[c]:
                    continue
                st = stats_at[c][d]
                if st["ready"] and st["cur"] < st["ma20"] and st["pullback_20"] >= 0.05:
                    proceeds = redeem_fund(c, d, pos_vals[c] + 10.0, max_fee_rate=0.0005, min_hold_days=30)
                    if proceeds > 10.0:
                        post_harvest_ma20_exits += 1
                        sat_harvested_once[c] = False
                        wallet_cash += proceeds
                        pos_vals[c] = shares_sum[c] * nav_at[c][d]

            # Exit 3: Month-End Zombie Regime Invalidation Exit (cut losers that fell below anti-zombie gate after >=30d fee-free period)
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
                            wallet_cash += proceeds
                            pos_vals[c] = shares_sum[c] * nav_at[c][d]

        # 3) Satellite Stage-2 Entry Evaluation across 20-Fund Multi-Industry Pool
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
                if st["vol200"] < 0.28:
                    continue
                if st["ret200"] < -0.15:
                    continue
                if pos_vals[c] >= total_val * single_sat_cap_pct:
                    continue
                if pos_vals[c] >= total_val * 0.05 and st["cur"] < st["ma20"]:
                    continue

            dd_score = min(100.0, (st["dd_from_peak"] / 0.35) * 100.0)
            exh_score = min(100.0, max(0.0, (40.0 - st["min_rsi"]) / 35.0 * 100.0)) * 0.85
            rec_score = min(100.0, max(0.0, (st["rebound"] / 0.10) * 100.0)) if st["rebound"] <= 0.12 else max(15.0, 100.0 - (st["rebound"] - 0.12) * 500.0)

            if anti_zombie:
                vol_score = min(100.0, max(0.0, (st["vol200"] - 0.18) / 0.22 * 100.0))
                rs_score = min(100.0, max(0.0, (st["ret200"] + 0.25) / 0.50 * 100.0))
                score = 0.25 * dd_score + 0.20 * exh_score + 0.15 * rec_score + 0.25 * vol_score + 0.15 * rs_score
            else:
                score = 0.40 * dd_score + 0.35 * exh_score + 0.25 * rec_score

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
                if sizing_mode == "fixed_1000":
                    desired = min(sat_cap_room, 1000.0 * len(selected))
                else:
                    desired_by_fund = []
                    for sc, c, _ in selected:
                        if sizing_mode == "proportional":
                            t = max(1000.0, total_val * proportional_tranche_pct)
                        elif sizing_mode == "regime_gated_100k":
                            if total_val >= 100000.0 and (
                                (erp_val is not None and erp_val >= 5.65 and sc >= 55.0)
                                or (pos_vals["006932"] > total_val * 0.25 and sc >= 60.0 and (erp_val is None or erp_val >= 5.35))
                            ):
                                t = min(3000.0, max(1000.0, total_val * 0.0175))
                            else:
                                t = 1000.0
                        elif sizing_mode == "regime_gated_50k":
                            if (erp_val is not None and erp_val >= 5.65 and sc >= 55.0) or (
                                pos_vals["006932"] > total_val * 0.25 and sc >= 60.0 and (erp_val is None or erp_val >= 5.35)
                            ):
                                t = min(3000.0, max(1000.0, total_val * 0.0175))
                            else:
                                t = 1000.0
                        else:
                            t = 1000.0
                        desired_by_fund.append(min(t, max(0.0, total_val * single_sat_cap_pct - pos_vals[c])))
                    desired = min(sat_cap_room, sum(desired_by_fund))
                if desired >= 200.0:
                    avail = min(discretionary_wallet, desired)
                    extra_from_bond = 0.0
                    if desired > avail + 100.0 and pos_vals["006932"] >= 200.0:
                        extra_from_bond = redeem_fund("006932", d, desired - avail, max_fee_rate=0.0, min_hold_days=30)
                        if extra_from_bond > 0:
                            bond_switch_redemptions += 1
                            pos_vals["006932"] = shares_sum["006932"] * nav_at["006932"][d]
                    deploy_total = avail + extra_from_bond
                    if deploy_total >= 100.0:
                        intramonth_sat_triggers += 1
                        wallet_cash -= avail
                        discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
                        per_fund = deploy_total / len(selected)
                        for _, c, th in selected:
                            month_sat_triggered_codes.add(c)
                            month_sat_triggered_themes.add(th)
                            buy_fund(c, d, per_fund)
                            pos_vals[c] = shares_sum[c] * nav_at[c][d]

        # 4) Priority 1.5: Managed-Pool Core Deep-Value Boost (定投底座不动 + 机动盘承担核心大底暴击增强)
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
                need_boost = sum(a for _, a in boost_targets)
                avail_w = min(discretionary_wallet, need_boost)
                from_bond = 0.0
                if avail_w < need_boost and pos_vals["006932"] >= 200.0:
                    from_bond = redeem_fund("006932", d, need_boost - avail_w, max_fee_rate=0.0, min_hold_days=30)
                    if from_bond > 0:
                        bond_switch_redemptions += 1
                        pos_vals["006932"] = shares_sum["006932"] * nav_at["006932"][d]
                total_boost = avail_w + from_bond
                if total_boost >= 200.0:
                    wallet_cash -= avail_w
                    discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
                    month_core_boost_done = True
                    core_boost_triggers += 1
                    core_boost_total_cny += total_boost
                    if boost_market == "cn":
                        last_cn_boost_date = d
                    else:
                        last_us_boost_date = d
                    for c, amt in boost_targets:
                        buy_fund(c, d, total_boost * (amt / need_boost))
                        pos_vals[c] = shares_sum[c] * nav_at[c][d]

        # 5) Month-End Single Sweep on or after 25th (Dynamic Gold 5%~10% + Overheat Harvest + Short Bond 006932 above ¥1,200 buffer)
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
                        wallet_cash += got
                        discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
                        pos_vals["000216"] = shares_sum["000216"] * nav_at["000216"][d]

            g_gap = max(0.0, total_val * target_gold_w - pos_vals["000216"])
            if g_gap >= 100.0 and discretionary_wallet > 200.0:
                g_amt = min(discretionary_wallet * 0.30, g_gap, 550.0)
                if g_amt >= 100.0:
                    wallet_cash -= g_amt
                    discretionary_wallet = max(0.0, wallet_cash - reserved_for_core)
                    buy_fund("000216", d, g_amt)
                    pos_vals["000216"] = shares_sum["000216"] * nav_at["000216"][d]

            effective_buffer = (
                min(2400.0, max(wallet_buffer_cny, total_val * 0.010))
                if sizing_mode in {"regime_gated_100k", "regime_gated_50k"} and total_val >= 100000.0
                else wallet_buffer_cny
            )
            excess_for_bond = wallet_cash - reserved_for_core - effective_buffer
            if excess_for_bond >= 100.0:
                buy_fund("006932", d, excess_for_bond)
                wallet_cash -= excess_for_bond
                pos_vals["006932"] = shares_sum["006932"] * nav_at["006932"][d]

        eod_val = wallet_cash + sum(pos_vals.values())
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
    for i, (d, val) in enumerate(daily_totals):
        if i > 0:
            prev_val = daily_totals[i - 1][1]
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
        "final_value_cny": round(final_val, 2),
        "total_contributions_cny": round(sum(-a for _, a in cashflows), 2),
        "xirr_pct": round(xirr_val, 3),
        "twr_cumulative_pct": round((twr - 1.0) * 100.0, 2),
        "annualized_vol_pct": round(vol_pct, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe": round(sharpe, 3),
        "calmar": round(calmar, 3),
        "total_purchase_fees_cny": round(total_purchase_fees, 2),
        "total_redemption_fees_cny": round(total_redemption_fees, 2),
        "intramonth_sat_triggers": intramonth_sat_triggers,
        "profit_lock_redemptions": profit_lock_redemptions,
        "tail_cleanup_exits": tail_cleanup_exits,
        "post_harvest_ma20_exits": post_harvest_ma20_exits,
        "zombie_regime_exits": zombie_regime_exits,
        "gold_overheat_harvests": gold_overheat_harvests,
        "active_satellites_end": active_satellites_end,
        "bond_switch_redemptions": bond_switch_redemptions,
        "core_boost_triggers": core_boost_triggers,
        "core_boost_total_cny": round(core_boost_total_cny, 2),
        "manual_plan_edits": manual_plan_edits,
    }


def main() -> None:
    configs = [
        {
            "label": "1. 11基核心定投 + 20基全池无过滤 (无缓冲垫 Buffer=0)",
            "wallet_buffer_cny": 0.0,
            "core_mode": "managed_deep_value_boost",
            "anti_zombie": False,
            "dedup_theme": False,
            "single_sat_cap_pct": 0.05,
            "enable_three_in_one_exit": False,
            "enable_gold_harvest": False,
        },
        {
            "label": "2. 11基核心定投 + 20基全池无过滤 (初始及常设缓冲 ¥1,200)",
            "wallet_buffer_cny": 1200.0,
            "core_mode": "managed_deep_value_boost",
            "anti_zombie": False,
            "dedup_theme": False,
            "single_sat_cap_pct": 0.05,
            "enable_three_in_one_exit": False,
            "enable_gold_harvest": False,
        },
        {
            "label": "3. 11基核心定投 + 20基防僵尸门禁 (允许同赛道双买)",
            "wallet_buffer_cny": 1200.0,
            "core_mode": "managed_deep_value_boost",
            "anti_zombie": True,
            "dedup_theme": False,
            "single_sat_cap_pct": 0.05,
            "enable_three_in_one_exit": False,
            "enable_gold_harvest": False,
        },
        {
            "label": "4. 6211 v2.0 (防僵尸+同赛道去重+单只5%+无三合一清仓)",
            "wallet_buffer_cny": 1200.0,
            "core_mode": "managed_deep_value_boost",
            "anti_zombie": True,
            "dedup_theme": True,
            "single_sat_cap_pct": 0.05,
            "enable_three_in_one_exit": False,
            "enable_gold_harvest": False,
        },
        {
            "label": "5. ★6211 v2.1 终极收敛 (选项A: 单只7.5%+双档止盈+三合一清仓+黄金回流)",
            "wallet_buffer_cny": 1200.0,
            "core_mode": "managed_deep_value_boost",
            "anti_zombie": True,
            "dedup_theme": True,
            "single_sat_cap_pct": 0.075,
            "enable_three_in_one_exit": True,
            "enable_gold_harvest": True,
        },
    ]
    print(
        f"{'回测方案':<64} | {'XIRR%':>7} | {'TWR%':>7} | {'MaxDD%':>7} | {'Sharpe':>6} | {'Calmar':>6} | {'止盈数':>6} | {'清仓数':>6} | {'期末只数':>6} | {'期末终值(元)':>11}"
    )
    print("-" * 160)
    for cfg in configs:
        res = run_ablation(**cfg)
        exits = res["tail_cleanup_exits"] + res["post_harvest_ma20_exits"] + res["zombie_regime_exits"]
        print(
            f"{res['label']:<64} | {res['xirr_pct']:>7.3f} | {res['twr_cumulative_pct']:>7.2f} | "
            f"{res['max_drawdown_pct']:>7.2f} | {res['sharpe']:>6.3f} | {res['calmar']:>6.3f} | "
            f"{res['profit_lock_redemptions']:>6d} | {exits:>6d} | "
            f"{res['active_satellites_end']:>6d} | {res['final_value_cny']:>11.2f}"
        )


if __name__ == "__main__":
    main()
