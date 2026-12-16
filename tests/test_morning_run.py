from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from invest_agent.automation import morning as m
from invest_agent.automation import market_commentary as api

NOW = datetime.fromisoformat("2026-12-14T08:00:00+08:00")


class MorningRun(unittest.TestCase):
    def test_breadth_status_requires_matching_close_date(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            db = root / 'data/private/invest_agent.sqlite3'
            db.parent.mkdir(parents=True)
            with m.sqlite3.connect(db) as conn:
                conn.executescript("""
                    CREATE TABLE market_data_batches (batch_id TEXT, quality_status TEXT);
                    CREATE TABLE market_numeric_observations
                        (batch_id TEXT, series_id TEXT, observation_date TEXT, first_seen_at TEXT);
                    INSERT INTO market_data_batches VALUES ('test', 'pass');
                    INSERT INTO market_numeric_observations VALUES
                        ('test', 'index_quote:sse:000001:close', '2026-12-11', '2026-12-11T18:00:00+08:00'),
                        ('test', 'breadth:china:all_a:guchacha:advancers', '2026-12-10', '2026-12-10T18:00:00+08:00');
                """)
                self.assertIn('缺少', m.breadth_status(root, NOW))
                conn.execute("UPDATE market_numeric_observations SET observation_date='2026-12-11' "
                             "WHERE series_id LIKE 'breadth:%'")
            self.assertIn('2026-12-11）已归档', m.breadth_status(root, NOW))

    def test_freshness(self):
        rows = [dict(fund_code='1', collection_status='published', freshness='fresh', latest_nav_after='2026-12-10')]
        funds = [dict(code='1', nav_date='2026-12-10', registry_type='QDII', name='test')]
        report = dict(run_at=NOW.isoformat(), jobs=[
            dict(job_id='market_daily_series', status='complete'),
            dict(job_id='fund_data_daily', status='complete', results=[dict(result=dict(results=rows))])])
        self.assertTrue(m.fresh(report, funds, NOW.date()))
        funds[0]['registry_type'] = 'domestic'
        self.assertFalse(m.fresh(report, funds, NOW.date()))
        funds[0]['nav_date'] = rows[0]['latest_nav_after'] = '2026-12-11'
        self.assertTrue(m.fresh(report, funds, NOW.date()))
        report['jobs'][0]['status'] = 'failed'
        self.assertFalse(m.fresh(report, funds, NOW.date()))

    def test_previous_attempt(self):
        with TemporaryDirectory() as t, patch.object(m, 'execute') as execute:
            root = Path(t)
            m.save(root/'data/private/automation/morning-briefs/2026-12-14.delivery.json', {'status':'attempting'})
            self.assertEqual(m.run(root, NOW, True), 0)
            execute.assert_not_called()

    def test_failed_collection_still_refreshes_then_blocks(self):
        with TemporaryDirectory() as t, patch.object(m, 'execute', return_value=1) as execute, patch.object(m,'send') as send:
            root = Path(t)
            self.assertEqual(m.run(root, NOW, True), 2)
            self.assertIn('--block-stale-data', execute.call_args.args[0])
            send.assert_not_called()
            jobs = m.Dashboard(root).maintenance()['history'][0]['jobs']
            self.assertTrue(any(j['id']=='brief_delivery' and j['status']=='blocked' for j in jobs))

    def test_no_secret_fallback_and_validation_before_send(self):
        ctx = dict(status='current', sources=dict(generated_at=NOW.isoformat()),
                   snapshot={'positions': [{'fund_name': '测试半导体基金'}]})
        with (TemporaryDirectory() as t, patch.object(m,'clock',return_value=NOW),
              patch.object(m,'execute',return_value=0), patch.object(m,'read_context',return_value=ctx),
              patch.object(m,'prepare',return_value=ctx), patch.object(m,'explain_brief',side_effect=FileNotFoundError),
              patch.object(m,'send',return_value=0) as send):
            root = Path(t)
            base = root/'data/private/automation'
            m.save(base/'kernel-6211-2026-12-14.json',dict(as_of=NOW.isoformat(),instructions=[]))
            m.save(base/'morning-briefs/2026-12-14.news.json', dict(date='2026-12-14', retrieved_at=NOW.isoformat(),
                jin10=dict(items=[dict(category='a_share', published_at='2026-12-11T15:08:00+08:00',
                    url='https://flash.jin10.com/detail/123', kind='released', summary='半导体指数上涨。')])))
            self.assertEqual(m.run(root,NOW,True),2)
            self.assertEqual([c.kwargs.get('dry_run',False) for c in send.call_args_list],[True,False])
            self.assertIn('暂停生成', (base/'morning-briefs/2026-12-14.md').read_text())
            self.assertIn('no_key',next(base.glob('morning-run*')).read_text())

    def test_brief_inputs_allowlist_model_fields(self):
        ctx = dict(status='current', snapshot={'positions': [
            {'fund_code': '016665', 'fund_name': '私有名称半导体',
             'market_value': 12345, 'shares': 98765}]}, summary={
            'instructions': [{'fund_code': '016665', 'fund_name': '私有名称半导体',
                              'action': 'redeem', 'recommended_amount_cny': 12345,
                              'rule_id': 'rule2_satellite_unharvested_30d_ma20_breakdown_stop',
                              'reason': '私有流水'}],
            'held_satellite_tracking': [{'fund_code': '016665', 'signal_nav_date': '2026-12-11'}],
        })
        payload, local_codes = api.brief_inputs(ctx, {'a_share': '半导体指数上涨。'})
        serialized = m.json.dumps(payload, ensure_ascii=False)
        for sensitive in ('016665', '私有', '12345', '98765'):
            self.assertNotIn(sensitive, serialized)
        self.assertEqual(payload['actions']['action_1']['signal_date'], '2026-12-11')
        self.assertEqual(payload['theme_news']['a_share']['themes'], ['半导体'])
        self.assertEqual(local_codes, {'action_1': '016665'})

    def test_model_rejects_actions(self):
        with TemporaryDirectory() as t, patch.object(api.http.client,'HTTPSConnection') as connection:
            path = Path(t)/'key'
            path.write_text('fixture')
            path.chmod(0o600)
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = m.json.dumps({'choices':[{'message':{'content':
                m.json.dumps({'a_share':'建议加仓科技板块'})}}]})
            with self.assertRaises(ValueError):
                api.explain({'a_share':'test'},path)
            response.read.return_value = m.json.dumps({'choices':[{'message':{'content':
                m.json.dumps({'a_share':'A 股科技板块表现分化。'})}}]})
            self.assertEqual(api.explain({'a_share':'test'},path),
                             {'a_share':'内地股市科技板块表现分化。'})
