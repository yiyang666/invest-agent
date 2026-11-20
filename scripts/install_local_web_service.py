"""Install the existing loopback Web service as a per-user macOS login service."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from invest_agent.web.access import validate_tailnet_ip, validate_tailnet_name

LABEL = 'com.ethan.invest-agent.web'


def service_config(root: Path) -> dict:
    return {'Label': LABEL,
            'ProgramArguments': [str(root / '.conda-env/bin/python'), '-m', 'invest_agent.web.server',
                                 '--workspace-root', str(root), '--port', '8765'],
            'WorkingDirectory': str(root), 'RunAtLoad': True, 'KeepAlive': True,
            'ThrottleInterval': 10, 'ProcessType': 'Background',
            'StandardOutPath': str(root / 'data/private/automation/web.stdout.log'),
            'StandardErrorPath': str(root / 'data/private/automation/web.stderr.log')}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tailnet-ip', required=True)
    parser.add_argument('--tailnet-name')
    parser.add_argument('--install', action='store_true', help='Install and start the login service')
    args = parser.parse_args()
    config = {'tailnet_ip': validate_tailnet_ip(args.tailnet_ip)}
    if args.tailnet_name:
        config['tailnet_name'] = validate_tailnet_name(args.tailnet_name)
    private = ROOT / 'data/private'
    logs = private / 'automation'
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = private / 'web_access.json'
    if target.exists() and json.loads(target.read_text()) != config:
        raise SystemExit('Existing access configuration differs; inspect it before replacing')
    target.write_text(json.dumps(config, indent=2) + '\n')
    target.chmod(0o600)
    payload = plistlib.dumps(service_config(ROOT))
    preview = logs / (LABEL + '.plist')
    preview.write_bytes(payload)
    preview.chmod(0o600)
    if not args.install:
        print(preview)
        return
    destination = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.read_bytes() != payload:
        raise SystemExit('Existing login service differs; inspect it before replacing')
    destination.write_bytes(payload)
    destination.chmod(0o600)
    result = subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(destination)],
                            capture_output=True, text=True, check=False)
    if result.returncode:
        raise SystemExit('Login service bootstrap did not succeed; inspect launchctl state before retrying')
    print('Web login service installed; loopback binding and existing Tailscale Serve are preserved.')


if __name__ == '__main__':
    main()
