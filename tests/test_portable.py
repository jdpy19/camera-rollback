"""Check the distributable in isolation from the source tree."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.build import build


class PortableTests(unittest.TestCase):
    def test_returns_failure_on_incomplete_export(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = root / "photos.pyz"
            build(app)
            (root / "export.jsonl").write_text('{"version": 1, "expected": 2}\n')
            result = subprocess.run(
                [sys.executable, "-I", str(app), "verify", str(root)],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("Incomplete report", result.stderr)
