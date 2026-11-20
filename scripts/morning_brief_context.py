"""Read-only, evidence-bound account and signal blocks for the morning message."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo('Asia/Shanghai')


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_context(root: Path, now: datetime) -> dict:
    """Never refresh an account, run a strategy, or modify its databases."""
    day = now.date().isoformat()
    report = root / f'data/private/automation/kernel-6211-{day}.json'
    context = {'date': day, 'status': 'unavailable', 'warnings': [], 'snapshot': None,
               'summary': None, 'sources': {}}
    try:
        summary = json.loads(report.read_text())
        context['sources']['kernel_sha256'] = sha(report)
        account = summary['account']
        generated = datetime.fromisoformat(summary['as_of'])
        captured = datetime.fromisoformat(account['snapshot_as_of'])
        if (summary['date'] != day or generated.date().isoformat() != day
                or account.get('refresh_status') != 'current'
                or captured.date().isoformat() != day or not captured <= generated <= now):
            raise ValueError('当日核心或账户快照未通过时点与刷新校验')
        journal = root / 'data/private/kernel_6211_journal.sqlite3'
        with sqlite3.connect(journal.as_uri() + '?mode=ro', uri=True) as con:
            row = con.execute('SELECT payload_json FROM daily_runs WHERE operation_date=? '
                              'ORDER BY generated_at DESC LIMIT 1', (day,)).fetchone()
        recorded = json.loads(row[0]) if row else {}
        for key in ('date', 'as_of', 'kernel_version', 'account', 'instructions', 'warnings'):
            if recorded.get(key) != summary.get(key):
                raise ValueError('核心报告与网页清单不属于同一次计算')
        db = root / 'data/private/invest_agent.sqlite3'
        with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as con:
            row = con.execute('SELECT payload_json FROM portfolio_snapshots WHERE captured_at=?',
                              (account['snapshot_as_of'],)).fetchone()
        snapshot = json.loads(row[0]) if row else {}
        if snapshot.get('quality_status') != 'pass' or snapshot.get('as_of') != account['snapshot_as_of']:
            raise ValueError('缺少与本次建议精确对应的完整账户快照')
        values = [Decimal(str(p['market_value'])) for p in snapshot['positions']]
        fund, cash, total = (Decimal(str(snapshot[k])) for k in ('total_fund_value', 'cash', 'total_assets'))
        if not all(x.is_finite() and x >= 0 for x in [*values, fund, cash, total]):
            raise ValueError('账户金额无效')
        if abs(sum(values) - fund) > Decimal('.01') or abs(fund + cash - total) > Decimal('.01'):
            raise ValueError('账户资产核对未通过')
        if any(abs(Decimal(str(account[k])) - v) > Decimal('.01') for k, v in (
                ('fund_value_cny', fund), ('snapshot_wallet_cash_cny', cash), ('total_assets_cny', total))):
            raise ValueError('核心账本与账户快照金额不一致')
        # Explicit field allowlist: never expose account identifiers, shares, or order ledgers.
        public = {k: snapshot[k] for k in ('as_of', 'total_assets', 'total_fund_value', 'cash')}
        public['positions'] = [{k: p.get(k) for k in (
            'fund_code', 'fund_name', 'market_value', 'holding_income', 'latest_income', 'income_date', 'status')}
            for p in snapshot['positions']]
        context.update(status='current', snapshot=public, summary={k: summary.get(k) for k in (
            'kernel_version', 'account', 'sleeves', 'monthly_state', 'instructions', 'warnings', 'held_satellite_tracking',
            'stage2_selected_candidates', 'stage2_eliminated_candidates', 'satellite_research_ranking')})
        context['sources']['snapshot_sha256'] = hashlib.sha256(row[0].encode()).hexdigest()
        context['sources']['generated_at'] = summary['as_of']
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error):
        context['warnings'].append('当日账户/核心/网页清单未通过一致性核验；仅发送异常说明，不展示旧持仓或建议。')
    context['maintenance'] = {'status': 'unavailable'}
    directory = root / 'data/private/automation'
    for path in sorted(directory.glob('data-maintenance-????????T*.json'), reverse=True)[:5]:
        try:
            report = json.loads(path.read_text())
            ran = datetime.fromisoformat(report['run_at'])
            if not now - timedelta(days=7) <= ran <= now:
                continue
            context['maintenance'] = {k: report.get(k) for k in
                ('run_at', 'status', 'completed_job_count', 'due_job_count', 'failed_job_count')}
            context['sources']['maintenance_sha256'] = sha(path)
            break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    news = root / f'data/private/automation/morning-briefs/{day}.news.json'
    context['news'] = {'status': 'unavailable', 'reason': '未执行固定新闻采集，不得声称已检索。'}
    if news.is_file():
        context['sources']['news_sha256'] = sha(news)
        try:
            packet = json.loads(news.read_text())
            fetched = datetime.fromisoformat(packet['retrieved_at'])
            if packet['date'] != day or not now - timedelta(hours=6) <= fetched <= now:
                raise ValueError('News packet is stale or future dated')
            context['news'] = {'status': 'collected', 'path': str(news),
                'providers': {k: packet[k]['status'] for k in ('jin10',)}}
        except (OSError, ValueError, KeyError, TypeError):
            context['news'] = {'status': 'unavailable', 'reason': '新闻包时点/schema校验失败，不引用旧新闻。'}
    return context


def read_events(path: Path, context: dict, now: datetime) -> dict:
    """Selected event citations only; never used by numerical strategy/risk modules."""
    if not path.is_file():
        return {'status': 'unavailable', 'items': [], 'reason': '近期事件尚未核验，不以旧新闻补齐。'}
    data = json.loads(path.read_text())
    fetched = datetime.fromisoformat(data['retrieved_at'])
    if data['date'] != now.date().isoformat() or not now - timedelta(hours=6) <= fetched <= now:
        raise ValueError('Event evidence must be retrieved today before the report')
    codes = {p['fund_code'] for p in (context.get('snapshot') or {}).get('positions', [])}
    items = data.get('items', [])
    if data.get('status') not in ('verified', 'no_relevant_events', 'unavailable') or len(items) > 3:
        raise ValueError('Invalid event status or too many selected events')
    if data['status'] != 'verified' and items:
        raise ValueError('Unverified events cannot enter the brief')
    clean = []
    for event in items:
        timestamp = datetime.fromisoformat(event['published_at'])
        url = urlsplit(event['url'])
        if not now - timedelta(days=7) <= timestamp <= fetched:
            raise ValueError('Event publication time is stale or in the future')
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('Event requires a public HTTPS source URL')
        if event.get('kind') not in ('released', 'scheduled'):
            raise ValueError('Separate released facts from scheduled events')
        scope = event.get('scope', 'portfolio')
        funds = event.get('fund_codes')
        if scope not in ('macro', 'portfolio') or not isinstance(funds, list):
            raise ValueError('Event requires an explicit scope and fund-code list')
        if not set(funds) <= codes or (scope == 'portfolio' and not funds):
            raise ValueError('Portfolio links must name verified actual holdings; macro events need no link')
        if not event.get('source') or not event.get('fact') or len(event['fact']) > 300:
            raise ValueError('Event needs a short attributed fact, not an article body')
        clean.append({**{k: event[k] for k in ('source', 'url', 'published_at', 'kind', 'fact', 'fund_codes')},
                      'scope': scope})
    if data['status'] == 'verified' and not clean:
        raise ValueError('Verified event evidence must contain an event')
    return {'status': data['status'], 'items': clean, 'sha256': sha(path),
            'reason': str(data.get('reason', ''))[:300]}


def system_text(context: dict) -> str:
    if context['status'] != 'current':
        return '**今日账户与建议暂不可用**\n' + '\n'.join(context['warnings'])
    s = context['summary']
    money = lambda v: f'{Decimal(str(v)):,.2f}'
    lines = ['**程序清单**']
    for action in s.get('instructions') or []:
        verb = {'buy': '拟申购', 'redeem': '拟赎回'}.get(action['action'], action['action'])
        lines.append(f"- {action['fund_code']} {action['fund_name']}：{verb} ¥{money(action['recommended_amount_cny'])}。{action.get('reason', '')}")
    if not s.get('instructions'):
        lines.append('**今日无主动申赎建议；不代表渠道既定定投停止。**')
    ranked = {r['fund_code']: r for r in s.get('satellite_research_ranking') or []}
    for r in s.get('stage2_eliminated_candidates') or []:
        nav = ranked.get(r['fund_code'], {}).get('nav_date') or '未注明'
        lines.append(f"- {r['fund_code']} {r['fund_name']}：{r['filter_reason']}（信号净值日 {nav}）。")
    for r in s.get('held_satellite_tracking') or []:
        action = {'hold': '继续持有观察', 'redeem': '触发赎回观察'}.get(r.get('lifecycle_action'), r.get('lifecycle_action', '待核验'))
        lines.append(f"- 已持有 {r['fund_code']}：{action}；持仓生命周期状态与新增买入评分分别判断。")
    lines += [f"⚠️ {w['message']}" for w in s.get('warnings') or []]
    return '\n'.join(lines)


def operations_text(context: dict) -> str:
    """Health and signal-data dates only; no portfolio values or income table."""
    lines = []
    if context['status'] != 'current':
        lines.extend(context['warnings'])
    else:
        s = context['summary']
        lines.append('当日内核、账户刷新与网页清单已通过一致性核验。')
        lines.append(f"核心版本：{s.get('kernel_version') or '未注明'}；计算时间：{context['sources']['generated_at']}。")
        dates = sorted({r['nav_date'] for r in s.get('satellite_research_ranking') or [] if r.get('nav_date')})
        lines.append('卫星候选信号净值日期：' + ('至'.join([dates[0], dates[-1]]) if dates else '未注明，需检查采集状态') + '。')
    maintenance = context.get('maintenance', {})
    if maintenance.get('run_at'):
        lines.append(f"最近数据维护：{maintenance['run_at']}；状态 {maintenance['status']}；"
                     f"完成 {maintenance.get('completed_job_count')}，失败 {maintenance.get('failed_job_count')}。")
    else:
        lines.append('最近数据维护结果未取得，不能据此声称日更全部成功。')
    return '\n'.join(lines)


def prepare(root: Path, now: datetime) -> dict:
    directory = root / 'data/private/automation/morning-briefs'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    day = now.date().isoformat()
    if (directory / f'{day}.delivery.json').exists():
        raise ValueError('Delivery already attempted; preserve the archived brief and evidence')
    context = read_context(root, now)
    context['events'] = read_events(directory / f'{day}.events.json', context, now)
    for suffix, text in [('context.json', json.dumps(context, ensure_ascii=False, indent=2)),
                         ('system.md', system_text(context)), ('operations.md', operations_text(context))]:
        path = directory / f'{day}.{suffix}'
        path.write_text(text + '\n', encoding='utf-8')
        path.chmod(0o600)
    return context


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace-root', type=Path, default=ROOT)
    args = parser.parse_args()
    result = prepare(args.workspace_root.resolve(), datetime.now(TZ))
    print(json.dumps({'date': result['date'], 'account_status': result['status'],
                      'events_status': result['events']['status']}, ensure_ascii=False))
