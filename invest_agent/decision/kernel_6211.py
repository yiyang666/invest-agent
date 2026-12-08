"""Stateful, account-aware daily operational kernel for cashflow_6211 v2.1.

Maps the exact backtest state machine (compare_buffer_and_core_boost_6211.py)
onto the user's real portfolio snapshot, monthly trade reconciliation, locked
Core DCA schedule, fee rules, and persistent runtime state.
Never calls real trading APIs; outputs structured daily instructions for human
execution and Feishu morning push.
"""

from __future__ import annotations

import calendar
import hashlib
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from invest_agent.strategies.cashflow_6211 import (
    evaluate_regime_gated_satellite_sizing,
    evaluate_satellite_fund_signal,
    evaluate_satellite_position_lifecycle,
    evaluate_v23_dynamic_non_core_regime,
    satellite_theme_group_v233,
)
from invest_agent.web.core_dca_service import CoreDcaService
from invest_agent.web.read_model import Dashboard
from invest_agent.data.identity import FundIdentityRegistry

TZ = ZoneInfo("Asia/Shanghai")

SAT_THEME_MAP: dict[str, str] = {
    "007300": "semiconductor",
    "018896": "consumer_electronics",
    "020893": "robotics",
    "014880": "robotics",
    "019861": "sci_tech_broad",
    "011035": "rare_metals",
    "019087": "rare_metals",
    "160646": "tech_platform",
    "100055": "tech_platform",
    "012636": "software",
    "016077": "agriculture",
    "017894": "healthcare",
    "004069": "securities",
    "007817": "telecom",
    "012862": "new_energy",
    "012321": "software",
    "003017": "defense",
    "009067": "new_energy",
    "005063": "consumption",
    "001631": "consumption",
}


class Kernel6211StateStore:
    """Persist runtime memory across days (cooldowns, harvested flags, daily tracking)."""

    def __init__(self, root: Path):
        self.path = root / "data/private/kernel_6211_state.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.execute(
            """CREATE TABLE IF NOT EXISTS runtime_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                strategy_version TEXT NOT NULL,
                wallet_buffer_cny REAL NOT NULL,
                pending_topup_cny REAL NOT NULL DEFAULT 0,
                pending_topup_note TEXT,
                pending_topup_recorded_at TEXT,
                last_cn_boost_date TEXT,
                last_us_boost_date TEXT,
                harvested_satellites_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS daily_ledger (
                run_date TEXT PRIMARY KEY,
                run_at TEXT NOT NULL,
                snapshot_as_of TEXT,
                total_assets_cny REAL NOT NULL,
                fund_value_cny REAL NOT NULL,
                wallet_cash_cny REAL NOT NULL,
                core_cny REAL NOT NULL,
                bond_cny REAL NOT NULL,
                gold_cny REAL NOT NULL,
                satellite_cny REAL NOT NULL,
                reserved_dca_cny REAL NOT NULL,
                discretionary_wallet_cny REAL NOT NULL,
                action_count INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            )"""
        )
        now_iso = datetime.now(TZ).isoformat(timespec="seconds")
        conn.execute(
            """INSERT OR IGNORE INTO runtime_state(
                id, strategy_version, wallet_buffer_cny, pending_topup_cny,
                harvested_satellites_json, updated_at
            ) VALUES (1, '2.3.0', 1200.0, 0.0, '{}', ?)""",
            (now_iso,),
        )
        conn.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return conn

    def load_state(self) -> dict:
        if not self.path.is_file():
            return {
                "id": 1,
                "strategy_version": "2.3.0",
                "wallet_buffer_cny": 1200.0,
                "pending_topup_cny": 0.0,
                "pending_topup_note": None,
                "pending_topup_recorded_at": None,
                "last_cn_boost_date": None,
                "last_us_boost_date": None,
                "harvested_satellites": {},
                "updated_at": None,
            }
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            row = dict(conn.execute("SELECT * FROM runtime_state WHERE id=1").fetchone())
        row["harvested_satellites"] = json.loads(row.pop("harvested_satellites_json") or "{}")
        return row

    def set_pending_topup(self, amount_cny: float, note: str = "") -> None:
        now_iso = datetime.now(TZ).isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """UPDATE runtime_state
                   SET pending_topup_cny=?, pending_topup_note=?,
                       pending_topup_recorded_at=?, updated_at=?
                   WHERE id=1""",
                (round(float(amount_cny), 2), note, now_iso, now_iso),
            )
            conn.commit()

    def set_wallet_buffer(self, amount_cny: float) -> None:
        now_iso = datetime.now(TZ).isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """UPDATE runtime_state
                   SET wallet_buffer_cny=?, updated_at=?
                   WHERE id=1""",
                (round(float(amount_cny), 2), now_iso),
            )
            conn.commit()

    def save_daily_run(self, summary: dict) -> None:
        now_iso = datetime.now(TZ).isoformat(timespec="seconds")
        acct = summary["account"]
        sleeves = summary["sleeves"]
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO daily_ledger(
                    run_date, run_at, snapshot_as_of, total_assets_cny, fund_value_cny,
                    wallet_cash_cny, core_cny, bond_cny, gold_cny, satellite_cny,
                    reserved_dca_cny, discretionary_wallet_cny, action_count, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    summary["date"],
                    now_iso,
                    acct["snapshot_as_of"],
                    acct["total_assets_cny"],
                    acct["fund_value_cny"],
                    acct["effective_wallet_cash_cny"],
                    sleeves["core"]["value_cny"],
                    sleeves["bond"]["value_cny"],
                    sleeves["gold"]["value_cny"],
                    sleeves["satellite"]["value_cny"],
                    acct["reserved_for_remaining_dca_cny"],
                    acct["discretionary_wallet_cny"],
                    len(summary["instructions"]),
                    json.dumps(summary, ensure_ascii=False),
                ),
            )
            conn.commit()


def _remaining_month_schedule(today: date, plans: list[dict], today_orders: list[dict]) -> dict:
    """Calculate today's scheduled DCA and remaining calendar-month DCA reserve."""
    _, last_day = calendar.monthrange(today.year, today.month)
    today_aip_codes = {
        str(o.get("fund_code"))
        for o in today_orders
        if o.get("accept_date") == today.isoformat() and o.get("trade_type") == "aip"
    }

    today_items = []
    rem_items_after_today = []
    is_weekday = today.weekday() < 5

    # Check if monthly 1st trading day is already past
    first_trading_day = date(today.year, today.month, 1)
    while first_trading_day.weekday() >= 5:
        first_trading_day = date(today.year, today.month, first_trading_day.day + 1)

    for p in plans:
        code = str(p["fund_code"])
        cad = p["cadence"]
        amt = float(p["amount_cny"])
        day_param = p.get("day")

        due_today = False
        if is_weekday:
            if cad == "daily":
                due_today = True
            elif cad == "weekly" and today.weekday() == (int(day_param or 4) - 1):
                due_today = True
            elif cad == "monthly" and today.day == int(day_param or 1):
                due_today = True

        already_deducted_today = code in today_aip_codes
        if due_today:
            today_items.append({
                "fund_code": code,
                "cadence": cad,
                "amount_cny": amt,
                "already_deducted_today": already_deducted_today,
            })

        # Future days strictly after today in the current month
        future_count = 0
        for d_num in range(today.day + 1, last_day + 1):
            dt = date(today.year, today.month, d_num)
            if dt.weekday() >= 5:
                continue
            if cad == "daily":
                future_count += 1
            elif cad == "weekly" and dt.weekday() == (int(day_param or 4) - 1):
                future_count += 1
            elif cad == "monthly" and dt.day == int(day_param or 1):
                future_count += 1

        if future_count > 0:
            rem_items_after_today.append({
                "fund_code": code,
                "cadence": cad,
                "count": future_count,
                "amount_cny": amt,
                "subtotal_cny": round(amt * future_count, 2),
            })

    today_unpaid_cny = round(
        sum(x["amount_cny"] for x in today_items if not x["already_deducted_today"]), 2
    )
    after_today_cny = round(sum(x["subtotal_cny"] for x in rem_items_after_today), 2)
    rem_weekdays = sum(
        1 for d_num in range(today.day + 1, last_day + 1)
        if date(today.year, today.month, d_num).weekday() < 5
    )
    rem_thursdays = sum(
        1 for d_num in range(today.day + 1, last_day + 1)
        if date(today.year, today.month, d_num).weekday() == 3
    )

    return {
        "today_is_trading_day": is_weekday,
        "today_scheduled_items": today_items,
        "today_unpaid_cny": today_unpaid_cny,
        "remaining_trading_days_after_today": rem_weekdays,
        "remaining_thursdays_after_today": rem_thursdays,
        "remaining_after_today_cny": after_today_cny,
        "total_reserved_for_core_cny": round(today_unpaid_cny + after_today_cny, 2),
        "breakdown_after_today": rem_items_after_today,
    }


def _lookup_redemption_fee_rate(fee_rule: dict | None, holding_days: int) -> float | None:
    """Resolve the exact redemption fee rate from product fee tiers for a given holding period."""
    if not isinstance(fee_rule, dict):
        return None
    tiers = fee_rule.get("redemption_fee_tiers")
    if isinstance(tiers, list) and tiers:
        for tier in tiers:
            if not isinstance(tier, dict) or tier.get("fee_rate") is None:
                continue
            lo = int(tier.get("min_holding_days_inclusive") or 0)
            hi = tier.get("max_holding_days_exclusive")
            if holding_days >= lo and (hi is None or holding_days < int(hi)):
                return float(tier["fee_rate"])
    if fee_rule.get("zero_redemption_fee_min_holding_days") is not None:
        zero_days = int(fee_rule["zero_redemption_fee_min_holding_days"])
        if holding_days >= zero_days:
            return 0.0
        if holding_days >= 7:
            return 0.005
        return 0.015
    return None


