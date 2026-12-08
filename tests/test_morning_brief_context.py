from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from scripts.morning_brief_context import prepare, read_context, read_events, system_text
from scripts.send_morning_brief import build_message, render_message, WORKBENCH


class MorningContextTests(unittest.TestCase):
    def test_news_packet_is_time_checked_and_bound_to_send_evidence(self):
        packet = {'date': self.day, 'retrieved_at': self.now.isoformat(),
                  'jin10': {'status': 'available'}}
        news = self.directory / f'{self.day}.news.json'
        news.write_text(json.dumps(packet))
        context = prepare(self.root, self.now)
        self.assertEqual(context['news']['status'], 'collected')
        self.assertIn('news_sha256', context['sources'])
        packet['jin10']['status'] = 'unavailable'
        news.write_text(json.dumps(packet))
        with self.assertRaises(ValueError):
            build_message(self.day + ' 内容 ' + WORKBENCH, root=self.root, now=self.now)
        packet['retrieved_at'] = (self.now + timedelta(hours=1)).isoformat()
        news.write_text(json.dumps(packet))
        self.assertEqual(read_context(self.root, self.now)['news']['status'], 'unavailable')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.day = '2026-11-11'
        self.now = datetime(2026, 11, 11, 8, 40, tzinfo=ZoneInfo('Asia/Shanghai'))
        self.directory = self.root / 'data/private/automation/morning-briefs'
        self.directory.mkdir(parents=True)
        self.snapshot = {'as_of': '2026-11-11T08:30:00+08:00', 'quality_status': 'pass',
            'total_assets': '2000', 'cash': '1000', 'total_fund_value': '1000',
            'account_id': 'PRIVATE_ACCOUNT',
            'positions': [{'fund_code': '000001', 'fund_name': '测试基金', 'market_value': '600',
                           'latest_income': '3', 'income_date': '2026-11-10', 'shares': 'PRIVATE_SHARES'},
                          {'fund_code': '000002', 'fund_name': '测试海外基金', 'market_value': '400',
                           'latest_income': '-2', 'income_date': '2026-11-09'}]}
        self.summary = {'date': self.day, 'as_of': '2026-11-11T08:30:02+08:00',
            'kernel_version': 'fixture', 'warnings': [], 'instructions': [],
            'account': {'refresh_status': 'current', 'snapshot_as_of': self.snapshot['as_of'],
                        'fund_value_cny': 1000, 'snapshot_wallet_cash_cny': 1000, 'total_assets_cny': 2000,
                        'reserved_for_remaining_dca_cny': 900, 'discretionary_wallet_cny': 100,
                        'wallet_buffer_target_cny': 1200},
            'monthly_state': {'active_sat_positions_count': 2, 'max_concurrent_sat_positions': 3,
                              'sat_buys_used': 0, 'sat_buys_limit': 2},
            'stage2_eliminated_candidates': [{'fund_code': '000001', 'fund_name': '测试基金',
                                             'filter_reason': '资金不足，未占用新增名额'}]}
        self.report = self.directory.parent / f'kernel-6211-{self.day}.json'
        self.report.write_text(json.dumps(self.summary))
        for file, sql, args in [
            ('invest_agent.sqlite3', 'CREATE TABLE portfolio_snapshots(captured_at TEXT,payload_json TEXT)',
             ('INSERT INTO portfolio_snapshots VALUES(?,?)', (self.snapshot['as_of'], json.dumps(self.snapshot)))),
            ('kernel_6211_journal.sqlite3', 'CREATE TABLE daily_runs(operation_date TEXT,generated_at TEXT,payload_json TEXT)',
             ('INSERT INTO daily_runs VALUES(?,?,?)', (self.day, self.summary['as_of'], json.dumps(self.summary))))]:
            with sqlite3.connect(self.root / 'data/private' / file) as con:
                con.execute(sql)
                con.execute(*args)

    def body(self):
        return (self.day + '\n## 🌏 市场回顾\n### 🇨🇳 A股\n前一交易日回顾。'
                '\n### 🇺🇸 美股\n正常时段收盘；盘前盘后覆盖未核实。'
                '\n## 🧩 基金与系统运行\n关注基金数据更新情况。'
                '\n## 🧭 系统建议\n建议解释不新增指令。\n' + WORKBENCH)

    def test_three_part_card_omits_holdings_and_income_and_preserves_kernel_advice(self):
        context = prepare(self.root, self.now)
        self.assertEqual(context['status'], 'current')
        self.assertNotIn('PRIVATE_', json.dumps(context))
        card = build_message(self.body(), root=self.root, now=self.now)
        tables = [b for b in card['body']['elements'] if b['tag'] == 'table']
        self.assertEqual(tables, [])
        rendered = json.dumps(card, ensure_ascii=False)
        self.assertNotIn('总资产', rendered)
        self.assertNotIn('持有收益', rendered)
        self.assertNotIn('2000', rendered)
        self.assertNotIn('PRIVATE_', rendered)
        self.assertIn('有候选未通过买入条件', rendered)
        self.assertIn('当日内核、账户刷新与网页清单已通过一致性核验', rendered)
        headings = [b['columns'][0]['elements'][0]['content'] for b in card['body']['elements'] if b['tag'] == 'column_set']
        self.assertEqual(headings, ['**🌏 市场回顾**', '**🧩 基金与系统运行**', '**🧭 系统建议**'])
        self.assertEqual(sum(b['tag'] == 'hr' for b in card['body']['elements']), 2)

    def test_card_excludes_private_values_embedded_in_kernel_text(self):
        context = prepare(self.root, self.now)
        context['summary'].update(
            instructions=[{'action': 'redeem', 'fund_code': '000001', 'fund_name': '测试基金',
                           'recommended_amount_cny': 547.94, 'reason': '净浮盈 +9.6%'}],
            warnings=[{'code': 'wallet_below_dca_reserve', 'message': '活期宝可用余额 ¥371.32'},
                      {'code': 'other', 'message': '逐只收益 ¥38.75'}],
        )
        card = render_message(self.body(), current=context, events=context['events'], day=self.day)
        rendered = json.dumps(card, ensure_ascii=False)
        for private_value in ('547.94', '净浮盈', '371.32', '38.75', '逐只收益'):
            self.assertNotIn(private_value, rendered)
        self.assertIn('000001 测试基金：拟赎回', rendered)
        self.assertIn('定投资金预留不足', rendered)
        self.assertIn('内核有其他提醒', rendered)

    def test_old_layout_or_missing_us_session_is_rejected(self):
        prepare(self.root, self.now)
        for text in [self.day + '旧的持仓格式' + WORKBENCH, self.body().replace('### 🇺🇸 美股', '美股')]:
            with self.assertRaises(ValueError):
                build_message(text, root=self.root, now=self.now)

    def test_stale_failed_or_mismatched_core_never_displays_old_positions(self):
        for mutate in [lambda s: s['account'].update(refresh_status='failed'),
                       lambda s: s.update(as_of='2026-11-11T09:30:00+08:00'),
                       lambda s: s.update(instructions=[{'action': 'buy'}])]:
            s = deepcopy(self.summary)
            mutate(s)
            self.report.write_text(json.dumps(s))
            ctx = read_context(self.root, self.now)
            self.assertEqual(ctx['status'], 'unavailable')
            self.assertIsNone(ctx['snapshot'])
            self.assertNotIn('测试基金', system_text(ctx))

    def test_render_rechecks_evidence_before_send_and_preserves_old_delivery(self):
        prepare(self.root, self.now)
        self.report.write_text(self.report.read_text() + ' ')
        with self.assertRaises(ValueError):
            build_message(self.day + WORKBENCH, root=self.root, now=self.now)
        (self.directory / f'{self.day}.delivery.json').write_text('{"status":"unknown_or_failed"}')
        with self.assertRaises(ValueError):
            prepare(self.root, self.now)

    def test_events_require_timestamp_public_citation_and_actual_holding(self):
        ctx = read_context(self.root, self.now)
        event = {'source': '测试机构', 'url': 'https://example.org/release',
                 'published_at': '2026-11-10T12:00:00+08:00', 'kind': 'released',
                 'fact': '已发布的测试事实', 'fund_codes': ['000001']}
        evidence = {'date': self.day, 'retrieved_at': self.now.isoformat(),
                    'status': 'verified', 'items': [event]}
        path = self.directory / f'{self.day}.events.json'
        path.write_text(json.dumps(evidence))
        self.assertEqual(len(read_events(path, ctx, self.now)['items']), 1)
        macro = deepcopy(evidence)
        macro['items'][0].update(scope='macro', fund_codes=[])
        path.write_text(json.dumps(macro))
        self.assertEqual(read_events(path, ctx, self.now)['items'][0]['fund_codes'], [])
        for key, value in [('published_at', (self.now + timedelta(hours=1)).isoformat()),
                           ('fund_codes', ['999999']), ('url', 'https://secret@example.org'),
                           ('fact', 'x' * 301)]:
            bad = deepcopy(evidence)
            bad['items'][0][key] = value
            path.write_text(json.dumps(bad))
            with self.assertRaises(ValueError):
                read_events(path, ctx, self.now)

    def test_retired_nightly_sender_cannot_send_even_with_old_automation_prompt(self):
        import sys
        with patch.dict(sys.modules):
            sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
            try:
                from scripts import send_data_maintenance_digest as old
            finally:
                sys.path.pop(0)
        self.assertEqual(old.main(['--report', '/does/not/exist']), 2)
