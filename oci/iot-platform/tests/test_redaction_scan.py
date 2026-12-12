#!/usr/bin/env python3
"""Exercise the real scanner against isolated synthetic package trees."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCANNER = Path(__file__).with_name("redaction_scan.sh")
CLEAN_MESSAGE = "No obvious secret or internal-provenance patterns found."
CANARY = "synthetic-value"
ADJACENT = "synthetic-neighbor"


class RedactionScanTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="iot-scanner-test-")
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.package = self.root / "package"
        (self.package / "tests").mkdir(parents=True)
        self.script = self.package / "tests" / SCANNER.name
        shutil.copyfile(SCANNER, self.script)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        # Needed for script-root discovery even when testing a missing rg.
        (self.bin / "dirname").symlink_to(shutil.which("dirname"))

    def run_scan(self, path=None):
        return subprocess.run(
            ["/bin/bash", str(self.script)], cwd=self.root,
            env={"PATH": path if path is not None else os.environ["PATH"],
                 "LC_ALL": "C"},
            capture_output=True, text=True, timeout=10,
        )

    def write_match(self, prefix=""):
        # Assemble a synthetic marker so this test's source remains scannable.
        marker = "IAM_" + "PASSWORD=" + CANARY
        (self.package / "example.md").write_text(prefix + marker + " " + ADJACENT + "\n", encoding="utf-8")

    def test_clean_input(self):
        (self.package / "example.md").write_text("Public example.\n", encoding="utf-8")
        result = self.run_scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CLEAN_MESSAGE, result.stdout)

    def test_matching_content(self):
        self.write_match()
        result = self.run_scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("example.md", result.stdout)
        for stream in (result.stdout, result.stderr):
            self.assertNotIn(CANARY, stream)
            self.assertNotIn(ADJACENT, stream)
        self.assertNotIn(CLEAN_MESSAGE, result.stdout)

    def test_filename_mention_does_not_hide_matching_content(self):
        self.write_match("tests/redaction_scan.sh ")
        result = self.run_scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("example.md", result.stdout)
        self.assertNotIn(CLEAN_MESSAGE, result.stdout)

    def test_only_scanner_path_is_excluded(self):
        result = self.run_scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CLEAN_MESSAGE, result.stdout)
        # A file with the same basename elsewhere is still scanned.
        shutil.copyfile(self.script, self.package / SCANNER.name)
        result = self.run_scan()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn(CLEAN_MESSAGE, result.stdout)

    def test_missing_search_tool_fails(self):
        result = self.run_scan(str(self.bin))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn(CLEAN_MESSAGE, result.stdout)
        self.assertIn("rg", result.stderr)

    def test_search_error_with_and_without_partial_output(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                mock = self.bin / "rg"
                mock.write_text(
                    "#!/bin/sh\n" +
                    ("echo 'partial scan output'\n" if partial else "") +
                    "echo 'synthetic read failure' >&2\nexit 2\n",
                    encoding="utf-8",
                )
                mock.chmod(0o700)
                result = self.run_scan(str(self.bin))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("partial scan output", result.stdout + result.stderr)
                self.assertNotIn(CLEAN_MESSAGE, result.stdout)
                self.assertIn("failed", result.stderr.lower())


if __name__ == "__main__":
    unittest.main()
