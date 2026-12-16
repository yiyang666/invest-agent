"""Join local evidence for display. No model, remote API, or trade calls."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from invest_agent.data.sync import load_sync_config, resolve_sync_funds
from invest_agent.decision.registry import load_strategy_registry, validate_strategy_registry
from invest_agent.metrics.rsi import simple_rsi

TZ = ZoneInfo("Asia/Shanghai")
FUND_TYPES = {
    "domestic_broad_core": "沪深300", "domestic_growth": "科创100",
    "defensive": "政策性金融债", "sh_hk_sz_passive_technology_satellite": "沪港深科技龙头",
    "us_broad_core": "标普500", "uk_broad_core": "富时100", "us_growth": "美国主动成长",
    "us_nasdaq_core": "纳斯达克100", "japan_broad_core": "日经225",
    "global_technology_satellite": "全球科技互联网主动", "biotechnology_satellite": "纳斯达克生物科技",
    "legacy_active_other": "存量主动基金", "legacy_theme_other": "存量主题基金",
    "us_broad_sp500": "标普500", "us_broad_sp500_equal_weight": "标普500等权",
    "us_large_sp100_equal_weight": "标普100等权", "us_growth_active": "美国主动成长",
    "us_nasdaq_style_active": "纳指风格主动", "global_growth_nasdaq_style_active": "全球行业主动",
    "us_information_technology": "标普信息科技", "global_technology_internet_active": "全球科技互联网主动",
    "uk_broad_ftse100": "富时100", "europe_equity_active": "欧洲主动",
    "germany_broad_dax": "德国DAX", "japan_broad_nikkei225": "日经225",
    "japan_equity_active": "日本主动增强", "global_equity_active": "全球主动",
    "gold_precious_metals": "全球黄金主题", "crude_oil": "原油",
    "global_natural_resources": "全球自然资源主动", "us_biotechnology": "纳斯达克生物科技",
    "us_biotechnology_alternative": "纳斯达克生物科技", "global_healthcare": "标普全球1200医疗保健",
}
CORE_SLEEVES = {
    "domestic_broad_core", "domestic_growth", "us_broad_core", "uk_broad_core", "us_growth",
    "us_nasdaq_core", "japan_broad_core", "us_broad_sp500", "us_broad_sp500_equal_weight",
    "us_large_sp100_equal_weight", "us_growth_active", "us_nasdaq_style_active",
    "global_growth_nasdaq_style_active", "europe_equity_active", "germany_broad_dax",
    "japan_broad_nikkei225", "japan_equity_active", "global_equity_active",
    "dividend_stabilizer", "dividend_low_volatility_stabilizer",
}
DEFENSIVE_SLEEVES = {"defensive", "gold_stabilizer", "gold_precious_metals", "bond_defensive"}


def position_bucket(sleeve: object) -> str:
    value = str(sleeve)
    if value in CORE_SLEEVES:
        return "核心仓"
    if value in DEFENSIVE_SLEEVES:
        return "防御仓"
    return "卫星仓"


STRATEGIES = {
    "dca_baseline": "631 长期定投",
    "cashflow_6211": "6211 人工复核策略",
}
JOB_NAMES = {
    "portfolio_daily": "每日持仓快照", "fund_data_daily": "基金净值",
    "market_daily_series": "每日市场背景", "market_weekly_context": "每周估值与拥挤度",
    "market_close_breadth": "盘后 A 股宽度",
    "market_monthly_context": "每月宏观与权重", "market_quarterly_context": "每季宏观",
    "market_context_bootstrap": "历史数据初始化",
    "morning_window": "早盘时间检查", "morning_collection": "早盘数据采集",
    "nav_check": "净值与市场日更核验", "morning_kernel": "内核与清单核验",
    "market_news": "收盘快讯", "market_commentary": "DeepSeek 规则与市场解读",
    "brief_validation": "早报校验", "brief_delivery": "飞书早报发送",
}
MARKET_INDEX_SPECS = (
    ("000001", "上证指数", "中国", ("sse",)),
    ("399006", "创业板指", "中国", ("cnindex",)),
    ("000680", "科创综指", "中国", ("sse",)),
    ("000300", "沪深300", "中国", ("jin10",)),
    ("HSI", "恒生指数", "中国香港", ("jin10",)),
    ("SPX", "标普500", "美国", ("jin10",)),
    ("IXIC", "纳斯达克综合指数", "美国", ("fred",)),
    ("NDX", "纳斯达克100", "美国", ("fred",)),
    ("FTSE", "富时100", "英国", ("jin10",)),
    ("GDAXI", "德国DAX", "德国", ("jin10",)),
    ("N225", "日经225", "日本", ("jin10",)),
)
MARKET_SOURCE_LABELS = {
    "jin10": "金十 / 本地校验仓", "cnindex": "国证指数 / 本地校验仓",
    "sse": "上交所 / 本地校验仓", "fred": "Nasdaq 经 FRED / 本地校验仓",
}


class Dashboard:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.database = self.root / "data/private/invest_agent.sqlite3"

    def json(self, name: str, default=None):
        path = self.root / name
        return json.loads(path.read_text()) if path.is_file() else default

    def source_revision(self) -> str:
        """Return a cheap version for every local input used by the dashboard."""
        paths = [
            self.database,
            Path(str(self.database) + "-wal"),
            self.root / "data/private/web_core_dca.sqlite3",
            self.root / "data/private/kernel_6211_state.sqlite3",
            self.root / "data/private/kernel_6211_journal.sqlite3",
            Path(__file__),
        ]
        paths.extend((self.root / "config").glob("*.json"))
        paths.append(self.root / "strategies/registry.json")
        paths.extend((self.root / "strategies/specs").glob("*.json"))
        paths.extend((self.root / "data/private/automation").glob("*.json"))
        paths.extend((self.root / "data/private/reports").glob("*.json"))
        paths.append(self.root / "data/reports/cashflow_6211_converged_v1_1.json")
        paths.append(self.root / "data/reports/cashflow_6211_converged_v2_0.json")
        paths.append(self.root / "data/reports/cashflow_6211_converged_v2_1.json")
        paths.append(self.root / "data/reports/cashflow_6211_converged_v2_2.json")
        digest = hashlib.sha256()
        # Channel eligibility is only valid for its Shanghai observation date.
        digest.update(datetime.now(TZ).date().isoformat().encode())
        for path in sorted(set(paths), key=lambda value: str(value)):
            try:
                stat = path.stat()
                rel = path.relative_to(self.root) if path.is_relative_to(self.root) else path.name
                marker = f"{rel}:{stat.st_mtime_ns}:{stat.st_size}\n"
            except FileNotFoundError:
                rel = path.relative_to(self.root) if path.is_relative_to(self.root) else path.name
                marker = f"{rel}:missing\n"
            digest.update(marker.encode())
        return digest.hexdigest()[:16]

    def rows(self, sql: str, params=()):
        if not self.database.is_file():
            return []
        with sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            try:
                return [dict(row) for row in connection.execute(sql, params)]
            except sqlite3.OperationalError as exc:
                if "no such table" in str(exc):
                    return []
                raise

    def portfolios(self):
        records = self.rows("SELECT snapshot_id, captured_at, payload_json FROM portfolio_snapshots ORDER BY captured_at DESC LIMIT 400")
        days = {}
        for row in records:
            day = row["captured_at"][:10]
            if day not in days:
                payload = json.loads(row["payload_json"])
                days[day] = {"id": row["snapshot_id"], **payload}
        return list(days.values())

    def latest_fund_income(self, portfolios):
        # 只汇总渠道快照里的逐基金收益；禁止用相邻快照市值差推算
        if not portfolios:
            return None
        snapshot = portfolios[0]
        rows = [row for row in snapshot.get("positions", []) if row.get("latest_income") is not None]
        if not rows:
            return None
        dates = sorted({row["income_date"] for row in rows if row.get("income_date")})
        return {"value": sum(float(row["latest_income"]) for row in rows),
                "position_count": len(rows), "total_position_count": len(snapshot.get("positions", [])),
                "income_date": dates[0] if len(dates) == 1 else None,
                "date_status": "reported" if len(dates) == 1 else "mixed" if dates else "unreported",
                "source": "channel", "snapshot_as_of": snapshot.get("as_of"), "excludes_cash": True}

    def funds(self, now: datetime):
        config = load_sync_config(self.root / "config/fund_data_sync_v1.json")
        universe = resolve_sync_funds(config, workspace_root=self.root)
        pool = self.json("config/qdii_purchase_route_pool_v1.json", {})
        research = self.json("config/global_qdii_research_pool_v1.json", {})
        monthly = self.json("config/monthly_decision_pack_v1.json", {})
        catalog = self.json("config/fund_watch_catalog_v1.json", {})
        names, registry_types, fund_types, buckets, tags = {}, {}, {}, {}, {}
        type_sources, bucket_sources = {}, {}
        for row in self.rows("SELECT fund_code,fund_name,fund_type FROM fund_metadata_observations ORDER BY source_observed_at"):
            names[row["fund_code"]] = row["fund_name"]
            registry_types[row["fund_code"]] = row["fund_type"]
        for row in research.get("funds", []):
            code = row["fund_code"]
            names[code] = row.get("fund_name")
            fund_types[code] = FUND_TYPES.get(row.get("sleeve"), str(row.get("sleeve", "待分类")))
            buckets[code] = position_bucket(row.get("sleeve"))
            type_sources[code] = bucket_sources[code] = "全球研究池"
            tags[code] = row.get("tags", [])
        routes = {r["fund_code"]: r for r in pool.get("purchase_candidates", [])}
        for code, row in routes.items():
            names[code] = row.get("fund_name")
            fund_types.setdefault(code, FUND_TYPES.get(row.get("sleeve"), str(row.get("sleeve", "待分类"))))
            buckets.setdefault(code, position_bucket(row.get("sleeve")))
            type_sources.setdefault(code, "购买路由池")
            bucket_sources.setdefault(code, "购买路由池")
        for code, sleeve in monthly.get("current_position_role_mapping", {}).items():
            buckets[code] = position_bucket(sleeve)
            bucket_sources[code] = "已核验持仓归属"
        for sleeve, code in monthly.get("target_routes", {}).items():
            fund_types.setdefault(code, FUND_TYPES.get(sleeve, sleeve))
            buckets[code] = position_bucket(sleeve)
            type_sources.setdefault(code, "631 目标配置")
            bucket_sources[code] = "631 目标配置"
        for row in catalog.get("classifications", []):
            code = row["fund_code"]
            names[code] = row["fund_name"]
            fund_types[code] = row["fund_type"]
            buckets[code] = row["position_bucket"]
            type_sources[code] = bucket_sources[code] = "监控基金目录"
            if "tags" in row:
                tags[code] = row["tags"]
        for snap in reversed(self.portfolios()):
            for row in snap["positions"]:
                if row.get("fund_name"):
                    names[row["fund_code"]] = row["fund_name"]
        # Names from reviewed product snapshots; this does not create a classification.
        def collect_names(value):
            if isinstance(value, dict):
                if value.get("fund_code") and value.get("fund_name"):
                    names.setdefault(value["fund_code"], value["fund_name"])
                for child in value.values():
                    collect_names(child)
            elif isinstance(value, list):
                for child in value:
                    collect_names(child)
        collect_names(self.json("config/aijijin_research_route_snapshot_v1.json", {}))
        latest = {r["fund_code"]: r for r in self.rows("""
            SELECT * FROM (SELECT n.fund_code,n.nav_date,n.unit_nav,n.source_observed_at,
              b.fetched_at,b.quality_status, ROW_NUMBER() OVER (
              PARTITION BY n.fund_code ORDER BY n.nav_date DESC,b.fetched_at DESC,n.batch_id DESC) AS rn
            FROM fund_nav_observations n JOIN data_batches b USING(batch_id)
            WHERE n.provider_id='akshare_eastmoney' AND b.quality_status IN ('pass','partial')) WHERE rn=1""")}
        funds = []
        held_role_overrides = {r["fund_code"]: r.get("position_bucket_if_held")
                               for r in config["fund_sources"].get("excluded_observation_funds", [])}
        satellite_pool = self.json("config/satellite_observation_pool_v2.json", {})
        held_share_families = {r.get("fund_family_id"): r for r in satellite_pool.get("routes", [])
                              if r.get("fund_family_id") != r.get("fund_code")}
        for fund in universe:
            code = fund.fund_code
            # Retiring an A share from observation does not retire the user's
            # actual holding. The published pool has already verified this A/C
            # family identity; inherit classification only, never code or name.
            if "current_portfolio_position" in fund.reasons and code in held_share_families:
                family = held_share_families[code]
                buckets.setdefault(code, "卫星仓")
                fund_types.setdefault(code, family["theme"])
                bucket_sources.setdefault(code, "已核验同基金份额归属（实际持仓）")
                type_sources.setdefault(code, "已核验同基金份额归属（实际持仓）")
            if "current_portfolio_position" in fund.reasons and held_role_overrides.get(code):
                buckets[code] = held_role_overrides[code]
                bucket_sources[code] = "用户最新持仓归属（已退出观察）"
            nav = latest.get(code, {})
            nav_date = nav.get("nav_date")
            lag = (now.date() - datetime.fromisoformat(nav_date).date()).days if nav_date else None
            funds.append({
                "code": code, "name": names.get(code) or f"基金 {code}",
                "fund_type": fund_types.get(code, registry_types.get(code) or "待分类"),
                "fund_type_source": type_sources.get(code),
                "position_bucket": buckets.get(code, "待归属"),
                "position_bucket_source": bucket_sources.get(code),
                "registry_type": registry_types.get(code) or ("QDII" if "QDII" in tags.get(code, []) else "未录入"),
                "tags": tags.get(code, []), "held": "current_portfolio_position" in fund.reasons,
                "target_route": code in set(monthly.get("target_routes", {}).values()),
                "nav": nav.get("unit_nav"), "nav_date": nav_date,
                "collected_at": nav.get("fetched_at"), "lag_days": lag,
                "freshness": "missing" if lag is None else "fresh" if 0 <= lag <= config["collection"]["maximum_nav_lag_calendar_days"] else "stale",
                "source": "东方财富 / 本地校验仓", "quality": nav.get("quality_status"),
                "route_as_of": routes.get(code, {}).get("source_checked_at"),
                "reasons": list(fund.reasons),
            })
        return funds

    def series(self, code: str):
        # 展示和 RSI 使用累计净值，避免分红把单位净值整体下移造成假信号。
        rows = self.rows("""SELECT nav_date,unit_nav,accumulated_nav FROM (
            SELECT n.nav_date,n.unit_nav,n.accumulated_nav, ROW_NUMBER() OVER (
              PARTITION BY n.nav_date ORDER BY b.fetched_at DESC,n.batch_id DESC) AS rn
            FROM fund_nav_observations n JOIN data_batches b USING(batch_id)
            WHERE n.fund_code=? AND n.provider_id='akshare_eastmoney'
              AND b.quality_status IN ('pass','partial')) WHERE rn=1 ORDER BY nav_date""", (code,))
        nav_values = [float(row.get("accumulated_nav") or row["unit_nav"]) for row in rows]
        rsi_values = simple_rsi(nav_values, period=13)
        for row, nav_value, rsi in zip(rows, nav_values, rsi_values):
            row["display_nav"] = nav_value
            row["rsi_13"] = None if rsi is None else round(rsi, 4)
        return rows

    def backtests(self):
        from invest_agent.data.identity import FundIdentityRegistry
        identities = FundIdentityRegistry(self.root)
        catalog = self.json("config/web_backtest_catalog_v1.json", {"results": []})
        results = {}
        for entry in catalog.get("results", []):
            path = self.root / entry.get("report_path", "")
            if not path.is_file():
                continue
            artifact = json.loads(path.read_text())
            identity_issue = identities.report_issue(entry.get("report_path", ""))
            if identity_issue:
                results[(entry.get("strategy_id"), entry.get("strategy_version"))] = {
                    "label": entry.get("label"), "classification": "invalidated_fund_identity",
                    "gate": {"status": "blocked", "reason": identity_issue},
                    "metrics": {}, "variants": [], "method_limits": [identity_issue],
                    "report_path": entry.get("report_path"),
                }
                continue
            if artifact.get("report_type") == "cashflow_6211_converged_trial":
                key = (entry.get("strategy_id"), entry.get("strategy_version"))
                if key != (artifact.get("strategy_id"), artifact.get("strategy_version")):
                    continue
                selected = next((item for item in artifact.get("variants", [])
                    if item.get("variant_id") == artifact.get("selected_variant_id")), None)
                if selected is None:
                    continue
                raw = selected["metrics"]
                results[key] = {
                    "label": entry.get("label"), "scenario_id": selected["variant_id"],
                    "mode": artifact.get("mode"), "classification": artifact.get("classification"),
                    "gate": artifact.get("gate"), "profile_id": selected["variant_id"],
                    "metrics": {
                        "start_date": artifact.get("period", {}).get("start_date"),
                        "end_date": artifact.get("period", {}).get("end_date"),
                        "time_weighted_return_pct": raw.get("twr_cumulative_pct"),
                        "xirr_pct": raw.get("xirr_pct"),
                        "annualized_return_pct": None,
                        "annualized_volatility_pct": raw.get("annualized_vol_pct"),
                        "maximum_drawdown_pct": raw.get("max_drawdown_pct"),
                        "contributions_cny": str(artifact.get("total_contributions_cny") or artifact.get("monthly_cashflow_cny", 0) * 33),
                        "final_value_cny": raw.get("final_value_cny"),
                        "purchase_fees_cny": raw.get("total_purchase_fees_cny"),
                    },
                    "variants": [{"label": item.get("label"), "xirr_pct": item.get("metrics", {}).get("xirr_pct"),
                                  "maximum_drawdown_pct": item.get("metrics", {}).get("max_drawdown_pct"),
                                  "final_value_cny": item.get("metrics", {}).get("final_value_cny")}
                                 for item in artifact.get("variants", [])],
                    "method_limits": artifact.get("method_limits", []),
                    "report_path": entry.get("report_path"),
                }
                continue
            report = artifact.get("result", artifact)
            identity = report.get("strategy")
            if identity and (identity.get("strategy_id"), identity.get("strategy_version")) != (
                entry.get("strategy_id"), entry.get("strategy_version")
            ):
                continue
            profiles = report.get("profile_results") or []
            if not profiles or not isinstance(profiles[0].get("metrics"), dict):
                continue
            metrics = profiles[0]["metrics"]
            key = (entry.get("strategy_id"), entry.get("strategy_version"))
            results[key] = {"label": entry.get("label"), "scenario_id": report.get("scenario_id"),
                "mode": report.get("mode"), "classification": report.get("classification"),
                "gate": report.get("official_rule_gate"), "profile_id": profiles[0].get("allocation_profile_id"),
                "metrics": {name: metrics.get(name) for name in ("start_date", "end_date",
                    "time_weighted_return_pct", "xirr_pct", "annualized_return_pct",
                    "annualized_volatility_pct", "maximum_drawdown_pct", "contributions_cny",
                    "final_value_cny", "purchase_fees_cny")}, "report_path": entry.get("report_path")}
        return results

    def strategies(self):
        registry = load_strategy_registry(self.root / "strategies/registry.json")
        try:
            validate_strategy_registry(registry, workspace_root=self.root)
            registry_valid = True
        except ValueError:
            registry_valid = False
        registrations = {(r["strategy_id"], r["strategy_version"]): r for r in registry["strategies"]}
        backtests = self.backtests()
        items = []
        for path in sorted((self.root / "strategies/specs").glob("*.json")):
            spec = json.loads(path.read_text())
            key = (spec.get("strategy_id"), spec.get("strategy_version"))
            registration = registrations.get(key)
            items.append({"id": path.stem, "name": STRATEGIES.get(key[0], key[0]),
                          "strategy_id": key[0], "version": key[1],
                          "purpose": spec.get("purpose", ""), "registered": registration is not None,
                          "is_benchmark": bool(registration and registration.get("decision_permissions", {}).get("target_allocation_authority")),
                          "mode": spec.get("mode"), "status": spec.get("status"), "backtest": backtests.get(key),
                          "registration": registration, "spec": spec,
                          "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        items.sort(key=lambda x: (not x["is_benchmark"], not x["registered"], x["name"],
                                  tuple(-int(part) for part in (x["version"] or "0.0.0").split("."))))
        runtime_policy = self.json("config/6211_runtime_policy_v1.json", {})
        return {"items": items, "registry_valid": registry_valid,
                "runtime_6211_version": runtime_policy.get("strategy_version"),
                "execution_status": "未登记实盘执行策略", "benchmark": "dca_baseline@1.5.0"}

    def maintenance(self):
        state = self.json("data/private/automation/data-maintenance-state.json", {})
        jobs = [{"id": key, "name": JOB_NAMES.get(key, key), **value}
                for key, value in state.get("jobs", {}).items()]
        if not any(j["id"] == "portfolio_daily" for j in jobs):
            jobs.insert(0, {"id": "portfolio_daily", "name": "每日持仓快照", "last_status": "not_run"})
        reports = []
        days = {}
        day_starts = {}
        base = self.root / "data/private/automation"
        paths = [*base.glob("data-maintenance-2*.json"), *base.glob("morning-run-2*.json")]
        for path in sorted(paths, key=lambda p: p.stem.rsplit("-", 1)[-1], reverse=True):
            data = json.loads(path.read_text())
            report = {k: data.get(k) for k in ("run_at", "status", "due_job_count", "completed_job_count", "failed_job_count")}
            report["jobs"] = []
            for job in data.get("jobs", []):
                started_at = job.get("started_at") or data.get("run_at", "")
                day = started_at[:10]
                if day not in days and len(days) >= 30:
                    continue
                row = {"id": job["job_id"], "name": JOB_NAMES.get(job["job_id"], job["job_id"]),
                       "status": job["status"], "started_at": started_at,
                       "completed_at": job.get("completed_at"),
                       "time_source": "job" if job.get("started_at") else "legacy_report"}
                for result in job.get("results", []):
                    summary = result.get("result", {})
                    if isinstance(summary, dict) and isinstance(summary.get("summary"), dict):
                        row["summary"] = {k: summary["summary"].get(k) for k in ("fund_count", "published", "rejected", "errors", "stale")}
                report["jobs"].append(row)
                days.setdefault(day, []).append(row)
                run_at = report.get("run_at") or started_at
                if run_at[:10] != day:
                    run_at = started_at
                day_starts[day] = min(day_starts.get(day, run_at), run_at)
            if path.name.startswith("data-maintenance-"):
                reports.append(report)
        latest = {job['id']: job for job in jobs}
        for rows in days.values():
            for row in rows:
                entry = latest.setdefault(row['id'], dict(id=row['id'], name=row['name']))
                if row['started_at'] >= (entry.get('last_attempt_at') or ''):
                    entry.update(last_attempt_at=row['started_at'], last_status=row['status'])
                if row['status'] == 'complete' and not entry.get('last_success_period'):
                    entry['last_success_period'] = row['started_at'][:10]
        jobs = list(latest.values())
        history = []
        for day, rows in sorted(days.items(), reverse=True):
            due = [row for row in rows if row["status"] not in {
                "already_attempted", "outside_window", "preview", "no_evidence",
            }]
            completed = sum(row["status"] == "complete" for row in due)
            active = sum(row["status"] == "running" for row in due)
            status = ("abnormal" if completed + active < len(due) else "running" if active
                      else "normal" if due else "skipped")
            history.append({
                "date": day, "run_at": day_starts[day], "completed_job_count": completed,
                "due_job_count": len(due), "status": status,
                "jobs": sorted(rows, key=lambda row: row["started_at"]),
            })
        return {"jobs": jobs, "reports": reports[:14], "history": history}

    def market_indices(self):
        rows = self.rows("""
            WITH revisions AS (
              SELECT o.series_id,o.observation_date,o.value,o.unit,o.first_seen_at,
                     ROW_NUMBER() OVER (
                       PARTITION BY o.series_id,o.observation_date
                       ORDER BY o.first_seen_at DESC,o.batch_id DESC
                     ) AS version_rank
              FROM market_numeric_observations o
              JOIN market_data_batches b USING(batch_id)
              WHERE (o.series_id LIKE 'jin10_quote:%' OR o.series_id LIKE 'index_quote:%')
                AND b.quality_status IN ('pass','partial')
            ), ranked AS (
              SELECT series_id,observation_date,value,unit,first_seen_at,
                     ROW_NUMBER() OVER (PARTITION BY series_id ORDER BY observation_date DESC) AS rn
              FROM revisions WHERE version_rank=1
            )
            SELECT series_id,observation_date,value,unit,first_seen_at,rn
            FROM ranked WHERE rn<=2 ORDER BY series_id,rn
        """)
        latest = {}
        for row in rows:
            latest.setdefault(row["series_id"], []).append(row)
        result = []
        for code, label, region, sources in MARKET_INDEX_SPECS:
            candidates = []
            for source in sources:
                prefix = f"jin10_quote:{code}" if source == "jin10" else f"index_quote:{source}:{code}"
                closes = latest.get(f"{prefix}:close", [])
                if not closes:
                    continue
                close = closes[0]
                changes = latest.get(f"{prefix}:change_pct", [])
                if changes and changes[0]["observation_date"] == close["observation_date"]:
                    value = float(close["value"])
                    pct = float(changes[0]["value"])
                    previous = value / (1 + pct / 100) if pct != -100 else None
                    change = None if previous is None else value - previous
                elif source == "fred" and len(closes) > 1:
                    value = float(close["value"])
                    previous = float(closes[1]["value"])
                    if previous <= 0:
                        continue
                    change, pct = value - previous, (value / previous - 1) * 100
                else:
                    continue
                candidates.append({
                    "code": code, "label": label, "region": region,
                    "value": value, "change": change, "change_pct": pct,
                    "observation_date": close["observation_date"],
                    "collected_at": close["first_seen_at"],
                    "source": MARKET_SOURCE_LABELS[source],
                })
            if candidates:
                result.append(max(candidates, key=lambda item: item["observation_date"]))
        return result

    def satellite_industries(self):
        """Show the 31-industry radar, candidate routes, and deterministic 6211 signal states."""
        from invest_agent.data.identity import FundIdentityRegistry
        identities = FundIdentityRegistry(self.root)
        config = self.json("config/satellite_industry_watchlist_v1.json", {})
        runtime_policy = self.json("config/6211_runtime_policy_v1.json", {})
        scoring_enabled = bool(runtime_policy.get("satellite_research_scoring_enabled", False))
        scoring_now = datetime.now(TZ)
        industries = config.get("industries", [])
        rows = self.rows("""
            WITH ranked AS (
              SELECT o.series_id, o.observation_date, o.value, o.first_seen_at,
                     ROW_NUMBER() OVER (
                       PARTITION BY o.series_id
                       ORDER BY o.observation_date DESC, o.first_seen_at DESC, o.batch_id DESC
                     ) AS rn
              FROM market_numeric_observations o
              JOIN market_data_batches b USING(batch_id)
              WHERE (
                o.series_id LIKE 'industry_crowding:%'
                OR o.series_id LIKE 'index_valuation:%'
                OR o.series_id = 'market_series:bond_yield:CN_10Y'
              )
                AND b.quality_status IN ('pass', 'partial')
            )
            SELECT series_id, observation_date, value, first_seen_at
            FROM ranked WHERE rn = 1
        """) if industries else []
        latest = {row["series_id"]: row for row in rows}

        pe_300_raw = latest.get("index_valuation:000300:pe_ttm", {}).get("value")
        cn_10y_raw = latest.get("market_series:bond_yield:CN_10Y", {}).get("value")
        pe_300 = float(pe_300_raw) if pe_300_raw is not None else None
        cn_10y = float(cn_10y_raw) if cn_10y_raw is not None else None
        erp_pct = round(100.0 / pe_300 - cn_10y, 2) if (pe_300 and pe_300 > 0 and cn_10y is not None) else None
        erp_inputs = [latest.get(key, {}) for key in (
            "index_valuation:000300:pe_ttm", "market_series:bond_yield:CN_10Y")]
        if scoring_enabled and any(not row.get("observation_date") or
                (scoring_now.date() - datetime.fromisoformat(row["observation_date"]).date()).days >
                int(runtime_policy.get("maximum_erp_age_calendar_days", 4)) for row in erp_inputs):
            erp_pct = None
        effective_rebound_min_pct = (
            2.0 if (erp_pct is not None and erp_pct >= 5.80)
            else (4.0 if (erp_pct is not None and erp_pct <= 5.25) else 3.0)
        )

        from invest_agent.strategies.cashflow_6211 import evaluate_satellite_fund_signal

        def eval_fund_signal(code: str) -> dict:
            pts = [p for p in self.series(code) if str(p["nav_date"]) <= scoring_now.date().isoformat()]
            is_defensive = code in ("006932", "000216")
            if scoring_enabled and pts and (scoring_now.date()-datetime.fromisoformat(pts[-1]["nav_date"]).date()).days > int(runtime_policy.get("maximum_nav_age_calendar_days", 7)):
                return {"fund_code": code, "status": "stale_nav", "stage": "data_refresh_required",
                        "observations": len(pts), "nav_date": pts[-1]["nav_date"], "reason": "净值过旧，等待更新后评分"}
            v23_entry = bool(runtime_policy.get("v2_3_right_side_trend_protection", False)) and not is_defensive
            return evaluate_satellite_fund_signal(
                pts,
                fund_code=code,
                erp_pct=erp_pct,
                is_defensive=is_defensive,
                allow_bootstrap_anti_zombie=not scoring_enabled or is_defensive,
                minimum_observations=int(runtime_policy.get("minimum_nav_observations", 201))
                    if scoring_enabled and not is_defensive else 20,
                require_ma20_when_200d_negative=v23_entry,
                max_entry_rebound=0.12 if v23_entry else None,
                max_entry_rsi_13=55.0 if v23_entry else 70.0,
            )

        fee_catalog = self.json("config/fund_fee_rules_v1.json", {})
        fee_by_code = {item["fund_code"]: item for item in fee_catalog.get("funds", [])}

        trade_advice_allowed = bool(runtime_policy.get("satellite_trade_advice_allowed", False))
        route_signals = {}
        route_identities = {}
        route_channels = {}
        for code in ("006932", "000216"):
            route_signals[code] = eval_fund_signal(code)
        for route in config.get("candidate_routes", []):
            code = route.get("fund_code")
            if code:
                identity = identities.check(code, route.get("fund_name", ""))
                route_identities[code] = identity
                channel = route.get("channel") or {}
                observed_at = str(channel.get("observed_at") or "")
                channel_current = observed_at[:10] == datetime.now(TZ).date().isoformat()
                route_channels[code] = {"status": channel.get("purchase_status", "unknown"),
                                        "observed_at": observed_at or None,
                                        "minimum_purchase_cny": channel.get("minimum_purchase_cny"),
                                        "maximum_single_purchase_cny": channel.get("maximum_single_purchase_cny"),
                                        "observed_remaining_daily_capacity_cny": channel.get("observed_remaining_daily_capacity_cny"),
                                        "current": channel_current}
                route_channels[code]["daily_capacity_verified_current"] = bool(
                    channel_current and route.get("daily_capacity_threshold_verified"))
                route_channels[code]["trade_advice_allowed"] = bool(
                    trade_advice_allowed and identity["status"] == "verified"
                )
                if identity["status"] in {"quarantined", "mismatch"}:
                    route_signals[code] = {"status": "blocked_identity", "stage": "identity_blocked",
                                           "reason": identity["reason"]}
                elif scoring_enabled and identity["status"] == "verified":
                    route_signals[code] = {
                        **eval_fund_signal(code),
                        "research_only": not trade_advice_allowed,
                        "advisory_signal_allowed": trade_advice_allowed,
                        "score_model": "6211_frozen_pool_research_v1",
                    }
                elif config.get("pool_version") == 2 and (
                    identity["status"] != "verified" or not channel_current
                    or channel.get("purchase_status") not in {"open", "limited"}
                ):
                    route_signals[code] = {"status": "blocked_channel", "stage": "channel_verification_required",
                                           "reason": "身份或当日渠道可申购证据不足；等待只读刷新"}
                elif config.get("pool_version") == 2 and route.get("observation_tier") == "regional_capacity_pending":
                    route_signals[code] = {"status": "blocked_capacity", "stage": "daily_capacity_verification_required",
                                           "reason": "区域备选；可申购不等于已证明日容量至少1000元，待额度确认"}
                elif config.get("pool_version") == 2:
                    route_signals[code] = {"status": "observation_only", "stage": "pool_review",
                                           "reason": "当前仅构建和核验行业观察池，暂不评分或生成入场信号"}
                else:
                    route_signals[code] = eval_fund_signal(code)

        return {
            "status": config.get("status", "unavailable"),
            "pool_version": config.get("pool_version", 1),
            "channel_verified_at": config.get("channel_verified_at"),
            "observation_only": config.get("pool_version") == 2,
            "research_scoring_enabled": scoring_enabled,
            "scoring_revision": runtime_policy.get("policy_id"),
            "satellite_trade_advice_allowed": trade_advice_allowed,
            "reference_routes": config.get("reference_routes", []),
            "pending_c_share_reviews": config.get("pending_c_share_reviews", []),
            "sector_categories": config.get("sector_categories", []),
            "source": "股叉叉 / 本地校验仓",
            "fee_rules_observed_at": fee_catalog.get("observed_at"),
            "focus_themes": [
                {key: theme[key] for key in ("id", "name", "industry_codes", "local_proxy_funds", "proxy_scope", "route_status")}
                for theme in config.get("focus_themes", [])
            ],
            "candidate_routes": [
                {
                    **{key: route[key] for key in ("fund_code", "fund_name", "theme", "evidence_status", "limitation")},
                    "signal": route_signals.get(route["fund_code"], {}),
                    "identity": route_identities.get(route["fund_code"], {}),
                    "group_id": route.get("group_id"),
                    "route_role": route.get("route_role"),
                    "risk_cluster": route.get("risk_cluster"),
                    "fund_family_id": route.get("fund_family_id"),
                    "share_class": route.get("share_class"),
                    "region": route.get("region"),
                    "vehicle_kind": route.get("vehicle_kind"),
                    "tags": route.get("tags", []),
                    "minimum_daily_capacity_cny": route.get("minimum_daily_capacity_cny"),
                    "observation_tier": route.get("observation_tier"),
                    "daily_capacity_threshold_verified": route.get("daily_capacity_threshold_verified", False),
                    "rotation_route_status": route.get("rotation_route_status"),
                    "tracking_benchmark": route.get("tracking_benchmark"),
                    "identity_metadata_batch_id": route.get("identity_metadata_batch_id"),
                    "channel_verification": route_channels.get(route["fund_code"], {}),
                    "advisory_signal_allowed": bool(
                        route_signals.get(route["fund_code"], {}).get(
                            "advisory_signal_allowed", route.get("advisory_signal_allowed", False)
                        )
                    ),
                    "fee_rule": fee_by_code.get(route["fund_code"], {}),
                }
                for route in config.get("candidate_routes", [])
            ],
            "defensive_signals": {
                "bond_006932": {**route_signals.get("006932", {}), "fee_rule": fee_by_code.get("006932", {})},
                "gold_000216": {**route_signals.get("000216", {}), "fee_rule": fee_by_code.get("000216", {})},
            },
            "valuation_highlights": {
                "000300_pe_ttm": pe_300_raw,
                "cn_10y_yield": cn_10y_raw,
                "csi300_erp_pct": erp_pct,
                "effective_rebound_min_pct": effective_rebound_min_pct,
                "erp_regime": (
                    "high_odds_equity_cheap" if (erp_pct is not None and erp_pct >= 5.80)
                    else ("low_odds_equity_expensive" if (erp_pct is not None and erp_pct <= 5.25) else "neutral")
                ),
                "399975_pe_pct": latest.get("index_valuation:399975:pe_pct", {}).get("value"),
                "399975_pb_pct": latest.get("index_valuation:399975:pb_pct", {}).get("value"),
                "000300_pb_pct": latest.get("index_valuation:000300:pb_pct", {}).get("value"),
                "399006_pe_pct": latest.get("index_valuation:399006:pe_pct", {}).get("value"),
                "H30184_pe_pct": latest.get("index_valuation:H30184:pe_pct", {}).get("value"),
            },
            "items": [
                {
                    "code": item["code"], "name": item["name"],
                    "exposure_group": item["exposure_group"],
                    "route_status": item["route_status"],
                    "proxy_funds": item.get("proxy_funds", []),
                    "crowding": latest.get(f"industry_crowding:{item['code']}:composite", {}).get("value"),
                    "momentum_pct": latest.get(f"industry_crowding:{item['code']}:momentum_pct", {}).get("value"),
                    "turnover_pct": latest.get(f"industry_crowding:{item['code']}:turnover_pct", {}).get("value"),
                    "ta_share_pct": latest.get(f"industry_crowding:{item['code']}:ta_share_pct", {}).get("value"),
                    "observation_date": latest.get(f"industry_crowding:{item['code']}:composite", {}).get("observation_date"),
                }
                for item in industries
            ],
        }

    def trade_reconciliation(self, portfolios, now: datetime):
        month_prefix = now.strftime("%Y-%m")
        latest_snap = portfolios[0] if portfolios else {}
        raw_tr = None
        for snap in portfolios:
            tr = snap.get("trade_reconciliation")
            if isinstance(tr, dict) and tr.get("month") == month_prefix:
                raw_tr = tr
                break
        if raw_tr is None and portfolios and isinstance(portfolios[0].get("trade_reconciliation"), dict):
            raw_tr = portfolios[0]["trade_reconciliation"]

        if isinstance(raw_tr, dict):
            return {
                "status": "connected",
                "snapshot_as_of": latest_snap.get("as_of"),
                "wallet_cash_cny": latest_snap.get("cash", "0.00"),
                **raw_tr,
            }
        return {
            "status": "pending_capture",
            "month": month_prefix,
            "snapshot_as_of": latest_snap.get("as_of"),
            "wallet_cash_cny": latest_snap.get("cash", "0.00"),
            "active_order_count": 0,
            "pending_order_count": 0,
            "confirmed_order_count": 0,
            "aip_cny": "0.00",
            "buy_cny": "0.00",
            "sell_cny": "0.00",
            "pending_cny": "0.00",
            "by_fund": [],
            "recent_orders": [],
        }

    def trial_6211(self):
        """Expose the recorded research contract without promoting it to execution."""
        spec_path = "strategies/specs/cashflow_6211_v2_3_3.json"
        spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v2_3_2.json"
            spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v2_3_1.json"
            spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v2_3_0.json"
            spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v2_1_0.json"
            spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v2_0_0.json"
            spec = self.json(spec_path)
        if spec is None:
            spec_path = "strategies/specs/cashflow_6211_v1_1_0.json"
            spec = self.json(spec_path, {})
        registry = self.json("strategies/registry.json", {})
        try:
            registrations = validate_strategy_registry(registry, workspace_root=self.root)
        except (ValueError, FileNotFoundError, KeyError):
            registrations = {}
        registered = (spec.get("strategy_id"), spec.get("strategy_version")) in registrations
        capital = spec.get("inputs", {}).get("capital", {})
        return {
            "strategy_id": spec.get("strategy_id"),
            "version": spec.get("strategy_version"),
            "mode": spec.get("mode"),
            "status": spec.get("status"),
            "registered": registered,
            "comparison_benchmark": spec.get("inputs", {}).get("comparison_benchmark"),
            "discretionary_max_cny": capital.get("monthly_discretionary_max_cny", 0),
            "selling_allowed": spec.get("rules", {}).get("execution", {}).get("selling_allowed", False),
            "known_blockers": spec.get("known_blockers", []),
            "rules": spec.get("rules", {}),
            "capital": capital,
            "spec_path": spec_path,
            "backtest_report_path": spec.get("backtest_scenarios", {}).get("report_path"),
        }

    def kernel_6211(self, now: datetime):
        from .checklist_6211_service import Kernel6211Journal
        try:
            journal = Kernel6211Journal(self.root)
            if not journal.path.is_file():
                return None
            return journal.current().get("summary")
        except Exception:
            return None

    def payload(self):
        now = datetime.now(TZ)
        portfolios = self.portfolios()
        return {"generated_at": now.isoformat(), "database_available": self.database.is_file(),
                "funds": self.funds(now), "portfolios": portfolios,
                "latest_fund_income": self.latest_fund_income(portfolios),
                "trade_reconciliation": self.trade_reconciliation(portfolios, now),
                "trial_6211": self.trial_6211(),
                "kernel_6211": self.kernel_6211(now),
                "market_indices": self.market_indices(),
                "satellite_industries": self.satellite_industries(),
                "strategies": self.strategies(), "maintenance": self.maintenance(),
                "local_only": True, "readonly": True,
                "manual_market_refresh_enabled": True,
                "trading_write_disabled": True}
