"""Import an existing kernel JSON report for the local Web; never runs the kernel."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from invest_agent.web.checklist_6211_service import Kernel6211Journal


def import_report(root: Path, report_path: Path) -> dict:
    summary = json.loads(report_path.read_text(encoding="utf-8"))
    return Kernel6211Journal(root).ingest(summary)


def main() -> None:
    parser = argparse.ArgumentParser(description="Import a saved 6211 JSON report into the Web checklist")
    parser.add_argument("--input", type=Path, required=True, help="JSON report produced by the kernel")
    args = parser.parse_args()
    try:
        result = import_report(ROOT, args.input)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"清单导入失败：{error}\n")
    print(json.dumps({"status": "imported", "run": result["run"],
                      "action_count": len(result["actions"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