def _estimate_holding_days(fund_code: str, portfolios: list[dict], today: date) -> int:
    """Estimate holding days of confirmed shares from archived trade logs & snapshots."""
    earliest_seen: date | None = None
    latest_buy_confirm: date | None = None
    for snap in reversed(portfolios):
        as_of_str = str(snap.get("as_of") or "")[:10]
        try:
            snap_dt = date.fromisoformat(as_of_str)
        except ValueError:
            continue
        for pos in snap.get("positions", []):
            if pos.get("fund_code") == fund_code and float(pos.get("market_value") or 0) > 0:
                if earliest_seen is None or snap_dt < earliest_seen:
                    earliest_seen = snap_dt
        tr = snap.get("trade_reconciliation") or {}
        for order in tr.get("recent_orders", []):
            if order.get("fund_code") == fund_code and order.get("trade_type") in {"buy", "aip"}:
                status = str(order.get("status") or "").lower()
                if status not in {"confirmed", "确认成功"}:
                    continue
                c_str = str(order.get("confirm_date") or "")[:10]
                try:
                    c_dt = date.fromisoformat(c_str)
                    if c_dt <= today and (latest_buy_confirm is None or c_dt > latest_buy_confirm):
                        latest_buy_confirm = c_dt
                except ValueError:
                    pass
    ref = latest_buy_confirm or earliest_seen
    if ref is None:
        return 30
    return max(0, (today - ref).days)


def _estimate_position_lot_metrics(
    fund_code: str,
    pos: dict,
    portfolios: list[dict],
    fee_rule: dict | None,
    today: date,
) -> dict:
    """Compute holding days, redemption fee rate, and net floating gain % from position & trade evidence."""
    if pos.get("holding_days") is not None:
        hold_days = max(0, int(pos["holding_days"]))
    else:
        hold_days = _estimate_holding_days(fund_code, portfolios, today)

    fee_rate = _lookup_redemption_fee_rate(fee_rule, hold_days)
    if fee_rate is None:
        fee_rate = 0.0 if hold_days >= 30 else (0.005 if hold_days >= 7 else 0.015)

    net_gain_pct: float | None = None
    gross_gain_pct: float | None = None
    val = float(pos.get("market_value") or 0.0)
    if pos.get("net_gain_pct") is not None:
        net_gain_pct = round(float(pos["net_gain_pct"]), 4)
        gross_gain_pct = net_gain_pct
    elif pos.get("holding_income") is not None and val > 0.0:
        inc = float(pos["holding_income"])
        cost = val - inc
        if cost > 0.0:
            gross_return = inc / cost
            net_return = (1.0 + gross_return) * (1.0 - float(fee_rate)) - 1.0
            gross_gain_pct = round(gross_return * 100.0, 4)
            net_gain_pct = round(net_return * 100.0, 4)
    elif pos.get("holding_income_rate") is not None:
        gross_return = float(pos["holding_income_rate"])
        net_return = (1.0 + gross_return) * (1.0 - float(fee_rate)) - 1.0
        gross_gain_pct = round(gross_return * 100.0, 4)
        net_gain_pct = round(net_return * 100.0, 4)

    return {
        "holding_days": hold_days,
        "redemption_fee_rate": round(float(fee_rate), 6),
        "gross_gain_pct": gross_gain_pct,
        "net_gain_pct": net_gain_pct,
    }


_PENDING_ORDER_STATUSES = {
    "pending_confirmation",
    "pending",
    "accepted",
    "unconfirmed",
    "processing",
    "待确认",
    "已受理",
    "确认中",
}
_TERMINAL_BAD_STATUSES = {
    "revoked",
    "canceled",
    "cancelled",
    "failed",
    "rejected",
    "已撤单",
    "撤单",
    "失败",
}
_BUY_TRADE_TYPES = {"buy", "aip", "subscribe", "申购", "买入", "定投"}


def _collect_pending_and_active_satellites(
    portfolios: list[dict],
    tr: dict,
    today: date,
    theme_map: dict[str, str],
    held_satellites: list[dict],
) -> tuple[set[str], set[str]]:
    """Return (pending_buy_sat_codes, active_held_sat_codes) using unified normalized enums,
    full monthly `by_fund` aggregates, and cross-month recent order snapshots.
    """
    confirmed_held_codes = {
        str(p["fund_code"])
        for p in held_satellites
        if float(p.get("market_value") or 0.0) >= 50.0
    }
    pending_buy_sat_codes: set[str] = set()

    for p in held_satellites:
        code = str(p.get("fund_code") or "")
        if not code:
            continue
        p_status = str(p.get("status") or "").strip().lower()
        if p_status in _PENDING_ORDER_STATUSES or float(p.get("pending_buy_cny") or 0.0) >= 50.0:
            pending_buy_sat_codes.add(code)

    # 1. Full monthly aggregate `by_fund` (never truncated by recent_orders 100-row limit)
    for row in tr.get("by_fund", []) if isinstance(tr, dict) and isinstance(tr.get("by_fund"), list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("fund_code") or "")
        if code not in theme_map:
            continue
        try:
            buy_cny = float(row.get("buy_cny") or 0.0) + float(row.get("aip_cny") or 0.0)
            sell_cny = float(row.get("sell_cny") or 0.0)
            pending_cny = float(row.get("pending_cny") or 0.0)
        except (TypeError, ValueError):
            continue
        latest_status = str(row.get("latest_status") or "").strip().lower()
        latest_ttype = str(row.get("latest_trade_type") or "").strip().lower()
        if pending_cny >= 50.0 and buy_cny >= 50.0 and latest_ttype not in {"sell", "redeem"}:
            pending_buy_sat_codes.add(code)
        elif latest_status in _PENDING_ORDER_STATUSES and buy_cny >= 50.0:
            pending_buy_sat_codes.add(code)
        elif buy_cny >= 50.0 and sell_cny <= 0.0 and code not in confirmed_held_codes:
            pending_buy_sat_codes.add(code)

    # 2. Cross-snapshot recent_orders (handles normalized `trade_type="buy"`, `status="pending_confirmation"`,
    # legacy Chinese labels, and cross-month in-flight orders submitted at the end of the previous month)
    snapshots_to_scan = list(portfolios[:3]) if portfolios else []
    if isinstance(tr, dict) and (not snapshots_to_scan or snapshots_to_scan[0].get("trade_reconciliation") is not tr):
        snapshots_to_scan.insert(0, {"trade_reconciliation": tr})

    resolved_order_ids: set[str] = set()
    for snap in snapshots_to_scan:
        snap_tr = snap.get("trade_reconciliation") if isinstance(snap, dict) else None
        if not isinstance(snap_tr, dict):
            continue
        for o in snap_tr.get("recent_orders", []) if isinstance(snap_tr.get("recent_orders"), list) else []:
            if not isinstance(o, dict):
                continue
            oid = str(o.get("order_id") or "")
            code = str(o.get("fund_code") or "")
            if code not in theme_map:
                continue
            ttype = str(o.get("trade_type") or "").strip().lower()
            status = str(o.get("status") or "").strip().lower()
            if oid and (status in {"confirmed", "确认成功"} or status in _TERMINAL_BAD_STATUSES):
                resolved_order_ids.add(oid)
                continue
            if oid and oid in resolved_order_ids:
                continue
            is_buy = (
                ttype in _BUY_TRADE_TYPES
                or "买" in ttype
                or "申购" in ttype
                or "定投" in ttype
            )
            if not is_buy:
                continue
            is_pending = (
                status in _PENDING_ORDER_STATUSES
                or (
                    bool(status)
                    and status not in {"confirmed", "确认成功"}
                    and status not in _TERMINAL_BAD_STATUSES
                    and "确认成功" not in status
                    and "撤" not in status
                    and "失败" not in status
                )
            )
            if not is_pending:
                continue
            dt_str = str(o.get("accept_date") or o.get("confirm_date") or "")[:10]
            if dt_str:
                try:
                    dt = date.fromisoformat(dt_str)
                    if not (0 <= (today - dt).days <= 15):
                        continue
                except ValueError:
                    pass
            try:
                amt = float(o.get("amount_cny") or o.get("amount") or 50.0)
            except (TypeError, ValueError):
                amt = 50.0
            if amt >= 50.0:
                pending_buy_sat_codes.add(code)

    active_held_sat_codes = confirmed_held_codes | pending_buy_sat_codes
    return pending_buy_sat_codes, active_held_sat_codes


def _estimate_matured_bond_cny(fund_code: str, current_bond_val: float, portfolios: list[dict], today: date) -> float:
    """Estimate FIFO 30-day matured (0-fee) bond value by subtracting recent (<30d) buys."""
    if current_bond_val <= 0.0:
        return 0.0
    seen_orders: set[tuple[str, str, float]] = set()
    recent_30d_buys = 0.0
    for snap in reversed(portfolios):
        tr = snap.get("trade_reconciliation") or {}
        for order in tr.get("recent_orders", []):
            if order.get("fund_code") != fund_code or order.get("trade_type") not in {"buy", "aip"}:
                continue
            status = str(order.get("status") or "").lower()
            if status in {"revoked", "canceled", "cancelled", "failed", "rejected", "已撤单", "失败"}:
                continue
            c_str = str(order.get("confirm_date") or order.get("accept_date") or "")[:10]
            try:
                c_dt = date.fromisoformat(c_str)
                amt = float(order.get("amount_cny") or order.get("amount") or 0.0)
            except (TypeError, ValueError):
                continue
            if amt <= 0.0 or not math.isfinite(amt):
                continue
            dedup_key = (
                str(order.get("order_id") or ""),
                str(order.get("accept_date") or c_str)[:10],
                round(amt, 2),
            )
            if dedup_key in seen_orders:
                continue
            seen_orders.add(dedup_key)
            if 0 <= (today - c_dt).days < 30:
                recent_30d_buys += amt
    return round(max(0.0, float(current_bond_val) - recent_30d_buys), 2)


