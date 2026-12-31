#!/usr/bin/env python3
"""The shared repository standard (standard/README.md): check a checkout against it, or bring it there.

  repo_standard.py check <checkout> [--json]      list what is missing; exit 1 when something is
  repo_standard.py apply <checkout> [--release vX.Y.Z --sha <commit>] [--skip FILE ...]
                                                  write the shared files, scripts and CI settings
  repo_standard.py commands <checkout>            the commands to work with, per folder, as JSON (AGENTS.md shows them)

`apply` only edits files: it installs nothing, formats nothing and commits nothing. Where it adds a formatter
or linter to package.json it has npm or pnpm update the lockfile (no packages installed, no scripts run).
--skip names files that open pull requests change; they stay out of the formatter until those are merged.
Needs PyYAML. What a repository is made of is read from its own CI: the ci-node and ci-python jobs.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent / "standard"
PRETTIER = "3.10.3"
BIOME = "2.6.12"
MYPY = "2.4.0"  # the versions ci-python falls back to
PYRIGHT = "1.1.414"
PYTEST_COV = "7.1.0"
CODE = "ts,tsx,js,jsx,mjs,cjs,mts,cts"  # not CSS: tests read some style sheets as text
PRETTIER_GLOB = f'"**/*.{{{CODE}}}"'
SKIP_HEAD = "# Changed by an open pull request when the formatter came in; remove a line once its file is formatted."
BUMP = ("ci-node", "ci-python", "security", "image-scan")
ENV_IGNORE = [".env", ".env.*", "!.env.example"]
CALL = re.compile(r"platform-ci-workflows/\.github/workflows/([\w-]+)\.yml@")
TOOLS = re.compile(r"bash scripts/|\./scripts/|(\./gradlew|swift|xcodebuild|flutter|dart|go|cargo|dotnet|terraform|make|task|python3?|uvx?|node|npx|npm|rojo|selene|stylua)\s")
GENERATED = "<!-- commands: platform-ci-workflows scripts/repo_standard.py -->"


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\0") if f]


def ignores_env(root: Path) -> bool:
    """Git itself says whether environment files stay out, however the rule is written."""
    names = [".env", ".env.local", ".env.production", "apps/web/.env.local"]
    out = subprocess.run(["git", "-C", str(root), "-c", "core.excludesFile=/dev/null", "check-ignore", "--no-index", *names], capture_output=True, text=True).stdout
    return out.split() == names


def formats(uses: str) -> bool:
    """The pinned ci-node has the Format step (v1.9.0), read from this repository's own history."""
    show = subprocess.run(["git", "-C", str(HERE.parent), "show", f"{uses.rsplit('@', 1)[-1]}:.github/workflows/ci-node.yml"],
                          capture_output=True, text=True)
    return "- name: Format\n" in show.stdout


