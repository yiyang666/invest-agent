"""Single weekday runner with private stage receipts."""
import argparse
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

from .maintenance_cli import _write_private_json as save
from .market_commentary import CommentaryHTTPError, brief_inputs, explain_brief
from invest_agent.web.read_model import Dashboard
from scripts.morning_brief_context import prepare, read_context, sha
from scripts.send_morning_brief import send, WORKBENCH

ROOT = Path(__file__).resolve().parents[2]
SH = ZoneInfo('Asia/Shanghai')


def clock():
    return datetime.now(SH)


def load(path):
    return json.loads(path.read_text())


def breadth_status(root, now):
    """Report archive availability only. The source is licensed for local research."""
    try:
        [row] = Dashboard(root).rows("""
            WITH latest_close AS (
                SELECT MAX(o.observation_date) AS session
                FROM market_numeric_observations o
                JOIN market_data_batches b USING(batch_id)
                WHERE o.series_id = 'index_quote:sse:000001:close'
                  AND o.observation_date < :today AND o.first_seen_at <= :now
                  AND b.quality_status IN ('pass', 'partial')
            )
            SELECT session,
                   EXISTS (
                       SELECT 1 FROM market_numeric_observations w
                       JOIN market_data_batches wb USING(batch_id)
                       WHERE w.series_id = 'breadth:china:all_a:guchacha:advancers'
                         AND w.observation_date = latest_close.session
                         AND w.first_seen_at <= :now
                         AND wb.quality_status IN ('pass', 'partial')
                   ) AS archived
            FROM latest_close
        """, {"today": now.date().isoformat(), "now": now.isoformat()})
    except (sqlite3.Error, ValueError):
        return "盘后 A 股宽度归档暂无法核对。"
    expected = now.date() - timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= timedelta(days=1)
    if row["session"] != expected.isoformat():
        return "未核实最近的 A 股收盘日期，盘后宽度暂不引用。"
    status = "已归档" if row["archived"] else "缺少已核验的盘后归档"
    return f"A 股收盘宽度（{row['session']}）{status}。"


def format_brief_insights(payload, actions, lines):
    advice = []
    for key, evidence in payload['actions'].items():
        signal_date = evidence.get('signal_date')
        date_note = f"（信号净值日 {signal_date}）" if signal_date else ''
        advice.append(f"- {actions[key]} 命中{evidence['rule']}{date_note}。{evidence['conditions']}。")
        if key in lines:
            advice.append(f"  模型解读：{lines[key]}")
    exposure = lines.get('exposure')
    if exposure:
        exposure = '持仓相关市场背景：' + exposure
    elif not payload['theme_news']:
        exposure = '本次公开快讯未提供足够证据，无法把市场变化关联到具体持仓主题。'
    else:
        exposure = '已找到同主题公开快讯，模型解读暂不可用。'
    return '\n'.join(advice), exposure


def fresh(report, funds, today):
    if datetime.fromisoformat(report['run_at']).astimezone(SH).date() != today:
        return False
    jobs = {j['job_id']: j for j in report['jobs']}
    if any(jobs.get(k, {}).get('status') != 'complete'
           for k in ('fund_data_daily', 'market_daily_series')):
        return False
    rows = jobs['fund_data_daily']['results'][0]['result']['results']
    by_code = {r['fund_code']: r for r in rows}
    if not funds or len(rows) != len(by_code) or set(by_code) != {f['code'] for f in funds}:
        return False
    days = []
    d = today
    while len(days) < 2:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            days.append(d.isoformat())
    for f in funds:
        r = by_code[f['code']]
        qdii = 'QDII' in (f['registry_type'] + f['name']).upper()
        if (r['collection_status'] != 'published' or r['freshness'] != 'fresh'
                or not f['nav_date'] or r['latest_nav_after'] != f['nav_date']
                or not days[int(qdii)] <= f['nav_date'] < today.isoformat()):
            return False
    return True


