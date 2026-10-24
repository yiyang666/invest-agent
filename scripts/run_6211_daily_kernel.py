"""CLI entry point for the 6211 daily operational kernel.

Designed to be called every morning (or after nightly data sync) by Codex /
automation to generate structured account-aware operational instructions and
record the daily checklist snapshot. Pure decision logic decoupled from presentation.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invest_agent.decision.kernel_6211 import evaluate_daily_kernel_6211


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the 6211 stateful daily operational kernel")
    parser.add_argument("--json", action="store_true", help="Print structured JSON summary")
    parser.add_argument("--pending-topup", type=float, default=None, help="Record/override uncaptured wallet recharge (CNY)")
    parser.add_argument("--target-buffer", type=float, default=None, help="Record/override target wallet buffer in CNY (default: 1200.0)")
    parser.add_argument("--output", type=Path, default=None, help="Optional path to write JSON report")
    args = parser.parse_args()

    summary = evaluate_daily_kernel_6211(
        ROOT,
        pending_topup_override_cny=args.pending_topup,
        wallet_buffer_override_cny=args.target_buffer,
        persist=True,
    )

    out_path = args.output or (ROOT / "data/private/automation" / f"kernel-6211-{summary['date']}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        from invest_agent.web.checklist_6211_service import Kernel6211Journal
        Kernel6211Journal(ROOT).ingest(summary)
    except Exception:
        pass

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(summary["markdown_brief"])


if __name__ == "__main__":
    main()
