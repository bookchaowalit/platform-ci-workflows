#!/usr/bin/env python3
"""security.yml, design-floor.yml: a report that cannot be stored is a warning; a failed check still fails the job."""

import unittest
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "security.yml"
MAY_FAIL = {
    "gitleaks": ["Upload report"],
    "semgrep": ["Upload report"],
    "osv-scanner": ["Upload report"],
    "trivy-fs": ["Upload report", "Save vulnerability DB"],
}


class SecurityUploadTest(unittest.TestCase):
    def test_only_storing_may_fail(self) -> None:
        jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(set(jobs), set(MAY_FAIL))
        for name, job in jobs.items():
            self.assertNotIn("continue-on-error", job, name)
            # Any value counts, an expression too: only these steps may carry the key at all.
            tolerant = [step.get("name") for step in job["steps"] if "continue-on-error" in step]
            self.assertEqual(tolerant, MAY_FAIL[name], name)
            for step in job["steps"]:
                if step.get("name") in MAY_FAIL[name]:
                    self.assertIs(step["continue-on-error"], True, name)
                    self.assertRegex(step["uses"], r"^actions/(upload-artifact|cache/save)@", name)

    def test_design_floor_only_storing_may_fail(self) -> None:
        jobs = yaml.safe_load(WORKFLOW.with_name("design-floor.yml").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(set(jobs), {"floor"})
        self.assertNotIn("continue-on-error", jobs["floor"])
        tolerant = [step for step in jobs["floor"]["steps"] if "continue-on-error" in step]
        self.assertEqual([step["name"] for step in tolerant], ["Upload report and screenshots"])
        self.assertIs(tolerant[0]["continue-on-error"], True)
        self.assertRegex(tolerant[0]["uses"], r"^actions/upload-artifact@")

    def test_image_scan_only_storing_may_fail(self) -> None:
        jobs = yaml.safe_load(WORKFLOW.with_name("image-scan.yml").read_text(encoding="utf-8"))["jobs"]
        tolerant = [s.get("name") for job in jobs.values() for s in job["steps"] if "continue-on-error" in s]
        self.assertEqual(tolerant, ["Upload report"])

    def test_private_reports_are_kept_for_less_time(self) -> None:
        for file, days in {"security.yml": 3, "image-scan.yml": 3, "design-floor.yml": 7}.items():
            jobs = yaml.safe_load(WORKFLOW.with_name(file).read_text(encoding="utf-8"))["jobs"]
            uploads = [
                step
                for job in jobs.values()
                for step in job["steps"]
                if step.get("uses", "").startswith("actions/upload-artifact@")
            ]
            self.assertTrue(uploads, file)
            for step in uploads:
                self.assertEqual(
                    step["with"]["retention-days"],
                    f"${{{{ github.event.repository.private && {days} || 14 }}}}",
                    file,
                )


if __name__ == "__main__":
    unittest.main()
