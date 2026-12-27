"""Run the Python install and coverage/test steps against crafted inputs,
including failure paths the reusable-workflow self-test cannot show.

Usage: python tests/gates_test.py   (needs PyYAML, node, uv, and coverage.py)
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


# Env names each tested step must receive from its `env:` block; the harness sets exactly these.
STEP_ENV = {
    ("ci-node.yml", "Coverage gate"): {"THRESHOLD"},
    ("ci-node.yml", "Format"): {"CMD", "LINT", "PM"},
    ("ci-node.yml", "Test"): {"CMD", "PM", "REQUIRE_TESTS", "THRESHOLD"},
    ("ci-python.yml", "Coverage gate"): {"THRESHOLD"},
    ("ci-python.yml", "Install dependencies"): {"CMD"},
    ("ci-python.yml", "Test"): {"CMD", "THRESHOLD"},
}


def step(workflow: str, name: str) -> str:
    doc = yaml.safe_load((WORKFLOWS / workflow).read_text())
    job = next(iter(doc["jobs"].values()))
    found = next(s for s in job["steps"] if s.get("name") == name)
    # The harness cannot evaluate expressions: every input must reach the script through env.
    assert "${{" not in found["run"], f"{workflow} {name}: expression inside run:"
    assert set(found.get("env", {})) == STEP_ENV[(workflow, name)], f"{workflow} {name}: env keys changed"
    assert job["defaults"]["run"]["shell"] == "bash", f"{workflow}: default shell changed"
    if name == "Test":
        assert found.get("if") == "inputs.test-command != '' || inputs.coverage-threshold != ''", (
            f"{workflow}: run the Test step whenever coverage is requested, including with an empty test command"
        )
    return found["run"]


def run(script: str, cwd: pathlib.Path, **env: str) -> subprocess.CompletedProcess:
    summary = cwd / "summary.md"
    full_env = {**os.environ, "GITHUB_STEP_SUMMARY": str(summary), **env}
    # `shell: bash` on GitHub runs `bash --noprofile --norc -eo pipefail {0}`.
    cmd = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script]
    return subprocess.run(cmd, cwd=cwd, env=full_env, capture_output=True, text=True)


FAILURES: list[str] = []


def check(label: str, result: subprocess.CompletedProcess, ok: bool, expect: str = "", forbid: str = "") -> None:
    out = result.stdout + result.stderr
    passed = (result.returncode == 0) == ok and expect in out and not (forbid and forbid in out)
    print(f"{'PASS' if passed else 'FAIL'}  {label}")
    if not passed:
        FAILURES.append(label)
        print(f"      rc={result.returncode}, expected {'0' if ok else 'non-zero'} and {expect!r}\n{out}")


def node_summary(d: pathlib.Path, pct: float, total: int = 10_000, *, covered: int | None = None) -> None:
    (d / "coverage").mkdir(exist_ok=True)
    metric = {"total": total, "covered": round(total * pct / 100) if covered is None else covered, "pct": pct}
    data = {"total": {k: metric for k in ("lines", "statements", "functions", "branches")}}
    (d / "coverage" / "coverage-summary.json").write_text(json.dumps(data))


def node_cases(tmp: pathlib.Path) -> None:
    gate = step("ci-node.yml", "Coverage gate")
    test = step("ci-node.yml", "Test")

    def case(name: str) -> pathlib.Path:
        d = tmp / f"node-{name}"
        d.mkdir()
        (d / "package.json").write_text('{"name": "x"}')
        return d

    d = case("pass"); node_summary(d, 85.0)
    check("node gate: 85% vs 80 passes", run(gate, d, THRESHOLD="80"), True, "meets the 80% threshold")
    d = case("nonotice"); node_summary(d, 81.0)
    check("node gate: 81% vs 80 passes without notice", run(gate, d, THRESHOLD="80"), True, "meets", forbid="::notice::")
    d = case("ratchet"); node_summary(d, 92.5)
    check("node gate: 92.5% vs 80 passes with ratchet notice", run(gate, d, THRESHOLD="80"), True, "raise coverage-threshold to 92")
    d = case("below"); node_summary(d, 33.33, total=3)
    check("node gate: 33.33% vs 90 fails", run(gate, d, THRESHOLD="90"), False, "is below the 90% threshold")
    d = case("inconsistent"); node_summary(d, 90.0, total=100, covered=40)
    check("node gate: a contradictory percentage fails", run(gate, d, THRESHOLD="80"),
          False, "does not match line counts")
    d = case("round-up"); node_summary(d, 80.0, total=30_000, covered=23_999)
    check("node gate: a reported 80% cannot round counts up to the threshold", run(gate, d, THRESHOLD="80"),
          False, "is below the 80% threshold")
    d = case("exact"); node_summary(d, 80.0, total=5, covered=4)
    check("node gate: exact line ratio meets the threshold", run(gate, d, THRESHOLD="80"), True,
          "meets the 80% threshold", forbid="::notice::")
    d = case("missing")
    check("node gate: missing summary fails", run(gate, d, THRESHOLD="80"), False, "not found")
    d = case("zero"); node_summary(d, 100.0, total=0)
    check("node gate: zero measured lines fails", run(gate, d, THRESHOLD="80"), False, "measured no lines")
    for label, change in (
        ("missing-percentage", {"pct": None}),
        ("non-numeric-percentage", {"pct": "Unknown"}),
        ("out-of-range-percentage", {"pct": 101}),
        ("invalid-line-count", {"covered": 10_001}),
    ):
        d = case(label)
        node_summary(d, 85.0)
        report = d / "coverage" / "coverage-summary.json"
        summary = json.loads(report.read_text())
        summary["total"]["lines"].update(change)
        report.write_text(json.dumps(summary))
        check(f"node gate: {label} fails with a clear diagnostic", run(gate, d, THRESHOLD="80"),
              False, "Invalid line coverage")
    for bad in ("101", "abc", "1e3", "-5", "80%"):
        d = case(f"bad{bad.replace('%', 'pct')}"); node_summary(d, 100.0)
        check(f"node gate: threshold {bad!r} rejected", run(gate, d, THRESHOLD=bad), False, "must be a number from 0 to 100")

    d = case("require")
    check("node test: require-tests without test script fails",
          run(test, d, CMD="auto", PM="npm", REQUIRE_TESTS="true", THRESHOLD=""), False, "require-tests is on")
    d = case("coverage-require")
    (d / "package.json").write_text(json.dumps({"devDependencies": {"vitest": "0.0.0-fixture"}}))
    bin_dir = d / "bin"
    bin_dir.mkdir()
    npm = bin_dir / "npm"
    npm.write_text("#!/bin/sh\necho 'fixture runner executed'\n")
    npm.chmod(0o755)
    path = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    check("node test: coverage auto runner cannot bypass require-tests",
          run(test, d, CMD="auto", PM="npm", REQUIRE_TESTS="true", THRESHOLD="80", PATH=path),
          False, "require-tests is on", forbid="fixture runner executed")
    check("node test: coverage auto runner works without a script when require-tests is off",
          run(test, d, CMD="auto", PM="npm", REQUIRE_TESTS="false", THRESHOLD="80", PATH=path),
          True, "fixture runner executed")
    d = case("warn")
    check("node test: no test script only warns by default",
          run(test, d, CMD="auto", PM="npm", REQUIRE_TESTS="false", THRESHOLD=""), True, "tests skipped")
    d = case("norunner")
    check("node test: threshold without vitest/jest fails",
          run(test, d, CMD="auto", PM="npm", REQUIRE_TESTS="false", THRESHOLD="80"), False, "needs vitest or jest")
    d = case("stale"); node_summary(d, 100.0)
    check("node test: custom test-command runs with the gate on",
          run(test, d, CMD="true", PM="npm", REQUIRE_TESTS="false", THRESHOLD="80"), True)
    check("node test+gate: stale committed summary does not satisfy the gate", run(gate, d, THRESHOLD="80"), False, "not found")
    d = case("disabled"); node_summary(d, 100.0)
    check("node test: coverage cannot be required with an empty test command",
          run(test, d, CMD="", PM="npm", REQUIRE_TESTS="false", THRESHOLD="80"),
          False, "coverage-threshold requires tests")


def python_install_cases(tmp: pathlib.Path) -> None:
    install = step("ci-python.yml", "Install dependencies")
    manifest = (
        '[project]\nname = "ci-lock-fixture"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = []\n'
        '[tool.uv]\npackage = false\n'
    )

    def fixture(name: str, *, stale: bool = False) -> tuple[pathlib.Path, bytes]:
        directory = tmp / name
        directory.mkdir()
        project = directory / "pyproject.toml"
        project.write_text(manifest)
        subprocess.run(
            ["uv", "lock", "--offline", "--python", sys.executable],
            cwd=directory,
            check=True,
            capture_output=True,
        )
        lock = (directory / "uv.lock").read_bytes()
        if stale:
            project.write_text(manifest.replace('"0.1.0"', '"0.2.0"'))
        return directory, lock

    def install_in(directory: pathlib.Path, command: str = "auto") -> subprocess.CompletedProcess:
        return run(
            install, directory, CMD=command, UV_OFFLINE="1", UV_PYTHON=sys.executable,
            UV_PROJECT_ENVIRONMENT=str(directory / ".venv"),
            GITHUB_ENV=str(directory / "github-env"), GITHUB_PATH=str(directory / "github-path"),
        )

    directory, lock = fixture("py-locked-current")
    check("python install: current uv.lock is accepted", install_in(directory), True)
    assert (directory / "uv.lock").read_bytes() == lock
    assert (directory / "github-env").is_file()

    directory, lock = fixture("py-locked-stale", stale=True)
    check(
        "python install: stale uv.lock is rejected",
        install_in(directory), False, "needs to be updated",
    )
    assert (directory / "uv.lock").read_bytes() == lock

    directory, lock = fixture("py-locked-custom", stale=True)
    check(
        "python install: explicit caller command retains control",
        install_in(directory, "echo custom install"), True, "custom install",
    )
    assert (directory / "uv.lock").read_bytes() == lock


def python_cases(tmp: pathlib.Path) -> None:
    gate = step("ci-python.yml", "Coverage gate")
    test = step("ci-python.yml", "Test")

    def case(name: str, covered_calls: int, functions: int = 4, rc: str = "") -> pathlib.Path:
        d = tmp / f"py-{name}"
        d.mkdir()
        (d / "mod.py").write_text("".join(f"def f{i}():\n    return {i}\n\n" for i in range(functions)))
        calls = "; ".join(f"mod.f{i}()" for i in range(covered_calls))
        (d / "drive.py").write_text(f"import mod\n{calls}\n")
        (d / ".coveragerc").write_text("[run]\nsource = mod\n" + rc)
        if covered_calls >= 0:
            subprocess.run([sys.executable, "-m", "coverage", "run", "drive.py"], cwd=d, check=True)
        return d

    # mod.py has 8 statements: 4 defs always run; each called function adds 1 (4 calls = 100%).
    d = case("pass", 4)
    check("python gate: 100% vs 80 passes with ratchet notice", run(gate, d, THRESHOLD="80"), True, "raise coverage-threshold to 100")
    d = case("below", 1)
    check("python gate: 62.5% vs 90 fails", run(gate, d, THRESHOLD="90"), False, "below the 90% threshold")
    d = case("exact", 2)
    check("python gate: 75% vs 75 passes without notice", run(gate, d, THRESHOLD="75"), True, "TOTAL", forbid="::notice::")
    # 100 functions = 200 statements; 59 calls = 159/200 = 79.5%, which coverage.py shows as 80%.
    d = case("rounding", 59, functions=100)
    check("python gate: 79.5% vs 80 fails (no rounding up)", run(gate, d, THRESHOLD="80"), False, "below the 80% threshold")
    # 3 calls = 7/8 = 87.5%: below the repo's own fail_under, above the CI threshold.
    d = case("ownfailunder", 3, rc="[report]\nfail_under = 100\nprecision = 0\n")
    check("python gate: repo [report] fail_under/precision do not hide the notice",
          run(gate, d, THRESHOLD="80"), True, "raise coverage-threshold to 87")
    d = case("nodata", -1)
    check("python gate: no .coverage data fails", run(gate, d, THRESHOLD="80"), False, "no coverage data")
    for bad in ("101", "abc", "1e3"):
        d = case(f"bad{bad}", 4)
        check(f"python gate: threshold {bad!r} rejected", run(gate, d, THRESHOLD=bad), False, "must be a number from 0 to 100")
    d = case("stale", 4)
    check("python test: custom test-command runs with the gate on", run(test, d, CMD="true", THRESHOLD="80"), True)
    check("python test+gate: stale .coverage does not satisfy the gate", run(gate, d, THRESHOLD="80"), False, "no coverage data")
    d = case("disabled", 4)
    check("python test: coverage cannot be required with an empty test command",
          run(test, d, CMD="", THRESHOLD="80"), False, "coverage-threshold requires tests")


def main() -> int:
    for command in ("node", "uv"):
        if shutil.which(command) is None:
            print(f"FAIL  {command} is not on PATH")
            return 1
    with tempfile.TemporaryDirectory() as t:
        tmp = pathlib.Path(t)
        node_cases(tmp)
        python_install_cases(tmp)
        python_cases(tmp)
    print(f"\n{len(FAILURES)} failed" if FAILURES else "\nall gate cases passed")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