def _month_end_sweep_status(tr: dict, today: date) -> dict[str, bool]:
    """Check whether month-end (day >= 25) gold or bond sweep orders were already submitted this month."""
    gold_swept = False
    bond_swept = False
    month_prefix = today.strftime("%Y-%m")
    for order in tr.get("recent_orders", []) if isinstance(tr, dict) else []:
        if not isinstance(order, dict):
            continue
        status = str(order.get("status") or "").lower()
        if status in {"revoked", "canceled", "cancelled", "failed", "rejected", "已撤单", "失败"}:
            continue
        dt_str = str(order.get("accept_date") or order.get("confirm_date") or "")[:10]
        if not dt_str.startswith(month_prefix):
            continue
        try:
            dt = date.fromisoformat(dt_str)
        except ValueError:
            continue
        if dt.day < 25:
            continue
        code = str(order.get("fund_code") or "")
        ttype = str(order.get("trade_type") or "").lower()
        if code == "000216" and ttype in {"buy", "aip", "sell", "redeem"}:
            gold_swept = True
        elif code == "006932" and ttype in {"buy", "aip"}:
            bond_swept = True
    return {"gold_swept": gold_swept, "bond_swept": bond_swept}


def _satellite_purchase_evidence(tr: dict, today: date, snapshot_as_of: str, theme_map=None) -> tuple[set[str], str | None]:
    """Use the full monthly aggregate, including accepted but unconfirmed buys."""
    try:
        snapshot_day = date.fromisoformat(snapshot_as_of[:10])
    except (TypeError, ValueError):
        return set(), "持仓快照日期无效"
    if snapshot_day > today or (today - snapshot_day).days > 3:
        return set(), "持仓快照过期，无法核实近期申购"
    if (tr.get("status") != "connected"
            or tr.get("month") != today.strftime("%Y-%m")
            or tr.get("source") != "thsfund_trade_list_read_only"
            or not isinstance(tr.get("by_fund"), list)):
        return set(), "本月渠道交易流水未完成归档，无法核实已申购和待确认订单"
    bought: set[str] = set()
    for row in tr["by_fund"]:
        if not isinstance(row, dict):
            return set(), "本月渠道交易汇总格式异常"
        code = str(row.get("fund_code"))
        if code not in (theme_map if theme_map is not None else SAT_THEME_MAP):
            continue
        try:
            amount = float(row.get("buy_cny") or 0)
        except (TypeError, ValueError):
            return set(), "本月渠道交易金额格式异常"
        if not math.isfinite(amount) or amount < 0:
            return set(), "本月渠道交易金额格式异常"
        if amount > 0:
            bought.add(code)
    return bought, None


