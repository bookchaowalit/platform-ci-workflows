# Repository standard

How every repository of the owner is laid out, so that anyone who knows one knows them all. The same
rules hold for public and private repositories; client repositories do not follow it.
`scripts/repo_standard.py check <checkout>` tells what a repository is missing, `apply` adds it.

## Every repository

| Part | Rule |
|---|---|
| `README.md` | what it is, how it is laid out, how to run it |
| `AGENTS.md`, `CLAUDE.md` | the working rules and the commands; `CLAUDE.md` holds `@AGENTS.md` |
| `.editorconfig` | the file here, unchanged |
| `.gitignore` | keeps environment files out |
| CI | the shared workflows of this repository, pinned to a release commit; the `security` scan always runs |
| Lockfile | committed; CI installs from it and never changes it |

## Node

| Script | Does |
|---|---|
| `lint` | ESLint where the repository has it (Next.js apps), otherwise Biome |
| `format`, `format:check` | Prettier next to ESLint, Biome where Biome lints. TypeScript and JavaScript, line width 100, the rest is the tool's default. Not CSS: tests read some style sheets as text |
| `typecheck` | `tsc --noEmit` |
| `test` | the whole suite, once |
| `build` | where there is something to build |
| `check` | all of the above, in the order CI runs them. Run it before every push |

`.nvmrc` names the Node version CI uses (or CI names its own file with `node-version-file`). New Biome projects start from [`biome.json`](biome.json): the recommended rules without two that judge style
(`noNonNullAssertion`, `noAssignInExpressions`) and one strict TypeScript already covers (`noImplicitAnyLet`). It does not sort imports: their order can matter. ESLint projects get no `biome.json`: `ci-node` runs `biome ci`
instead of the `lint` script when it finds one.

## Python

- uv installs from `uv.lock` (or from pinned requirements); `python-version` in CI is the version production runs.
- Ruff lints and formats. A repository keeps its own rules; one without rules gets [`ruff.toml`](ruff.toml).
- CI runs `ruff check`, `ruff format --check`, the type checker when configured, and the tests.
  `format-check: false` is not used.

## Other languages

Their own formatter (`dart format`, `swift format`, `gofmt`, `terraform fmt`), with the shared `.editorconfig`.

## Files left out of the formatter

- Output, vendored files and files another tool writes (`design-floor/`, `generated/`).
- Files an open pull request changed on the day the formatter came in. They are listed under their own
  comment in `.prettierignore`, `biome.json` or the Ruff config. When that pull request is merged, delete
  the line and run `format`.

## Exceptions

Write an exception, with its reason, next to the setting it changes. A repository that cannot meet a rule
says so in its `AGENTS.md`.
