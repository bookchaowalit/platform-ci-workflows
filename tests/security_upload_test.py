#!/usr/bin/env python3
"""security.yml: a report that cannot be stored is a warning; a scan that fails still fails the job."""

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "security.yml"
JOBS = ("gitleaks", "semgrep", "osv-scanner", "trivy-fs")


def steps(job: str) -> dict[str, str]:
    text = WORKFLOW.read_text(encoding="utf-8")
    body = re.search(rf"^  {re.escape(job)}:\n(.*?)(?=^  \S|\Z)", text, re.S | re.M).group(1)
    assert "\n    continue-on-error" not in body, f"{job}: the whole job must not be allowed to fail"
    return {part.split("\n", 1)[0]: part for part in re.split(r"^      - name: ", body, flags=re.M)[1:]}


class SecurityUploadTest(unittest.TestCase):
    def test_only_storing_may_fail(self) -> None:
        for job in JOBS:
            allowed = {name for name, step in steps(job).items() if re.search(r"^        continue-on-error: true", step, re.M)}
            self.assertEqual(allowed - {"Save vulnerability DB"}, {"Upload report"}, job)

    def test_every_job_has_a_scan_step(self) -> None:
        for job in JOBS:
            self.assertTrue([name for name in steps(job) if name.startswith("Scan")], job)


if __name__ == "__main__":
    unittest.main()
