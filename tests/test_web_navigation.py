from pathlib import Path
import shutil
import subprocess
import unittest


class WebNavigationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for JavaScript navigation checks')
    def test_legacy_links_and_workspace_sections_keep_their_functions(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(['node', str(root/'tests/web_navigation.cjs'), str(root)],
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
