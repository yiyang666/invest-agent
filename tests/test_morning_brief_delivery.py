import importlib.util
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import tempfile
import unittest
from unittest.mock import Mock, patch
import subprocess

spec = importlib.util.spec_from_file_location('morning_brief', Path(__file__).resolve().parents[1] / 'scripts/send_morning_brief.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class DeliveryTests(unittest.TestCase):
    def setUp(self):
        # Delivery tests isolate the transport; evidence/card integration is tested separately.
        stub = patch.object(m, 'build_message', return_value={'schema': '2.0', 'body': {}})
        stub.start()
        self.addCleanup(stub.stop)

    def test_link_validation(self):
        with self.assertRaises(ValueError):
            m.validate('2026-11-03 ' + 'x' * 80 + 'http://127.0.0.1:8765', '2026-11-03')

    def test_success_and_timeout_both_prevent_duplicate(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
                report = directory / f'{day}.md'
                report.write_text(day + '\n' + m.WORKBENCH + '\n' + '今日系统建议：无主动申赎。' * 6)
                runner = Mock(side_effect=subprocess.TimeoutExpired('lark-cli', 90)) if timeout else Mock(return_value=subprocess.CompletedProcess([], 0, '{"ok":true}', ''))
                self.assertEqual(m.send(report, directory=directory, runner=runner), 1 if timeout else 0)
                self.assertEqual(m.send(report, directory=directory, runner=runner), 2)
                self.assertEqual(runner.call_count, 1)
                self.assertIn('--content', runner.call_args.args[0])
                self.assertIn('interactive', runner.call_args.args[0])

    def test_dry_run_no_send_or_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
            report = directory / f'{day}.md'
            report.write_text(day + '\n' + m.WORKBENCH + '正文' * 30)
            runner = Mock()
            self.assertEqual(m.send(report, directory=directory, runner=runner, dry_run=True), 0)
            runner.assert_not_called()
            self.assertFalse(list(directory.glob('*.json')))
            with self.assertRaises(ValueError):
                m.send(directory / '2000-01-01.md', directory=directory, runner=runner)
