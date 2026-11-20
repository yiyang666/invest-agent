from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_6211_daily_kernel as runner


class Morning6211Tests(unittest.TestCase):
    def test_capture_is_fixed_readonly_job_and_failure_is_not_retried(self):
        for returncode in (0, 2):
            with self.subTest(returncode=returncode), patch.object(
                runner.subprocess, 'run', return_value=subprocess.CompletedProcess([], returncode),
            ) as run:
                error = runner.refresh_morning_account(Path('/fixture'))
            self.assertEqual(run.call_count, 1)
            self.assertIn('--preserve-schedule', run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-2:], ['portfolio_daily', '--preserve-schedule'])
            self.assertEqual(error is None, returncode == 0)

    def test_refresh_precedes_calculation_and_failure_is_passed_to_kernel(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            events = []
            summary = {'date': '2026-11-02', 'instructions': [], 'markdown_brief': 'blocked'}
            def refresh(_root):
                events.append('refresh')
                return 'fixture refresh failed'
            def evaluate(*_args, **kwargs):
                events.append('evaluate')
                self.assertTrue(kwargs['require_current_account_snapshot'])
                self.assertEqual(kwargs['account_refresh_error'], 'fixture refresh failed')
                return summary
            with (
                patch.object(runner, 'ROOT', root),
                patch.object(runner, 'refresh_morning_account', side_effect=refresh),
                patch.object(runner, 'evaluate_daily_kernel_6211', side_effect=evaluate),
                patch('invest_agent.web.checklist_6211_service.Kernel6211Journal'),
                patch.object(runner.sys, 'argv', ['run_6211_daily_kernel.py', '--json']),
                redirect_stdout(StringIO()),
            ):
                runner.main()
            self.assertEqual(events, ['refresh', 'evaluate'])
            self.assertEqual(json.loads((root/'data/private/automation/kernel-6211-2026-11-02.json').read_text()), summary)