def select_news(packet, now):
    fetched = datetime.fromisoformat(packet['retrieved_at'])
    if packet['date'] != now.date().isoformat() or not now - timedelta(hours=6) <= fetched <= now:
        raise ValueError
    facts, items = {}, []
    for row in packet['jin10']['items']:
        try:
            key = row['category']
            stamp = datetime.fromisoformat(row['published_at'])
            if (key not in ('a_share', 'us_regular') or key in facts or row['kind'] != 'released'
                    or not now - timedelta(days=7) <= stamp <= fetched
                    or not re.fullmatch(r'https://flash\.jin10\.com/detail/[0-9]+', row['url'])):
                continue
            zone = SH if key == 'a_share' else ZoneInfo('America/New_York')
            local = stamp.astimezone(zone)
            if local.hour < (15 if key == 'a_share' else 16) or local.weekday() >= 5:
                continue
            summary = row['summary'].strip()
            if not re.search('涨|跌|收报|收于', summary) or re.search(r'买入|卖出|加仓|减仓|https?[:：]|[#*<>\[\]\x60]', summary):
                continue
            fact = f'{local.date()} ' + summary.split('。')[0][:210].replace('\n', ' ')
            facts[key] = fact
            items.append(dict(source='金十（单一来源）', url=row['url'], published_at=row['published_at'],
                              fact=fact, kind='released', scope='macro', fund_codes=[]))
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
    # A stock chart caption alone cannot substantiate an index close.
    if 'us_regular' not in facts:
        for row in packet['jin10']['items']:
            if row.get('category') != 'global_breakfast' or row.get('kind') != 'released':
                continue
            if not re.fullmatch(r'https://xnews\.jin10\.com/details/[0-9]+', row.get('url', '')):
                continue
            stamp = datetime.fromisoformat(row['published_at'])
            if not now - timedelta(hours=12) <= stamp <= fetched:
                continue
            match = re.search(r'美股[\u4e00-\u9fff0-9%，、.% ]{3,110}。', row['summary'])
            if match and re.search('道指|纳指|标普', match[0]) and not re.search('买|卖|仓|建议|预计', match[0]):
                fact = '金十早餐摘录（美东交易日未独立核实）：' + match[0]
                facts['us_regular'] = fact
                items.append(dict(source='金十早餐（单一来源）', url=row['url'], published_at=row['published_at'],
                                  fact=fact, kind='released', scope='macro', fund_codes=[]))
                break
    return facts, items


