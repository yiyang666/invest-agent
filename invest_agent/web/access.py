"""Explicit local/Tailnet host configuration; never permits public binding."""
import ipaddress
import json
from pathlib import Path
import re


def validate_tailnet_ip(value: str) -> str:
    address = ipaddress.ip_address(value)
    if address.version != 4 or address not in ipaddress.ip_network('100.64.0.0/10'):
        raise ValueError('tailnet host must be a Tailscale IPv4 address')
    return str(address)


def validate_tailnet_name(value: str) -> str:
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+\.ts\.net', value):
        raise ValueError('tailnet name must be an explicit MagicDNS .ts.net hostname')
    return value


def read_access_config(root: Path) -> dict:
    path = root / 'data/private/web_access.json'
    if not path.exists():
        return {}
    config = json.loads(path.read_text())
    if not isinstance(config, dict) or set(config) - {'tailnet_ip', 'tailnet_name'}:
        raise ValueError('invalid private web access configuration')
    if config.get('tailnet_ip'):
        config['tailnet_ip'] = validate_tailnet_ip(config['tailnet_ip'])
    if config.get('tailnet_name'):
        config['tailnet_name'] = validate_tailnet_name(config['tailnet_name'])
    return config


def access_info(port: int, ip: str | None, name: str | None) -> dict:
    return {'local_url': f'http://127.0.0.1:{port}/',
            'tailnet_url': f'http://{ip}:{port}/' if ip else None,
            'tailnet_name_url': f'http://{name}:{port}/' if name else None,
            'ssh_forward': f'ssh -N -o ExitOnForwardFailure=yes -L 18765:127.0.0.1:{port} <Mac-mini-SSH别名>',
            'ssh_url': 'http://127.0.0.1:18765/', 'binding': '127.0.0.1'}
