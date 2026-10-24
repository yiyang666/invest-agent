"""Validate and publish an observation pool; does not calculate signals or backtests."""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from invest_agent.data.identity import FundIdentityRegistry, _name
from scripts.sync_fund_fee_rules import _parse_redemption_tier


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def validate_unique_families(routes):
    ids = [r["fund_family_id"] for r in routes]
    names = [(_name(r["fund_name"][:-1]), r.get("management_company")) for r in routes]
    if len(ids) != len(set(ids)) or len(names) != len(set(names)):
        raise ValueError("only one share class per fund may be observed")


def validate_route(group, planned, evidence, identities, now):
    code = planned["fund_code"]
    meta = identities.metadata.get(code)
    if not meta or not evidence:
        raise ValueError(f"{code}: missing identity or channel evidence")
    fields = json.loads(meta["raw_fields_json"])
    name = fields.get("基金全称") or meta["fund_name"]
    if identities.check(code, name)["status"] != "verified":
        raise ValueError(f"{code}: identity mismatch or quarantine")
    benchmark = fields.get("业绩比较基准", "")
    if _name(planned["benchmark_term"]) not in _name(benchmark):
        raise ValueError(f"{code}: benchmark does not support the planned exposure")
    if not name.endswith(planned["share_class"]):
        raise ValueError(f"{code}: share class is not proved by the full fund name")
    family_code = planned.get("family_code", code)
    if family_code != code:
        parent = identities.metadata.get(family_code)
        if not parent:
            raise ValueError(f"{code}: missing original share identity")
        parent_fields = json.loads(parent["raw_fields_json"])
        parent_name = parent_fields.get("基金全称") or parent["fund_name"]
        if (_name(parent_name[:-1]) != _name(name[:-1])
                or parent.get("management_company") != meta.get("management_company")
                or _name(parent_fields.get("业绩比较基准", "")) != _name(benchmark)):
            raise ValueError(f"{code}: A/C are not proved to belong to the same fund")
    # Aliases are explicit reviewed pairs, never fuzzy matching.
    aliases = [name, meta["fund_name"], planned.get("channel_alias", "")]
    if evidence.get("fund_code") != code or _name(evidence.get("fund_name", "")) not in {_name(x) for x in aliases if x}:
        raise ValueError(f"{code}: channel identity has not been reviewed")
    checked = datetime.fromisoformat(evidence["observed_at"])
    if checked.tzinfo is None or checked > now or checked.astimezone(ZoneInfo("Asia/Shanghai")).date() != now.date():
        raise ValueError(f"{code}: channel evidence must be from the same Shanghai day")
    if evidence.get("purchase_status") not in {"open", "limited"}:
        raise ValueError(f"{code}: subscription is unavailable or unknown")
    minimum, maximum = evidence.get("minimum_purchase_cny"), evidence.get("maximum_single_purchase_cny")
    if minimum is None or maximum is None or Decimal(maximum) < Decimal(minimum):
        raise ValueError(f"{code}: unusable channel capacity")
    remaining = evidence.get("observed_remaining_daily_capacity_cny")
    if remaining is not None and Decimal(remaining) < Decimal(minimum):
        raise ValueError(f"{code}: remaining daily capacity is below the minimum")
    threshold = planned.get("minimum_daily_capacity_cny")
    if threshold is not None and (remaining is None
            or Decimal(remaining) >= Decimal("10000000000")
            or min(Decimal(maximum), Decimal(remaining)) < Decimal(threshold)):
        raise ValueError(f"{code}: daily capacity threshold is not proved by a finite channel amount")
    vehicle_kind = planned.get("vehicle_kind", "ETF联接")
    tags = planned.get("tags", ["ETF联接"] + (["LOF"] if fields.get("基金类型") == "LOF" else []))
    if vehicle_kind not in {"ETF联接", "主动股票QDII", "主动混合QDII", "指数QDII"}:
        raise ValueError(f"{code}: unsupported product structure")
    if vehicle_kind.startswith("主动") and "ETF联接" in tags:
        raise ValueError(f"{code}: active QDII cannot be labelled ETF-linked")
    fee = evidence.get("fee_rule") or {}
    if fee.get("fund_code") != code or fee.get("discounted_first_tier_purchase_fee_rate") is None or not fee.get("redemption_fee_tiers"):
        raise ValueError(f"{code}: incomplete fee evidence")
    if any(t.get("rate") is None for t in fee["redemption_fee_tiers"]):
        raise ValueError(f"{code}: unknown redemption fee tier")
    # Replay must not trust the legacy parser's silent zero defaults.
    for tier in fee["redemption_fee_tiers"]:
        parsed = _parse_redemption_tier({"time": tier.get("label"), "rate": tier.get("rate_display")})
        if any(tier.get(key) != parsed[key] for key in (
                "rate", "minimum_holding_days_inclusive", "maximum_holding_days_exclusive")):
            raise ValueError(f"{code}: normalized redemption tier conflicts with source display")
    if planned["share_class"] == "C" and fee.get("sales_service_fee_rate_display") in (None, "", "--"):
        raise ValueError(f"{code}: C-class sales service fee is unknown")
    zero_days = fee.get("zero_redemption_fee_min_holding_days")
    limitation = f"{group['representativeness']}；当前赎回费归零所需持有天数：{zero_days if zero_days is not None else '快照未提供零费率档'}。代表路线不是买入推荐。"
    return {
        "fund_code": code, "fund_name": name, "theme": group["name"],
        "group_id": group["id"], "region": group["region"], "risk_cluster": group["risk_cluster"],
        "route_role": planned["role"], "share_class": planned["share_class"],
        "fund_family_id": family_code,
        "sector_category_id": group["risk_cluster"],
        "rotation_route_status": "c_verified" if planned["share_class"] == "C" else "c_identity_review_pending",
        "tracking_benchmark": benchmark, "management_company": meta.get("management_company"),
        "currency": "CNY", "currency_hedged": "not_verified",
        "tags": tags, "vehicle_kind": vehicle_kind,
        "minimum_daily_capacity_cny": threshold,
        "observation_tier": "capacity_verified" if threshold else "regional_capacity_pending",
        "daily_capacity_threshold_verified": threshold is not None,
        "capacity_evidence_scope": "当轮明确剩余日容量下界，不证明永久基金日限额" if threshold else None,
        "evidence_status": "代码/份额/基准/同花顺可申购与费用已核验；仅观察，策略准入未批准",
        "limitation": limitation,
        "identity_metadata_batch_id": meta["batch_id"],
        "channel_identity_name": evidence["fund_name"],
        "channel": evidence,
        "channel_eligible_at_verification": True,
        "advisory_signal_allowed": False, "strategy_admission": "not_approved",
    }