def execute(args, timeout):
    with subprocess.Popen([sys.executable, '-B', *args], cwd=ROOT, start_new_session=True,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            raise


def run(root, start, deliver):
    base = root / 'data/private/automation'
    directory = base / 'morning-briefs'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    day = start.date().isoformat()
    stamp = start.strftime('%Y%m%dT%H%M%S%f%z')
    receipt = base / f'morning-run-{stamp}.json'
    report = base / f'data-maintenance-{stamp}.json'
    kernel = base / f'kernel-6211-{day}.json'
    log = dict(run_at=start.isoformat(), jobs=[])

    def file(suffix):
        return directory / f'{day}.{suffix}'

    def stage(name, fn, *, failure_status='failed'):
        row = dict(job_id=name, started_at=clock().isoformat(), status='running')
        log['jobs'].append(row)
        save(receipt, log)
        try:
            row['status'] = fn() or 'complete'
        except Exception as exc:
            row.update(status=failure_status, error_type=type(exc).__name__)
            if isinstance(exc, CommentaryHTTPError):
                row['http_status'] = exc.args[0]
        row['completed_at'] = clock().isoformat()
        save(receipt, log)
        return row['status']

    if file('delivery.json').exists():
        stage('brief_delivery', lambda: 'already_attempted')
        return 0
    if start.weekday() >= 5 or not 8 <= start.hour < 10:
        stage('morning_window', lambda: 'outside_window')
        return 2

    def collect():
        rc = execute(['-m', 'invest_agent.market_credentials', 'maintenance', 'run-due',
                      '--morning', '--output', str(report)], 1500)
        return 'complete' if rc == 0 else 'partial' if report.exists() else 'failed'

    stage('morning_collection', collect)
    allowed = stage('nav_check', lambda: 'complete' if fresh(load(report), Dashboard(root).funds(start),
                                                          start.date()) else 'blocked') == 'complete'

    def compute():
        args = ['scripts/run_6211_daily_kernel.py'] + ([] if allowed else ['--block-stale-data'])
        if execute(args, 600):
            return 'failed'
        result = load(kernel)
        if (datetime.fromisoformat(result['as_of']) < start or read_context(root, clock())['status'] != 'current'
                or not allowed and result.get('instructions')):
            return 'failed'
        return 'complete' if allowed else 'blocked'

    if stage('morning_kernel', compute) == 'failed':
        stage('brief_delivery', lambda: 'blocked')
        return 2
    facts, items, lines = {}, [], {}

    def news():
        rc = execute(['-m', 'invest_agent.market_events', 'morning'], 150)
        packet = load(file('news.json'))
        if datetime.fromisoformat(packet['retrieved_at']) < start.replace(microsecond=0):
            raise ValueError
        selected, events = select_news(packet, clock())
        facts.update(selected)
        items.extend(events)
        return 'complete' if not rc and len(facts) == 2 else 'partial' if facts else 'failed'

    stage('market_news', news)

    verified = read_context(root, clock())
    payload, action_codes = brief_inputs(verified, facts)

    def commentary():
        if not payload['actions'] and not payload['theme_news']:
            return 'no_evidence'
        try:
            lines.update(explain_brief(payload))
        except FileNotFoundError:
            return 'no_key'

    stage('market_commentary', commentary, failure_status='fallback')

    def build():
        save(file('events.json'), dict(date=day, retrieved_at=clock().isoformat(), items=items,
             status='verified' if items else 'unavailable', reason='' if items else '缺少可核验的收盘快讯。'))
        context = prepare(root, clock())
        if context['status'] != 'current' or datetime.fromisoformat(context['sources']['generated_at']) < start:
            raise ValueError
        if any(context['sources'].get(key) != verified['sources'].get(key)
               for key in ('kernel_sha256', 'snapshot_sha256')):
            raise ValueError("Decision evidence changed while preparing commentary")

        def section(key):
            return facts.get(key, '收盘数据未核实。')
        rule_notes, exposure = format_brief_insights(payload, action_codes, lines)
        health = '本次净值与日更作业通过检查。' if allowed else '净值或市场日更未通过检查，已暂停生成申赎建议。'
        health += '\n' + breadth_status(root, clock())
        text = (f'# {day} 早盘必读\n## 🌏 市场回顾\n### 🇨🇳 A股\n{section("a_share")}\n'
                f'### 🇺🇸 美股\n{section("us_regular")}\n盘前、盘后和夜盘未核实。\n{exposure}\n'
                f'## 🧩 基金与系统运行\n{health}\n## 🧭 系统建议\n{rule_notes}\n仅供人工复核，未执行交易。\n{WORKBENCH}')
        file('md').write_text(text)
        file('md').chmod(0o600)
        paths = [kernel, report] + [file(s) for s in ('news.json','events.json','context.json','system.md','operations.md','md')]
        save(file('sources.json'), dict(date=day, generated_at=clock().isoformat(), status=context['status'],
             stages=log['jobs'][:-1], sources={str(p.relative_to(root)):sha(p) for p in paths if p.is_file()}))
        if send(file('md'), root=root, directory=directory, dry_run=True):
            raise ValueError

    if stage('brief_validation', build) != 'complete':
        return 2

    def deliver_once():
        if not deliver:
            return 'preview'
        if clock().date() != start.date() or clock().hour >= 10:
            return 'outside_window'
        return 'failed' if send(file('md'), root=root, directory=directory) else 'complete'
    stage('brief_delivery', deliver_once)
    return 2 if any(j['status'] in ('blocked','partial','failed','outside_window') for j in log['jobs']) else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--deliver', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    os.environ['PATH'] = str(Path.home() / '.local/bin') + ':/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    base = ROOT / 'data/private/automation'
    base.mkdir(parents=True, exist_ok=True)
    with (base / '.morning.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 2
        return run(ROOT, clock(), args.deliver)


if __name__ == '__main__':
    raise SystemExit(main())
