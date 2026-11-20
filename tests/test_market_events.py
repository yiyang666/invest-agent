from datetime import datetime
import errno
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock
import requests

from invest_agent.market_events import EventStore, TZ, collect_market_recap, collect_morning, failure_details
from invest_agent.market_data.mcp_client import RawToolResponse
from invest_agent.market_data.jin10 import Jin10McpClient

NOW = datetime(2026, 11, 17, 8, 40, tzinfo=TZ)


def response(tool, data):
    payload = json.dumps({'result': {'structuredContent': {'status': 200, 'data': data}}}).encode()
    return RawToolResponse(tool, {}, NOW, payload, 'application/json')


def fixture_client():
    def call(tool, args):
        if tool == 'get_news':
            return response(tool, {'id': '42', 'time': '2026-11-17T07:02:00+08:00',
                'url': 'https://xnews.jin10.com/details/42',
                'content': 'Intro not archived.市场盘点\nA股及美股市场事实。\n国际要闻FULL_ARTICLE_NOT_KEEP'})
        keyword = args['keyword']
        rows = {
            'A股收评': [{'time': '2026-11-16T15:05:00+08:00', 'content': 'A股收评：收盘事实。',
                         'url': 'https://flash.jin10.com/detail/1'}],
            '美股收盘': [{'time': '2026-11-17T05:01:00+08:00', 'content': '美股收盘：正常交易时段收盘事实。',
                         'url': 'https://flash.jin10.com/detail/2'}],
            '全球财经早餐': [{'id': '42', 'time': '2026-11-17T07:02:00+08:00', 'title': '全球财经早餐',
                              'introduction': 'Global market summary', 'url': 'https://xnews.jin10.com/details/42'}],
        }[keyword]
        rows += [{'time': '2026-11-17T10:30:00+08:00', 'content': keyword + ' FUTURE_CORPUS',
                  'url': 'https://flash.jin10.com/detail/future'},
                 {'time': 'not-a-date', 'content': 'BAD_CORPUS', 'url': 'https://evil.test'}]
        return response(tool, {'items': rows})
    client = Mock()
    client.call_tool.side_effect = call
    return client


class MarketEventTests(unittest.TestCase):
    def test_local_store_token_is_used_only_in_transport_headers(self):
        client = Jin10McpClient(token='fixture-secret')
        self.assertEqual(client._headers()['Authorization'], 'Bearer fixture-secret')
        self.assertNotIn('fixture-secret', client.endpoint)

    def test_three_selected_sources_no_corpus_no_future_no_article_full_text(self):
        with tempfile.TemporaryDirectory() as d:
            store = EventStore(Path(d)); client = fixture_client()
            result = collect_market_recap(Path(d), NOW, store, client)
            self.assertEqual(result['status'], 'available')
            self.assertEqual(len(result['items']), 3)
            self.assertEqual(client.call_tool.call_count, 4)
            self.assertEqual([c.args[1].get('keyword') for c in client.call_tool.call_args_list[:3]],
                             ['A股收评', '美股收盘', '全球财经早餐'])
            self.assertEqual(result['sections']['a_share']['source_date'], '2026-11-16')
            self.assertEqual(result['sections']['us_regular']['source_date'], '2026-11-16')
            self.assertIn('不保证', result['coverage']['us_extended'])
            for path in (store.directory / 'raw').rglob('*'):
                if path.is_file():
                    self.assertNotIn(b'CORPUS', path.read_bytes())
                    self.assertNotIn(b'FULL_ARTICLE_NOT_KEEP', path.read_bytes())
            self.assertIn('市场盘点', result['items'][2]['summary'])

    def test_proxy_permission_failure_is_specific_not_misreported_as_schema(self):
        error = requests.exceptions.ProxyError(PermissionError(errno.EPERM, 'private-proxy-secret'))
        details = failure_details(error, stage='a_share')
        self.assertEqual(details['error_code'], 'network_permission_denied')
        self.assertNotIn('secret', json.dumps(details))
        client = Mock(); client.call_tool.side_effect = error
        with tempfile.TemporaryDirectory() as d:
            result = collect_market_recap(Path(d), NOW, EventStore(Path(d)), client)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(client.call_tool.call_count, 1)
        self.assertEqual(result['attempts'][0]['error_code'], 'network_permission_denied')

    def test_http_failure_and_timeout_are_distinct(self):
        error = requests.HTTPError('do not serialize credentials', response=Mock(status_code=401))
        self.assertEqual(failure_details(error, stage='query')['error_code'], 'authentication_rejected')
        self.assertEqual(failure_details(requests.Timeout(), stage='query')['error_code'], 'timeout')
        self.assertEqual(failure_details(ValueError(), stage='decode')['error_code'], 'response_schema_error')

    def test_delivery_evidence_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            ledger = root / f'data/private/automation/morning-briefs/{NOW.date()}.delivery.json'
            ledger.parent.mkdir(parents=True); ledger.write_text('{}')
            with self.assertRaises(ValueError): collect_morning(root, NOW)

    def test_store_preserves_revisions_and_deduplicates_replay(self):
        with tempfile.TemporaryDirectory() as d:
            store = EventStore(Path(d))
            for event in [{'fact': 'a'}, {'fact': 'a'}, {'fact': 'b'}]:
                store.publish('fixture', 'event1', event, NOW)
            with sqlite3.connect(store.path) as db:
                self.assertEqual(db.execute('select count(*) from events').fetchone()[0], 2)


if __name__ == '__main__': unittest.main()
