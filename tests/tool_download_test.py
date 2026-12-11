"""Exercise release asset installation steps against loopback HTTP."""

import hashlib
import io
import os
import re
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
INSTALLERS = (
    ("security.yml", "gitleaks", "Gitleaks", "GITLEAKS", "bin/gitleaks"),
    ("security.yml", "osv-scanner", "OSV-Scanner", "OSV_SCANNER", "bin/osv-scanner"),
    ("security.yml", "trivy-fs", "Trivy", "TRIVY", "bin/trivy"),
    ("image-scan.yml", "image", "Trivy", "TRIVY", "bin/trivy"),
    ("self-test.yml", "actionlint", "actionlint", "ACTIONLINT", "actionlint"),
)
FIXTURE = b"#!/bin/sh\nexit 0\n"


def release_asset(program: str) -> bytes:
    if program == "osv-scanner":
        return FIXTURE
    contents = io.BytesIO()
    with tarfile.open(fileobj=contents, mode="w:gz") as archive:
        entry = tarfile.TarInfo(program)
        entry.mode = 0o755
        entry.size = len(FIXTURE)
        archive.addfile(entry, io.BytesIO(FIXTURE))
    return contents.getvalue()


class ToolDownloadTest(unittest.TestCase):
    def run_installer(self, installer, statuses, *, checksum_matches=True, stall_first=False):
        workflow, job, tool_name, env_prefix, binary = installer
        job_steps = yaml.safe_load((WORKFLOWS / workflow).read_text())["jobs"][job]["steps"]
        script = next(step["run"] for step in job_steps if step.get("name", "").startswith(f"Install {tool_name} "))
        artifact = release_asset(Path(binary).name)
        observed = []
        release_stall = threading.Event()

        class AssetHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                status = statuses[min(len(observed), len(statuses) - 1)]
                observed.append(status)
                if stall_first and len(observed) == 1:
                    release_stall.wait(10)
                    return
                body = artifact if status == 200 else b"fixture download error"
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), AssetHandler) as server, tempfile.TemporaryDirectory() as tmp:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/asset"
                script, count = re.subn(r'"https://github\.com/[^"\n]+/releases/download/[^"\n]+"', f'"{url}"', script)
                self.assertEqual(count, 1, script)
                if stall_first:
                    # Scale the real time limits down while preserving their ratio.
                    attempt = int(re.search(r"--max-time (\d+)", script)[1])
                    budget = int(re.search(r"--retry-max-time (\d+)", script)[1])
                    script = re.sub(r"--max-time \d+", "--max-time 2", script)
                    script = re.sub(r"--retry-max-time \d+", f"--retry-max-time {2 * budget // attempt}", script)
                root = Path(tmp)
                digest = hashlib.sha256(artifact if checksum_matches else b"other contents").hexdigest()
                env = {
                    "PATH": os.environ["PATH"],
                    "HOME": tmp,
                    "RUNNER_TEMP": tmp,
                    "GITHUB_PATH": str(root / "github_path"),
                    f"{env_prefix}_VERSION": "0.0.0",
                    f"{env_prefix}_SHA256": digest,
                }
                result = subprocess.run(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                    cwd=root, env=env, capture_output=True, text=True, timeout=20,
                )
                path = root / binary
                installed = path.is_file() and os.access(path, os.X_OK)
                published = (root / "github_path").exists()
                if installed:
                    self.assertEqual(path.read_bytes(), FIXTURE)
                return result, observed, installed, published
            finally:
                release_stall.set()
                server.shutdown()
                thread.join()

    def test_transient_http_error_retries_across_installers(self):
        for installer in INSTALLERS:
            with self.subTest(workflow=installer[0], job=installer[1]):
                result, seen, installed, _ = self.run_installer(installer, [500, 200])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(seen, [500, 200])
                self.assertTrue(installed)

    def test_permanent_http_error_fails_without_installing(self):
        result, seen, installed, published = self.run_installer(INSTALLERS[0], [404])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(seen, [404])
        self.assertFalse(installed)
        self.assertFalse(published)

    def test_persistent_transient_error_stops_after_three_retries(self):
        result, seen, installed, published = self.run_installer(INSTALLERS[0], [503])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(seen, [503] * 4)
        self.assertFalse(installed)
        self.assertFalse(published)

    def test_timed_out_attempt_can_retry(self):
        result, seen, installed, published = self.run_installer(INSTALLERS[0], [200, 200], stall_first=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seen, [200, 200])
        self.assertTrue(installed)
        self.assertTrue(published)

    def test_checksum_mismatch_never_installs_the_asset_after_retry(self):
        result, seen, installed, published = self.run_installer(INSTALLERS[0], [500, 200], checksum_matches=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(seen, [500, 200])
        self.assertIn("FAILED", result.stdout)
        self.assertFalse(installed)
        self.assertFalse(published)


if __name__ == "__main__":
    unittest.main()
