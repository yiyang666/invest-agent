import json
from pathlib import Path
import plistlib
import tempfile
import unittest

from invest_agent.web.read_model import Dashboard


class MaintenanceHistoryTests(unittest.TestCase):
    def test_groups_individual_jobs_by_actual_date_with_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = root / 'data/private/automation'
            reports.mkdir(parents=True)
            (reports / 'data-maintenance-20261214.json').write_text(json.dumps({
                'run_at': '2026-12-13T23:59:00+08:00',
                'jobs': [
                    {'job_id': 'fund_data_daily', 'status': 'complete',
                     'started_at': '2026-12-14T00:01:00+08:00',
                     'completed_at': '2026-12-14T00:02:00+08:00'},
                    {'job_id': 'portfolio_daily', 'status': 'failed'},
                ],
            }))
            history = Dashboard(root).maintenance()['history']
            self.assertEqual([day['date'] for day in history], ['2026-12-14', '2026-12-13'])
            self.assertEqual(history[0]['jobs'][0]['time_source'], 'job')
            self.assertEqual(history[0]['run_at'], '2026-12-14T00:01:00+08:00')
            self.assertEqual((history[0]['completed_job_count'], history[0]['due_job_count'], history[0]['status']),
                             (1, 1, 'normal'))
            self.assertEqual((history[1]['completed_job_count'], history[1]['due_job_count'], history[1]['status']),
                             (0, 1, 'abnormal'))
            legacy = history[1]['jobs'][0]
            self.assertEqual(legacy['status'], 'failed')
            self.assertEqual(legacy['time_source'], 'legacy_report')
            self.assertIsNone(legacy['completed_at'])

    def test_single_weekday_trigger_matches_morning_due_time(self):
        root = Path(__file__).resolve().parents[1]
        with (root / 'config/launchd/com.example.invest-agent.data-maintenance.plist.example').open('rb') as handle:
            config = plistlib.load(handle)
        self.assertEqual(config['StartCalendarInterval'], [
            {'Weekday': day, 'Hour': 8, 'Minute': 0} for day in range(1, 6)
        ])
        self.assertFalse(config['RunAtLoad'])
