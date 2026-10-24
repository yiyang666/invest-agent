"""Local identity checks and explicit incident quarantine; never fetches data."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import unicodedata


def _name(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


class FundIdentityRegistry:
    def __init__(self, root: Path):
        self.root = Path(root)
        path = self.root / "config/fund_identity_incidents_v1.json"
        config = json.loads(path.read_text()) if path.is_file() else {}
        self.revision = config.get("revision", "unversioned")
        self.incidents = config.get("incidents", [])
        self.metadata: dict[str, dict] = {}
        database = self.root / "data/private/invest_agent.sqlite3"
        if not database.is_file():
            return
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as con:
            con.row_factory = sqlite3.Row
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"fund_metadata_observations", "data_batches"} <= tables:
                return
            rows = con.execute("""
                SELECT m.* FROM fund_metadata_observations m
                JOIN data_batches b USING(batch_id)
                WHERE b.quality_status IN ('pass','partial')
                ORDER BY m.source_observed_at, m.batch_id
            """)
            for row in rows:
                self.metadata[row["fund_code"]] = dict(row)

    def check(self, code: str, configured_name: str) -> dict:
        for incident in self.incidents:
            if incident["fund_code"] == code and incident.get("quarantined"):
                return {"status": "quarantined", "fund_code": code,
                        "confirmed_name": incident["confirmed_name"], "reason": incident["reason"]}
        record = self.metadata.get(code)
        if not record:
            return {"status": "unverified", "fund_code": code, "reason": "缺少已发布的基金身份元数据"}
        fields = json.loads(record["raw_fields_json"])
        aliases = {record["fund_name"], fields.get("基金全称"), fields.get("基金简称")}
        valid = _name(configured_name) in {_name(v) for v in aliases if v}
        return {"status": "verified" if valid else "mismatch", "fund_code": code,
                "confirmed_name": record["fund_name"], "batch_id": record["batch_id"],
                "reason": "代码与名称一致" if valid else "配置名称与已发布的身份元数据冲突"}

    def report_issue(self, path: str) -> str | None:
        for incident in self.incidents:
            if path in incident.get("invalidated_report_paths", []):
                return incident["reason"]
        return None

    def summary_issue(self, summary: dict) -> str | None:
        """Old research context is invalid even if the affected fund was filtered."""
        def contains(value, code):
            if isinstance(value, dict):
                return value.get("fund_code") == code or any(contains(v, code) for v in value.values())
            return isinstance(value, list) and any(contains(v, code) for v in value)

        for incident in self.incidents:
            if summary.get("identity_revision") != self.revision and contains(summary, incident["fund_code"]):
                return incident["reason"]
        for action in summary.get("instructions", []):
            # New reports cannot bypass quarantine by claiming the current revision.
            result = self.check(str(action.get("fund_code")), str(action.get("fund_name", "")))
            if result["status"] in {"quarantined", "mismatch"}:
                return result["reason"]
        return None
