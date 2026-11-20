"""Bounded, archived human-readable event evidence. Never a strategy input.

No SDK, paging, streaming, model call, provider fallback or trading capability.
"""
from __future__ import annotations

import argparse
import errno
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests

from invest_agent.credentials import INTEGRATION_SPECS, ProjectCredentialStore
from invest_agent.market_data.jin10 import Jin10McpClient, decode_jin10_tool_payload

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo('Asia/Shanghai')


def stamp(value: str, *, default_timezone=None) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        if default_timezone is None:
            raise ValueError('Timestamp must include timezone')
        parsed = parsed.replace(tzinfo=default_timezone)
    return parsed


def private_json(path: Path, value: object, *, exclusive=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write('\n')
    path.chmod(0o600)


def public_url(value: str, base: str, hosts: set[str]) -> str:
    url = urljoin(base, str(value))
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
        raise ValueError('Unreviewed event URL')
    return url


def credential(root: Path, provider: str) -> str | None:
    return (os.environ.get(INTEGRATION_SPECS[provider].environment_variable)
            or ProjectCredentialStore(root).get(provider))


def failure_details(error: Exception, *, stage: str) -> dict:
    """Categorize failures without retaining URLs, provider text, headers or secrets."""
    pending, seen, denied = [error], set(), False
    while pending:
        item = pending.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        denied |= isinstance(item, PermissionError) or getattr(item, 'errno', None) in (errno.EPERM, errno.EACCES)
        pending.extend([getattr(item, '__cause__', None), getattr(item, '__context__', None),
                        getattr(item, 'reason', None), *getattr(item, 'args', ())])
    status = getattr(getattr(error, 'response', None), 'status_code', None)
    code = ('network_permission_denied' if denied else
            'timeout' if isinstance(error, requests.Timeout) else
            'authentication_rejected' if status in (401, 403) else
            'rate_limited' if status == 429 else
            'upstream_http_error' if status else
            'network_error' if isinstance(error, requests.RequestException) else 'response_schema_error')
    return {'error_code': code, 'stage': stage, 'exception_type': type(error).__name__,
            'http_status': status}


class EventStore:
    """Private, separate from numeric market tables; revisions remain immutable."""

    def __init__(self, root: Path):
        self.directory = root / 'data/private/market-events'
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'events.sqlite3'
        self.path.touch(mode=0o600, exist_ok=True)
        self.path.chmod(0o600)
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS events (provider TEXT, identity TEXT, '
                       'revision TEXT, first_seen_at TEXT, payload TEXT, '
                       'PRIMARY KEY(provider,identity,revision))')

    def archive(self, provider: str, payload: bytes, metadata: dict) -> str:
        digest = hashlib.sha256(payload).hexdigest()
        target = self.directory / 'raw' / provider / digest
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as out:
                out.write(payload)
        except FileExistsError:
            if target.read_bytes() != payload:
                raise ValueError('Immutable archive conflict')
        record = {**metadata, 'raw_sha256': digest}
        meta_path = target.with_name(digest + '-' + hashlib.sha256(
            json.dumps(record, sort_keys=True).encode()).hexdigest()[:16] + '.json')
        if not meta_path.exists():
            private_json(meta_path, record, exclusive=True)
        return digest

    def publish(self, provider: str, identity: str, event: dict, now: datetime) -> None:
        text = json.dumps(event, ensure_ascii=False, sort_keys=True)
        revision = hashlib.sha256(text.encode()).hexdigest()
        with sqlite3.connect(self.path) as db:
            db.execute('INSERT OR IGNORE INTO events VALUES (?,?,?,?,?)',
                       (provider, identity, revision, now.isoformat(), text))


def collect_market_recap(root: Path, now: datetime, store: EventStore, client=None) -> dict:
    """Three bounded searches and at most one article's market section, no feeds/paging."""
    token = credential(root, 'jin10') if client is None else 'fixture'
    if not token:
        return {'status': 'unavailable', 'items': [], 'error_code': 'credential_missing', 'attempts': []}
    client = client or Jin10McpClient(token=token)
    selected, attempts, sections = [], [], {}
    queries = [('a_share', 'search_flash', 'A股收评'),
               ('us_regular', 'search_flash', '美股收盘'),
               ('global_breakfast', 'search_news', '全球财经早餐')]

    def query(tool, arguments):
        response = client.call_tool(tool, arguments)
        return decode_jin10_tool_payload(response.payload, response.content_type)['data']

    def publish(item, tool, arguments):
        # Only selected citations/excerpts, never the search corpus or article full text.
        digest = store.archive('jin10-selected-recap', json.dumps(item, ensure_ascii=False).encode(),
                               {'tool': tool, 'arguments': arguments, 'retrieved_at': now.isoformat()})
        item['raw_sha256'] = digest
        store.publish('jin10', item['category'] + ':' + item['url'], item, now)

    for category, tool, keyword in queries:
        args = {'keyword': keyword}
        try:
            rows = query(tool, args)['items']
            if not isinstance(rows, list):
                raise ValueError('Expected selected search items')
            candidates, rejected = [], 0
            for row in rows:
                try:
                    published = stamp(row['time'])
                    if not now - timedelta(days=7) <= published <= now:
                        continue
                    # At any actual execution time, A-share recap concerns an earlier date.
                    if category == 'a_share' and published.astimezone(TZ).date() >= now.date():
                        continue
                    content = str(row.get('content') or row.get('introduction') or '')
                    title = str(row.get('title') or '')
                    if keyword not in title + content:
                        continue
                    url = public_url(row['url'], 'https://flash.jin10.com',
                                     {'flash.jin10.com', 'xnews.jin10.com'})
                    item = {'category': category, 'published_at': published.isoformat(),
                            'source': '金十数据（单一来源）', 'url': url, 'title': title or keyword,
                            'summary': content[:3000], 'scope': 'macro', 'fund_codes': [],
                            'kind': 'released', 'authority': 'research_only',
                            'source_calendar_date': published.astimezone(
                                ZoneInfo('America/New_York') if category == 'us_regular' else TZ).date().isoformat()}
                    if category == 'global_breakfast':
                        item['id'] = str(row['id'])
                    candidates.append(item)
                except (ValueError, KeyError, TypeError):
                    rejected += 1
            item = max(candidates, key=lambda x: stamp(x['published_at'])) if candidates else None
            if item:
                publish(item, tool, args)
                selected.append(item)
            sections[category] = {'status': 'available' if item else 'no_current_result',
                                  'source_date': item.get('source_calendar_date') if item else None}
            attempts.append({'tool': tool, 'keyword': keyword, 'status': 'ok',
                             'selected': bool(item), 'rejected_rows': rejected})
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            detail = failure_details(error, stage=category)
            attempts.append({'tool': tool, 'keyword': keyword, 'status': 'failed', **detail})
            sections[category] = {'status': 'unavailable', **detail}
            # A denied transport is not retried under another search label.
            if detail['error_code'] == 'network_permission_denied':
                break

    breakfast = next((x for x in selected if x['category'] == 'global_breakfast'), None)
    if breakfast:
        try:
            article = query('get_news', {'id': breakfast['id']})
            if (str(article['id']) != breakfast['id'] or article['url'] != breakfast['url']
                    or not now - timedelta(days=7) <= stamp(article['time']) <= now):
                raise ValueError('Article does not match selected citation')
            body = str(article['content'])
            start = body.find('市场盘点')
            end = body.find('国际要闻', start)
            if start < 0:
                raise ValueError('Article market section unavailable')
            excerpt = body[start:end if end > start else start + 3500][:3500]
            # Preserve the search citation unchanged; publish the selected market excerpt separately.
            detailed = {**breakfast, 'summary': excerpt, 'selection': 'market_section_only'}
            detailed.pop('raw_sha256', None)
            publish(detailed, 'get_news', {'id': breakfast['id']})
            selected[selected.index(breakfast)] = detailed
            attempts.append({'tool': 'get_news', 'status': 'ok', 'selected': True})
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            attempts.append({'tool': 'get_news', 'status': 'failed', **failure_details(error, stage='breakfast_detail')})

    status = ('available' if len(selected) == 3 and all(a['status'] == 'ok' for a in attempts)
              else 'partial' if selected else 'unavailable')
    return {'status': status, 'items': selected, 'sections': sections, 'attempts': attempts,
            'coverage': {'a_share': '来源注明的最近收盘交易日，休市不冒充昨日开市',
                         'us_regular': '来源注明的美东交易日正常时段收盘',
                         'us_extended': '早餐市场段不保证覆盖完整盘前/盘后/夜盘，须单独核实并注明截止时间'}}


def collect_morning(root: Path, now: datetime) -> dict:
    directory = root / 'data/private/automation/morning-briefs'
    if (directory / f'{now.date()}.delivery.json').exists():
        raise ValueError('Preserve already attempted morning delivery evidence')
    store = EventStore(root)
    packet = {'date': now.date().isoformat(), 'retrieved_at': now.isoformat(),
              'window': '昨日00:00至本次实际检索时间（Asia/Shanghai）',
              'jin10': collect_market_recap(root, now, store)}
    private_json(directory / f'{now.date()}.news.json', packet)
    return packet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['morning', 'probe'])
    parser.add_argument('--workspace-root', type=Path, default=ROOT)
    args = parser.parse_args()
    now = datetime.now(TZ)
    try:
        if args.action == 'probe':
            root = args.workspace_root.resolve()
            result = {'date': now.date().isoformat(), 'retrieved_at': now.isoformat(),
                      'jin10': collect_market_recap(root, now, EventStore(root))}
            path = root / 'data/private/market-events/probes' / (now.strftime('%Y%m%dT%H%M%S') + '.json')
            private_json(path, result, exclusive=True)
        else:
            result = collect_morning(args.workspace_root.resolve(), now)
        summary = {'jin10': result['jin10']['status']}
        summary['attempts'] = result['jin10'].get('attempts', [])
        if args.action == 'probe':
            summary['evidence'] = str(path)
        print(json.dumps(summary, ensure_ascii=False))
        if any(a.get('error_code') == 'network_permission_denied' for a in summary['attempts']):
            raise SystemExit(77)
    except (OSError, ValueError, sqlite3.Error):
        print(json.dumps({'status': 'blocked', 'reason': '私有证据/凭证/发送状态检查未通过'}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
