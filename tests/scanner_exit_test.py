"""Verify how the OSV workflow handles scanner and checkout errors."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "security.yml"


class OsvExitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["osv-scanner"]
        cls.script = next(step["run"] for step in job["steps"] if step.get("name") == "Scan")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        tool = self.root / "osv-scanner"
        tool.write_text("#!/bin/sh\ncase \" $* \" in\n"
                        "  *' --format sarif '*) exit \"$SCAN_EXIT\" ;;\n"
                        "  *' --format table '*) exit \"$TABLE_EXIT\" ;;\n"
                        "  *) exit 93 ;;\nesac\n")
        tool.chmod(0o755)

    def run_scan(self, scan_exit, *, table_exit=0):
        env = {**os.environ, "PATH": f"{self.root}{os.pathsep}{os.environ['PATH']}",
               "RUNNER_TEMP": str(self.root), "SCAN_EXIT": str(scan_exit), "TABLE_EXIT": str(table_exit)}
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", self.script],
                              cwd=self.repo, env=env, capture_output=True, text=True)

    def test_propagates_scanner_exit_status(self):
        for code in (0, 1, 2):
            with self.subTest(code=code):
                self.assertEqual(self.run_scan(code, table_exit=2).returncode, code)

    def test_no_packages_passes_in_an_empty_checkout(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        result = self.run_scan(128)
        self.assertEqual(result.returncode, 0)
        self.assertIn("nothing to scan", result.stdout)

    def test_no_packages_fails_when_a_manifest_is_tracked(self):
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        file = self.repo / "package-lock.json"
        file.write_text("{}\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "--", file.name], check=True)
        result = self.run_scan(128)
        self.assertEqual(result.returncode, 1)
        self.assertIn(file.name, result.stdout)

    def test_no_packages_fails_when_git_cannot_read_the_checkout(self):
        result = self.run_scan(128)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("nothing to scan", result.stdout)


if __name__ == "__main__":
    unittest.main()
