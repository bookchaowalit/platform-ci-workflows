"""Run security.yml's Trivy "Scan filesystem" step script with a stub trivy, to prove that the
checkout's trivy.yaml is never read and that a pull request's own .trivyignore(.yaml) cannot
suppress its findings (the base commit's file is used instead).

Usage: python tests/trivy_scan_test.py   (needs PyYAML and bash)
"""

import os
import pathlib
import subprocess
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "security.yml"

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$TRIVY_ARGS_LOG"
printf -- '--\\n' >> "$TRIVY_ARGS_LOG"
"""


def job():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["trivy-fs"]


def scan_script() -> str:
    found = next(s for s in job()["steps"] if s.get("name") == "Scan filesystem")
    assert "${{" not in found["run"], "expression inside run:"
    assert set(found["env"]) == {"TRIVY_CACHE_DIR", "SEVERITY", "SCANNERS", "EVENT"}, "env keys changed"
    return found["run"]


def run(event: str, files: dict[str, str]) -> list[list[str]]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        work, temp, bin_dir = tmp / "work", tmp / "runner-temp", tmp / "bin"
        for d in (work, temp, bin_dir):
            d.mkdir()
        for rel, text in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        stub = bin_dir / "trivy"
        stub.write_text(STUB)
        stub.chmod(0o755)
        log = tmp / "args.log"
        env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(temp),
            "TRIVY_CACHE_DIR": str(temp / "trivy-cache"),
            "SEVERITY": "HIGH,CRITICAL",
            "SCANNERS": "vuln,misconfig",
            "EVENT": event,
            "TRIVY_ARGS_LOG": str(log),
        }
        subprocess.run(["bash", "-eo", "pipefail", "-c", scan_script()], cwd=work, env=env, check=True,
                       capture_output=True, text=True)
        runs, current = [], []
        for line in log.read_text().splitlines():
            if line == "--":
                runs.append(current)
                current = []
            else:
                current.append(line)
        # Normalise RUNNER_TEMP so assertions do not depend on the temp path.
        return [[a.replace(str(temp), "$RUNNER_TEMP") for a in r] for r in runs]


def opt(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def main() -> None:
    hostile = {"trivy.yaml": "misconfiguration:\n  checks: [./evil]\n", ".trivyignore": "CVE-PR-OWN\n",
               ".trivyignore.yaml": "vulnerabilities:\n  - id: CVE-PR-OWN\n"}

    # Pull request: the PR's own ignore files and trivy.yaml are not used.
    runs = run("pull_request", {**hostile, ".trivy-base/.trivyignore": "CVE-BASE\n"})
    assert len(runs) == 2, runs
    for args in runs:
        assert opt(args, "--config") == "$RUNNER_TEMP/trivy-config.yaml", args
        assert opt(args, "--ignorefile") == ".trivy-base/.trivyignore", args
        assert ".trivy-base" in args, args
        assert args[args.index("--ignorefile") + 2] == ".", args

    # Pull request whose base has no ignore file: an empty one, never ./.trivyignore.
    for args in run("pull_request_target", hostile):
        assert opt(args, "--ignorefile") == "$RUNNER_TEMP/trivyignore-none", args

    # Base .trivyignore.yaml wins over base .trivyignore, as the checkout's did before.
    for args in run("pull_request", {".trivy-base/.trivyignore": "A\n", ".trivy-base/.trivyignore.yaml": "x: 1\n"}):
        assert opt(args, "--ignorefile") == ".trivy-base/.trivyignore.yaml", args

    # Push / schedule: the checkout's own files (unchanged behaviour), still never its trivy.yaml.
    for args in run("push", hostile):
        assert opt(args, "--ignorefile") == "./.trivyignore.yaml", args
        assert opt(args, "--config") == "$RUNNER_TEMP/trivy-config.yaml", args
    for args in run("schedule", {".trivyignore": "A\n"}):
        assert opt(args, "--ignorefile") == "./.trivyignore", args

    # The base checkout step exists, is PR-only, sparse and credential-free.
    step = next(s for s in job()["steps"] if s.get("name") == "Checkout base ignore files")
    assert "pull_request" in step["if"], step
    assert step["with"]["ref"] == "${{ github.event.pull_request.base.sha }}", step
    assert step["with"]["path"] == ".trivy-base", step
    assert step["with"]["persist-credentials"] is False, step
    assert step["with"]["sparse-checkout-cone-mode"] is False, step
    print("trivy scan step: ok")


if __name__ == "__main__":
    main()
