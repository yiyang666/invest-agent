"""Web checklist persistence and human feedback; independent of strategy calculation."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
STATUSES = {"pending", "executed", "partial", "skipped"}


class Kernel6211Journal:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = root / "data/private/kernel_6211_journal.sqlite3"

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        con.executescript("""
        CREATE TABLE IF NOT EXISTS daily_runs (
          run_id TEXT PRIMARY KEY, operation_date TEXT NOT NULL, generated_at TEXT NOT NULL,
          kernel_version TEXT NOT NULL, snapshot_as_of TEXT, payload_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS action_feedback (
          action_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL,
          actual_amount_cny REAL, note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
          FOREIGN KEY(run_id) REFERENCES daily_runs(run_id)
        );
        """)
        con.commit()
        os.chmod(self.path, 0o600)
        return con

    @staticmethod
    def _ids(summary: dict) -> tuple[str, list[dict]]:
        operation_date = str(summary.get("date") or "")
        generated_at = str(summary.get("as_of") or datetime.now(TZ).isoformat(timespec="seconds"))
        basis_payload = {"date": operation_date, "version": summary.get("kernel_version"),
                            "snapshot_as_of": summary.get("account", {}).get("snapshot_as_of"),
                            "instructions": summary.get("instructions", []),
                            "identity_revision": summary.get("identity_revision")}
        if summary.get("satellite_scoring", {}).get("enabled"):
            basis_payload["satellite_scoring_evidence"] = summary["satellite_scoring"].get("evidence_sha256")
            basis_payload["satellite_scoring_revision"] = summary["satellite_scoring"].get("revision")
        basis = json.dumps(basis_payload,
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        run_id = hashlib.sha256(basis.encode()).hexdigest()[:20]
        nav_dates = {str(x.get("fund_code")): x.get("nav_date")
                     for x in summary.get("stage2_selected_candidates", [])}
        actions = []
        for index, item in enumerate(summary.get("instructions", [])):
            raw = f"{run_id}|{index}|{item.get('rule_id')}|{item.get('action')}|{item.get('fund_code')}"
            action = dict(item)
            action["action_id"] = hashlib.sha256(raw.encode()).hexdigest()[:20]
            action["signal_nav_date"] = nav_dates.get(str(item.get("fund_code")))
            actions.append(action)
        return run_id, actions

    def ingest(self, summary: dict) -> dict:
        if not isinstance(summary, dict) or not summary.get("date") or not isinstance(summary.get("instructions"), list):
            raise ValueError("6211 日报格式无效")
        run_id, actions = self._ids(summary)
        payload = dict(summary)
        payload["run_id"], payload["actions"] = run_id, actions
        generated_at = str(summary.get("as_of") or datetime.now(TZ).isoformat(timespec="seconds"))
        with self._connect() as con:
            con.execute("INSERT OR IGNORE INTO daily_runs VALUES (?,?,?,?,?,?)", (
                run_id, str(summary["date"]), generated_at, str(summary.get("kernel_version") or "unknown"),
                summary.get("account", {}).get("snapshot_as_of"),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":"))))
        return self.current(str(summary["date"]))

    def current(self, operation_date: str | None = None) -> dict:
        with self._connect() as con:
            if operation_date:
                row = con.execute("SELECT * FROM daily_runs WHERE operation_date=? ORDER BY generated_at DESC LIMIT 1", (operation_date,)).fetchone()
            else:
                row = con.execute("SELECT * FROM daily_runs ORDER BY operation_date DESC, generated_at DESC LIMIT 1").fetchone()
            if row is None:
                return {"run": None, "actions": []}
            payload = json.loads(row["payload_json"])
            feedback = {r["action_id"]: dict(r) for r in con.execute("SELECT * FROM action_feedback WHERE run_id=?", (row["run_id"],))}
        actions = []
        for action in payload.get("actions", []):
            saved = feedback.get(action["action_id"], {})
            actions.append({**action, "status": saved.get("status", "pending"),
                            "actual_amount_cny": saved.get("actual_amount_cny"),
                            "note": saved.get("note", ""), "feedback_updated_at": saved.get("updated_at")})
        from invest_agent.data.identity import FundIdentityRegistry
        issue = FundIdentityRegistry(self.root).summary_issue(payload)
        invalidated_actions = []
        if issue:
            invalidated_actions, actions = actions, []
            payload["instructions"] = []
            payload["actions"] = []
            payload["action_required"] = True
            payload["validity_status"] = "invalidated"
            payload["warnings"] = [*payload.get("warnings", []),
                                   {"code": "fund_identity_invalidated", "message": "旧清单已失效：" + issue}]
            payload["markdown_brief"] = "清单已失效，请勿执行。" + issue
        return {"run": {"run_id": row["run_id"], "operation_date": row["operation_date"],
                         "generated_at": row["generated_at"], "kernel_version": row["kernel_version"],
                         "snapshot_as_of": row["snapshot_as_of"],
                         "validity_status": "invalidated" if issue else "current"}, "actions": actions,
                "invalidated_actions": invalidated_actions,
                "summary": payload,
                "notice": "反馈仅作人工留痕；渠道交易记录和持仓才是确认事实。"}

    def update(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("反馈格式无效")
        action_id, status = payload.get("action_id"), payload.get("status")
        if not isinstance(action_id, str) or len(action_id) != 20 or status not in STATUSES:
            raise ValueError("动作或状态无效")
        amount = payload.get("actual_amount_cny")
        if amount in ("", None): amount = None
        if amount is not None and (isinstance(amount, bool) or not isinstance(amount, (int, float)) or amount < 0 or amount > 1000000):
            raise ValueError("实际金额无效")
        note = payload.get("note", "")
        if not isinstance(note, str) or len(note.strip()) > 500:
            raise ValueError("备注最多500字")
        updated_at = datetime.now(TZ).isoformat(timespec="seconds")
        with self._connect() as con:
            row = con.execute("SELECT run_id FROM daily_runs WHERE payload_json LIKE ?", (f'%"action_id":"{action_id}"%',)).fetchone()
            if row is None: raise ValueError("动作不存在，请刷新页面")
            con.execute("INSERT INTO action_feedback VALUES (?,?,?,?,?,?) ON CONFLICT(action_id) DO UPDATE SET status=excluded.status,actual_amount_cny=excluded.actual_amount_cny,note=excluded.note,updated_at=excluded.updated_at",
                        (action_id, row["run_id"], status, amount, note.strip(), updated_at))
        return self.current()