def evaluate_daily_kernel_6211(
    root: Path,
    *,
    now: datetime | None = None,
    pending_topup_override_cny: float | None = None,
    wallet_buffer_override_cny: float | None = None,
    persist: bool = True,
    require_current_account_snapshot: bool = False,
    account_refresh_error: str | None = None,
) -> dict:
    """Run the full 6211 v2.1 daily operational kernel against local data & holdings."""
    now = now or datetime.now(TZ)
    today = now.date()
    dashboard = Dashboard(root)
    runtime_policy = dashboard.json("config/6211_runtime_policy_v1.json", {})
    active_version = str(runtime_policy.get("strategy_version") or "2.3.4")
    is_v233 = active_version not in {"2.3.0", "2.3.1", "2.3.2"}
    max_concurrent_sat_positions = int(runtime_policy.get("max_concurrent_satellite_positions", 3))
    theme_map = dict(SAT_THEME_MAP)
    pool = dashboard.json("config/satellite_observation_pool_v2.json", {})
    if is_v233:
        for code_k, theme_v in list(theme_map.items()):
            theme_map[code_k] = satellite_theme_group_v233(code_k, theme_v)
        for route in pool.get("routes", []):
            code = route["fund_code"]
            key = satellite_theme_group_v233(code, route.get("group_id", code))
            theme_map[code] = key
            if route.get("fund_family_id"):
                theme_map[route["fund_family_id"]] = key
    else:
        separate_directions = {"020894":"robotics_cni", "014881":"robotics_csi",
            "012863":"battery", "009068":"new_energy_vehicle",
            "019088":"rare_metals", "011036":"rare_earth"}
        for route in pool.get("routes", []):
            code = route["fund_code"]
            key = separate_directions.get(code, route.get("group_id", code))
            theme_map[code] = key
            if route.get("fund_family_id"):
                theme_map[route["fund_family_id"]] = key
    identities = FundIdentityRegistry(root)
    state_store = Kernel6211StateStore(root)
    runtime_state = state_store.load_state()

    if pending_topup_override_cny is not None:
        state_store.set_pending_topup(pending_topup_override_cny, "user_confirmed_topup")
        runtime_state = state_store.load_state()

    if wallet_buffer_override_cny is not None:
        if persist:
            state_store.set_wallet_buffer(wallet_buffer_override_cny)
        runtime_state["wallet_buffer_cny"] = float(wallet_buffer_override_cny)

    portfolios = dashboard.portfolios()
    latest_snap = portfolios[0] if portfolios else {}
    snap_as_of = str(latest_snap.get("as_of") or "")
    snap_cash = float(latest_snap.get("cash") or 0.0)
    fund_value = float(latest_snap.get("total_fund_value") or 0.0)

    # Auto-clear pending topup if snapshot was captured after topup was recorded
    pending_topup = float(runtime_state.get("pending_topup_cny") or 0.0)
    topup_recorded_at = str(runtime_state.get("pending_topup_recorded_at") or "")
    if pending_topup > 0 and snap_as_of and topup_recorded_at and snap_as_of > topup_recorded_at:
        if persist:
            state_store.set_pending_topup(0.0, "reconciled_by_newer_snapshot")
        pending_topup = 0.0

    # If snapshot is from a previous day, estimate today's already-deducted daily DCA if any
    snap_date_str = snap_as_of[:10] if len(snap_as_of) >= 10 else ""
    # The kernel must use the trade ledger from the very same account snapshot.
    # The Web read model may fall back to an older snapshot for display, which
    # would hide a just-submitted order from the operational guard.
    snapshot_tr = latest_snap.get("trade_reconciliation")
    tr = {"status": "connected", **snapshot_tr} if isinstance(snapshot_tr, dict) else {}
    recent_orders = tr.get("recent_orders", [])

    dca_db_path = root / "data/private/web_core_dca.sqlite3"
    dca_state = CoreDcaService(root).current() if dca_db_path.is_file() else {"plans": [], "locked": False}
    plans = dca_state.get("plans", [])
    dca_schedule = _remaining_month_schedule(today, plans, recent_orders)

    # If snapshot is from yesterday and today is a trading day, today's unpaid DCA is in dca_schedule["today_unpaid_cny"]
    effective_wallet_cash = round(snap_cash + pending_topup, 2)
    reserved_for_core = dca_schedule["total_reserved_for_core_cny"]
    discretionary_wallet = round(max(0.0, effective_wallet_cash - reserved_for_core), 2)
    wallet_buffer_target = float(runtime_state.get("wallet_buffer_cny") or 1200.0)
    excess_above_buffer = round(max(0.0, discretionary_wallet - wallet_buffer_target), 2)
    total_assets = round(fund_value + effective_wallet_cash, 2)

    # Classify positions into Core / Bond / Gold / Satellite
    funds_meta = {f["code"]: f for f in dashboard.funds(now)}
    positions = latest_snap.get("positions", [])
    pos_by_code = {p["fund_code"]: p for p in positions}

    core_val = bond_val = gold_val = sat_val = 0.0
    held_satellites: list[dict] = []
    for p in positions:
        code = p["fund_code"]
        val = float(p.get("market_value") or 0.0)
        if code == "006932":
            bond_val += val
        elif code == "000216":
            gold_val += val
        elif funds_meta.get(code, {}).get("position_bucket") == "核心仓":
            core_val += val
        elif code in theme_map or funds_meta.get(code, {}).get("position_bucket") == "卫星仓":
            sat_val += val
            held_satellites.append(p)
        else:
            core_val += val

    denom = total_assets if total_assets > 0 else 1.0
    sleeves = {
        "core": {"value_cny": round(core_val, 2), "weight_pct": round(core_val / denom * 100, 2), "target_band": "60.0% 锚定"},
        "bond": {"value_cny": round(bond_val, 2), "weight_pct": round(bond_val / denom * 100, 2), "target_band": "10.0% ~ 35.0%"},
        "gold": {"value_cny": round(gold_val, 2), "weight_pct": round(gold_val / denom * 100, 2), "target_band": "5.0% ~ 9.0% (7.5%中枢)"},
        "satellite": {"value_cny": round(sat_val, 2), "weight_pct": round(sat_val / denom * 100, 2), "target_band": "0.0% ~ 20.0% (随ERP浮动)"},
    }

    # Monthly aggregate covers every archived order, including pending buys
    # beyond the capped recent_orders preview. Missing evidence blocks actions.
    month_sat_triggered_codes, trade_evidence_error = _satellite_purchase_evidence(tr, today, snap_as_of, theme_map)
    if require_current_account_snapshot:
        if snap_date_str != today.isoformat():
            account_refresh_error = account_refresh_error or "早盘未取得当日账户快照；旧快照仅供参考，暂停生成操作建议。"
        elif latest_snap.get("quality_status") != "pass":
            account_refresh_error = account_refresh_error or "当日账户采集不完整，暂停生成操作建议，请核对钱包及持仓。"
    if account_refresh_error:
        trade_evidence_error = account_refresh_error
    month_sat_triggered_themes = {theme_map[c] for c in month_sat_triggered_codes}
    pending_buy_sat_codes, active_held_sat_codes = _collect_pending_and_active_satellites(
        portfolios, tr, today, theme_map, held_satellites
    )
    # Also include currently held satellites in theme deduplication
    held_sat_themes = {theme_map[c] for c in active_held_sat_codes if c in theme_map}

    sat_data = dashboard.satellite_industries()
    val_highlights = sat_data.get("valuation_highlights", {})
    erp_pct = float(val_highlights["csi300_erp_pct"]) if val_highlights.get("csi300_erp_pct") is not None else None
    backtest_rebound_min_pct = 2.0 if (erp_pct is not None and erp_pct >= 5.80) else (4.0 if (erp_pct is not None and erp_pct <= 5.25) else 3.0)
    live_rebound_min_pct = float(val_highlights.get("effective_rebound_min_pct", backtest_rebound_min_pct))

    gold_sig = sat_data.get("defensive_signals", {}).get("gold_000216", {})
    g_rsi = float(gold_sig.get("rsi_13") or 50.0)
    g_above_ma200 = bool(gold_sig.get("above_ma200", True))
    bond_free_cny = _estimate_matured_bond_cny("006932", bond_val, portfolios, today)
    stage1_pit_routes = [
        r for r in sat_data.get("candidate_routes", [])
        if (r.get("signal") or {}).get("stage") == "stage1_trough_watch"
        and (r.get("signal") or {}).get("anti_zombie_pass", True)
    ]
    v23_regime = evaluate_v23_dynamic_non_core_regime(
        total_assets_cny=total_assets,
        erp_pct=erp_pct,
        gold_rsi_13=g_rsi,
        gold_above_ma200=g_above_ma200,
        current_satellite_value_cny=sat_val,
        current_bond_value_cny=bond_val,
        matured_free_bond_cny=bond_free_cny,
        discretionary_wallet_cny=discretionary_wallet,
        wallet_buffer_target_cny=wallet_buffer_target,
        stage1_pit_count=len(stage1_pit_routes),
        month_sat_buys_used=len(month_sat_triggered_codes),
        is_post_sweep_window=(today.day >= 25),
        active_satellite_positions_count=len(active_held_sat_codes),
        max_concurrent_satellite_positions=max_concurrent_sat_positions,
        strategy_version=active_version,
    )

    is_month_end_window = 25 <= today.day <= 28
    instructions: list[dict] = []
    warnings: list[dict] = []
    if backtest_rebound_min_pct != live_rebound_min_pct:
        warnings.append({
            "code": "rebound_gate_mismatch",
            "message": (
                f"卫星实时筛选仍按反弹 ≥{live_rebound_min_pct:.0f}% 执行，研究回测的 ERP 动态门槛为 "
                f"≥{backtest_rebound_min_pct:.0f}%；两者尚未对齐，不能把高分观察标的直接当成可买信号。"
            ),
        })

    remaining_discretionary_cash = excess_above_buffer
    remaining_sat_room = float(v23_regime["sat_remaining_room_cny"])
    remaining_bond_redeemable = float(v23_regime["redeemable_bond_above_floor_cny"])

    # --- RULE 1: Core DCA Schedule & Channel Limit / Wallet Safety Check ---
    if effective_wallet_cash < reserved_for_core:
        shortfall = round(reserved_for_core - effective_wallet_cash, 2)
        warnings.append({
            "code": "wallet_below_dca_reserve",
            "message": (
                f"活期宝可用余额 ¥{effective_wallet_cash:.2f} 低于本月剩余定投预留 ¥{reserved_for_core:.2f}，"
                f"资金缺口 ¥{shortfall:.2f}；请充值或等待赎回资金到账，到账前暂停额外买入。"
            ),
        })
        if bond_val >= 100.0:
            redeem_amt = round(max(200.0, shortfall + 100.0), 2)
            actual_replenish = min(round(bond_val, 2), redeem_amt)
            instructions.append({
                "rule_id": "rule1_wallet_replenish",
                "priority": "P0 · 定投断供保护",
                "action": "redeem",
                "fund_code": "006932",
                "fund_name": "平安0-3年政策性金融债A",
                "recommended_amount_cny": actual_replenish,
                "funding_source": "短债蓄水池转活期宝",
                "reason": f"活期宝余额 ¥{effective_wallet_cash:.2f} 低于本月剩余定投刚性预留 ¥{reserved_for_core:.2f}（缺口 ¥{shortfall:.2f}），需从短债赎回补水。",
            })
            remaining_bond_redeemable = round(max(0.0, remaining_bond_redeemable - actual_replenish), 2)

    # --- RULE 2: Held Satellite v2.3 MA20 Trailing Profit Lock & 30d Breakdown Stop ---
    harvested_map = runtime_state.get("harvested_satellites", {})
    route_by_code = {r["fund_code"]: r for r in sat_data.get("candidate_routes", [])}
    fee_catalog = dashboard.json("config/fund_fee_rules_v1.json", {})
    fee_by_code = {item["fund_code"]: item for item in fee_catalog.get("funds", []) if isinstance(item, dict)}
    held_sat_tracking: list[dict] = []
    v23_exit_enabled = bool(runtime_policy.get("v2_3_ma20_trailing_and_30d_stop", True))

    for pos in held_satellites:
        code = pos["fund_code"]
        val = float(pos.get("market_value") or 0.0)
        if val <= 10.0:
            continue
        route = route_by_code.get(code, {})
        fee_rule = fee_by_code.get(code) or route.get("fee_rule")
        lot_info = _estimate_position_lot_metrics(code, pos, portfolios, fee_rule, today)
        if code in pending_buy_sat_codes:
            # A combined market value cannot establish fees or returns for confirmed shares.
            lot_info["redemption_fee_rate"] = None
            lot_info["net_gain_pct"] = None
        hold_days = lot_info["holding_days"]
        has_harvested = bool(harvested_map.get(code, False))

        pts = [p for p in dashboard.series(code) if str(p.get("nav_date") or "") <= today.isoformat()]
        max_nav_age = int(runtime_policy.get("maximum_nav_age_calendar_days", 7))
        own_sig = (
            evaluate_satellite_fund_signal(
                pts,
                fund_code=code,
                erp_pct=erp_pct,
                is_defensive=False,
                allow_bootstrap_anti_zombie=True,
                minimum_observations=60,
            )
            if len(pts) >= 60
            else {}
        )
        sig_ready = own_sig.get("status") == "ready" and bool(own_sig.get("nav_date"))
        sig_stale = False
        if sig_ready:
            try:
                sig_dt = date.fromisoformat(str(own_sig["nav_date"])[:10])
                sig_stale = (today - sig_dt).days > max_nav_age
            except ValueError:
                sig_stale = True

        if not sig_ready or sig_stale:
            held_sat_tracking.append({
                "fund_code": code,
                "fund_name": pos.get("fund_name") or route.get("fund_name") or funds_meta.get(code, {}).get("name") or code,
                "market_value_cny": round(val, 2),
                "weight_pct": round(val / denom * 100, 2),
                "holding_days_est": hold_days,
                "net_gain_pct": lot_info["net_gain_pct"],
                "redemption_fee_rate": lot_info["redemption_fee_rate"],
                "rsi_13": None,
                "runup_60d_pct": None,
                "above_ma20": None,
                "lifecycle_action": "monitoring_blocked_missing_or_stale_nav",
                "should_redeem": False,
            })
            warnings.append({
                "code": "held_satellite_monitoring_degraded",
                "message": (
                    f"真实持仓卫星 {code}（{pos.get('fund_name') or code}）缺少本基金有效净值序列或净值过期"
                    f"（状态：{own_sig.get('status', 'no_data')}，最新净值日：{own_sig.get('nav_date', '无')}），"
                    "已阻断退出评估，严禁回退默认值或混用C类数据，请先同步该基金净值。"
                ),
            })
            continue

        cur_nav = float(own_sig["nav"])
        ma20 = float(own_sig["ma_20"])
        pullback_20_pct = abs(float(own_sig["pullback_20d_pct"]))
        runup_60_pct = float(own_sig["rebound_from_trough_pct"])
        cur_rsi = float(own_sig["rsi_13"])
        vol_200 = float(own_sig["vol_200d_pct"]) / 100.0
        ret_200 = float(own_sig["ret_200d_pct"]) / 100.0

        life = evaluate_satellite_position_lifecycle(
            holding_days=hold_days,
            position_value_cny=val,
            runup_60d_pct=runup_60_pct,
            current_rsi_13=cur_rsi,
            current_nav=cur_nav,
            ma20_nav=ma20,
            pullback_20d_pct=pullback_20_pct,
            vol_200d=vol_200,
            ret_200d=ret_200,
            has_harvested_before=has_harvested,
            is_month_end_review=is_month_end_window,
            tier1_runup_min_pct=28.0 if v23_exit_enabled else 18.0,
            tier1_rsi_min=74.0 if v23_exit_enabled else 70.0,
            tier1_min_net_gain_pct=12.0 if v23_exit_enabled else 10.0,
            tier1_max_fee_rate=0.0005,
            tier2_runup_min_pct=35.0 if v23_exit_enabled else 25.0,
            tier2_rsi_min=78.0 if v23_exit_enabled else 75.0,
            tier2_min_net_gain_pct=18.0 if v23_exit_enabled else 14.0,
            tier2_max_fee_rate=0.005,
            enable_ma20_trailing_lock_from_15pct=v23_exit_enabled,
            enable_unharvested_30d_breakdown_stop=v23_exit_enabled,
            net_gain_pct=lot_info["net_gain_pct"],
            redemption_fee_rate=lot_info["redemption_fee_rate"],
            require_net_gain_evidence_for_harvest=True,
        )
        held_sat_tracking.append({
            "fund_code": code,
            "fund_name": pos.get("fund_name") or route.get("fund_name") or funds_meta.get(code, {}).get("name") or code,
            "market_value_cny": round(val, 2),
            "weight_pct": round(val / denom * 100, 2),
            "holding_days_est": hold_days,
            "rsi_13": cur_rsi,
            "runup_60d_pct": runup_60_pct,
            "net_gain_pct": lot_info["net_gain_pct"],
            "redemption_fee_rate": lot_info["redemption_fee_rate"],
            "above_ma20": cur_nav >= ma20,
            "lifecycle_action": life["action"],
            "should_redeem": life["should_redeem"],
        })
        if life["action"] == "hold_missing_net_gain_evidence":
            warnings.append({
                "code": "held_satellite_cost_evidence_missing",
                "message": f"真实持仓卫星 {code}（{pos.get('fund_name') or code}）达到反弹与RSI门槛，但缺失建仓成本或净收益证据，已阻断止盈建议，请人工复核账面收益。",
            })
        if life["should_redeem"] and code in pending_buy_sat_codes:
            warnings.append({
                "code": "held_satellite_pending_buy_exit_review",
                "message": f"{code} 已触发退出规则；存在待确认申购，请核对已确认份额及费用后人工复核。",
            })
        elif life["should_redeem"]:
            frac = float(life["recommended_redeem_fraction"])
            redeem_cny = round(val * frac, 2)
            gain_label = f"，净浮动收益 {lot_info['net_gain_pct']:+.1f}%" if lot_info['net_gain_pct'] is not None else ""
            fee_label = f"，赎回费率 {lot_info['redemption_fee_rate']*100:.2f}%" if lot_info['redemption_fee_rate'] is not None else ""
            instructions.append({
                "rule_id": f"rule2_satellite_{life['action']}",
                "priority": "P1 · 卫星止盈/清仓风控",
                "action": "redeem",
                "fund_code": code,
                "fund_name": pos.get("fund_name") or route.get("fund_name") or code,
                "recommended_redeem_fraction": frac,
                "recommended_amount_cny": redeem_cny,
                "funding_source": "赎回回流至活期宝 / 006932 短债",
                "reason": (
                    f"触发 v2.3 {life['action']}（估算持有 {hold_days} 天{gain_label}{fee_label}，60日反弹 +{runup_60_pct:.1f}%，"
                    f"RSI13={cur_rsi:.1f}，20日回撤 -{pullback_20_pct:.1f}%，建议赎回 {int(frac*100)}% 约 ¥{redeem_cny:.2f}）。"
                ),
            })

    # --- RULE 3: 19-Fund Satellite Pool Stage-2 Sniper Evaluation (with v2.3 Right-Side Protection & ERP-Coupled Caps) ---
    sat_total_cap_cny = v23_regime["sat_total_cap_cny"]
    sat_cap_room_cny = v23_regime["sat_remaining_room_cny"]
    single_sat_cap_cny = v23_regime["sat_single_cap_cny"]
    raw_candidates = []
    eliminated_candidates = []
    for route in sat_data.get("candidate_routes", []):
        code = route["fund_code"]
        identity = identities.check(code, route.get("fund_name", ""))
        if identity["status"] != "verified":
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"],
                                          "score": 0.0, "filter_reason": "基金身份门禁：" + identity["reason"]})
            continue
        sig = route.get("signal") or {}
        if sig.get("status") != "ready":
            continue
        theme_key = theme_map.get(code, route.get("theme", code))
        score = float(sig.get("odds_score") or 0.0)
        stage = sig.get("stage")
        held_val = float(pos_by_code.get(code, {}).get("market_value") or 0.0)
        above_ma20 = bool(sig.get("above_ma20", True))

        if stage != "stage2_entry_confirmed":
            continue

        if sat_data.get("research_scoring_enabled") and not route.get("advisory_signal_allowed", False):
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"],
                "score": score, "filter_reason": "研究评分已恢复；当日渠道额度与卫星操作准入尚未通过"})
            continue

        # Check account-level v2.3 filters
        if not sig.get("anti_zombie_pass", True):
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"], "score": score, "filter_reason": "防僵尸门禁过滤 (200日波动<28%或涨幅<-15%)"})
            continue
        if held_val > 0.0 and not above_ma20:
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"], "score": score, "filter_reason": "v2.3 右侧趋势保护：当前持仓位于 MA20 下方，严禁逆势补仓"})
            continue
        if code in month_sat_triggered_codes:
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"], "score": score, "filter_reason": "本月已申购过该标的 (单月单只限1次)"})
            continue
        if theme_key in month_sat_triggered_themes or (theme_key in held_sat_themes and code not in active_held_sat_codes):
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"], "score": score, "filter_reason": f"同赛道或孪生高相关组 ({theme_key}) 已持有或本月已买"})
            continue
        if is_v233 and code not in active_held_sat_codes and len(active_held_sat_codes) >= max_concurrent_sat_positions:
            eliminated_candidates.append({
                "fund_code": code,
                "fund_name": route["fund_name"],
                "score": score,
                "filter_reason": f"已达卫星并发持仓上限 (最多同时持有 {max_concurrent_sat_positions} 只，当前已占 {len(active_held_sat_codes)} 只)",
            })
            continue
        if held_val >= single_sat_cap_cny and total_assets > 0:
            eliminated_candidates.append({"fund_code": code, "fund_name": route["fund_name"], "score": score, "filter_reason": f"已达单只 {v23_regime['sat_single_cap_pct']}% 上限 (¥{single_sat_cap_cny:.0f})"})
            continue

        channel = route.get("channel_verification") or {}
        try:
            channel_limits = [
                float(value)
                for value in (
                    channel.get("maximum_single_purchase_cny"),
                    channel.get("observed_remaining_daily_capacity_cny") if channel.get("current") else None,
                )
                if value is not None and value != ""
            ]
            if channel_limits:
                ch_max = min(channel_limits) if all(math.isfinite(value) for value in channel_limits) else 0.0
            else:
                ch_max = float(route.get("minimum_daily_capacity_cny") or 0)
        except (TypeError, ValueError):
            ch_max = 0.0
        if not math.isfinite(ch_max) or ch_max <= 0:
            eliminated_candidates.append({
                "fund_code": code, "fund_name": route["fund_name"], "score": score,
                "filter_reason": "当日渠道可用额度不足或未核验",
            })
            continue
        raw_candidates.append({
            "fund_code": code,
            "fund_name": route["fund_name"],
            "theme_key": theme_key,
            "theme_label": route.get("theme", ""),
            "score": score,
            "nav_date": sig.get("nav_date"),
            "rsi_13": sig.get("rsi_13"),
            "min_rsi_60d": sig.get("min_rsi_60d"),
            "dd_60d_pct": sig.get("dd_60d_pct"),
            "rebound_pct": sig.get("rebound_from_trough_pct"),
            "vol_200d_pct": sig.get("vol_200d_pct"),
            "ret_200d_pct": sig.get("ret_200d_pct"),
            "buy_fee_rate": (route.get("fee_rule") or {}).get("discounted_first_tier_purchase_fee_rate", "0.0012"),
            "zero_fee_days": (route.get("fee_rule") or {}).get("zero_redemption_fee_min_holding_days", 30),
            "held_val_cny": held_val,
            "channel_daily_cap_cny": float(ch_max),
        })

    # Sort descending by sniper score, then deduplicate same theme, then cap at remaining monthly slots (max 2/month) and concurrent cap (max 3 held)
    raw_candidates.sort(key=lambda x: (-x["score"], x["fund_code"]))
    remaining_monthly_slots = max(0, 2 - len(month_sat_triggered_codes))
    selected_satellites = []
    funding_satellites = []
    seen_themes_today: set[str] = set()
    projected_active_sat_codes: set[str] = set(active_held_sat_codes)
    projected_candidate_cash = remaining_discretionary_cash
    projected_candidate_room = remaining_sat_room

    def candidate_amount(cand, available_cash, available_room):
        regime = evaluate_v23_dynamic_non_core_regime(
            total_assets_cny=total_assets, erp_pct=erp_pct, gold_rsi_13=g_rsi,
            gold_above_ma200=g_above_ma200, current_satellite_value_cny=sat_val,
            current_bond_value_cny=bond_val, matured_free_bond_cny=bond_free_cny,
            discretionary_wallet_cny=available_cash, wallet_buffer_target_cny=wallet_buffer_target,
            stage1_pit_count=len(stage1_pit_routes), month_sat_buys_used=len(month_sat_triggered_codes),
            sniper_score=cand["score"], channel_daily_cap_cny=cand["channel_daily_cap_cny"],
            active_satellite_positions_count=len(active_held_sat_codes),
            max_concurrent_satellite_positions=max_concurrent_sat_positions, strategy_version=active_version,
        )
        return round(min(regime["effective_tranche_cny"],
                         max(0.0, single_sat_cap_cny - cand["held_val_cny"]),
                         cand["channel_daily_cap_cny"], available_room), 2)

    for cand in raw_candidates:
        if trade_evidence_error:
            eliminated_candidates.append({
                "fund_code": cand["fund_code"], "fund_name": cand["fund_name"], "score": cand["score"],
                "filter_reason": "账户或当月流水未通过核验，暂停操作建议；本候选未占用新增持仓名额",
            })
            continue
        th = cand["theme_key"]
        if th in seen_themes_today:
            eliminated_candidates.append({
                "fund_code": cand["fund_code"],
                "fund_name": cand["fund_name"],
                "score": cand["score"],
                "filter_reason": f"同赛道去重：被更高分同赛道标的淘汰 ({th})",
            })
            continue
        if is_v233 and cand["fund_code"] not in projected_active_sat_codes and len(projected_active_sat_codes) >= max_concurrent_sat_positions:
            eliminated_candidates.append({
                "fund_code": cand["fund_code"],
                "fund_name": cand["fund_name"],
                "score": cand["score"],
                "filter_reason": (
                    f"现有持仓及待确认 {len(active_held_sat_codes)} 只，今日已有资金支持的拟新增 "
                    f"{len(projected_active_sat_codes - active_held_sat_codes)} 只；合计达到 {max_concurrent_sat_positions} 只并发上限"
                    "（拟新增尚非实际持仓，跨月不清空现有持仓名额）"
                ),
            })
            continue
        if len(selected_satellites) >= remaining_monthly_slots:
            eliminated_candidates.append({
                "fund_code": cand["fund_code"],
                "fund_name": cand["fund_name"],
                "score": cand["score"],
                "filter_reason": f"超出单月最多 2 只卫星配额（排名 #{len(selected_satellites) + 1}）",
            })
            continue
        desired_preview = candidate_amount(cand, projected_candidate_cash, projected_candidate_room)
        buy_preview = round(min(desired_preview, projected_candidate_cash), 2)
        if buy_preview >= 100.0:
            seen_themes_today.add(th)
            projected_active_sat_codes.add(cand["fund_code"])
            projected_candidate_cash = round(max(0.0, projected_candidate_cash - buy_preview), 2)
            projected_candidate_room = round(max(0.0, projected_candidate_room - buy_preview), 2)
        else:
            eliminated_candidates.append({
                "fund_code": cand["fund_code"], "fund_name": cand["fund_name"], "score": cand["score"],
                "filter_reason": "当前可用机动现金或仓位额度不足以生成100元起的买入建议；未占用新增持仓名额",
            })
            if (desired_preview >= 100.0 and remaining_bond_redeemable >= 100.0
                    and len(funding_satellites) < remaining_monthly_slots - len(selected_satellites)
                    and len(funding_satellites) < max_concurrent_sat_positions - len(projected_active_sat_codes)):
                funding_satellites.append(cand)
            continue
        selected_satellites.append(cand)

    if (selected_satellites or funding_satellites) and remaining_sat_room >= 100.0:
        total_shortfall = 0.0
        for idx, cand in enumerate(selected_satellites + funding_satellites, 1):
            cand_regime = evaluate_v23_dynamic_non_core_regime(
                total_assets_cny=total_assets,
                erp_pct=erp_pct,
                gold_rsi_13=g_rsi,
                gold_above_ma200=g_above_ma200,
                current_satellite_value_cny=sat_val,
                current_bond_value_cny=bond_val,
                matured_free_bond_cny=bond_free_cny,
                discretionary_wallet_cny=remaining_discretionary_cash,
                wallet_buffer_target_cny=wallet_buffer_target,
                stage1_pit_count=len(stage1_pit_routes),
                month_sat_buys_used=len(month_sat_triggered_codes),
                sniper_score=cand["score"],
                channel_daily_cap_cny=cand["channel_daily_cap_cny"],
                active_satellite_positions_count=len(active_held_sat_codes),
                max_concurrent_satellite_positions=max_concurrent_sat_positions,
                strategy_version=active_version,
            )
            single_room = max(0.0, single_sat_cap_cny - cand["held_val_cny"])
            ch_cap = cand["channel_daily_cap_cny"]
            desired_cny = round(min(cand_regime["effective_tranche_cny"], single_room, ch_cap, remaining_sat_room), 2)
            buy_cny = round(min(desired_cny, remaining_discretionary_cash), 2)
            if buy_cny >= 100.0:
                instructions.append({
                    "rule_id": "rule3_satellite_stage2_entry",
                    "priority": f"P1 · 卫星二阶段右侧狙击 (排名 #{idx})",
                    "action": "buy",
                    "fund_code": cand["fund_code"],
                    "fund_name": cand["fund_name"],
                    "theme": cand["theme_label"],
                    "sniper_score": cand["score"],
                    "recommended_amount_cny": buy_cny,
                    "single_cap_7_5_pct_cny": single_sat_cap_cny,
                    "funding_source": f"活期宝机动池 ¥{buy_cny:.2f}",
                    "buffer_hold_alternative": "已预留核心定投和资金垫。",
                    "reason": (
                        f"通过 v2.3 右侧趋势保护、防僵尸门禁与同赛道去重（狙击分 {cand['score']} 分，60日回撤 {cand['dd_60d_pct']}%，"
                        f"谷底RSI {cand['min_rsi_60d']}，右侧反弹 +{cand['rebound_pct']}%，200日波动 {cand['vol_200d_pct']}%）。"
                        f"按单只上限 ¥{single_sat_cap_cny:.0f}（剩余额度 ¥{single_room:.2f}）、渠道限额 ¥{ch_cap:.0f} 及组合剩余上限 ¥{remaining_sat_room:.2f} 严格核定。"
                    ),
                })
                remaining_discretionary_cash = round(max(0.0, remaining_discretionary_cash - buy_cny), 2)
                remaining_sat_room = round(max(0.0, remaining_sat_room - buy_cny), 2)
                shortfall = round(max(0.0, desired_cny - buy_cny), 2)
            else:
                shortfall = desired_cny
            total_shortfall = round(total_shortfall + shortfall, 2)

        if total_shortfall >= 100.0 and remaining_bond_redeemable >= 100.0:
            bond_funding_amt = round(min(total_shortfall, remaining_bond_redeemable), 2)
            instructions.append({
                "rule_id": "rule3_bond_funding_for_satellite",
                "priority": "P1.1 · 卫星头寸短债调仓补水",
                "action": "redeem",
                "fund_code": "006932",
                "fund_name": "平安0-3年政策性金融债A",
                "recommended_amount_cny": bond_funding_amt,
                "funding_source": "超 10% 底仓的满 30 天免赎费短债转入活期宝",
                "reason": (
                    f"今日入选卫星产生资金缺口 ¥{total_shortfall:.2f}；从 006932 短债赎回 ¥{bond_funding_amt:.2f} 补充活期宝，"
                    "赎回款预计 T+1/T+2 到账后方可动用，今日严禁在未到账现金上提前透支申购。"
                ),
            })
            remaining_bond_redeemable = round(max(0.0, remaining_bond_redeemable - bond_funding_amt), 2)

    # --- RULE 3.5: Stage-1 Proactive Ammo Pre-load (T+2 Settlement Bridge) ---
    if v23_regime["should_preload_ammo"] and not any(i["rule_id"] == "rule3_satellite_stage2_entry" for i in instructions):
        pit_names = "、".join(f"{r['fund_code']}({r['fund_name'][:6]})" for r in stage1_pit_routes[:3])
        instructions.append({
            "rule_id": "rule3_5_stage1_ammo_preload",
            "priority": "P1.2 · Stage-1 左侧预装弹药 (T+2交割桥接)",
            "action": "redeem",
            "fund_code": "006932",
            "fund_name": "平安0-3年政策性金融债A",
            "recommended_amount_cny": v23_regime["recommended_preload_redeem_cny"],
            "funding_source": "超 10% 底仓的满 30 天免赎费短债转入活期宝待命",
            "reason": (
                f"当前已有 {v23_regime['stage1_pit_count']} 只卫星进入 Stage-1 左侧深坑观察态（如 {pit_names}），"
                f"且本月卫星配额尚余 {remaining_monthly_slots} 次；提前从超 10% 底仓的满30天 006932 短债中赎回 "
                f"¥{v23_regime['recommended_preload_redeem_cny']:.2f} 至活期宝预装弹药，避免右侧反弹触发时受 T+2 赎回交割延迟踏空。"
            ),
        })

    # --- RULE 4: Core Deep-Value Boost (CSI 300 ERP >= 6.15% + Pit & Right-Side Rebound, or US S&P 500 Deep Drawdown) ---
    csi_pts = dashboard.series("110020")
    csi_sig = (
        evaluate_satellite_fund_signal(
            csi_pts,
            fund_code="110020",
            erp_pct=erp_pct,
            is_defensive=True,
            allow_bootstrap_anti_zombie=True,
            minimum_observations=20,
        )
        if csi_pts
        else {}
    )
    csi_dd_pct = abs(float(csi_sig.get("dd_60d_pct") or 0.0))
    csi_min_rsi = float(csi_sig.get("min_rsi_60d") if csi_sig.get("min_rsi_60d") is not None else 100.0)
    csi_rebound_pct = float(csi_sig.get("rebound_from_trough_pct") or 0.0)
    core_boost_triggered = bool(
        erp_pct is not None
        and erp_pct >= 6.15
        and csi_dd_pct >= 7.5
        and csi_min_rsi <= 36.0
        and 2.0 <= csi_rebound_pct <= 8.0
    )
    core_boost_status = {
        "csi300_erp_pct": erp_pct,
        "erp_threshold_pct": 6.15,
        "csi300_dd_60d_pct": round(-csi_dd_pct, 2),
        "csi300_min_rsi_60d": round(csi_min_rsi, 1) if csi_min_rsi < 100.0 else None,
        "csi300_rebound_pct": round(csi_rebound_pct, 2),
        "rebound_band_pct": [2.0, 8.0],
        "triggered": core_boost_triggered,
        "last_cn_boost_date": runtime_state.get("last_cn_boost_date"),
        "last_us_boost_date": runtime_state.get("last_us_boost_date"),
    }
    if core_boost_triggered and not any(i.get("action") == "buy" and str(i.get("rule_id", "")).startswith("rule3_satellite_") for i in instructions):
        boost_avail = min(remaining_discretionary_cash, 1000.0)
        if boost_avail >= 200.0:
            boost_amt = round(boost_avail * 0.60, 2)
            instructions.append({
                "rule_id": "rule4_core_deep_value_boost",
                "priority": "P1.5 · A股核心大底暴击",
                "action": "buy",
                "fund_code": "110020",
                "fund_name": "易方达沪深300ETF联接A",
                "recommended_amount_cny": boost_amt,
                "funding_source": "活期宝机动池 (暴击60%配比)",
                "reason": (
                    f"沪深300 ERP 达 {erp_pct}% >= 6.15%，60日回撤 -{csi_dd_pct:.1f}%、谷底RSI {csi_min_rsi:.1f}，"
                    f"且右侧企稳反弹 +{csi_rebound_pct:.1f}% 落入 2%~8% 区间，触发核心大底暴击。"
                ),
            })
            remaining_discretionary_cash = round(max(0.0, remaining_discretionary_cash - boost_amt), 2)

    # --- RULE 5: Month-End Sweep (25th ~ 28th) Scheme 3 Gold 7.5% Center & Coupled Short Bond Reservoir ---
    target_gold_pct = v23_regime["target_gold_pct"]
    gold_regime_label = v23_regime["gold_regime_label"]
    gold_overheat = sleeves["gold"]["weight_pct"] > 9.0 and g_rsi >= 75.0
    gold_gap_cny = round(max(0.0, total_assets * (target_gold_pct / 100.0) - gold_val), 2)
    bond_target_pct = v23_regime["effective_bond_target_pct"]
    bond_gap_cny = round(max(0.0, total_assets * (bond_target_pct / 100.0) - bond_val), 2)
    extra_sweep_ammo_cny = v23_regime["extra_sweep_ammo_cny"]
    sweep_status = _month_end_sweep_status(tr, today)

    if is_month_end_window:
        if not sweep_status["gold_swept"]:
            if gold_overheat:
                harvest_gold_cny = round(gold_val - total_assets * 0.075, 2)
                if harvest_gold_cny >= 200.0:
                    instructions.append({
                        "rule_id": "rule5_gold_overheat_harvest",
                        "priority": "P2 · 月末黄金超配过热收割",
                        "action": "redeem",
                        "fund_code": "000216",
                        "fund_name": "华安黄金ETF联接A",
                        "recommended_amount_cny": harvest_gold_cny,
                        "funding_source": "赎回超 7.5% 中枢部分回流 006932 短债",
                        "reason": f"黄金占比 {sleeves['gold']['weight_pct']}% > 9% 且 RSI13={g_rsi:.1f} >= 75 极度过热。",
                    })
            else:
                curr_excess_above_buffer = remaining_discretionary_cash
                if gold_gap_cny >= 100.0 and curr_excess_above_buffer >= 200.0:
                    g_buy = round(min(curr_excess_above_buffer * 0.60, gold_gap_cny, 1200.0, remaining_discretionary_cash), 2)
                    if g_buy >= 100.0:
                        instructions.append({
                            "rule_id": "rule5_month_end_gold_gap",
                            "priority": "P2 · 月末黄金 7.5% 中枢优先补缺",
                            "action": "buy",
                            "fund_code": "000216",
                            "fund_name": "华安黄金ETF联接A",
                            "recommended_amount_cny": g_buy,
                            "funding_source": "超出 ¥1,200 缓冲垫的月末结余 (优先分配上限 60% / ¥1,200)",
                            "reason": f"月末归集窗口：{gold_regime_label}，黄金目标缺口 ¥{gold_gap_cny:.2f}，按方案3缺口优先制补齐。",
                        })
                        remaining_discretionary_cash = round(max(0.0, remaining_discretionary_cash - g_buy), 2)
        if not sweep_status["bond_swept"]:
            after_gold_excess = remaining_discretionary_cash
            rem_for_bond = round(min(max(0.0, after_gold_excess - extra_sweep_ammo_cny), bond_gap_cny, remaining_discretionary_cash), 2)
            if rem_for_bond >= 100.0:
                instructions.append({
                    "rule_id": "rule5_month_end_bond_sweep",
                    "priority": "P3 · 月末三态耦合短债归集",
                    "action": "buy",
                    "fund_code": "006932",
                    "fund_name": "平安0-3年政策性金融债A",
                    "recommended_amount_cny": rem_for_bond,
                    "funding_source": f"活期宝保留定投预留 + ¥{wallet_buffer_target + extra_sweep_ammo_cny:.0f} 机动弹药后的净结余",
                    "reason": (
                        f"每月 25~28 日按 v2.3.1 三态耦合目标（短债动态目标 {bond_target_pct:.1f}%，缺口 ¥{bond_gap_cny:.0f}）归集闲置现金至 006932 短债。"
                    ),
                })
                remaining_discretionary_cash = round(max(0.0, remaining_discretionary_cash - rem_for_bond), 2)

    # Top-5 overall sniper leaderboard for visibility
    all_ranked_routes = sorted(
        [
            {
                "fund_code": r["fund_code"],
                "fund_name": r["fund_name"],
                "theme": r.get("theme", ""),
                "stage": (r.get("signal") or {}).get("stage", "neutral"),
                "score": (r.get("signal") or {}).get("odds_score"),
                "rsi_13": (r.get("signal") or {}).get("rsi_13"),
                "rebound_pct": (r.get("signal") or {}).get("rebound_from_trough_pct"),
                "anti_zombie_pass": (r.get("signal") or {}).get("anti_zombie_pass"),
                "nav_date": (r.get("signal") or {}).get("nav_date"),
            }
            for r in sat_data.get("candidate_routes", [])
            if (r.get("signal") or {}).get("status") == "ready"
        ],
        key=lambda x: (-(float(x["score"]) if x["score"] is not None else -1.0), x["fund_code"]),
    )

    if trade_evidence_error:
        instructions.clear()
        selected_satellites.clear()
        warnings.append({"code": "trade_evidence_unavailable", "message": trade_evidence_error + "；今日暂停自动生成申赎清单，请人工核对。"})

    trade_advice_allowed = bool(runtime_policy.get("satellite_trade_advice_allowed", False))
    evidence_issue = identities.report_issue("data/reports/cashflow_6211_converged_v2_3.json")
    if evidence_issue and not trade_advice_allowed:
        instructions = [i for i in instructions if i.get("rule_id") != "rule3_satellite_stage2_entry"]
        warnings.append({"code": "satellite_evidence_invalidated",
                         "message": "新19条卫星研究评分已恢复；旧20池证据仍失效，研究回测未自动升级为卫星操作建议。"
                         if sat_data.get("research_scoring_enabled") else "卫星新增建议已暂停：旧候选池回测证据受身份错配影响，须修订复核。"})
    if sat_data.get("research_scoring_enabled") and not trade_advice_allowed:
        instructions = [i for i in instructions if not str(i.get("rule_id", "")).startswith(("rule2_satellite_", "rule3_satellite_"))]
    # A final check also covers held-fund exits and future instruction branches.
    checked_instructions = []
    for instruction in instructions:
        identity = identities.check(instruction["fund_code"], instruction.get("fund_name", ""))
        if identity["status"] == "verified":
            checked_instructions.append(instruction)
        else:
            warnings.append({"code": "fund_identity_blocked", "message": f"{instruction['fund_code']}：{identity['reason']}；本项建议已阻断。"})
    instructions = checked_instructions
    surviving_satellite_buys = {
        i["fund_code"] for i in instructions if i["rule_id"] == "rule3_satellite_stage2_entry"
    }
    selected_satellites = [c for c in selected_satellites if c["fund_code"] in surviving_satellite_buys]
    # Recompute the ledger from the final advice after all gates have run.
    total_buy_cny = round(sum(i["recommended_amount_cny"] for i in instructions if i.get("action") == "buy"), 2)
    if total_buy_cny > excess_above_buffer + 0.01:
        raise AssertionError(
            f"资金守恒校验失败：当日申购建议总额 ¥{total_buy_cny:.2f} 超出资金垫外可用现金 ¥{excess_above_buffer:.2f}"
        )
    # An existing funding shortfall is reported above, not a calculation failure.
    # Any positive buy must still leave the full core reserve untouched.
    if total_buy_cny > 0 and (effective_wallet_cash - total_buy_cny) < (reserved_for_core - 0.01):
        raise AssertionError(
            f"定投预留保护失败：当日申购扣减后活期宝 ¥{effective_wallet_cash - total_buy_cny:.2f} 低于定投预留 ¥{reserved_for_core:.2f}"
        )

    remaining_discretionary_cash = round(max(0.0, discretionary_wallet - total_buy_cny), 2)
    summary = {
        "satellite_scoring": {"enabled": sat_data.get("research_scoring_enabled", False),
            "revision": sat_data.get("scoring_revision"),
            "pool_size": len(sat_data.get("candidate_routes", [])), "scored_count": len(all_ranked_routes),
            "trade_advice_allowed": trade_advice_allowed,
            "evidence_sha256": hashlib.sha256(json.dumps(all_ranked_routes, sort_keys=True).encode()).hexdigest()},
        "identity_revision": identities.revision,
        "kernel_version": f"cashflow_6211@{active_version}",
        "as_of": now.isoformat(),
        "date": today.isoformat(),
        "window_phase": "月末归集窗口 (25~28日)" if is_month_end_window else "月内机动待命期 (1~24日)",
        "action_required": bool(instructions or warnings),
        "account": {
            "refresh_status": "failed" if account_refresh_error else "current" if require_current_account_snapshot else "archived",
            "snapshot_as_of": snap_as_of,
            "fund_value_cny": round(fund_value, 2),
            "snapshot_wallet_cash_cny": round(snap_cash, 2),
            "pending_topup_cny": round(pending_topup, 2),
            "effective_wallet_cash_cny": effective_wallet_cash,
            "total_assets_cny": total_assets,
            "reserved_for_remaining_dca_cny": reserved_for_core,
            "discretionary_wallet_cny": discretionary_wallet,
            "wallet_buffer_target_cny": wallet_buffer_target,
            "excess_above_buffer_cny": excess_above_buffer,
            "total_recommended_buys_cny": total_buy_cny,
            "remaining_discretionary_cash_cny": round(remaining_discretionary_cash, 2),
            "post_trade_wallet_cash_cny": round(effective_wallet_cash - total_buy_cny, 2),
            "cash_conservation_verified": True,
        },
        "dca_schedule": dca_schedule,
        "sleeves": sleeves,
        "monthly_state": {
            "month": today.strftime("%Y-%m"),
            "sat_buys_used": len(month_sat_triggered_codes),
            "sat_buys_limit": 2,
            "active_sat_positions_count": len(active_held_sat_codes),
            "active_sat_codes": sorted(active_held_sat_codes),
            "pending_sat_codes": sorted(pending_buy_sat_codes),
            "proposed_new_sat_codes": sorted({
                i["fund_code"] for i in instructions
                if i.get("rule_id") == "rule3_satellite_stage2_entry"
                and i["fund_code"] not in active_held_sat_codes
            }),
            "max_concurrent_sat_positions": max_concurrent_sat_positions,
            "sat_triggered_codes": sorted(month_sat_triggered_codes),
            "sat_triggered_themes": sorted(month_sat_triggered_themes),
            "sat_total_cap_pct": v23_regime["sat_total_cap_pct"],
            "sat_single_cap_pct": v23_regime["sat_single_cap_pct"],
            "sat_total_cap_15pct_cny": sat_total_cap_cny,
            "sat_single_cap_7_5pct_cny": single_sat_cap_cny,
            "sat_remaining_room_cny": sat_cap_room_cny,
            "stage1_pit_count": v23_regime["stage1_pit_count"],
        },
        "market_regime": {
            "csi300_erp_pct": erp_pct,
            "erp_regime": v23_regime["erp_regime"],
            "erp_regime_label": v23_regime["erp_regime_label"],
            "effective_satellite_rebound_min_pct": live_rebound_min_pct,
            "backtest_dynamic_rebound_min_pct": backtest_rebound_min_pct,
            "core_boost_status": core_boost_status,
            "gold_regime_label": gold_regime_label,
            "gold_target_weight_pct": target_gold_pct,
            "gold_rsi_13": g_rsi,
            "gold_gap_cny": gold_gap_cny,
            "bond_target_weight_pct": bond_target_pct,
            "bond_floor_weight_pct": v23_regime["bond_floor_pct"],
            "bond_gap_cny": bond_gap_cny,
            "v23_dynamic_non_core_regime": v23_regime,
        },
        "instructions": instructions,
        "warnings": warnings,
        "held_satellite_tracking": held_sat_tracking,
        "stage2_selected_candidates": selected_satellites,
        "stage2_eliminated_candidates": eliminated_candidates,
        "top5_watchlist": all_ranked_routes[:5],
        "satellite_research_ranking": all_ranked_routes,
    }
    summary["markdown_brief"] = render_kernel_markdown(summary)
    if persist:
        state_store.save_daily_run(summary)
    return summary