def build(root=ROOT, now=None):
    now = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    design_path = root / "config/satellite_pool_design_v2.json"
    design = read(design_path)
    evidence_path = root / design["channel_evidence_path"]
    snapshot = read(evidence_path)
    if snapshot.get("channel") != "aijijin_thsfund_current_channel" or snapshot.get("raw_protected_response_persisted") is not False:
        raise ValueError("unreviewed channel evidence")
    codes = [r["fund_code"] for r in snapshot["routes"]]
    if len(codes) != len(set(codes)):
        raise ValueError("duplicate channel evidence")
    evidence_sets = {"baseline": {r["fund_code"]: r for r in snapshot["routes"]}}
    extra_evidence_hashes = {}
    for key, relative in design.get("supplementary_channel_evidence_paths", {}).items():
        source_path = root / relative
        source = read(source_path)
        if source.get("channel") != snapshot["channel"] or source.get("raw_protected_response_persisted") is not False:
            raise ValueError("unreviewed supplementary evidence")
        if len(source["routes"]) != len({r["fund_code"] for r in source["routes"]}):
            raise ValueError("duplicate supplementary channel evidence")
        evidence_sets[key] = {r["fund_code"]: r for r in source["routes"]}
        extra_evidence_hashes[key] = {"path": relative, "sha256": hashlib.sha256(source_path.read_bytes()).hexdigest()}
    evidence = evidence_sets["baseline"]
    identities = FundIdentityRegistry(root)
    groups, routes = [], []
    for group in design["groups"]:
        if sum(r["role"] == "representative" for r in group["routes"]) != 1:
            raise ValueError("each group needs exactly one representative")
        checked = [validate_route(group, r, evidence_sets[r.get("evidence_source", "baseline")].get(r["fund_code"]), identities, now) for r in group["routes"]]
        groups.append({**{k: v for k, v in group.items() if k != "routes"},
                       "fund_codes": [r["fund_code"] for r in checked]})
        routes.extend(checked)
    if len(routes) != len({r["fund_code"] for r in routes}):
        raise ValueError("a route may belong to only one exposure group")
    validate_unique_families(routes)
    categories = design.get("sector_categories", [])
    if len(categories) != len({c["id"] for c in categories}) or not {
        r["sector_category_id"] for r in routes} <= {c["id"] for c in categories}:
        raise ValueError("every observation direction needs one registered sector category")
    references = []
    for ref in design["references"]:
        meta = identities.metadata.get(ref["fund_code"], {})
        fields = json.loads(meta.get("raw_fields_json", "{}"))
        references.append({**ref, "fund_name": fields.get("基金全称") or meta.get("fund_name") or ref["fund_code"],
                           "channel": evidence.get(ref["fund_code"]), "advisory_signal_allowed": False})
    excluded = {r["fund_code"] for r in design.get("excluded_observation_funds", [])}
    if excluded & {r["fund_code"] for r in routes + references}:
        raise ValueError("retired funds must not re-enter active or reference observations")
    return {
        "schema_version": 2, "pool_id": design["pool_id"], "status": "verified_channel_observation_only",
        "as_of": now.isoformat(timespec="seconds"), "channel_rules_validity": "same_shanghai_day_only",
        "selection_principle": design["selection_principle"], "groups": groups, "routes": routes,
        "sector_categories": design.get("sector_categories", []),
        "retired_share_routes": design.get("retired_share_routes", []),
        "excluded_observation_funds": design.get("excluded_observation_funds", []),
        "reference_classifications": design.get("reference_classifications", []),
        "pending_c_share_reviews": design.get("pending_c_share_reviews", []),
        "reference_routes": references, "primary_sources": design["primary_sources"],
        "backtests_run": False, "advisory_signal_allowed": False,
        "evidence": {"channel_snapshot_path": design["channel_evidence_path"],
                     "channel_snapshot_sha256": hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
                     "supplementary_snapshots": extra_evidence_hashes,
                     "design_sha256": hashlib.sha256(design_path.read_bytes()).hexdigest()},
    }


