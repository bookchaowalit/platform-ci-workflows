#!/usr/bin/env python3
"""The shared repository standard (standard/README.md): check a checkout against it, or bring it there.

  repo_standard.py check <checkout> [--json]      list what is missing; exit 1 when something is
  repo_standard.py apply <checkout> [--release vX.Y.Z --sha <commit>] [--skip FILE ...]
                                                  write the shared files, scripts and CI settings
  repo_standard.py commands <checkout>            the commands CI runs, per folder, as JSON

`apply` only edits files: it installs nothing, formats nothing and commits nothing. --skip names files that
open pull requests change; they stay out of the formatter until those are merged.
Needs PyYAML. What a repository is made of is read from its own CI: the ci-node and ci-python jobs.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent / "standard"
PRETTIER = "3.10.3"
BIOME = "2.6.12"
CODE = "ts,tsx,js,jsx,mjs,cjs,mts,cts,css,scss"
PRETTIER_GLOB = f'"**/*.{{{CODE}}}"'
SKIP_HEAD = "# Changed by an open pull request when the formatter came in; remove a line once its file is formatted."
BUMP = ("ci-node", "ci-python", "security", "image-scan")
ENV_IGNORE = [".env", ".env.*", "!.env.example"]
CALL = re.compile(r"platform-ci-workflows/\.github/workflows/([\w-]+)\.yml@")
GENERATED = "<!-- commands: platform-ci-workflows scripts/repo_standard.py -->"


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\0") if f]


def workflows(root: Path) -> list[Path]:
    return sorted(p for p in (root / ".github" / "workflows").glob("*.y*ml"))


def jobs(root: Path) -> list[tuple[str, dict]]:
    """(reusable workflow name, its `with:` inputs) for every call of a shared workflow."""
    found = []
    for path in workflows(root):
        doc = yaml.safe_load(path.read_text()) or {}
        for job in (doc.get("jobs") or {}).values():
            m = CALL.search(str((job or {}).get("uses", "")))
            if m:
                found.append((m[1], job.get("with") or {}))
    return found


def package(folder: Path) -> dict | None:
    path = folder / "package.json"
    return json.loads(path.read_text()) if path.exists() else None


def deps(pkg: dict) -> dict:
    return {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}


def is_app(pkg: dict | None) -> bool:
    """A package.json that only carries a deploy tool (Railway config as code) is not a Node project."""
    return bool(pkg) and set(deps(pkg)) != {"railway"} and bool(deps(pkg) or pkg.get("scripts"))


def manager(folder: Path) -> str:
    if (folder / "pnpm-lock.yaml").exists():
        return "pnpm"
    return "yarn" if (folder / "yarn.lock").exists() else "npm"


def node_folders(root: Path) -> list[tuple[str, dict]]:
    """Node projects CI knows, plus the root one: (folder, CI inputs)."""
    out: dict[str, dict] = {}
    for name, inputs in jobs(root):
        if name == "ci-node":
            out.setdefault(str(inputs.get("working-directory", ".")), inputs)
    out.setdefault(".", {})
    return [(d, i) for d, i in out.items() if is_app(package(root / d))]


def python_folders(root: Path) -> list[tuple[str, dict]]:
    out: dict[str, dict] = {}
    for name, inputs in jobs(root):
        d = str(inputs.get("working-directory", "."))
        # Several jobs may share a folder: the one that lints is the one that decides about formatting.
        if name == "ci-python" and (d not in out or (out[d].get("lint-command") == "" != inputs.get("lint-command"))):
            out[d] = inputs
    return list(out.items())


def linter(folder: Path, pkg: dict) -> str:
    if (folder / "biome.json").exists() or (folder / "biome.jsonc").exists():
        return "biome"
    return "eslint" if "eslint" in deps(pkg) or "lint" in pkg.get("scripts", {}) else ""


def ruff_configured(root: Path, folder: Path) -> bool:
    for d in [folder, *folder.parents]:
        if (d / "ruff.toml").exists() or (d / ".ruff.toml").exists():
            return True
        if (d / "pyproject.toml").exists() and "[tool.ruff" in (d / "pyproject.toml").read_text():
            return True
        if d == root:
            break
    return False


def commands(root: Path) -> list[dict]:
    """What to run in each folder, taken from the CI inputs so the page and CI cannot tell two stories."""
    out = []
    for d, inputs in node_folders(root):
        pkg, pm = package(root / d), manager(root / d)
        scripts = pkg.get("scripts", {})
        install = {"npm": "npm ci", "pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --immutable"}[pm]
        run = "npm run " if pm == "npm" else pm + " "
        out.append({"folder": d, "kind": "node", "node": str(inputs.get("node-version", "22")), "install": install,
                    **{k: run + k for k in ("dev", "format", "check") if k in scripts}})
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
            entry["lint"] = "uvx ruff@0.17.1 check ."
            if inputs.get("format-check", True):
                entry["format"] = "uvx ruff@0.17.1 format ."
        elif inputs["lint-command"]:
            entry["lint"] = inputs["lint-command"]
        test = inputs.get("test-command", "auto")
        entry["test"] = "uv run --no-sync python -m pytest -q" if test == "auto" else test
        out.append(entry)
    return [{k: str(v).strip() for k, v in e.items() if str(v).strip()} for e in out]


def check(root: Path) -> list[str]:
    files, gaps = set(tracked(root)), []
    need = lambda ok, text: None if ok else gaps.append(text)  # noqa: E731
    for f in ("README.md", "AGENTS.md", "CLAUDE.md", ".gitignore", ".editorconfig"):
        need(f in files, f"{f} is missing")
    if ".editorconfig" in files:
        need((root / ".editorconfig").read_text() == (HERE / "editorconfig").read_text(), ".editorconfig differs")
    if ".gitignore" in files:
        lines = {x.strip().lstrip("/") for x in (root / ".gitignore").read_text().splitlines()}
        need(lines & {".env", ".env*", "*.env", "**/.env"}, ".gitignore lets .env files in")
    need(workflows(root), "no CI workflow")
    scan = re.compile(r"uses:\s*\S*/\.github/workflows/security\.yml")
    need(any(scan.search(p.read_text()) for p in workflows(root)), "the shared security scan does not run")
    for d, inputs in node_folders(root):
        folder, pkg = root / d, package(root / d)
        scripts, at = pkg.get("scripts", {}), "" if d == "." else f"{d}: "
        need(any((folder / x).exists() for x in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock")), at + "no lockfile")
        for s in ("lint", "format", "format:check", "check"):
            need(s in scripts, f"{at}no `{s}` script")
        need("tsconfig.json" not in {p.name for p in folder.iterdir()} or "typecheck" in scripts, at + "no `typecheck` script")
        need((folder / ".nvmrc").exists(), at + "no .nvmrc")
        if inputs and (folder / ".nvmrc").exists() and not inputs.get("node-version-file"):
            need((folder / ".nvmrc").read_text().strip() == str(inputs.get("node-version", "22")),
                 at + ".nvmrc and the CI Node version differ")
    for d, inputs in python_folders(root):
        at = "" if d == "." else f"{d}: "
        need(ruff_configured(root, root / d), at + "no Ruff rules")
        if inputs.get("lint-command", "auto") == "auto":
            need(inputs.get("format-check", True), at + "CI does not check the Python format")
    return gaps


def add_scripts(folder: Path, lint: str, pm: str) -> None:
    path = folder / "package.json"
    text = path.read_text()
    pkg = json.loads(text)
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
    path.write_text(json.dumps(pkg, indent=indent[1] if indent else 2, ensure_ascii=False) + "\n")


def guide(root: Path) -> str:
    """AGENTS.md for a repository that has none."""
    rows = []
    for e in commands(root):
        where = "" if e["folder"] == "." else f" (in `{e['folder']}/`)"
        name = "Node " + e["node"] if e["kind"] == "node" else "Python " + e["python"]
        body = "\n".join(e[k] + f"  # {t}" if "\n" not in e[k] else e[k] for k, t in
                         (("install", "install"), ("dev", "run it locally"), ("format", "format the code"),
                          ("lint", "lint"), ("test", "test"), ("check", "all of the checks, before every push")) if k in e)
        rows.append(f"{name}{where}:\n\n```bash\n{body}\n```\n")
    ci = "\n".join(rows) or "There is nothing to build: CI (`.github/workflows/`) runs the checks.\n"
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


def edit_ci(root: Path, release: str, sha: str) -> None:
    for path in workflows(root):
        text = path.read_text()
        if sha:
            text = re.sub(rf"(platform-ci-workflows/\.github/workflows/(?:{'|'.join(BUMP)})\.yml@)[0-9a-f]{{40}}([ \t]*#[ \t]*v[\d.]+)?",
                          rf"\g<1>{sha} # {release}", text)
        text = re.sub(r"^[ \t]*format-check:[ \t]*false\b.*\n", "", text, flags=re.M)
        path.write_text(text)


def ruff_skip(root: Path, folder: Path, skip: list[str]) -> None:
    """Keep files other branches change out of `ruff format` (lint still reads them)."""
    files = [f for f in skip if f.endswith(".py") and (root / f).exists() and (root / f).resolve().is_relative_to(folder.resolve())]
    conf = next((p for p in (folder / "ruff.toml", folder / ".ruff.toml", folder / "pyproject.toml") if p.exists()
                 and (p.name != "pyproject.toml" or "[tool.ruff" in p.read_text())), None)
    if not files or conf is None:
        return
    table = "[tool.ruff.format]" if conf.name == "pyproject.toml" else "[format]"
    rel = [str((root / f).resolve().relative_to(folder.resolve())) for f in sorted(files)]
    text = conf.read_text()
    if table in text:
        raise SystemExit(f"{conf}: has {table} already; add the exclude list by hand")
    body = "".join(f'    "{f}",\n' for f in rel)
    conf.write_text(f"{text.rstrip()}\n\n{table}\n{SKIP_HEAD}\nexclude = [\n{body}]\n")


def apply(root: Path, release: str = "", sha: str = "", skip: list[str] = ()) -> None:
    (root / ".editorconfig").write_text((HERE / "editorconfig").read_text())
    ignore = root / ".gitignore"
    lines = ignore.read_text().splitlines() if ignore.exists() else []
    if not {x.strip().lstrip("/") for x in lines} & {".env", ".env*", "*.env", "**/.env"}:
        ignore.write_text("\n".join([*lines, *([""] if lines else []), "# environment files", *ENV_IGNORE]) + "\n")
    for d, inputs in node_folders(root):
        folder, pkg = root / d, package(root / d)
        lint, pm = linter(folder, pkg) or "biome", manager(folder)
        mine = [str((root / f).resolve().relative_to(folder.resolve())) for f in sorted(skip)
                if (root / f).exists() and (root / f).resolve().is_relative_to(folder.resolve())
                and f.rsplit(".", 1)[-1] in CODE.split(",")]
        if lint == "biome" and not (folder / "biome.json").exists():
            conf = json.loads((HERE / "biome.json").read_text())
            if mine:
                conf["formatter"]["includes"] = ["**", *(f"!{f}" for f in mine)]
            (folder / "biome.json").write_text(json.dumps(conf, indent=2) + "\n")
        elif lint == "eslint":
            if not any(folder.glob(".prettierrc*")) and "prettier" not in pkg:
                (folder / ".prettierrc.json").write_text((HERE / "prettierrc.json").read_text())
            if not (folder / ".prettierignore").exists():
                extra = "\n".join(["", SKIP_HEAD, *mine, ""]) if mine else ""
                (folder / ".prettierignore").write_text((HERE / "prettierignore").read_text() + extra)
        add_scripts(folder, lint, pm)
        if not (folder / ".nvmrc").exists():
            (folder / ".nvmrc").write_text(str(inputs.get("node-version", "22")) + "\n")
    for d, inputs in python_folders(root):
        if not ruff_configured(root, root / d) and "$" not in d:
            (root / "ruff.toml").write_text((HERE / "ruff.toml").read_text())
        if inputs.get("lint-command", "auto") == "auto" and not inputs.get("format-check", True):
            ruff_skip(root, root / d, skip)
    edit_ci(root, release, sha)
    if not (root / "AGENTS.md").exists():
        (root / "AGENTS.md").write_text(guide(root))
    if not (root / "CLAUDE.md").exists():
        (root / "CLAUDE.md").write_text("@AGENTS.md\n")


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