def render_kernel_markdown(summary: dict) -> str:
    """Format the daily kernel output into a clear morning operational brief."""
    acct = summary["account"]
    dca = summary["dca_schedule"]
    sl = summary["sleeves"]
    ms = summary["monthly_state"]
    mr = summary["market_regime"]
    insts = summary["instructions"]
    warns = summary["warnings"]

    header_icon = "🚨" if insts else ("⚠️" if warns else "✅")
    sat_cap_pct = ms.get("sat_total_cap_pct", 15.0)
    single_cap_pct = ms.get("sat_single_cap_pct", 7.5)
    lines = [
        f"{header_icon} **【6211 每日早盘人工复核】** ({summary['date']})",
        f"策略内核：`{summary['kernel_version']}` ｜ 阶段：{summary['window_phase']} ｜ 快照基准：`{acct['snapshot_as_of'][:16] if acct['snapshot_as_of'] else '未知'}`",
        "",
        "### 一、 账户资金与定投水位账本",
        f"- **总资产**：¥{acct['total_assets_cny']:,.2f}（基金持仓 ¥{acct['fund_value_cny']:,.2f} ＋ 活期宝有效余额 ¥{acct['effective_wallet_cash_cny']:,.2f}"
        + (f"，含待对账新充值 ¥{acct['pending_topup_cny']:,.2f}）" if acct["pending_topup_cny"] > 0 else "）"),
        f"- **本月剩余核心定投预留**：**¥{acct['reserved_for_remaining_dca_cny']:,.2f}**（今日待扣 ¥{dca['today_unpaid_cny']:,.2f} ＋ 后续 {dca['remaining_trading_days_after_today']} 个交易日/含 {dca['remaining_thursdays_after_today']} 个周四共 ¥{dca['remaining_after_today_cny']:,.2f}）",
        f"- **活期宝可动用机动池**：**¥{acct['discretionary_wallet_cny']:,.2f}**（常设资金垫目标 ¥{acct['wallet_buffer_target_cny']:,.0f}，超垫净结余 ¥{acct['excess_above_buffer_cny']:,.2f}）",
        f"- **四仓当前水位**：核心 **{sl['core']['weight_pct']}%** (¥{sl['core']['value_cny']:,.2f}) ｜ 短债 **{sl['bond']['weight_pct']}%** (¥{sl['bond']['value_cny']:,.2f}) ｜ 黄金 **{sl['gold']['weight_pct']}%** (¥{sl['gold']['value_cny']:,.2f}) ｜ 卫星 **{sl['satellite']['weight_pct']}%** (¥{sl['satellite']['value_cny']:,.2f})",
        f"- **v2.3 三态耦合门禁**：{mr.get('erp_regime_label', '中性态')} ｜ 本月已触发 {ms['sat_buys_used']}/{ms['sat_buys_limit']} 次 ｜ 并发持仓 {ms.get('active_sat_positions_count', 0)}/{ms.get('max_concurrent_sat_positions', 3)} 只 ｜ {sat_cap_pct:.0f}% 卫星总上限 ¥{ms['sat_total_cap_15pct_cny']:,.0f} ｜ {single_cap_pct:.1f}% 单只上限 ¥{ms['sat_single_cap_7_5pct_cny']:,.0f} ｜ Stage-1 左侧坑 {ms.get('stage1_pit_count', 0)} 只",
        "",
        "### 二、 今日建议与观察（须按渠道记录人工复核）",
    ]

    if insts:
        for idx, item in enumerate(insts, 1):
            act_label = "🟢 申购" if item["action"] == "buy" else "🔴 赎回"
            lines.append(
                f"{idx}. **[{item['priority']}] {act_label} `{item['fund_code']}` {item['fund_name']}**"
            )
            lines.append(f"   - **建议金额**：**¥{item['recommended_amount_cny']:,.2f}**（资金通道：{item['funding_source']}）")
            if item.get("buffer_hold_alternative"):
                lines.append(f"   - **首月建垫提示**：{item['buffer_hold_alternative']}")
            lines.append(f"   - **规则依据**：{item['reason']}")
    else:
        lines.append("- **今日无主动申赎指令**：核心仓由同花顺自动定投扣款，机动盘继续静默待命。")

    if warns:
        lines.append("")
        lines.append("### 三、 渠道定投与账户异常提醒")
        for w in warns:
            lines.append(f"- ⚠️ {w['message']}")

    if summary["stage2_eliminated_candidates"]:
        lines.append("")
        lines.append("### 四、 同日二阶段候选门禁过滤明细（为何未入选）")
        for elim in summary["stage2_eliminated_candidates"]:
            lines.append(f"- `{elim['fund_code']}` {elim['fund_name']}（{elim['score']}分）：**已过滤** —— {elim['filter_reason']}")

    lines.append("")
    lines.append("### 五、 宏观温度计与 Top-5 卫星赔率雷达")
    alignment_note = "口径完全对齐" if mr['effective_satellite_rebound_min_pct'] == mr['backtest_dynamic_rebound_min_pct'] else "口径尚未对齐"
    lines.append(
        f"- **A股核心大底监控**：沪深300 ERP **{mr['csi300_erp_pct']}%**（暴击阈值 ≥6.15%，当前{'已触发' if mr['core_boost_status']['triggered'] else '未触发'}；卫星右侧反弹门槛已按 ERP 动态设为 ≥{mr['effective_satellite_rebound_min_pct']:.1f}%，{alignment_note}）"
    )
    lines.append(
        f"- **非核心 40% 三态耦合**：黄金 (`000216`) RSI13={mr['gold_rsi_13']:.1f} 处于「{mr['gold_regime_label']}」（缺口 ¥{mr['gold_gap_cny']:,.2f}）｜ 短债 (`006932`) 动态目标 **{mr.get('bond_target_weight_pct', 20.0):.1f}%**（硬底线 10.0%）"
    )
    for idx, r in enumerate(summary["top5_watchlist"], 1):
        lines.append(
            f"  {idx}. `{r['fund_code']}` {r['fund_name']} ｜ 评分 **{r['score']}** ｜ 状态 `{r['stage']}` ｜ RSI13 {r['rsi_13']} ｜ 反弹 +{r['rebound_pct']}%（净值日 {r['nav_date']}）"
        )

    return "\n".join(lines)