def publish(root, pool):
    # Validate everything before touching the existing catalogs. Keep an audit copy.
    files = ["config/satellite_industry_watchlist_v1.json", "config/fund_watch_catalog_v1.json", "config/fund_fee_rules_v1.json", "config/fund_data_sync_v1.json"]
    originals = {p: read(root / p) for p in files}
    backup = root / ("data/private/incidents/satellite-pool-before-" +
                     pool["evidence"]["design_sha256"][:16] + ".json")
    if not backup.exists():
        write(backup, originals)
        backup.chmod(0o600)
    watch = originals[files[0]]
    watch.update(status=pool["status"], selection_policy=pool["selection_principle"],
                 channel_verified_at=pool["as_of"],
                 scope="global_sector_assets_with_a_share_regional_subpool",
                 pool_version=2, pool_path="config/satellite_observation_pool_v2.json",
                 sector_categories=pool["sector_categories"],
                 candidate_routes=pool["routes"], reference_routes=pool["reference_routes"],
                 pending_c_share_reviews=pool["pending_c_share_reviews"],
                 focus_themes=[{"id": g["id"], "name": g["name"], "industry_codes": g["industry_codes"],
                                "local_proxy_funds": g["fund_codes"], "proxy_scope": g["representativeness"],
                                "route_status": "verified_channel_observation_only"} for g in pool["groups"]])
    replacement = {r["fund_code"]: r["selected_code"] for r in pool["retired_share_routes"]}
    for industry in watch.get("industries", []):
        industry["proxy_funds"] = list(dict.fromkeys(replacement.get(c, c) for c in industry.get("proxy_funds", [])))
        industry["proxy_funds"] = [c for c in industry["proxy_funds"]
                                   if c not in {r["fund_code"] for r in pool["excluded_observation_funds"]}]
        if industry["code"] == "370000":
            industry.update(proxy_funds=["012323"], route_status="verified_domestic_medical_proxy")
    catalog = originals[files[1]]
    by_code = {r["fund_code"]: r for r in catalog["classifications"]}
    excluded = {r["fund_code"] for r in pool["excluded_observation_funds"]}
    for code in set(replacement) | excluded:
        by_code.pop(code, None)
    for route in pool["routes"]:
        by_code[route["fund_code"]] = {"fund_code": route["fund_code"], "fund_name": route["fund_name"],
            "sleeve": route["group_id"] + "_satellite", "fund_type": route["theme"],
            "position_bucket": "卫星仓", "basis": route["tracking_benchmark"],
            "tags": route["tags"], "region": route["region"], "vehicle_kind": route["vehicle_kind"]}
    for row in pool["reference_classifications"]:
        by_code[row["fund_code"]] = row
    catalog["classifications"] = sorted(by_code.values(), key=lambda r: r["fund_code"])
    catalog["as_of"] = pool["as_of"]
    fees = originals[files[2]]
    by_fee = {r["fund_code"]: r for r in fees["funds"]}
    for route in pool["routes"]:
        by_fee[route["fund_code"]] = {**route["channel"]["fee_rule"], "fund_name": route["fund_name"],
            "position_bucket": "卫星仓", "sleeve": route["group_id"] + "_satellite", "fund_type": route["theme"],
            "observed_at": route["channel"]["observed_at"]}
    for row in pool["reference_classifications"]:
        if row["fund_code"] in by_fee:
            by_fee[row["fund_code"]].update({key: row[key] for key in (
                "fund_name", "position_bucket", "sleeve", "fund_type")})
    fees["funds"] = sorted(by_fee.values(), key=lambda r: r["fund_code"])
    sync = originals[files[3]]
    prior_excluded = {r["fund_code"]: r for r in sync["fund_sources"].get("excluded_observation_funds", [])}
    # A validated restoration must clear exclusions from earlier publications.
    # Current design exclusions were already checked against all active codes.
    for route in pool["routes"] + pool["reference_routes"]:
        prior_excluded.pop(route["fund_code"], None)
    prior_excluded.update({r["fund_code"]: r for r in pool["excluded_observation_funds"]})
    sync["fund_sources"]["excluded_observation_funds"] = list(prior_excluded.values())
    # NAV and fee history remain in their stores. Actual holdings are independently
    # included by latest_portfolio_snapshot even when their share is not observed.
    sync["fund_sources"]["static_funds"] = [r for r in sync["fund_sources"].get("static_funds", [])
        if r["fund_code"] not in excluded and (r["fund_code"] not in replacement or r.get("reason") not in {
            "satellite_theme_observation_candidate", "hierarchical_strategy_research_candidate"})]
    # Per-fund observed_at is authoritative; other untouched funds keep their original timestamps.
    for path, value in [(files[0], watch), (files[1], catalog), (files[2], fees),
                        (files[3], sync),
                        ("config/satellite_observation_pool_v2.json", pool)]:
        write(root / path, value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    pool = build()
    if args.publish:
        publish(ROOT, pool)
    print(json.dumps({"status": pool["status"], "groups": len(pool["groups"]),
                      "verified_routes": len(pool["routes"]), "reference_routes": len(pool["reference_routes"]),
                      "published": args.publish, "backtests_run": False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
