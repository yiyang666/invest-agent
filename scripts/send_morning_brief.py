"""Send an independently archived morning brief; never invokes the strategy kernel."""
from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.morning_brief_context import read_context, read_events, operations_text
DIRECTORY = ROOT / 'data/private/automation/morning-briefs'
CHAT_ID = 'oc_e997b73af8a921f1a4a7f38986dcd745'
WORKBENCH = 'http://100.125.188.43:8765/#core_dca'


def validate(text: str, day: str, maximum: int = 10000) -> None:
    if day not in text or WORKBENCH not in text:
        raise ValueError('Brief must include its date and the configured Tailscale workbench link')
    if not 50 <= len(text) <= maximum:
        raise ValueError('Brief length is outside the allowed range')
    for marker in ('127.0.0.1', 'localhost', 'Bearer ', 'refresh_token', 'work_token', 'access_token'):
        if marker.lower() in text.lower():
            raise ValueError('Brief contains forbidden local link or credential field')


def build_message(text: str, *, root: Path, now: datetime) -> dict:
    day = now.date().isoformat()
    directory = root / 'data/private/automation/morning-briefs'
    prepared = json.loads((directory / f'{day}.context.json').read_text())
    current = read_context(root, now)
    events = read_events(directory / f'{day}.events.json', current, now)
    if (prepared['status'] != current['status'] or prepared['sources'] != current['sources']
            or prepared.get('events') != events):
        raise ValueError('Morning evidence changed after preparation; regenerate the unsent brief')
    return render_message(text, current=current, events=events, day=day)


def card_system_text(context: dict) -> str:
    """Render only the decision fields approved for the notification group."""
    if context['status'] != 'current':
        return '**今日建议暂不可用，请到工作台查看核验状态。**'
    summary = context['summary']
    lines = ['**程序建议摘要**']
    actions = summary.get('instructions') or []
    for action in actions:
        verb = {'buy': '拟申购', 'redeem': '拟赎回'}.get(action['action'], '请核对建议')
        lines.append(f"- {action['fund_code']} {action['fund_name']}：{verb}。")
    if not actions:
        lines.append('**今日无主动申赎建议。渠道定投按既定计划运行。**')
    if summary.get('stage2_eliminated_candidates'):
        lines.append('有候选未通过买入条件，未占用新增持仓名额。')
    warning_codes = {w.get('code') for w in summary.get('warnings') or []}
    if 'wallet_below_dca_reserve' in warning_codes:
        lines.append('⚠️ 定投资金预留不足。资金补足前暂停额外买入。')
    if warning_codes - {'wallet_below_dca_reserve'}:
        lines.append('⚠️ 内核有其他提醒，请到工作台复核。')
    lines.append('建议金额及触发明细请在工作台查看。')
    return '\n'.join(lines)


def render_message(text: str, *, current: dict, events: dict, day: str) -> dict:
    """Pure renderer, also usable for previews without modifying sent artifacts."""
    sections = split_sections(text)
    event_lines = []
    for e in events['items']:
        label = '已发布' if e['kind'] == 'released' else '预告，尚未公布结果'
        event_lines.append(f"- [{e['source']}]({e['url']}) · {e['published_at']} · {label}")
    if not events['items']:
        event_lines.append(events.get('reason') or '本次未确认新的相关事件。')
    def block(title, content):
        return {'tag': 'column_set', 'flex_mode': 'none', 'columns': [
            {'tag': 'column', 'width': 'weighted', 'weight': 1, 'background_style': 'grey-50',
             'padding': '12px', 'vertical_spacing': '8px', 'elements': [
                 {'tag': 'markdown', 'text_size': 'heading-3', 'content': '**' + title + '**'},
                 {'tag': 'markdown', 'content': content}]}]}
    market = sections[0].replace('### 🇨🇳 A股', '**🇨🇳 A股**').replace('### 🇺🇸 美股', '**🇺🇸 美股**')
    card = {'schema': '2.0', 'config': {'width_mode': 'default', 'enable_forward': False,
            'summary': {'content': day + ' 早盘必读 · 市场、系统与建议'}},
            'header': {'title': {'tag': 'plain_text', 'content': '早盘必读'},
                       'subtitle': {'tag': 'plain_text', 'content': day + ' · Asia/Shanghai'},
                       'template': 'blue' if current['status'] == 'current' else 'orange',
                       'icon': {'tag': 'standard_icon', 'token': 'notice_colorful'}},
            'body': {'direction': 'vertical', 'padding': '12px', 'vertical_spacing': '12px',
                     'elements': [block('🌏 市场回顾', market), {'tag': 'hr'},
                                  block('🧩 基金与系统运行', sections[1] + '\n\n' + operations_text(current)), {'tag': 'hr'},
                                  block('🧭 系统建议', card_system_text(current) + '\n\n' + sections[2]),
                                  {'tag': 'markdown', 'text_size': 'notation',
                                   'content': '**🔗 来源与工作台**\n' + '\n'.join(event_lines)
                                       + '\n[查看投资工作台](' + WORKBENCH + ')（需连接Tailscale）'}]}}
    validate(json.dumps(card, ensure_ascii=False), day, maximum=60000)
    return card


