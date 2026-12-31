"""scripts/repo_standard.py on made-up repositories. Usage: python tests/repo_standard_test.py (needs PyYAML, git)."""

import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import repo_standard as rs  # noqa: E402

SHA = "b" * 40
USES = "    uses: bookchaowalit/platform-ci-workflows/.github/workflows/{}.yml@" + "a" * 40 + " # v1.1.1\n"


class Standard(unittest.TestCase):
    def setUp(self):
        real, rs.formats = rs.formats, lambda uses: SHA in uses
        self.addCleanup(setattr, rs, "formats", real)
        self.locked = []  # stands in for npm and pnpm, which need the registry
        self.addCleanup(setattr, rs, "update_lockfile", rs.update_lockfile)
        rs.update_lockfile = self.lock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def write(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text if isinstance(text, str) else json.dumps(text, indent=2))

    def ci(self, *calls):
        self.write({".github/workflows/ci.yml": "name: CI\njobs:\n" + "".join(
            f"  j{i}:\n" + USES.format(name) + extra for i, (name, extra) in enumerate(calls))})

    def lock(self, folder, pm):
        self.locked.append((folder, pm))
        if (folder / "package-lock.json").exists():
            (folder / "package-lock.json").write_text(json.dumps({"packages": {"": rs.package(folder)}}))

    def gaps(self):
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        return rs.check(self.root)

    def test_eslint_app_reaches_the_standard_and_a_second_run_changes_nothing(self):
        self.ci(("ci-node", '    with:\n      node-version: "24"\n'), ("security", ""), ("design-floor", ""))
        self.write({"README.md": "x\n", "package-lock.json": {}, "tsconfig.json": {}, "app/page.tsx": "", "app/[id]/a.ts": "", "app/a.py": "",
                    "package.json": {"scripts": {"lint": "eslint", "test": "vitest run", "build": "next build"},
                                     "devDependencies": {"eslint": "^9"}}})
        self.assertTrue(self.gaps())
        rs.apply(self.root, "v9.9.9", SHA, ["app/page.tsx", "app/[id]/a.ts", "app/a.py", "gone.ts"])
        self.assertEqual(self.gaps(), [])
        scripts = rs.package(self.root)["scripts"]
        self.assertEqual(scripts["check"], "npm run format:check && npm run lint && npm run typecheck && npm run test && npm run build")
        self.assertEqual((self.root / ".nvmrc").read_text(), "24\n")
        ignore = (self.root / ".prettierignore").read_text()
        self.assertIn("\n/app/\\[id\\]/a.ts\n/app/page.tsx\n", ignore)
        self.assertNotIn("gone.ts", ignore)
        self.assertNotIn("a.py", ignore)
        ci = (self.root / ".github/workflows/ci.yml").read_text()
        self.assertEqual(ci.count(SHA + " # v9.9.9"), 2)
        self.assertIn("design-floor.yml@" + "a" * 40, ci)  # its checker gets stricter: moved on its own
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".git/" not in str(p)}
        rs.apply(self.root, "v9.9.9", SHA)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(self.locked, [(self.root, "npm")])  # only when a dependency was added

    def test_a_project_without_a_linter_gets_biome(self):
        self.ci(("ci-node", ""), ("security", ""))
        self.write({"README.md": "x\n", "package-lock.json": {}, "yarn.lock": "", "prettier.config.js": "", "src/a.ts": "",
                    "package.json": {"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "5"}}})
        rs.apply(self.root, "v9.9.9", SHA, ["src/a.ts"])
        self.assertEqual(self.gaps(), [])
        self.assertEqual(json.loads((self.root / "biome.json").read_text())["formatter"]["includes"], ["**", "!src/a.ts"])
        self.assertFalse((self.root / ".prettierrc.json").exists())

    def test_python_turns_the_format_check_on_and_leaves_open_work_alone(self):
        self.ci(("ci-python", "    with:\n      format-check: false # follow-up\n      python-version: \"3.12\"\n"), ("security", ""))
        self.write({"README.md": "x\n", "pyproject.toml": '[project]\nname = "x"\n\n[tool.ruff]\nline-length = 120\n',
                    "package.json": {"devDependencies": {"railway": "^3"}}, "src/a.py": "", "src/b.py": ""})
        self.assertIn("CI does not check the Python format", self.gaps())
        rs.apply(self.root, skip=["src/a.py"])
        self.assertEqual(self.gaps(), [])
        self.assertIn('[tool.ruff.format]', (self.root / "pyproject.toml").read_text())
        self.assertIn('    "src/a.py",\n', (self.root / "pyproject.toml").read_text())
        self.assertNotIn("scripts", rs.package(self.root))  # Railway config only: not a Node project
        guide = (self.root / "AGENTS.md").read_text()
        self.assertIn("uvx ruff@0.17.1 format --check .", guide)
        self.assertIn("Python 3.12", guide)

    def test_an_environment_file_in_git_and_a_stale_lockfile_are_named(self):
        self.ci(("ci-node", ""), ("security", ""))
        self.write({"README.md": "x\n", ".env.production": "", ".env.example": "", "package.json": {"devDependencies": {"vitest": "5"}},
                    "package-lock.json": {"packages": {"": {"devDependencies": {"vitest": "5"}}}}})
        rs.apply(self.root)
        self.write({"package-lock.json": {"packages": {"": {"devDependencies": {"vitest": "5"}}}}})  # someone's old one
        subprocess.run(["git", "-C", str(self.root), "add", "-Af"], check=True)
        self.assertEqual(rs.check(self.root), [".env.production is in Git", "the pinned ci-node does not check the format",
                                               "the lockfile is behind package.json"])

    def test_a_setting_on_a_shared_line_is_left_for_a_person(self):
        self.ci(("ci-python", "    with: {working-directory: api, format-check: false}\n"), ("security", ""))
        self.write({"api/a.py": "", "README.md": "x\n"})
        with self.assertRaises(SystemExit):
            rs.apply(self.root)

    def test_the_last_input_takes_its_with_along(self):
        self.ci(("ci-python", "    with:\n      format-check: false\n"), ("security", ""))
        self.write({"a.py": "", "README.md": "x\n"})
        rs.apply(self.root)
        self.assertNotIn("with:", (self.root / ".github/workflows/ci.yml").read_text())
        self.assertEqual(self.gaps(), [])

    def test_the_guide_shows_the_commands_of_the_repositorys_own_jobs(self):
        self.write({".github/workflows/ci.yml": """jobs:
  app:
    defaults: {run: {working-directory: ./ios}}
    steps:
      - run: swift test
      - run: |
          echo hello
          swift build -c release
          swift test
      - run: flutter test --token ${{ secrets.X }}
"""})
        guide = rs.guide(self.root)
        self.assertIn("swift test  # in ios/\nswift build -c release  # in ios/\n```", guide)
        self.assertNotIn("flutter", guide)

    def test_a_matrix_is_read_run_by_run(self):
        self.write({"README.md": "x\n", "ruff.toml": "", "sources/fx/a.py": "", "sources/defi/a.py": "", ".github/workflows/ci.yml": """jobs:
  s:
    strategy:
      matrix:
        python-version: ["3.9", "3.13"]
        source: [fx, defi]
        include:
          - source: fx
            cli: fx-data
          - source: defi
            cli: defi-data
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@%s
    with:
      working-directory: sources/${{ matrix.source }}
      python-version: ${{matrix.python-version}}
      test-command: ${{ matrix.cli }} check
""" % ("a" * 40)})
        self.assertEqual([(e["folder"], e["python"], e["test"]) for e in rs.commands(self.root)],
                         [("sources/fx", "3.13", "fx-data check"), ("sources/defi", "3.13", "defi-data check")])
        self.assertNotIn("matrix", rs.guide(self.root))

    def test_include_and_exclude_decide_which_projects_a_matrix_has(self):
        uses = "    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@" + "a" * 40
        with_ = "\n    with:\n      working-directory: ./${{ matrix.d }}\n"
        self.write({".github/workflows/a.yml": "jobs:\n  a:\n    strategy: {matrix: {include: [{d: one}, {d: two}]}}\n" + uses + with_,
                    ".github/workflows/b.yml": "jobs:\n  b:\n    strategy: {matrix: {d: [three, gone], exclude: [{d: gone}]}}\n" + uses + with_})
        self.assertEqual([d for d, _ in rs.python_folders(self.root)], ["one", "two", "three"])

    def test_a_matrix_known_only_while_ci_runs_keeps_the_job(self):
        inputs = {"working-directory": "${{ matrix.d }}", "python-version": "${{ matrix.py }}"}

        def runs(matrix):
            return rs.matrix_runs({"strategy": {"matrix": matrix}, "with": inputs})
        later = "${{ fromJSON(needs.a.outputs.b) }}"
        self.assertEqual(runs({"include": later}), [inputs])
        self.assertEqual(runs({"d": later}), [inputs])
        self.assertEqual(runs({"d": later, "py": ["3.12"], "exclude": later}), [{**inputs, "python-version": "3.12"}])
        self.assertEqual(runs({"d": later, "include": [{"d": "one"}]}), [inputs, {**inputs, "working-directory": "one"}])

    def test_a_node_job_without_a_project_is_named(self):
        self.ci(("ci-node", "    with:\n      working-directory: gone\n"), ("ci-node", "    with:\n      working-directory: web\n"))
        self.write({"web/package.json": {"scripts": {"build": "x"}}})
        subprocess.run(["git", "-C", str(self.root), "add", "-A"], check=True)
        named = [g for g in rs.check(self.root) if "no package.json" in g]
        self.assertEqual(named, ["gone: CI runs ci-node here, and there is no package.json"])

    def test_the_guide_names_the_tools_and_node_ci_uses(self):
        self.write({"requirements-dev.txt": "ruff==0.16.0\n", "a.py": "", "package.json": {"engines": {"node": ">=24"}}})
        self.ci(("ci-python", ""))
        self.assertEqual(rs.commands(self.root)[0]["lint"], "uv run --no-sync ruff check .")
        self.assertEqual(rs.node_version(self.root, {"node-version-file": "package.json"}), ">=24")
        self.write({".nvmrc": "24\n"})
        self.assertEqual((rs.node_version(self.root, {}), rs.node_version(self.root, {"working-directory": "."})), ("24", "22"))

    def test_a_folder_spelled_with_a_dot_finds_its_lockfile(self):
        self.ci(("ci-node", "    with:\n      working-directory: ./web\n"), ("security", ""))
        self.write({"README.md": "x\n", "web/package.json": {"devDependencies": {"vitest": "5"}}, "web/package-lock.json": {}})
        rs.apply(self.root)
        self.assertNotIn("web: no lockfile", self.gaps())

    def test_nothing_outside_the_checkout_is_written(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        other = pathlib.Path(outside.name)
        (other / "package.json").write_text('{"scripts": {"test": "x"}}')
        (self.root / "link").symlink_to(other)
        for folder in (str(other), "../" + other.name, "link"):
            self.ci(("ci-node", f"    with:\n      working-directory: {folder}\n"))
            with self.assertRaises(SystemExit):
                rs.apply(self.root)
        (self.root / ".github/workflows/ci.yml").unlink()
        (self.root / "CLAUDE.md").symlink_to(other / "CLAUDE.md")
        with self.assertRaises(SystemExit):
            rs.apply(self.root)
        self.assertEqual([p.name for p in other.iterdir()], ["package.json"])

    def test_commands_follow_the_inputs_of_ci(self):
        self.ci(("ci-node", '    with:\n      lint-command: make lint\n      test-command: ""\n      build-command: make build\n'),
                ("ci-python", "    with:\n      working-directory: api\n"))
        self.write({"package.json": {"scripts": {"test": "x", "format:check": "x"}}, "tsconfig.json": {},
                    "api/pyproject.toml": "[tool.mypy]\n"})
        node, python = rs.commands(self.root)
        self.assertEqual([node.get(k) for k in ("format:check", "lint", "typecheck", "test", "build")],
                         ["npm run format:check", "make lint", "npm exec --no -- tsc --noEmit", None, "make build"])
        self.assertEqual(python["typecheck"], "uv run --no-sync --with mypy==2.4.0 mypy .")

    def test_a_failed_lockfile_update_leaves_nothing_half_done(self):
        self.ci(("ci-node", ""), ("security", ""))
        self.write({"README.md": "x\n", "package.json": {"devDependencies": {"vitest": "5"}},
                    "package-lock.json": {"packages": {"": {"devDependencies": {"vitest": "5"}}}}})
        before = (self.root / "package.json").read_text()

        def fail(folder, pm):
            raise subprocess.CalledProcessError(1, pm)

        rs.update_lockfile = fail
        with self.assertRaises(subprocess.CalledProcessError):
            rs.apply(self.root)
        self.assertEqual((self.root / "package.json").read_text(), before)
        rs.update_lockfile = self.lock
        rs.apply(self.root)
        self.assertNotIn("the lockfile is behind package.json", self.gaps())
        self.write({"package-lock.json": {}})  # left behind by an earlier run
        rs.apply(self.root)
        self.assertNotIn("the lockfile is behind package.json", self.gaps())

    def test_a_retry_takes_the_newest_skip_list(self):
        self.write({"README.md": "x\n", "a.js": "", "b.js": "", "package-lock.json": {},
                    "package.json": {"devDependencies": {"eslint": "9"}}})

        def fail(folder, pm):
            raise subprocess.CalledProcessError(1, pm)

        rs.update_lockfile = fail
        with self.assertRaises(subprocess.CalledProcessError):
            rs.apply(self.root, skip=["a.js"])
        rs.update_lockfile = self.lock
        rs.apply(self.root, skip=["b.js"])
        ignore = (self.root / ".prettierignore").read_text()
        self.assertEqual(ignore.count(rs.SKIP_HEAD), 1)
        self.assertIn("\n/b.js\n", ignore)
        self.assertNotIn("/a.js", ignore)

    def test_a_failed_update_undoes_every_file_of_the_run(self):
        self.ci(("ci-node", "    with:\n      working-directory: web\n"))
        manifest = {"devDependencies": {"vitest": "5"}}
        self.write({"a.js": "", "web/b.js": "", "web/c.js": "", "package.json": manifest, "package-lock.json": {},
                    "web/package.json": manifest, "web/package-lock.json": {}})

        def files():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and ".git/" not in str(p)}

        def fail(folder, pm):  # the first folder goes well, the second does not
            if folder == self.root:
                raise subprocess.CalledProcessError(1, pm)
            self.lock(folder, pm)

        before = files()
        rs.update_lockfile = fail
        with self.assertRaises(subprocess.CalledProcessError):
            rs.apply(self.root, skip=["a.js", "web/b.js"])
        self.assertEqual(files(), before)
        rs.update_lockfile = self.lock
        rs.apply(self.root, skip=["web/c.js"])
        self.assertNotIn("!a.js", (self.root / "biome.json").read_text())
        self.assertEqual(json.loads((self.root / "web/biome.json").read_text())["formatter"]["includes"], ["**", "!c.js"])

    def test_check_names_a_stale_pnpm_lockfile(self):
        stale = "the lockfile is behind package.json"
        self.ci(("ci-node", ""))
        self.write({"package.json": {"devDependencies": {"a": "2"}, "peerDependencies": {"p": "1"}},
                    "pnpm-lock.yaml": "importers:\n  .:\n    devDependencies:\n      a: {specifier: '1', version: '1'}\n"})
        self.assertIn(stale, self.gaps())
        # Current, with an override and a peer the way pnpm records them.
        self.write({"pnpm-lock.yaml": "settings: {autoInstallPeers: true}\noverrides: {'a@<3': '3'}\nimporters:\n  .:\n"
                    "    dependencies:\n      p: {specifier: '1', version: '1'}\n    devDependencies:\n      a: {specifier: '3', version: '3'}\n"})
        self.assertNotIn(stale, self.gaps())

    def test_a_peer_that_is_optional_too_is_locked_once(self):
        self.write({"pnpm-lock.yaml": "settings: {autoInstallPeers: true}\nimporters:\n  .:\n"
                    "    optionalDependencies:\n      p: {specifier: '1', version: '1'}\n"})
        self.assertFalse(rs.lock_behind(self.root, {"optionalDependencies": {"p": "1"}, "peerDependencies": {"p": "1"}}))
        self.assertFalse(rs.lock_behind(self.root, {k: {"p": "1"} for k in ("dependencies", "devDependencies", "optionalDependencies")}))

    def test_an_uncommitted_lockfile_does_not_hide_the_committed_one(self):
        self.ci(("ci-node", ""))
        self.write({"package.json": {"devDependencies": {"a": "2"}}, "package-lock.json": {}})
        self.gaps()
        self.write({"pnpm-lock.yaml": "importers:\n  .:\n    devDependencies:\n      a: {specifier: '2', version: '2'}\n"})
        self.assertIn("the lockfile is behind package.json", rs.check(self.root))

    def test_a_shared_with_block_is_left_for_a_person(self):
        uses = "    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@" + "a" * 40 + "\n"
        for more in ("", "      python-version: '3.12'\n"):  # the block would go, or lose the other job's input
            ci = ("jobs:\n  a:\n" + uses + "    with: &w\n      format-check: false\n" + more
                  + "  b:\n    uses: someone/else/.github/workflows/x.yml@v1\n    with: *w\n")
            self.write({"a.py": "", ".github/workflows/ci.yml": ci})
            with self.assertRaises(SystemExit):
                rs.apply(self.root)
            self.assertEqual((self.root / ".github/workflows/ci.yml").read_text(), ci)
            self.assertFalse((self.root / "ruff.toml").exists())

    def test_a_job_may_be_called_off(self):
        self.write({"a.py": "", ".github/workflows/ci.yml": "jobs:\n  off:\n    strategy: {matrix: {fmt: [false]}}\n" + USES.format("ci-python")
                    + "    with:\n      format-check: ${{ matrix.fmt }}\n"})
        rs.apply(self.root)
        self.assertNotIn("format-check", (self.root / ".github/workflows/ci.yml").read_text())

    def test_one_file_that_cannot_be_put_back_does_not_stop_the_rest(self):
        self.write({"package.json": {"devDependencies": {"vitest": "5"}}, "package-lock.json": {}})
        before = (self.root / "package.json").read_text()

        def fail(folder, pm):  # a folder in the place of the file: nobody can write it, root included
            (folder / ".editorconfig").unlink()
            (folder / ".editorconfig").mkdir()
            raise subprocess.CalledProcessError(1, pm)

        rs.update_lockfile = fail
        with contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(subprocess.CalledProcessError):
            rs.apply(self.root)
        self.assertIn(".editorconfig: not put back", said.getvalue())
        self.assertEqual((self.root / "package.json").read_text(), before)

    def test_check_asks_for_the_tests_ci_requires(self):
        gap = "no `test` script, and CI requires one"
        self.write({"package.json": {"scripts": {"lint": "x"}}})
        self.ci(("ci-node", ""), ("ci-node", "    with:\n      require-tests: true\n"))
        self.assertIn(gap, self.gaps())
        self.ci(("ci-node", "    with:\n      require-tests: true\n      test-command: make test\n"))
        self.assertNotIn(gap, self.gaps())
        self.ci(("ci-node", "    with:\n      require-tests: true\n"))
        self.write({"package.json": {"scripts": {"test": "x"}}})
        self.assertNotIn(gap, self.gaps())

    def test_a_format_check_a_matrix_turns_off_is_turned_on(self):
        self.write({"a.py": "", "ruff.toml": "", ".github/workflows/ci.yml": """jobs:
  s:
    strategy: {matrix: {include: [{py: "3.13", fmt: true}, {py: "3.12", fmt: false}]}}
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@%s
    with:
      python-version: ${{ matrix.py }}
      format-check: ${{ matrix.fmt }}
""" % ("a" * 40)})
        self.assertIn("CI does not check the Python format", self.gaps())
        self.assertNotIn("format:check", rs.commands(self.root)[0])
        rs.apply(self.root)
        self.assertNotIn("CI does not check the Python format", self.gaps())
        self.assertNotIn("format-check", (self.root / ".github/workflows/ci.yml").read_text())
        self.assertIn("format:check", rs.commands(self.root)[0])

    def test_python_coverage_follows_ci(self):
        self.ci(("ci-python", '    with:\n      coverage-threshold: "80"\n'))
        self.write({"pyproject.toml": '[project]\ndependencies = ["pytest-cov>=7"]\n'})
        gate = "uv run --no-sync python -m coverage report --show-missing --precision=2 --fail-under=80"
        clean = "rm -f .coverage .coverage.* && "
        self.assertEqual(rs.commands(self.root)[0]["test"], clean + "uv run --no-sync python -m pytest -q --cov --cov-report= && " + gate)
        self.ci(("ci-python", '    with:\n      test-command: "make test # all"\n      coverage-threshold: "80"\n'))
        self.assertEqual(rs.commands(self.root)[0]["test"], clean + "bash -eo pipefail -c 'make test # all' && " + gate)
        self.ci(("ci-python", "    with:\n      coverage-threshold: 80; id\n"))
        self.assertTrue(rs.commands(self.root)[0]["test"].endswith("--fail-under='80; id'"))
        self.write({"requirements.txt": "x\n", "requirements-lint.txt": "pytest-cov\n"})  # CI installs the first only
        self.assertIn("--with pytest-cov==7.1.0 python -m pytest", rs.commands(self.root)[0]["test"])

    def test_the_lockfile_is_judged_group_by_group(self):
        self.write({"pnpm-lock.yaml": "importers:\n  .:\n    devDependencies:\n      a: {specifier: '1', version: '1'}\n"})
        self.assertFalse(rs.lock_behind(self.root, {"devDependencies": {"a": "1"}}))
        self.assertTrue(rs.lock_behind(self.root, {"dependencies": {"a": "1"}}))
        self.assertTrue(rs.lock_behind(self.root, {"devDependencies": {"a": "1"}, "optionalDependencies": {"b": "1"}}))

    def test_a_matrix_with_nothing_left_runs_nothing_and_expressions_are_not_commands(self):
        self.assertEqual(rs.matrix_runs({"strategy": {"matrix": {"d": ["a"], "exclude": [{"d": "a"}]}}}), [])
        self.ci(("ci-node", "    with:\n      build-command: make ${{ vars.MODE }}\n"))
        self.write({"package.json": {"scripts": {"test": "x"}}})
        self.assertEqual(rs.commands(self.root)[0]["build"], "# CI only: make ${{ vars.MODE }}")

    def test_coverage_and_build_follow_ci(self):
        self.ci(("ci-node", '    with:\n      coverage-threshold: "80"\n'))
        self.write({"package.json": {"scripts": {"test": "x", "build": "x"}, "devDependencies": {"vitest": "5"}}})
        node = rs.commands(self.root)[0]
        self.assertTrue(node["test"].startswith("npm exec --no -- vitest run --coverage.enabled=true"))
        self.assertNotIn("build", node)

    def test_an_unpinned_call_is_named(self):
        self.write({"README.md": "x\n", ".github/workflows/ci.yml":
                    "jobs:\n  s:\n    uses: bookchaowalit/platform-ci-workflows/.github/workflows/security.yml@main\n"})
        rs.apply(self.root)
        self.assertEqual(self.gaps(), ["security is not pinned to a commit"])

    def test_what_a_repository_wrote_itself_is_kept(self):
        self.ci(("security", ""))
        self.write({"README.md": "x\n", "AGENTS.md": "mine\n", "CLAUDE.md": "mine too\n", ".gitignore": ".env*\n"})
        rs.apply(self.root)
        self.assertEqual(self.gaps(), [])
        self.assertEqual((self.root / "AGENTS.md").read_text(), "mine\n")
        self.assertEqual((self.root / ".gitignore").read_text(), ".env*\n")

    def test_details_a_review_found(self):
        self.write({".github/workflows/ci.yml": """jobs:
  api:
    with:
      working-directory: api
      format-check: false
    uses: "bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@%s"
  other:
    uses: someone/else/.github/workflows/x.yml@v1
    with:
      format-check: false
  web:
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-node.yml@%s # v1.1.1
    with:
      node-version-file: .node-version
      format-command: ""
  security:
    if: ${{ false }}
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/security.yml@x
""" % ("a" * 40, "a" * 40), "ruff.toml": "line-length = 120\n", "api/a.py": "", ".node-version": "24\n", ".prettierignore": "x/\n",
                    "yarn.lock": "", "a.js": "", "package.json": {"scripts": {"test": "x"}, "devDependencies": {"eslint": "9"}},
                    ".gitignore": ".env\n", "README.md": "x\n"})
        self.assertIn(".gitignore lets .env files in", self.gaps())
        rs.apply(self.root, "v9.9.9", SHA, ["api/a.py", "a.js"])
        self.assertEqual(self.gaps(), ["the shared security scan does not run", "no lockfile", "CI skips the format check"])
        self.assertIn("Node 24:", (self.root / "AGENTS.md").read_text())
        ci = (self.root / ".github/workflows/ci.yml").read_text()
        self.assertIn(f'ci-python.yml@{SHA}" # v9.9.9', ci)
        self.assertEqual(ci.count("format-check: false"), 1)  # the other workflow's own input stays
        self.assertIn('"api/a.py"', (self.root / "ruff.toml").read_text())
        self.assertIn("\n/a.js\n", (self.root / ".prettierignore").read_text())
        self.assertFalse((self.root / ".nvmrc").exists())
        self.assertEqual(rs.package(self.root)["scripts"]["lint"], "eslint .")


if __name__ == "__main__":
    unittest.main()
