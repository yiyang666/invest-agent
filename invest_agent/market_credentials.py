"""Run reviewed market collectors with project-local credentials.

Tokens are read inside this process and passed only to the fixed collector
entry points through their environment. No command prints or returns a token.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from invest_agent.credentials import INTEGRATION_SPECS, ProjectCredentialStore


ROOT = Path(__file__).resolve().parents[1]


def collector_environment(root: Path = ROOT) -> dict[str, str]:
    environment = os.environ.copy()
    store = ProjectCredentialStore(root)
    for provider, spec in INTEGRATION_SPECS.items():
        if not environment.get(spec.environment_variable):
            token = store.get(provider)
            if token:
                environment[spec.environment_variable] = token
    return environment


def command_for(action: str, arguments: list[str], root: Path = ROOT) -> list[str]:
    if action == "quotes" and not arguments:
        return [sys.executable, "-m", "invest_agent.market_data.cli", "collect-jin10-quotes"]
    if action == "maintenance" and arguments and arguments[0] in {
        "plan", "run-due", "run-job", "run-bootstrap",
    }:
        return [sys.executable, "-m", "invest_agent.automation.maintenance_cli", *arguments,
                "--workspace-root", str(root)]
    raise ValueError("unsupported market credential action")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run reviewed market collectors with local credentials")
    parser.add_argument("action", choices=["quotes", "maintenance"])
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    parsed = parser.parse_args()
    command = command_for(parsed.action, parsed.arguments)
    environment = collector_environment()
    if parsed.action == "quotes" and not environment.get("JIN10_MCP_TOKEN"):
        raise SystemExit(78)
    os.execve(sys.executable, command, environment)


if __name__ == "__main__":
    main()