def env_file(name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    return bool(re.fullmatch(r"\.env(\..+)?", base)) and not re.search(r"example|sample|template|dist$", base)


def inside(root: Path, path: Path) -> Path:
    """`path`, unless it (or a symlink on the way) leads out of the checkout."""
    if not path.resolve().is_relative_to(root.resolve()):
        raise SystemExit(f"{path}: leads out of the checkout")
    return path


UNDO: dict[Path, bytes | None] = {}  # what the files `apply` touches held before; None: there was no file


def remember(root: Path, path: Path) -> None:
    real = inside(root, path).resolve()
    UNDO.setdefault(real, real.read_bytes() if real.exists() else None)


def write(root: Path, path: Path, text: str) -> None:
    remember(root, path)
    path.write_text(text)


def project(root: Path, inputs: dict) -> str:
    """A job's working directory, spelled the way Git spells paths."""
    d = os.path.normpath(str(inputs.get("working-directory") or "."))
    inside(root, root / d)
    return d


def workflows(root: Path) -> list[Path]:
    return sorted(p for p in (root / ".github" / "workflows").glob("*.y*ml"))


def matrix_runs(job: dict) -> list[dict]:
    """The inputs of each run of a job: `${{ matrix.x }}` replaced by its values."""
    matrix, inputs = ((job.get("strategy") or {}).get("matrix")) or {}, job.get("with") or {}
    if not isinstance(matrix, dict):
        return [inputs]
    axes = {k: v for k, v in matrix.items() if isinstance(v, list) and k not in ("include", "exclude")}
    # `${{ fromJSON(...) }}` is known only while CI runs: the job stays, with that expression left in its inputs
    dynamic = {k for k, v in matrix.items() if isinstance(v, str)}
    runs = [dict(zip(axes, combo, strict=True)) for combo in itertools.product(*axes.values())] if axes or dynamic else []
    static = {k: matrix.get(k) if isinstance(matrix.get(k), list) else [] for k in ("include", "exclude")}
    runs = [r for r in runs if not any(all(r.get(k) == v for k, v in x.items()) for x in static["exclude"])]
    original = list(runs)  # `include` extends these only, never a run another `include` added
    for extra in static["include"]:
        same = [r for r in original if all(r[k] == v for k, v in extra.items() if k in axes)] if not dynamic & set(extra) else []
        for r in same:
            r.update(extra)
        if not same:
            runs.append(dict(extra))

    def fill(value: object, run: dict) -> object:
        if not isinstance(value, str):
            return value
        expression = r"\$\{\{\s*matrix\.([\w-]+)\s*\}\}"
        whole = re.fullmatch(expression, value.strip())
        if whole and isinstance(run.get(whole[1]), bool):
            return run[whole[1]]  # a boolean input stays one: the text "False" would count as true

        def text(m: re.Match) -> str:
            found = run.get(m[1], m[0])
            return str(found).lower() if isinstance(found, bool) else str(found)

        return re.sub(expression, text, value)

    return [{k: fill(v, r) for k, v in inputs.items()} for r in (runs if matrix else [{}])]


def calls(root: Path) -> list[tuple[str, dict]]:
    """(`uses:`, `with:`) of every job that calls a reusable workflow, once for each run of a matrix."""
    found = []
    for path in workflows(root):
        doc = yaml.safe_load(path.read_text()) or {}
        found += [(str(j["uses"]), inputs) for j in (doc.get("jobs") or {}).values()
                  if j and "uses" in j and not re.fullmatch(r"(\$\{\{)?\s*false\s*(\}\})?", str(j.get("if", "")), re.I)
                  for inputs in matrix_runs(j)]
    return found


def jobs(root: Path) -> list[tuple[str, dict]]:
    """(shared workflow name, its `with:` inputs) for every call of a workflow of this repository."""
    return [(m[1], inputs) for uses, inputs in calls(root) if (m := CALL.search(uses))]


def package(folder: Path) -> dict | None:
    path = folder / "package.json"
    return json.loads(path.read_text()) if path.exists() else None


def deps(pkg: dict) -> dict:
    return {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}


def is_app(pkg: dict | None) -> bool:
    """A package.json that only carries a deploy tool (Railway config as code) is not a Node project."""
    return bool(pkg) and set(deps(pkg)) != {"railway"} and bool(deps(pkg) or pkg.get("scripts"))


def manager(folder: Path) -> str:
    """The choice ci-node makes: pnpm, then npm. Yarn only where nothing else is locked."""
    for lock, name in (("pnpm-lock.yaml", "pnpm"), ("package-lock.json", "npm"), ("yarn.lock", "yarn")):
        if (folder / lock).exists():
            return name
    return "npm"


def node_folders(root: Path) -> list[tuple[str, dict]]:
    """Node projects CI knows, plus the root one: (folder, CI inputs)."""
    out: dict[str, dict] = {}
    for name, inputs in jobs(root):
        if name == "ci-node":
            d = project(root, inputs)
            out.setdefault(d, {**inputs, "working-directory": d})
    out.setdefault(".", {})  # empty: CI does not run it as a Node project
    return [(d, i) for d, i in out.items() if is_app(package(root / d))]


def node_version(root: Path, inputs: dict) -> str:
    """The Node version CI uses: from the file it names, or the input."""
    file = root / str(inputs.get("node-version-file") or ("-" if inputs else ".nvmrc"))  # no inputs: CI does not run this one
    if file.is_file() and file.name == "package.json":  # in the order of setup-node
        pkg = json.loads(file.read_text())
        runtime = (pkg.get("devEngines") or {}).get("runtime") or []
        named = [r.get("version") for r in (runtime if isinstance(runtime, list) else [runtime]) if r.get("name") == "node"]
        found = [(pkg.get("volta") or {}).get("node"), *named, (pkg.get("engines") or {}).get("node")]
        return next((str(v) for v in found if v), str(inputs.get("node-version", "22")))
    if file.is_file():
        return file.read_text().strip()
    return str(inputs.get("node-version", "22"))


def release(inputs: dict) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", str(inputs.get("python-version", "3.13"))))


def python_folders(root: Path) -> list[tuple[str, dict]]:
    out: dict[str, dict] = {}
    for name, inputs in jobs(root):
        # Several jobs may share a folder: the one that lints is the one that decides about formatting.
        if name != "ci-python":
            continue
        d = project(root, inputs)
        if d not in out or (out[d].get("lint-command") == "" != inputs.get("lint-command")):
            out[d] = inputs
        elif (out[d].get("lint-command") == "") == (inputs.get("lint-command") == ""):
            newest = inputs if release(inputs) > release(out[d]) else out[d]
            out[d] = {**newest, "format-check": inputs.get("format-check", True) and out[d].get("format-check", True)}
    return list(out.items())


def linter(folder: Path, pkg: dict) -> str:
    if (folder / "biome.json").exists() or (folder / "biome.jsonc").exists():
        return "biome"
    return "eslint" if "eslint" in deps(pkg) or "lint" in pkg.get("scripts", {}) else ""


def ruff_config(root: Path, folder: Path) -> Path | None:
    """The Ruff config a folder is judged by: its own, or the nearest one above it in the repository."""
    root, folder = root.resolve(), folder.resolve()
    for d in [folder, *folder.parents]:
        for name in (".ruff.toml", "ruff.toml", "pyproject.toml"):
            if (d / name).exists() and (name != "pyproject.toml" or "[tool.ruff" in (d / name).read_text()):
                return d / name
        if d == root:
            break
    return None


def node_steps(folder: Path, inputs: dict, scripts: dict, pm: str) -> dict:
    """What ci-node runs for these inputs, step by step."""
    run = "npm run " if pm == "npm" else pm + " "
    script = lambda name: run + name if name in scripts else ""  # noqa: E731
    exe = "npm exec --no -- " if pm == "npm" else pm + " exec "
    biome = any((folder / f).exists() for f in ("biome.json", "biome.jsonc"))
    auto = {
        "format:check": ("format-command", script("format:check")),
        "lint": ("lint-command", f"{exe}biome ci ." if biome else script("lint")),
        "typecheck": ("typecheck-command", script("typecheck") or (f"{exe}tsc --noEmit" if (folder / "tsconfig.json").exists() else "")),
        "test": ("test-command", script("test")),
    }
    steps = {k: fallback if inputs.get(key, "auto") == "auto" else inputs[key] for k, (key, fallback) in auto.items()}
    if inputs.get("coverage-threshold") and inputs.get("test-command", "auto") == "auto":
        # ci-node calls the runner itself for coverage, whatever the `test` script says.
        found = deps(package(folder) or {})
        steps["test"] = (
            f"{exe}vitest run --coverage.enabled=true --coverage.reporter=text "
            "--coverage.reporter=json-summary --coverage.reportsDirectory=coverage" if "vitest" in found else
            f"{exe}jest --coverage --coverageReporters=text --coverageReporters=json-summary "
            "--coverageDirectory=coverage" if "jest" in found else "")
    # A job without `build-command` builds nothing; a folder CI does not run keeps its own script.
    return {**steps, "build": inputs.get("build-command", "") if inputs else script("build")}


def installs(folder: Path, tool: str) -> bool:
    """Whether the project puts this tool into its own environment."""
    # Read only what the install step of ci-python installs from.
    pins = [p for p in (folder / "requirements.txt", folder / "requirements-dev.txt") if p.exists()]
    if (folder / "uv.lock").exists() or not pins:
        pins = [p for p in [folder / "pyproject.toml"] if p.exists()]
    asked = "\n".join(p.read_text() for p in pins)
    return bool(re.search(rf"(^|[\"'])\s*{tool}\s*([\[=<>~!;\"']|$)", asked, re.M))


def uv_run(folder: Path, tool: str, fallback: str, command: str) -> str:
    """As CI: the project's own tool where it installs one, the fallback version otherwise."""
    return f"uv run --no-sync {'' if installs(folder, tool) else f'--with {tool}=={fallback} '}{command}"


def python_test(folder: Path, inputs: dict) -> str:
    """The Test step of ci-python and, with a threshold, its coverage gate."""
    test, threshold = str(inputs.get("test-command", "auto")).strip(), str(inputs.get("coverage-threshold", ""))
    if not test or not threshold:
        return "uv run --no-sync python -m pytest -q" if test == "auto" else test
    if test != "auto":  # in its own shell, as CI: a comment or a second line must not swallow the gate
        test = f"bash -eo pipefail -c {shlex.quote(test)}"
    else:
        test = uv_run(folder, "pytest-cov", PYTEST_COV, "python -m pytest -q --cov --cov-report=")
    gate = uv_run(folder, "pytest-cov", PYTEST_COV, f"python -m coverage report --show-missing --precision=2 --fail-under={shlex.quote(threshold)}")
    return f"rm -f .coverage .coverage.* && {test} && {gate}"  # data of an earlier run must not satisfy the gate


def typecheck(folder: Path) -> str:
    """The type checker ci-python picks on its own."""
    config = folder / "pyproject.toml"
    text = config.read_text() if config.exists() else ""
    if re.search(r"^\[tool\.mypy\]", text, re.M) or (folder / "mypy.ini").exists() or (folder / ".mypy.ini").exists():
        return uv_run(folder, "mypy", MYPY, "mypy .")
    if re.search(r"^\[tool\.pyright\]", text, re.M) or (folder / "pyrightconfig.json").exists():
        return uv_run(folder, "pyright", PYRIGHT, "pyright")
    return ""


def commands(root: Path) -> list[dict]:
    """What a person runs in each folder: the package scripts, and what the CI inputs say."""
    out = []
    for d, inputs in node_folders(root):
        pkg, pm = package(root / d), manager(root / d)
        scripts = pkg.get("scripts", {})
        install = {"npm": "npm ci", "pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --immutable"}[pm]
        run = "npm run " if pm == "npm" else pm + " "
        out.append({"folder": d, "kind": "node", "node": node_version(root, inputs), "install": install,
                    **{k: run + k for k in ("dev", "format", "check") if k in scripts},
                    **node_steps(root / d, inputs, scripts, pm)})
    for d, inputs in python_folders(root):
        folder = root / d
        install = inputs.get("install-command", "auto")
        if install == "auto":
            reqs = [f for f in ("requirements.txt", "requirements-dev.txt") if (folder / f).exists()]
            install = "uv sync --locked --all-extras" if (folder / "uv.lock").exists() else (
                "uv venv && uv pip install " + " ".join(f"-r {f}" for f in reqs) if reqs else
                'uv venv && uv pip install -e ".[dev]"' if (folder / "pyproject.toml").exists() else "")
        entry = {"folder": d, "kind": "python", "python": str(inputs.get("python-version", "3.13")), "install": install}
        if inputs.get("lint-command", "auto") == "auto":
            ruff = "uv run --no-sync ruff" if installs(folder, "ruff") else "uvx ruff@0.17.1"
            entry["lint"] = f"{ruff} check ."
            if inputs.get("format-check", True):
                entry["format:check"] = f"{ruff} format --check ."
        elif inputs["lint-command"]:
            entry["lint"] = inputs["lint-command"]
        types = inputs.get("typecheck-command", "auto")
        entry["typecheck"] = typecheck(folder) if types == "auto" else types
        entry["test"] = python_test(folder, inputs)
        out.append(entry)
    def shown(command: str) -> str:
        """A shell cannot expand a GitHub expression: such a command is for reading only."""
        return "\n".join(f"# CI only: {line}" for line in command.splitlines()) if "${{" in command else command

    return [{k: shown(str(v).strip()) for k, v in e.items() if str(v).strip()} for e in out]


def check(root: Path) -> list[str]:
    files, gaps = set(tracked(root)), []
    need = lambda ok, text: None if ok else gaps.append(text)  # noqa: E731
    for f in ("README.md", "AGENTS.md", "CLAUDE.md", ".gitignore", ".editorconfig"):
        need(f in files, f"{f} is missing")
    if ".editorconfig" in files:
        need((root / ".editorconfig").read_text() == (HERE / "editorconfig").read_text(), ".editorconfig differs")
    if ".gitignore" in files:
        need(ignores_env(root), ".gitignore lets .env files in")
    for f in files:
        need(not env_file(f), f"{f} is in Git")
    need(workflows(root), "no CI workflow")
    need(any(re.search(r"(^\.|/platform-ci-workflows)/\.github/workflows/security\.yml", uses) for uses, _ in calls(root)), "the shared security scan does not run")
    for uses, _ in calls(root):
        m = CALL.search(uses)
        if m:
            need(re.search(r"@[0-9a-f]{40}$", uses), f"{m[1]} is not pinned to a commit")
            need(m[1] != "ci-node" or formats(uses), "the pinned ci-node does not check the format")
    for d in dict.fromkeys(project(root, i) for name, i in jobs(root) if name == "ci-node"):
        # (a folder that is known only while CI runs cannot be looked at here)
        need("${{" in d or ("package.json" if d == "." else f"{d}/package.json") in files, f"{d}: CI runs ci-node here, and there is no package.json")
    for d, inputs in node_folders(root):
        folder, pkg = root / d, package(root / d)
        scripts, at = pkg.get("scripts", {}), "" if d == "." else f"{d}: "
        # ci-node installs with npm or pnpm only; a project CI does not know may use Yarn.
        accepted = ("package-lock.json", "pnpm-lock.yaml", *(() if inputs else ("yarn.lock",)))
        need(any((x if d == "." else f"{d}/{x}") in files for x in accepted), at + "no lockfile")
        # Only what Git has: CI does not see a lockfile that was never committed.
        need(not lock_behind(folder, pkg, lambda p: p.exists() and p.relative_to(root).as_posix() in files), at + "the lockfile is behind package.json")
        need(inputs.get("format-command", "auto") != "", at + "CI skips the format check")
        for s in ("lint", "format", "format:check", "check"):
            need(s in scripts, f"{at}no `{s}` script")
        # Any job of this folder may ask for tests, not only the first one.
        tests = any(name == "ci-node" and project(root, i) == d and i.get("require-tests") is True and i.get("test-command", "auto") == "auto"
                    for name, i in jobs(root))
        need(scripts.get("test") or not tests, at + "no `test` script, and CI requires one")
        need("tsconfig.json" not in {p.name for p in folder.iterdir()} or "typecheck" in scripts, at + "no `typecheck` script")
        need((folder / ".nvmrc").exists() or "node-version-file" in inputs, at + "no .nvmrc")
        if inputs and (folder / ".nvmrc").exists() and not inputs.get("node-version-file"):
            need((folder / ".nvmrc").read_text().strip() == str(inputs.get("node-version", "22")),
                 at + ".nvmrc and the CI Node version differ")
    for d, inputs in python_folders(root):
        at = "" if d == "." else f"{d}: "
        need(ruff_config(root, root / d), at + "no Ruff rules")
        config = root / d / "pyproject.toml"
        if config.exists() and inputs.get("install-command", "auto") == "auto" and re.search(r"^dependencies\s*=\s*\[\s*[^\]\s]", config.read_text(), re.M):
            need((root / d / "uv.lock").exists() or any((root / d).glob("requirements*.txt")), at + "no uv.lock")
        if inputs.get("lint-command", "auto") == "auto":
            need(inputs.get("format-check", True), at + "CI does not check the Python format")
    return gaps


def update_lockfile(folder: Path, pm: str) -> None:
    """CI installs exactly what is locked, so the lockfile has to follow package.json."""
    # Neither may pick a workspace root further up, outside the checkout: the lockfile here is the one to write.
    alone = [] if (folder / "pnpm-workspace.yaml").exists() else ["--ignore-workspace"]
    lock, command = {"npm": ("package-lock.json", ["npm", "install", "--prefix", ".", "--package-lock-only", "--ignore-scripts"]),
                     "pnpm": ("pnpm-lock.yaml", ["pnpm", "install", "--lockfile-only", "--ignore-scripts", "--ignore-pnpmfile", *alone]),
                     "yarn": ("yarn.lock", [])}[pm]
    if not (folder / lock).exists():
        return  # `check` names a missing lockfile
    if not command:
        print(f"{folder}: run `yarn install` to update yarn.lock", file=sys.stderr)
        return
    subprocess.run(command, cwd=folder, check=True)


def lock_behind(folder: Path, pkg: dict, there: Callable[[Path], bool] = Path.exists) -> bool:
    """The lockfile does not record the dependencies package.json asks for."""
    npm, pnpm = folder / "package-lock.json", folder / "pnpm-lock.yaml"
    groups = ("dependencies", "devDependencies", "optionalDependencies")
    if there(pnpm):
        doc = (list(yaml.safe_load_all(pnpm.read_text())) or [None])[-1] or {}
        entry = (doc.get("importers") or {}).get(".", doc)
        asked = {k: pkg.get(k, {}) for k in groups}
        if (doc.get("settings") or {}).get("autoInstallPeers"):  # pnpm locks the peers as dependencies
            peers = {n: v for n, v in pkg.get("peerDependencies", {}).items() if not any(n in names for names in asked.values())}
            asked["dependencies"] = {**peers, **asked["dependencies"]}
        # A name in several groups is locked in one: optional, then dependencies, then dev.
        optional = asked["optionalDependencies"]
        asked["dependencies"] = {n: v for n, v in asked["dependencies"].items() if n not in optional}
        asked["devDependencies"] = {n: v for n, v in asked["devDependencies"].items() if n not in optional and n not in asked["dependencies"]}
        # An override (`name` or `name@range`) takes the place of what package.json asks for.
        forced = {(re.sub(r"(?<=.)@.*", "", str(k)), v) for k, v in (doc.get("overrides") or {}).items()}

        def behind(group: str) -> bool:
            locked = {n: v.get("specifier") if isinstance(v, dict) else None for n, v in (entry.get(group) or {}).items()}
            return set(locked) != set(asked[group]) or any(v != asked[group][n] and (n, v) not in forced for n, v in locked.items())

        return any(behind(k) for k in groups)
    if there(npm):
        locked = json.loads(npm.read_text()).get("packages", {}).get("", {})
        return any(locked.get(k, {}) != pkg.get(k, {}) for k in groups)
    return False


def add_scripts(root: Path, folder: Path, lint: str, pm: str) -> None:
    path = folder / "package.json"
    text = path.read_text()
    pkg = json.loads(text)
    before = deps(pkg)
    s = pkg.setdefault("scripts", {})
    dev = pkg.setdefault("devDependencies", {})
    run = "npm run " if pm == "npm" else pm + " "
    if lint == "biome":
        if "@biomejs/biome" not in deps(pkg):
            dev["@biomejs/biome"] = BIOME
        s.setdefault("lint", "biome lint .")
        s.setdefault("format", "biome format --write .")
        s.setdefault("format:check", "biome format .")
    else:
        if "eslint" in deps(pkg):
            s.setdefault("lint", "eslint .")
        if "prettier" not in deps(pkg):
            dev["prettier"] = PRETTIER
        s.setdefault("format", f"prettier --write {PRETTIER_GLOB}")
        s.setdefault("format:check", f"prettier --check {PRETTIER_GLOB}")
    if (folder / "tsconfig.json").exists():
        s.setdefault("typecheck", "tsc --noEmit")
    if "check" not in s:
        s["check"] = " && ".join(run + k for k in ("format:check", "lint", "typecheck", "test", "build") if k in s)
    elif "format:check" not in s["check"]:
        s["check"] = f"{run}format:check && {s['check']}"
    pkg["devDependencies"] = dict(sorted(dev.items()))
    indent = re.search(r"^([ \t]+)\"", text, re.M)
    for name in ("package-lock.json", "pnpm-lock.yaml"):
        remember(root, folder / name)
    stale = lock_behind(folder, pkg) or deps(pkg) != before
    write(root, path, json.dumps(pkg, indent=indent[1] if indent else 2, ensure_ascii=False) + "\n")
    if stale:
        update_lockfile(folder, pm)


def ci_steps(root: Path) -> list[str]:
    """Build and test commands of the repository's own CI jobs (Swift, Kotlin, Flutter, Go ...), as CI has them."""
    found = []
    for path in workflows(root):
        for job in ((yaml.safe_load(path.read_text()) or {}).get("jobs") or {}).values():
            home = (((job or {}).get("defaults") or {}).get("run") or {}).get("working-directory", "")
            for step in (job or {}).get("steps") or []:
                folder = str(step.get("working-directory", home)).strip("./")
                for line in str(step.get("run", "")).splitlines():
                    line = line.strip()
                    if TOOLS.match(line) and not re.search(r"[$\\|;&<>]|-version$", line):
                        found.append(line + (f"  # in {folder}/" if folder else ""))
    return list(dict.fromkeys(found))[:12]


def guide(root: Path) -> str:
    """AGENTS.md for a repository that has none."""
    rows = []
    for e in commands(root):
        where = "" if e["folder"] == "." else f" (in `{e['folder']}/`)"
        name = "Node " + e["node"] if e["kind"] == "node" else "Python " + e["python"]
        body = "\n".join(e[k] + f"  # {t}" if "\n" not in e[k] else e[k] for k, t in
                         (("install", "install"), ("dev", "run it locally"), ("format", "format the code"),
                          ("format:check", "check the format"), ("lint", "lint"), ("typecheck", "check the types"),
                          ("test", "test"), ("build", "build"), ("check", "all of the checks, before every push")) if k in e)
        rows.append(f"{name}{where}:\n\n```bash\n{body}\n```\n")
    own = ci_steps(root)
    if own:
        rows.append("The repository's own CI jobs run:\n\n```bash\n" + "\n".join(own) + "\n```\n")
    ci = "\n".join(rows) or "How to build and test is in the README; CI is in `.github/workflows/`.\n"
    return f"""# Agent Instructions

What this repository is and how it is laid out: [README.md](README.md).

- Human-facing replies are in Thai by default; keep code, commands and identifiers as they are.
- Never print, commit or copy secrets; environment files stay out of Git.
- Work on a branch and open a pull request. Merge only when every check on its latest commit passed.
- Fix what a check finds. Do not loosen, skip or delete the check.

## Commands

{GENERATED}
{ci}
The file layout, script names and formatters follow the shared
[repository standard](https://github.com/bookchaowalit/platform-ci-workflows/blob/main/standard/README.md).
"""


def format_check_off(text: str) -> set[int]:
    """The lines where a ci-python job turns the format check off, found by the YAML parser."""
    def items(node: yaml.Node | None) -> dict:
        return {k.value: (k, v) for k, v in node.value} if isinstance(node, yaml.MappingNode) else {}

    seen, shared = set(), []  # shared: the nodes an alias points at

    def walk(node: yaml.Node | None) -> None:
        if id(node) in seen:
            shared.append(node)
        elif isinstance(node, yaml.CollectionNode):
            seen.add(id(node))
            for child in node.value:
                for part in child if isinstance(child, tuple) else (child,):
                    walk(part)

    lines, tree = set(), yaml.compose(text)
    walk(tree)
    for _, job in items(items(tree).get("jobs", (None, None))[1]).values():
        parts = items(job)
        if "uses" in parts and "platform-ci-workflows/.github/workflows/ci-python.yml@" in parts["uses"][1].value:
            block, inputs = parts.get("with", (None, None))
            key, value = items(inputs).get("format-check", (None, None))
            # Off outright, or through the matrix in at least one run.
            if key and (value.value == "false" or any(run.get("format-check") is False for run in matrix_runs(yaml.SafeLoader("").construct_document(job)))):
                if not re.fullmatch(r"\s*format-check:\s*(false|([\"']?)\$\{\{[^{}]*\}\}\2)\s*(#.*)?", text.splitlines()[key.start_mark.line]):
                    raise SystemExit("format-check: false shares its line with other settings; edit it by hand")
                if any(n.start_mark.index <= key.start_mark.index < n.end_mark.index for n in shared):
                    raise SystemExit("format-check: false is in a block that a YAML alias uses elsewhere; edit it by hand")
                lines.add(key.start_mark.line)
                if len(inputs.value) == 1:  # its only input: an empty `with:` is not valid
                    lines.add(block.start_mark.line)
    return lines


def edit_ci(root: Path, release: str, sha: str) -> None:
    for path in workflows(root):
        text = path.read_text()
        if sha:
            text = re.sub(rf"(platform-ci-workflows/\.github/workflows/(?:{'|'.join(BUMP)})\.yml@)[0-9a-f]{{40}}([\"']?)([ \t]*#[ \t]*v[\d.]+)?",
                          rf"\g<1>{sha}\g<2> # {release}", text)
        drop = format_check_off(text)
        write(root, path, "".join(x for i, x in enumerate(text.splitlines(keepends=True)) if i not in drop))


def ruff_skip(root: Path, folders: list[Path], skip: list[str]) -> None:
    """Keep files other branches change out of `ruff format` (lint still reads them)."""
    by_config: dict[Path, list[str]] = {}
    for f in sorted(skip):
        path = (root / f).resolve()
        if f.endswith(".py") and path.exists() and any(path.is_relative_to(d.resolve()) for d in folders):
            conf = ruff_config(root, path.parent)
            if conf:
                by_config.setdefault(conf, []).append(str(path.relative_to(conf.parent)))
    for conf, rel in by_config.items():
        exclude(root, inside(root, conf), rel)


def exclude(root: Path, conf: Path, rel: list[str]) -> None:
    table = "[tool.ruff.format]" if conf.name == "pyproject.toml" else "[format]"
    text = conf.read_text()
    if table in text:
        raise SystemExit(f"{conf}: has {table} already; add the exclude list by hand")
    body = "".join(f'    "{f}",\n' for f in rel)
    write(root, conf, f"{text.rstrip()}\n\n{table}\n{SKIP_HEAD}\nexclude = [\n{body}]\n")


def apply(root: Path, release: str = "", sha: str = "", skip: list[str] = ()) -> None:
    """All or nothing: what a failed run left would pass for the repository's own choices on the next one."""
    UNDO.clear()
    try:
        bring(root, release, sha, skip)
    except BaseException:
        for path, content in UNDO.items():
            try:  # one file that cannot be put back must not keep the others from it
                if content is None:
                    path.unlink(missing_ok=True)
                elif not path.exists() or path.read_bytes() != content:
                    path.write_bytes(content)
            except OSError as error:
                print(f"{path}: not put back: {error}", file=sys.stderr)
        raise


def bring(root: Path, release: str, sha: str, skip: list[str]) -> None:
    write(root, root / ".editorconfig", (HERE / "editorconfig").read_text())
    ignore = root / ".gitignore"
    lines = ignore.read_text().splitlines() if ignore.exists() else []
    if not ignores_env(root):
        write(root, ignore, "\n".join([*lines, *([""] if lines else []), "# environment files", *ENV_IGNORE]) + "\n")
    for d, inputs in node_folders(root):
        folder, pkg = root / d, package(root / d)
        lint, pm = linter(folder, pkg) or "biome", manager(folder)
        # Escaped: a route folder such as `app/[slug]` is a name here, not a pattern.
        mine = [re.sub(r"([\[\]*?{}])", r"\\\1", str((root / f).resolve().relative_to(folder.resolve()))) for f in sorted(skip)
                if (root / f).exists() and (root / f).resolve().is_relative_to(folder.resolve())
                and f.rsplit(".", 1)[-1] in CODE.split(",")]
        # An existing biome.json is left alone: `biome ci` already checked the format of every file.
        if lint == "biome" and not any(folder.glob("biome.json*")):
            conf = json.loads((HERE / "biome.json").read_text())
            if mine:
                conf["formatter"]["includes"] = ["**", *(f"!{f}" for f in mine)]
            write(root, folder / "biome.json",json.dumps(conf, indent=2) + "\n")
        elif lint == "eslint":
            if not any(folder.glob(".prettierrc*")) and not any(folder.glob("prettier.config.*")) and "prettier" not in pkg:
                write(root, folder / ".prettierrc.json",(HERE / "prettierrc.json").read_text())
            path = folder / ".prettierignore"
            text = path.read_text() if path.exists() else (HERE / "prettierignore").read_text()
            if mine and "format:check" not in pkg.get("scripts", {}):
                text = re.sub(rf"\n*{re.escape(SKIP_HEAD)}\n(?:/.*(?:\n|$))*", "\n", text)  # an earlier try's list
                text ="\n".join([text.rstrip("\n"), "", SKIP_HEAD, *(f"/{f}" for f in mine), ""])
            write(root, path, text)
        add_scripts(root, folder, lint, pm)
        if not (folder / ".nvmrc").exists() and "node-version-file" not in inputs:
            write(root, folder / ".nvmrc",str(inputs.get("node-version", "22")) + "\n")
    unformatted = []
    for d, inputs in python_folders(root):
        if not ruff_config(root, root / d) and "$" not in d:
            write(root, root / "ruff.toml",(HERE / "ruff.toml").read_text())
        if inputs.get("lint-command", "auto") == "auto" and not inputs.get("format-check", True):
            unformatted.append(root / d)
    ruff_skip(root, unformatted, skip)
    edit_ci(root, release, sha)
    if not (root / "AGENTS.md").exists():
        write(root, root / "AGENTS.md", guide(root))
    if not (root / "CLAUDE.md").exists():
        write(root, root / "CLAUDE.md", "@AGENTS.md\n")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("check", "apply", "commands"))
    ap.add_argument("checkout", type=Path)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--release", default="")
    ap.add_argument("--sha", default="")
    ap.add_argument("--skip", nargs="*", default=[])
    a = ap.parse_args(argv)
    if a.action == "commands":
        print(json.dumps(commands(a.checkout), indent=2))
        return 0
    if a.action == "apply":
        if bool(a.release) != bool(a.sha) or (a.sha and not re.fullmatch(r"[0-9a-f]{40}", a.sha)):
            ap.error("--release and --sha (a full commit) go together")
        apply(a.checkout, a.release, a.sha, a.skip)
        return 0
    gaps = check(a.checkout)
    print(json.dumps(gaps, ensure_ascii=False) if a.json else "\n".join(gaps) or "meets the standard")
    return 1 if gaps else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