def split_sections(text: str) -> list[str]:
    matches = list(re.finditer(r'^## (🌏 市场回顾|🧩 基金与系统运行|🧭 系统建议)\s*$', text, re.MULTILINE))
    if [m.group(1) for m in matches] != ['🌏 市场回顾', '🧩 基金与系统运行', '🧭 系统建议']:
        raise ValueError('Morning brief requires the three approved emoji sections in order')
    sections = [text[m.end():(matches[i + 1].start() if i < 2 else len(text))].strip()
                for i, m in enumerate(matches)]
    if not all(sections) or '### 🇨🇳 A股' not in sections[0] or '### 🇺🇸 美股' not in sections[0]:
        raise ValueError('Market recap must separately cover A shares and US sessions, including gaps')
    return sections


def send(path: Path, *, dry_run: bool = False, directory: Path = DIRECTORY, runner=subprocess.run,
         root: Path = ROOT, preview_output: Path | None = None) -> int:
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    day = now.date().isoformat()
    if path.resolve() != (directory / f'{day}.md').resolve():
        raise ValueError('Only today\'s archived brief can be sent')
    text = path.read_text(encoding='utf-8')
    validate(text, day)
    card = build_message(text, root=root, now=now)
    content = json.dumps(card, ensure_ascii=False)
    digest = hashlib.sha256(content.encode()).hexdigest()
    if preview_output:
        if not dry_run:
            raise ValueError('Preview output requires --dry-run')
        preview_output.write_text(content + '\n', encoding='utf-8')
        preview_output.chmod(0o600)
    if dry_run:
        print(json.dumps({'status': 'validated', 'date': day, 'sha256': digest, 'characters': len(text)}))
        return 0
    ledger = directory / f'{day}.delivery.json'
    record = {'date': day, 'sha256': digest, 'status': 'attempting'}
    # Atomic claim: a timeout/crash also blocks automatic duplicate sends.
    try:
        fd = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print('Already attempted; inspect delivery record before any resend')
        return 2
    with os.fdopen(fd, 'w') as stream:
        json.dump(record, stream)
    try:
        result = runner(['lark-cli', 'im', '+messages-send', '--as', 'bot', '--chat-id', CHAT_ID,
                         '--msg-type', 'interactive', '--content', content,
                         '--idempotency-key', 'invest-morning-brief-' + day],
                        capture_output=True, text=True, timeout=90, check=False)
        response = json.loads(result.stdout)
        success = result.returncode == 0 and isinstance(response, dict) and response.get('ok') is True
    except (OSError, subprocess.TimeoutExpired, ValueError):
        success = False
    record['status'] = 'sent' if success else 'unknown_or_failed'
    ledger.write_text(json.dumps(record), encoding='utf-8')
    print('FEISHU_STATUS=' + record['status'])
    return 0 if success else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--preview-output', type=Path)
    args = parser.parse_args()
    try:
        return send(args.report, dry_run=args.dry_run, preview_output=args.preview_output)
    except (OSError, ValueError) as exc:
        print(str(exc))
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
