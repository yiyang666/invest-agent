"""Frozen-pool 6211 exploratory event ledger. Offline; no execution imports.

Submission, NAV pricing, confirmation and redemption receipt are distinct events.
All product rules applied to the past are explicit counterfactual assumptions.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from statistics import stdev

from invest_agent.data.identity import FundIdentityRegistry
from invest_agent.metrics.fund import load_nav_series
from invest_agent.metrics.rsi import simple_rsi
from invest_agent.backtest.local_research import calculate_path_metrics
from invest_agent.backtest.subscription_engine import CashContribution
from invest_agent.strategies.cashflow_6211 import satellite_theme_group_v233
from scripts.sync_fund_fee_rules import _parse_redemption_tier

D = Decimal
CENT = D("0.01")
ZERO = D(0)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def money(value):
    return D(str(value)).quantize(CENT, rounding=ROUND_DOWN)


def direction(route):
    # Same sector is not a duplicate; these indices remain parallel directions.
    if route["fund_code"] == "020894":
        return "robotics_cni"
    if route["fund_code"] == "014881":
        return "robotics_csi"
    return {"012863": "battery", "009068": "new_energy_vehicle",
            "019088": "rare_metals", "011036": "rare_earth"}.get(
                route["fund_code"], route["group_id"])


def fee_at(rule, holding_days):
    for tier in rule["redemption_fee_tiers"]:
        parsed = _parse_redemption_tier({"time": tier["label"], "rate": tier["rate_display"]})
        lo, hi = parsed["minimum_holding_days_inclusive"], parsed["maximum_holding_days_exclusive"]
        if holding_days >= lo and (hi is None or holding_days < hi):
            return D(str(parsed["rate"]))
    raise ValueError("holding period not covered by frozen fees")


class Inputs:
    def __init__(self, root, database, spec, fees, benchmark=None):
        self.root, self.database, self.spec, self.fees = Path(root), Path(database), spec, fees
        self.routes = {r["fund_code"]: r for r in spec["pool_snapshot"]["routes"]}
        if len(self.routes) != 19 or any(r["share_class"] != "C" for r in self.routes.values()):
            raise ValueError("frozen 19-C-class pool required")
        registry = FundIdentityRegistry(self.root)
        # NAV and product identities must belong to the same frozen database.
        with sqlite3.connect(f"file:{self.database}?mode=ro", uri=True) as con:
            con.row_factory=sqlite3.Row
            metadata=con.execute("SELECT m.* FROM fund_metadata_observations m JOIN data_batches b USING(batch_id) "
                "WHERE b.quality_status IN ('pass','partial') ORDER BY m.source_observed_at,m.batch_id")
            registry.metadata={r["fund_code"]:dict(r) for r in metadata}
        for code, route in self.routes.items():
            if registry.check(code, route["fund_name"])["status"] != "verified":
                raise ValueError(f"identity/quarantine blocked: {code}")
        schedule = spec["rules"]["core_dca"]
        self.plans = [(c, "daily", D(10)) for c in schedule["daily_8_funds_10cny_each"]]
        self.plans += [(c, "weekly", D(str(v))) for c, v in schedule["weekly_thursday_funds"].items()]
        self.plans += [(c, "monthly", D(str(v))) for c, v in schedule["monthly_first_trading_day_funds"].items()]
        benchmark = benchmark or json.loads((self.root / "config/backtest_research_scenario_v11.json").read_text())
        self.benchmark = benchmark
        for route in benchmark["routes"]:
            fees.setdefault(route["fund_code"], {"discounted_first_tier_purchase_fee_rate": route["purchase_fee_rate"],
                                                "redemption_fee_tiers": []})
        codes = set(self.routes) | {c for c, _, _ in self.plans} | {"006932", "000216"} | {r["fund_code"] for r in benchmark["routes"]}
        self.codes = sorted(codes)
        self.units, self.acc, self.dates, self.rsis = {}, {}, {}, {}
        self.provenance = {}
        self.qdii = set()
        for code in self.codes:
            meta = registry.metadata.get(code)
            if not meta:
                raise ValueError(f"missing identity: {code}")
            fields = json.loads(meta["raw_fields_json"])
            full = fields.get("基金全称", meta["fund_name"])
            if "QDII" in full.upper():
                self.qdii.add(code)
            self.units[code] = load_nav_series(database, fund_code=code, nav_field="unit_nav", as_of=date(2026, 9, 30))
            self.acc[code] = load_nav_series(database, fund_code=code, as_of=date(2026, 9, 30))
            self.dates[code] = [p.nav_date for p in self.units[code]]
            self.rsis[code] = simple_rsi([float(p.nav) for p in self.acc[code]], 13)
            if code not in fees or fees[code].get("discounted_first_tier_purchase_fee_rate") is None:
                raise ValueError(f"unknown purchase fee: {code}")
            for t in fees[code].get("redemption_fee_tiers", []):
                _parse_redemption_tier({"time": t["label"], "rate": t["rate_display"]})
            self.provenance[code] = {"name": full, "first_nav": str(self.dates[code][0]),
                "last_nav": str(self.dates[code][-1]), "observations": len(self.dates[code]),
                "batches": sorted({(p.batch_id, p.content_sha256) for p in self.units[code] + self.acc[code]})}
        # The common decision calendar is explicit, rather than the union of
        # overseas NAV dates (which can create spurious Chinese DCA sessions).
        self.calendar = [p.nav_date for p in self.units["110020"]]
        self.stats_cache = {}
        with sqlite3.connect(f"file:{self.database}?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            self.distributions = list(con.execute("""
                WITH ranked AS (
                  SELECT n.*, b.content_sha256, ROW_NUMBER() OVER(
                    PARTITION BY n.fund_code,n.ex_date ORDER BY b.published_at DESC,n.batch_id DESC) rn
                  FROM fund_distribution_observations n JOIN fund_distribution_batches b USING(batch_id)
                  WHERE b.quality_status IN ('pass','partial'))
                SELECT * FROM ranked WHERE rn=1 ORDER BY ex_date
            """))
            self.market = {}
            for sid in ("index_valuation:000300:pe_ttm", "market_series:bond_yield:CN_10Y"):
                self.market[sid] = list(con.execute("""
                    WITH ranked AS (
                      SELECT n.*,b.content_sha256,ROW_NUMBER() OVER(PARTITION BY series_id,observation_date
                        ORDER BY b.published_at DESC,n.batch_id DESC) rn
                      FROM market_numeric_observations n JOIN market_data_batches b USING(batch_id)
                      WHERE b.quality_status IN ('pass','partial') AND series_id=?)
                    SELECT * FROM ranked WHERE rn=1 ORDER BY observation_date
                """, (sid,)))
        self.distribution_manifest = [{"fund_code": r["fund_code"], "date": r["ex_date"],
            "cash_per_share": r["cash_per_share"], "batch": r["batch_id"], "sha256": r["content_sha256"]}
            for r in self.distributions if r["fund_code"] in codes]

    def shift(self, when, sessions):
        idx = bisect_left(self.calendar, when) + sessions
        if 0 <= idx < len(self.calendar):
            return self.calendar[idx]
        # Outstanding events after the last observed session remain in transit.
        result = self.calendar[-1]
        for _ in range(idx - len(self.calendar) + 1):
            result += timedelta(days=1)
            while result.weekday() >= 5:
                result += timedelta(days=1)
        return result

    def lag(self, code, kind, extra=0):
        return self.spec["execution_assumptions"][kind + "_lag_sessions"]["qdii" if code in self.qdii else "domestic"] + extra

    def mark(self, code, when):
        i = bisect_right(self.dates[code], when) - 1
        if i < 0:
            return None
        return self.units[code][i]

    def exact(self, code, when):
        i = bisect_left(self.dates[code], when)
        return self.units[code][i].nav if i < len(self.dates[code]) and self.dates[code][i] == when else None

    def stats(self, code, when, publication_extra=0):
        cutoff = self.shift(when, -self.lag(code, "signal", publication_extra))
        pts = self.acc[code]
        dates = [p.nav_date for p in pts]
        n = bisect_right(dates, cutoff)
        if n < 21 or (when - dates[n - 1]).days > 7:
            return None
        key = code, n
        if key in self.stats_cache:
            return self.stats_cache[key]
        values = [float(p.nav) for p in pts[max(0, n - 201):n]]
        tail = values[-60:]
        rsi = [v for v in self.rsis[code][max(0, n - 60):n] if v is not None]
        rets = [b / a - 1 for a, b in zip(values, values[1:])]
        peak, dd = tail[0], 0.0
        for value in tail:
            peak = max(peak, value)
            dd = max(dd, 1 - value / peak)
        low, current = min(tail), tail[-1]
        result = {"date": dates[n-1], "count": n, "cur": current,
            "ma5": sum(values[-5:])/5, "ma10": sum(values[-10:])/10,
            "ma20": sum(values[-20:])/20, "ma200": sum(values[-200:])/min(200,n),
            "vol": stdev(rets)*math.sqrt(252) if len(rets)>1 else 0,
            "ret": current/values[0]-1, "drawdown": dd,
            "rebound": current/low-1, "rsi": rsi[-1] if rsi else 50,
            "min_rsi": min(rsi) if rsi else 50,
            "pullback": 1-current/max(values[-20:])}
        self.stats_cache[key] = result
        return result

    def erp(self, when):
        values = []
        for sid, rows in self.market.items():
            prior = [r for r in rows if r["observation_date"] < str(when)
                     and (not r["published_date"] or r["published_date"] < str(when))]
            if not prior:
                return None
            row = prior[-1]
            if (when-date.fromisoformat(row["observation_date"])).days > 31:
                return None
            values.append(float(row["value"]))
        return 100 / values[0] - values[1] if values[0] > 0 else None


@dataclass
class Lot:
    code: str
    priced: date
    confirmed: date
    shares: Decimal
    cost: Decimal
    locked: Decimal = ZERO


class Ledger:
    def __init__(self, inputs, start, end, monthly=5000, publication_extra=0, arrival_extra=0,
                 satellite_cap=1000, strict_shared_caps=False,
                 initial_buffer_cny=None, wallet_buffer_target_cny=None):
        self.inputs, self.start, self.end = inputs, start, end
        self.days = [d for d in inputs.calendar if start <= d <= end]
        if len(self.days) < 2:
            raise ValueError("insufficient calendar")
        self.monthly = D(monthly)
        self.publication_extra, self.arrival_extra = publication_extra, arrival_extra
        self.satellite_cap, self.strict_shared_caps = D(satellite_cap), strict_shared_caps
        capital = getattr(inputs, "spec", {}).get("inputs", {}).get("capital", {})
        self.initial_buffer = money(initial_buffer_cny if initial_buffer_cny is not None
                                    else capital.get("initial_and_ongoing_wallet_buffer_cny", 1200))
        self.wallet_buffer_target = money(wallet_buffer_target_cny if wallet_buffer_target_cny is not None
                                          else capital.get("wallet_buffer_target_cny", 1200))
        if min(self.initial_buffer, self.wallet_buffer_target) < 0:
            raise ValueError("wallet buffers must be nonnegative")
        self.cash = self.initial_buffer
        self.revolving_buffer = getattr(inputs, "spec", {}).get("execution_assumptions", {}).get("wallet_buffer_mode") == "revolving_cash_bridge"
        self.lots, self.orders, self.receivables, self.events, self.rows = [], [], [], [], []
        self.counters = Counter()
        self.fees, self.purchase_fees, self.distribution_cash = ZERO, ZERO, ZERO
        self.contributions = []
        self.harvested = set()
        self.core_codes = {c for c, _, _ in inputs.plans}
        self.day_spend = defaultdict(Decimal)
        self.month_codes, self.month_directions = set(), set()
        self.last_boost = {}
        self.month_boost = False
        self.month_swept = False
        self.month = None

    def values(self, when, visible=False):
        vals = defaultdict(Decimal)
        for lot in self.lots:
            mark_date = self.inputs.shift(when, -self.inputs.lag(lot.code,"signal",self.publication_extra)) if visible else when
            mark = self.inputs.mark(lot.code, mark_date)
            if mark:
                vals[lot.code] += lot.shares * (lot.cost if visible and lot.confirmed>when else mark.nav)
        for order in self.orders:
            if order["side"] == "buy":
                vals[order["code"]] += order["amount"]
        return vals

    def total(self, when, visible=False):
        return self.cash + sum(self.values(when,visible=visible).values(), ZERO) + sum((r[1] for r in self.receivables), ZERO)

    def reserve(self, when):
        future = [d for d in self.days if d > when and (d.year,d.month)==(when.year,when.month)]
        return sum((amount for d in future for _, cadence, amount in self.inputs.plans
                    if cadence == "daily" or (cadence == "weekly" and d.weekday()==3)), ZERO) + self.wallet_buffer_target

    def submit_buy(self, code, amount, when, reason):
        amount = money(min(D(amount), self.cash))
        if self.inputs.mark(code, self.inputs.shift(when, -1)) is None:
            self.counters["preinception_buy_blocked"] += 1
            return False
        if code in self.inputs.routes:
            route_cap = getattr(self, "route_daily_caps", {}).get(code, self.satellite_cap)
            amount = min(amount, max(ZERO, route_cap-self.day_spend[code]))
            minimum = D(100)
        else:
            minimum = D(1)
        if self.strict_shared_caps:
            group = next((g for g in (("017641","019305"),("019441","019172")) if code in g), None)
            if group:
                cap = D(10)-sum((self.day_spend[c] for c in group), ZERO)
                if amount > cap:
                    self.counters["shared_cap_reduced_orders"] += 1
                amount = min(amount, max(ZERO, cap))
        if amount < minimum:
            return False
        self.cash -= amount
        self.day_spend[code] += amount
        self.orders.append({"side":"buy","code":code,"amount":amount,"submitted":when,"reason":reason})
        self.counters["buy_orders"] += 1
        return True

    def submit_sell(self, code, amount, when, reason, min_days=30, max_fee=D("0.0005"), min_gain=None):
        mark = self.inputs.mark(code, self.inputs.shift(when, -self.inputs.lag(code,"signal",self.publication_extra)))
        if mark is None:
            return ZERO
        chosen, gross = [], ZERO
        for lot in self.lots:
            if lot.code != code or lot.confirmed > when:
                continue
            days = (when-lot.confirmed).days
            fee = fee_at(self.inputs.fees[code], days)
            gain = mark.nav*(1-fee)/lot.cost-1
            available = lot.shares-lot.locked
            if days < min_days or fee > max_fee or (min_gain is not None and gain < min_gain) or available <= 0:
                continue
            qty = min(available, max(ZERO, (D(amount)-gross)/mark.nav)).quantize(CENT, rounding=ROUND_DOWN)
            if qty <= 0:
                continue
            lot.locked += qty
            chosen.append((lot,qty))
            gross += qty*mark.nav
            if gross >= D(amount)-D(1):
                break
        if not chosen:
            return ZERO
        self.orders.append({"side":"sell","code":code,"lots":chosen,"submitted":when,"reason":reason})
        self.counters[reason] += 1
        return gross

    def request_bond_funding(self, desired, available, when):
        # All unreceived proceeds remain unavailable. Already expected proceeds
        # reduce the funding request, not the available trading cash.
        incoming = sum((amount for _,amount in self.receivables), ZERO)
        needed = max(ZERO,D(desired)-D(available)-incoming)
        if needed < 100 or any(o["code"]=="006932" and o["side"]=="sell" for o in self.orders):
            return ZERO
        return self.submit_sell("006932",needed,when,"bond_funding",30,D(0))

    def satellite_cash(self, when):
        protected = self.reserve(when) - (self.wallet_buffer_target if self.revolving_buffer else ZERO)
        return max(ZERO, self.cash - protected)

    def replenish_buffer(self, when):
        if self.revolving_buffer:
            return self.request_bond_funding(self.reserve(when), self.cash, when)
        return ZERO

    def settle(self, when):
        for r in list(self.receivables):
            if r[0] <= when:
                self.cash += r[1]
                self.receivables.remove(r)
        for row in self.inputs.distributions:
            if row["ex_date"] != str(when):
                continue
            qty = sum((l.shares for l in self.lots if l.code==row["fund_code"] and l.priced < when), ZERO)
            if qty > 0:
                amount = money(qty*D(row["cash_per_share"]))
                self.receivables.append((self.inputs.shift(when,3),amount))
                self.distribution_cash += amount
                self.counters["cash_dividends"] += 1

    def price_orders(self, when):
        remaining = []
        for order in self.orders:
            code = order["code"]
            nav = self.inputs.exact(code,when)
            if nav is None:
                remaining.append(order)
                continue
            if order["side"] == "buy":
                rate = D(str(order.get("fee_override",self.inputs.fees[code]["discounted_first_tier_purchase_fee_rate"])))
                fee = money(order["amount"]*rate/(1+rate))
                shares = ((order["amount"]-fee)/nav).quantize(CENT,rounding=ROUND_DOWN)
                # Return share rounding residual rather than silently destroying cash.
                residual = order["amount"]-fee-shares*nav
                self.cash += residual
                self.lots.append(Lot(code,when,self.inputs.shift(when,self.inputs.lag(code,"confirmation")),
                                     shares,(order["amount"]-residual)/shares))
                self.fees += fee
                self.purchase_fees += fee
                value = order["amount"]
            else:
                value = ZERO
                for lot,qty in order["lots"]:
                    rate = fee_at(self.inputs.fees[code],(when-lot.confirmed).days)
                    fee = money(qty*nav*rate)
                    lot.shares -= qty
                    lot.locked -= qty
                    self.fees += fee
                    value += qty*nav-fee
                self.receivables.append((self.inputs.shift(when,self.inputs.lag(code,"redemption_arrival",self.arrival_extra)),value))
            self.events.append({"date":str(when),"submitted":str(order["submitted"]),"side":order["side"],
                                "code":code,"amount":str(money(value)),"reason":order["reason"]})
        self.orders = remaining

    def append_row(self, when, flow):
        if self.cash < 0 or any(l.shares < 0 or l.locked < 0 or l.locked > l.shares for l in self.lots):
            raise AssertionError("cash/share conservation failed")
        vals = self.values(when)
        pending = sum((o["amount"] for o in self.orders if o["side"]=="buy"),ZERO)
        receivable = sum((r[1] for r in self.receivables),ZERO)
        value = self.cash+sum(vals.values(),ZERO)+receivable
        ages = [(when-self.inputs.mark(c,when).nav_date).days for c,v in vals.items()
                if v>0 and self.inputs.mark(c,when)]
        self.rows.append({"visible_date":str(when),"total_value_cny":str(value),
            "invested_value_cny":str(sum(vals.values(),ZERO)-pending),"available_cash_cny":str(self.cash),
            "pending_subscription_cash_cny":str(pending),"distribution_receivable_cny":str(receivable),
            "external_flow_cny":str(int(flow)) if flow == flow.to_integral_value() else str(flow),
            "fees_total_cny":str(self.fees),
            "position_values":{c:str(v) for c,v in vals.items() if v>0},
            "maximum_mark_age_days":max(ages,default=0)})

    def run_benchmark(self):
        """631 v1.5 target-gap policy, priority routes, caps and 5/15/25 tranches.

        Uses the same ledger/timing as the candidate, while the authoritative
        allocation and queue rules come from the frozen baseline v11 scenario.
        """
        scenario=self.inputs.benchmark
        weights={k:D(v) for k,v in scenario["allocation_profiles"][0]["weights"].items()}
        routes=sorted(scenario["routes"],key=lambda r:(r["sleeve"],r["priority"]))
        sleeve_of={r["fund_code"]:r["sleeve"] for r in routes}
        queued=defaultdict(Decimal)
        for when in self.days:
            self.day_spend.clear()
            vals=self.values(when,visible=True)
            if (when.year,when.month)!=self.month:
                self.month=when.year,when.month
                self.cash+=self.monthly
                flow=self.monthly+(self.initial_buffer if when==self.days[0] else ZERO)
                self.contributions.append(CashContribution("flow-"+str(when),when,flow))
                total=self.total(when,visible=True)
                sleeve_values=defaultdict(Decimal)
                for c,value in vals.items():sleeve_values[sleeve_of[c]]+=value
                gaps={k:max(ZERO,total*w-sleeve_values[k]-queued[k]) for k,w in weights.items()}
                denominator=sum(gaps.values(),ZERO)
                free=max(ZERO,self.cash-sum(queued.values(),ZERO))
                allocated=ZERO
                for k in sorted(gaps):
                    amount=money(free*gaps[k]/denominator) if denominator else ZERO
                    queued[k]+=amount;allocated+=amount
                if denominator and allocated<free:
                    queued[max(gaps,key=gaps.get)]+=free-allocated
            else:flow=ZERO
            self.settle(when)
            shared_spent=defaultdict(Decimal)
            # Unlimited routes execute on the first common session on/after
            # each 5/15/25 target. Unfilled limited orders carry across months.
            tranche_dates=[]
            month_days=[d for d in self.days if (d.year,d.month)==self.month]
            for target in (5,15,25):
                tranche_dates.extend([next((d for d in month_days if d.day>=target),None)])
            for r in routes:
                sleeve,code=r["sleeve"],r["fund_code"]
                if queued[sleeve]<=0:continue
                cap=D(r["daily_cap_cny"]) if r.get("daily_cap_cny") else None
                if cap is None and when not in tranche_dates:continue
                amount=min(queued[sleeve],self.cash)
                if cap is not None:amount=min(amount,cap)
                else:
                    remaining=max(1,sum(d is not None and d>=when for d in tranche_dates))
                    amount=money(amount/D(remaining))
                group=r.get("shared_daily_cap_group")
                if group:amount=min(amount,max(ZERO,D(r["shared_daily_cap_cny"])-shared_spent[group]))
                if amount<D(r["minimum_order_cny"]):continue
                # Baseline route purchase costs are baseline assumptions, not
                # the candidate's current fee snapshot.
                if self.submit_buy(code,amount,when,"631_target_gap"):
                    self.orders[-1]["fee_override"]=r["purchase_fee_rate"]
                    queued[sleeve]-=amount
                    if group:shared_spent[group]+=amount
            self.price_orders(when)
            self.append_row(when,flow)
        return self.finish("631_v1_5")

    def run(self, variant="global_expanded_lifecycle", vol_floor=.28, parallel=False):
        if str(variant).startswith("v2_3_"):
            return self.run_v23(variant=variant, vol_floor=vol_floor)
        full_exit = variant != "expanded_no_three_exit"
        selected_routes = self.inputs.routes
        if variant == "regional_lifecycle":
            selected_routes = {c:r for c,r in selected_routes.items() if r.get("minimum_daily_capacity_cny") is None}
        elif variant == "verified_capacity_only":
            selected_routes = {c:r for c,r in selected_routes.items() if r.get("minimum_daily_capacity_cny") is not None}
        elif variant == "core_defensive_only":
            selected_routes = {}
        parallel = parallel or variant == "expanded_parallel_directions"
        for when in self.days:
            self.day_spend.clear()
            flow = ZERO
            if (when.year,when.month) != self.month:
                self.month = when.year,when.month
                self.month_codes, self.month_directions = set(),set()
                self.month_boost, self.month_swept = False,False
                self.cash += self.monthly
                flow = self.monthly+(self.initial_buffer if when==self.days[0] else ZERO)
                self.contributions.append(CashContribution("flow-"+str(when), when, flow))
            self.settle(when)
            first = when==next(d for d in self.days if (d.year,d.month)==self.month)
            for code,cadence,amount in self.inputs.plans:
                if cadence=="daily" or (cadence=="weekly" and when.weekday()==3) or (cadence=="monthly" and first):
                    if self.cash < amount:
                        self.counters["core_cash_shortfall_orders"] += 1
                    self.submit_buy(code,min(self.cash,amount),when,"core_dca")
            vals, total = self.values(when,visible=True), self.total(when,visible=True)
            satval = sum((vals[c] for c in selected_routes),ZERO)
            stats = {c:self.inputs.stats(c,when,self.publication_extra) for c in selected_routes}
            for c,st in stats.items():
                if not st or vals[c] <= 0:
                    continue
                reason, fraction, min_days, max_fee, gain = None,D("0.5"),30,D("0.0005"),D("0.10")
                if st["rebound"] >= .18 and st["rsi"] >= 70:
                    reason="normal_half_harvest"
                elif st["rebound"] >= .25 and st["rsi"] >= 75:
                    reason,min_days,max_fee,gain="extreme_half_harvest",7,D("0.005"),D("0.14")
                if reason:
                    if full_exit and vals[c]/2 < 150:
                        fraction,reason=D(1),"tail_exit"
                    sold=self.submit_sell(c,vals[c]*fraction,when,reason,min_days,max_fee,gain)
                    if sold:
                        self.harvested.add(c)
                        continue
                    # If the normal tier cannot sell any eligible lot, try extreme.
                    if st["rebound"]>=.25 and st["rsi"]>=75:
                        if self.submit_sell(c,vals[c]*fraction,when,"extreme_half_harvest",7,D("0.005"),D("0.14")):
                            self.harvested.add(c)
                            continue
                if full_exit and c in self.harvested and st["cur"]<st["ma20"] and st["pullback"]>=.05:
                    self.submit_sell(c,vals[c],when,"post_harvest_exit")
                elif full_exit and when.day>=25 and not self.month_swept and st["cur"]<st["ma20"] and (st["vol"]<vol_floor or st["ret"]<-.15):
                    self.submit_sell(c,vals[c],when,"zombie_exit")
            erp = self.inputs.erp(when)
            rebound_min = .02 if erp is not None and erp>=5.8 else .04 if erp is not None and erp<=5.25 else .03
            candidates=[]
            for c,st in stats.items():
                if not st or st["count"]<201 or c in self.month_codes:
                    continue
                group=direction(selected_routes[c])
                if not parallel and group in self.month_directions:
                    continue
                if not (st["min_rsi"]<=35 or st["drawdown"]>=.15):continue
                if st["vol"]<vol_floor or st["ret"]<-.15:continue
                if not rebound_min<=st["rebound"]<.18 or st["rsi"]>70:continue
                if st["rebound"]>=.14 and st["pullback"]>=.03:continue
                if not (st["cur"]>=st["ma5"] or st["ma5"]>=st["ma10"] or st["rsi"]>=st["min_rsi"]+5):continue
                if vals[c]>=total*D("0.05") and st["cur"]<st["ma20"]:continue
                score=(.25*min(100,st["drawdown"]/.35*100)+.20*min(100,max(0,(40-st["min_rsi"])/35*100))*.85
                    +.15*(min(100,st["rebound"]/.10*100) if st["rebound"]<=.12 else max(15,100-(st["rebound"]-.12)*500))
                    +.25*min(100,max(0,(st["vol"]-.18)/.22*100))+.15*min(100,max(0,(st["ret"]+.25)/.5*100)))
                candidates.append((-score,c,group))
            for _,c,group in sorted(candidates):
                if len(self.month_codes)>=2:break
                if not parallel and group in self.month_directions:continue
                room=min(total*D("0.15")-satval,total*D("0.075")-vals[c])
                available=self.satellite_cash(when)
                amount=min(D(1000),room,available)
                if amount>=100 and self.submit_buy(c,amount,when,"satellite_entry"):
                    self.month_codes.add(c);self.month_directions.add(group)
                    satval+=amount
                    self.replenish_buffer(when)
                elif amount<100 and room>=100 and candidates:
                    # Never spend an unreceived redemption. Request funding and
                    # re-evaluate the signal on later sessions after settlement.
                    self.request_bond_funding(min(D(1000),room),available,when)
            # Core deep-value augmentation is identical across satellite variants.
            if not self.month_boost:
                for market,code,dd,rsi in (("cn","110020",.075,36),("us","017641",.095,34)):
                    st=self.inputs.stats(code,when,self.publication_extra)
                    if market=="cn" and (erp is None or erp<6.15):continue
                    if market in self.last_boost and (when-self.last_boost[market]).days<60:continue
                    if st and st["drawdown"]>=dd and st["min_rsi"]<=rsi and .02<=st["rebound"]<=.08:
                        amount=min(D(1000),max(ZERO,self.cash-self.reserve(when)))
                        targets=(("110020",D(".6")),("009051",D(".4"))) if market=="cn" else (("017641",D(".5")),("019441",D(".5")))
                        if amount>=200:
                            for target,weight in targets:self.submit_buy(target,amount*weight,when,"core_deep_value")
                            self.month_boost=True;self.last_boost[market]=when
                            break
            if when.day>=25 and not self.month_swept:
                self.month_swept=True
                gst=self.inputs.stats("000216",when,self.publication_extra)
                target=D(".05")
                if gst and gst["cur"]>=gst["ma200"] and gst["rsi"]<75 and satval<total*D(".10"):
                    target=D(".10") if gst["rsi"]<=55 or (erp is not None and erp<=5.25) else D(".075")
                if gst and gst["rsi"]>=75 and vals["000216"]>total*D(".09"):
                    self.submit_sell("000216",max(ZERO,vals["000216"]-total*D(".075")),when,"gold_overheat")
                available=max(ZERO,self.cash-self.reserve(when))
                gold=min(available*D(".30"),D(550),max(ZERO,total*target-vals["000216"]))
                if gold>=100:self.submit_buy("000216",gold,when,"gold_accumulation")
                available=max(ZERO,self.cash-self.reserve(when))
                if available>=100:self.submit_buy("006932",available,when,"bond_sweep")
            self.replenish_buffer(when)
            self.price_orders(when)
            self.append_row(when,flow)
        return self.finish(variant)

    def run_v23(self, variant="v2_3_dynamic_coupled", vol_floor=.28):
        """6211 v2.3 deterministic research runner:
        - v2_3_mod1_entry_only: Module 1 (Right-Side Trend Protection) only
        - v2_3_mod1_mod2_entry_exit: Module 1 + Module 2 (MA20 Trailing Profit Lock + 30d Unharvested Breakdown Stop)
        - v2_3_static_20_bond: Module 1 + Module 2 + Static 20% Bond Ceiling
        - v2_3_dynamic_coupled: Module 1 + Module 2 + Module 3 (ERP-Coupled 12%/15%/20% Sat Cap + 10%~35% Dynamic Bond + Stage-1 Proactive Ammo Pre-load)
        - v2_3_3_focused_satellite: v2.3.2 Scheme 3 + Plan A (Max 3 Concurrent Satellite Positions & Twin-Group Deduplication) + Plan B (Focused 1500/2000/2800 Score-Tiered Tranches)
        """
        selected_routes = self.inputs.routes
        watchlist_path = self.inputs.root / "config/satellite_industry_watchlist_v1.json"
        watchlist_caps = {}
        if watchlist_path.is_file():
            wl = json.loads(watchlist_path.read_text(encoding="utf-8"))
            for r in wl.get("candidate_routes", []):
                ms = (r.get("channel") or {}).get("maximum_single_purchase_cny")
                watchlist_caps[r["fund_code"]] = D(str(ms)) if ms else D("100000")
        is_v233_focused = variant == "v2_3_3_focused_satellite"
        enable_mod2 = variant in {
            "v2_3_mod1_mod2_entry_exit",
            "v2_3_static_20_bond",
            "v2_3_dynamic_coupled",
            "v2_3_1_dynamic_coupled",
            "v2_3_2_dynamic_coupled",
            "v2_3_3_focused_satellite",
        }
        enable_static_20 = variant == "v2_3_static_20_bond"
        enable_dynamic_coupled = variant in {
            "v2_3_dynamic_coupled",
            "v2_3_1_dynamic_coupled",
            "v2_3_2_dynamic_coupled",
            "v2_3_3_focused_satellite",
        }
        is_v231_or_v232 = variant in {
            "v2_3_1_dynamic_coupled",
            "v2_3_2_dynamic_coupled",
            "v2_3_3_focused_satellite",
        }
        is_v232_scheme3 = variant in {"v2_3_2_dynamic_coupled", "v2_3_3_focused_satellite"}
        decouple_gold_from_sat = is_v231_or_v232
        daily_cap_ceiling = D(2800) if is_v233_focused else D(2500)
        self.route_daily_caps = {
            c: (
                D(1000)
                if not (enable_dynamic_coupled or enable_static_20)
                else min(daily_cap_ceiling, watchlist_caps.get(c, D(1000)))
            )
            for c in selected_routes
        }

        for when in self.days:
            self.day_spend.clear()
            flow = ZERO
            if (when.year, when.month) != self.month:
                self.month = when.year, when.month
                self.month_codes, self.month_directions = set(), set()
                self.month_boost, self.month_swept = False, False
                self.cash += self.monthly
                flow = self.monthly + (self.initial_buffer if when == self.days[0] else ZERO)
                self.contributions.append(CashContribution("flow-" + str(when), when, flow))
            self.settle(when)
            first = when == next(d for d in self.days if (d.year, d.month) == self.month)
            for code, cadence, amount in self.inputs.plans:
                if cadence == "daily" or (cadence == "weekly" and when.weekday() == 3) or (cadence == "monthly" and first):
                    if self.cash < amount:
                        self.counters["core_cash_shortfall_orders"] += 1
                    self.submit_buy(code, min(self.cash, amount), when, "core_dca")

            vals, total = self.values(when, visible=True), self.total(when, visible=True)
            satval = sum((vals[c] for c in selected_routes), ZERO)
            stats = {c: self.inputs.stats(c, when, self.publication_extra) for c in selected_routes}

            # --- SATELLITE EXITS (Module 2 when enabled, else v2.1 exits) ---
            for c, st in stats.items():
                if not st or vals[c] <= 0:
                    continue
                if enable_mod2:
                    if st["rebound"] >= .28 and st["rsi"] >= 74:
                        frac = D(1) if vals[c] / 2 < 150 else D("0.5")
                        if self.submit_sell(c, vals[c] * frac, when, "normal_half_harvest", 30, D("0.0005"), D("0.12")):
                            self.harvested.add(c)
                            continue
                    if (c in self.harvested or st["rebound"] >= .15) and st["cur"] < st["ma20"] and st["pullback"] >= .05:
                        self.submit_sell(c, vals[c], when, "post_harvest_exit", 30, D("0.0005"), None)
                    elif st["cur"] < st["ma20"] and st["pullback"] >= .08 and st["ret"] < 0:
                        self.submit_sell(c, vals[c], when, "zombie_exit", 30, D("0.0005"), None)
                    elif when.day >= 25 and not self.month_swept and st["cur"] < st["ma20"] and (st["vol"] < vol_floor or st["ret"] < -.15):
                        self.submit_sell(c, vals[c], when, "zombie_exit", 30, D("0.0005"), None)
                else:
                    reason, fraction, min_days, max_fee, gain = None, D("0.5"), 30, D("0.0005"), D("0.10")
                    if st["rebound"] >= .18 and st["rsi"] >= 70:
                        reason = "normal_half_harvest"
                    elif st["rebound"] >= .25 and st["rsi"] >= 75:
                        reason, min_days, max_fee, gain = "extreme_half_harvest", 7, D("0.005"), D("0.14")
                    if reason:
                        if vals[c] / 2 < 150:
                            fraction, reason = D(1), "tail_exit"
                        sold = self.submit_sell(c, vals[c] * fraction, when, reason, min_days, max_fee, gain)
                        if sold:
                            self.harvested.add(c)
                            continue
                        if st["rebound"] >= .25 and st["rsi"] >= 75:
                            if self.submit_sell(c, vals[c] * fraction, when, "extreme_half_harvest", 7, D("0.005"), D("0.14")):
                                self.harvested.add(c)
                                continue
                    if c in self.harvested and st["cur"] < st["ma20"] and st["pullback"] >= .05:
                        self.submit_sell(c, vals[c], when, "post_harvest_exit")
                    elif when.day >= 25 and not self.month_swept and st["cur"] < st["ma20"] and (st["vol"] < vol_floor or st["ret"] < -.15):
                        self.submit_sell(c, vals[c], when, "zombie_exit")

            erp = self.inputs.erp(when)
            rebound_min = .02 if erp is not None and erp >= 5.8 else .04 if erp is not None and erp <= 5.25 else .03

            # --- DYNAMIC REGIME CAPS (Module 3) ---
            if enable_dynamic_coupled:
                if erp is not None and erp >= 5.80:
                    sat_total_cap_pct = D("0.20")
                    sat_single_cap_pct = D("0.09")
                elif erp is not None and erp <= 5.25:
                    sat_total_cap_pct = D("0.12")
                    sat_single_cap_pct = D("0.06")
                else:
                    sat_total_cap_pct = D("0.15")
                    sat_single_cap_pct = D("0.075")
            elif enable_static_20:
                sat_total_cap_pct = D("0.20")
                sat_single_cap_pct = D("0.10")
            else:
                sat_total_cap_pct = D("0.15")
                sat_single_cap_pct = D("0.075")

            # --- SATELLITE STAGE-1 & STAGE-2 EVALUATION (Module 1) ---
            pending_sat_codes = {o["code"] for o in self.orders if o["side"] == "buy" and o["code"] in selected_routes}
            held_sat_codes = {c for c in selected_routes if vals[c] > D(50)} | pending_sat_codes
            held_groups = (
                {satellite_theme_group_v233(c, selected_routes[c].get("group_id")): c for c in held_sat_codes}
                if is_v233_focused
                else {}
            )
            candidates = []
            stage1_pit_count = 0
            for c, st in stats.items():
                if not st or st["count"] < 201:
                    continue
                is_pit = (st["min_rsi"] <= 35 or st["drawdown"] >= .15) and st["vol"] >= vol_floor and st["ret"] >= -.15
                if is_pit and st["rebound"] < rebound_min:
                    stage1_pit_count += 1
                if c in self.month_codes or not is_pit:
                    continue
                group = (
                    satellite_theme_group_v233(c, selected_routes[c].get("group_id"))
                    if is_v233_focused
                    else direction(selected_routes[c])
                )
                if group in self.month_directions:
                    continue
                if is_v233_focused:
                    if group in held_groups and c not in held_sat_codes:
                        continue
                    if c not in held_sat_codes and len(held_sat_codes) >= 3:
                        continue
                if not rebound_min <= st["rebound"] <= .12 or st["rsi"] > 55:
                    continue
                if not (st["cur"] >= st["ma5"] or st["ma5"] >= st["ma10"] or st["rsi"] >= st["min_rsi"] + 5):
                    continue
                if vals[c] > ZERO and st["cur"] < st["ma20"]:
                    continue
                if st["ret"] < 0 and st["cur"] < st["ma20"]:
                    continue
                score = (
                    .25 * min(100, st["drawdown"] / .35 * 100)
                    + .20 * min(100, max(0, (40 - st["min_rsi"]) / 35 * 100)) * .85
                    + .15 * (min(100, st["rebound"] / .10 * 100) if st["rebound"] <= .12 else max(15, 100 - (st["rebound"] - .12) * 500))
                    + .25 * min(100, max(0, (st["vol"] - .18) / .22 * 100))
                    + .15 * min(100, max(0, (st["ret"] + .25) / .5 * 100))
                )
                candidates.append((-score, c, group, score))

            for _, c, group, raw_score in sorted(candidates):
                if len(self.month_codes) >= 2:
                    break
                if group in self.month_directions:
                    continue
                if is_v233_focused:
                    if group in held_groups and c not in held_sat_codes:
                        continue
                    if c not in held_sat_codes and len(held_sat_codes) >= 3:
                        continue
                ch_cap = watchlist_caps.get(c, D(1000))
                if is_v233_focused:
                    base_tranche = D(2800) if (raw_score >= 72 and erp is not None and erp >= 5.80) else D(2000) if raw_score >= 66 else D(1500)
                    desired = min(base_tranche, ch_cap)
                elif enable_dynamic_coupled or enable_static_20:
                    base_tranche = D(2200) if (raw_score >= 72 and erp is not None and erp >= 5.80) else D(1600) if raw_score >= 66 else D(1200)
                    desired = min(base_tranche, ch_cap)
                else:
                    desired = D(1000)
                room = min(total * sat_total_cap_pct - satval, total * sat_single_cap_pct - vals[c])
                available = self.satellite_cash(when)
                amount = min(desired, room, available)
                if amount >= 100 and self.submit_buy(c, amount, when, "satellite_entry"):
                    self.month_codes.add(c)
                    self.month_directions.add(group)
                    held_sat_codes.add(c)
                    if is_v233_focused:
                        held_groups[group] = c
                    satval += amount
                    self.replenish_buffer(when)
                elif amount < 100 and room >= 100 and candidates:
                    self.request_bond_funding(min(desired, room), available, when)

            # --- STAGE-1 PROACTIVE AMMO PRE-LOAD (Module 3 T+2 Bridge) ---
            preload_window_ok = (when.day < 25 and not self.month_swept) if is_v232_scheme3 else True
            slot_ok_for_preload = (len(held_sat_codes) < 3) if is_v233_focused else True
            if enable_dynamic_coupled and preload_window_ok and slot_ok_for_preload and len(self.month_codes) < 2 and stage1_pit_count >= 2:
                sat_room = max(ZERO, total * sat_total_cap_pct - satval)
                if sat_room >= 500:
                    target_ammo = min(D(2800) if is_v233_focused else D(2500), sat_room)
                    bond_excess = max(ZERO, vals.get("006932", ZERO) - total * D("0.10"))
                    reload_need = min(bond_excess, max(ZERO, target_ammo - self.satellite_cash(when)))
                    if reload_need >= 300:
                        self.request_bond_funding(self.reserve(when) + reload_need, self.cash, when)

            # --- CORE DEEP-VALUE BOOST ---
            if not self.month_boost:
                for market, code, dd, rsi in (("cn", "110020", .075, 36), ("us", "017641", .095, 34)):
                    st = self.inputs.stats(code, when, self.publication_extra)
                    if market == "cn" and (erp is None or erp < 6.15):
                        continue
                    if market in self.last_boost and (when - self.last_boost[market]).days < 60:
                        continue
                    if st and st["drawdown"] >= dd and st["min_rsi"] <= rsi and .02 <= st["rebound"] <= .08:
                        amount = min(D(1000), max(ZERO, self.cash - self.reserve(when)))
                        targets = (("110020", D(".6")), ("009051", D(".4"))) if market == "cn" else (("017641", D(".5")), ("019441", D(".5")))
                        if amount >= 200:
                            for target, weight in targets:
                                self.submit_buy(target, amount * weight, when, "core_deep_value")
                            self.month_boost = True
                            self.last_boost[market] = when
                            break

            # --- MONTH-END GOLD & DYNAMIC BOND SWEEP ---
            if when.day >= 25 and not self.month_swept:
                self.month_swept = True
                gst = self.inputs.stats("000216", when, self.publication_extra)
                gold_target = D(".05")
                if is_v232_scheme3:
                    # Scheme 3: Pure 7.5% solid center when in uptrend (>= MA200) and not overheated (< 75); completely independent of ERP and satellite weight
                    if gst and gst["cur"] >= gst["ma200"] and gst["rsi"] < 75:
                        gold_target = D(".075")
                else:
                    sat_cond_met = True if decouple_gold_from_sat else (satval < total * D(".12"))
                    if gst and gst["cur"] >= gst["ma200"] and gst["rsi"] < 75 and sat_cond_met:
                        gold_target = D(".10") if gst["rsi"] <= 55 or (erp is not None and erp <= 5.25) else D(".075")
                if gst and gst["rsi"] >= 75 and vals["000216"] > total * D(".09"):
                    self.submit_sell("000216", max(ZERO, vals["000216"] - total * D(".075")), when, "gold_overheat")
                available = max(ZERO, self.cash - self.reserve(when))
                if is_v232_scheme3:
                    gold_buy = min(available * D(".60"), D(1200), max(ZERO, total * gold_target - vals["000216"]))
                else:
                    gold_buy = min(available * D(".30"), D(550), max(ZERO, total * gold_target - vals["000216"]))
                if gold_buy >= 100:
                    self.submit_buy("000216", gold_buy, when, "gold_accumulation")
                available = max(ZERO, self.cash - self.reserve(when))

                if enable_dynamic_coupled:
                    gold_w = vals.get("000216", ZERO) / total if total > 0 else D("0.05")
                    sat_w = satval / total if total > 0 else ZERO
                    if erp is not None and erp <= 5.25 and stage1_pit_count == 0:
                        bond_target_pct = max(D("0.10"), D("0.40") - gold_w - sat_w)
                        extra_ammo_keep = ZERO
                    elif erp is not None and erp >= 5.80 or stage1_pit_count >= 2:
                        bond_target_pct = max(D("0.10"), D("0.40") - gold_w - max(sat_w, D("0.15")))
                        extra_ammo_keep = D(1300)
                    else:
                        bond_target_pct = max(D("0.10"), D("0.40") - gold_w - max(sat_w, D("0.10")))
                        extra_ammo_keep = D(600)

                    sweepable = max(ZERO, available - extra_ammo_keep)
                    bond_room = max(ZERO, total * bond_target_pct - vals.get("006932", ZERO))
                    bond_buy = min(sweepable, bond_room)
                    if bond_buy >= 100:
                        self.submit_buy("006932", bond_buy, when, "bond_sweep")
                    elif not is_v232_scheme3 and (erp is not None and erp >= 5.80 and stage1_pit_count >= 2) and available < extra_ammo_keep:
                        bond_surplus = max(ZERO, vals.get("006932", ZERO) - total * bond_target_pct)
                        reload_amt = min(bond_surplus, extra_ammo_keep - available)
                        if reload_amt >= 300:
                            self.submit_sell("006932", reload_amt, when, "bond_funding", 30, D(0))
                elif enable_static_20:
                    bond_room = max(ZERO, total * D("0.20") - vals.get("006932", ZERO))
                    bond_buy = min(available, bond_room)
                    if bond_buy >= 100:
                        self.submit_buy("006932", bond_buy, when, "bond_sweep")
                else:
                    if available >= 100:
                        self.submit_buy("006932", available, when, "bond_sweep")

            self.replenish_buffer(when)
            self.price_orders(when)
            self.append_row(when, flow)
        return self.finish(variant)

    def finish(self, variant):
        metrics=calculate_path_metrics({"daily_valuations":self.rows,"skipped_valuations":[]},
            {"summary":{"contributions_cny":str(sum((c.amount_cny for c in self.contributions),ZERO)),
             "purchase_fees_cny":str(self.purchase_fees),"rejected_subscriptions":0}},self.contributions)
        # Include first-session costs in TWR via an opening-capital anchor.
        opening=sum((c.amount_cny for c in self.contributions if c.contribution_date==self.days[0]),ZERO)
        first_factor=D(self.rows[0]["total_value_cny"])/opening
        metrics["time_weighted_return_pct"]=(float(first_factor)*(1+metrics["time_weighted_return_pct"]/100)-1)*100
        metrics.update(total_fees_cny=str(money(self.fees)),redemption_fees_cny=str(money(self.fees-self.purchase_fees)),
            cash_distributions_cny=str(self.distribution_cash),
            end_receivable_cny=str(sum((r[1] for r in self.receivables),ZERO)),
            ending_cash_cny=str(money(self.cash)),
            maximum_mark_age_days=max(r["maximum_mark_age_days"] for r in self.rows),
            counts=dict(self.counters),pending_orders=len(self.orders))
        return {"variant":variant,"metrics":metrics,"daily":self.rows,"events":self.events,
                "research_only":True,"result_sha256":digest({"rows":self.rows,"events":self.events})}


def attribution_periods(result):
    rows=result["daily"]
    first=rows[0]
    periods=[{"period_start":str(date.fromisoformat(first["visible_date"])-timedelta(days=1)),
        "period_end":first["visible_date"],"start_value_cny":"0","end_value_cny":first["total_value_cny"],
        "external_flows":[{"amount_cny":first["external_flow_cny"],"remaining_weight":"1"}]}]
    for prev,cur in zip(rows,rows[1:]):
        periods.append({"period_start":prev["visible_date"],"period_end":cur["visible_date"],
            "start_value_cny":prev["total_value_cny"],"end_value_cny":cur["total_value_cny"],
            "external_flows":[{"amount_cny":cur["external_flow_cny"],"remaining_weight":"0"}]
                if D(cur["external_flow_cny"]) else []})
    return periods
