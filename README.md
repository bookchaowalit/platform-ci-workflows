# platform-ci-workflows

Reusable GitHub Actions workflows (`workflow_call`) for the CI and security baseline of
`bookchaowalit` repositories (DevSecOps Phase 1). Client repositories do not use these: they
get no CI/CD.

| Workflow | Does |
|---|---|
| [`ci-node.yml`](.github/workflows/ci-node.yml) | npm/pnpm install (lockfile required), format check, Biome or ESLint, typecheck, Vitest / `test` script, optional coverage gate, optional build |
| [`ci-python.yml`](.github/workflows/ci-python.yml) | uv install, Ruff lint + format check, mypy or pyright, pytest (or a custom test command), optional coverage gate |
| [`security.yml`](.github/workflows/security.yml) | Gitleaks, Semgrep CE, OSV-Scanner, Trivy fs (vuln + IaC misconfig) |
| [`deploy-railway.yml`](.github/workflows/deploy-railway.yml) | CD after CI passes on `main`: `mode: verify` (v1.3.0) waits for the deployment Railway makes itself and checks it, read-only; `mode: deploy` (v1.2.0) asks Railway to deploy that exact commit. Both smoke-test (health + commit) and fail loudly with a rollback command |
| [`deploy-vercel.yml`](.github/workflows/deploy-vercel.yml) | The same for a Vercel project, through the REST API with `gitSource` at the commit SHA (no CLI, no upload). Approved by the owner on 2026-11-28 (D9) for web-starter: the template's `ci.yml` gains a caller at v1.6.6 after `web`, `security` and `design-floor`, gated by `vars.CD_DEPLOY` (G1; no repository deploys through it yet). Callers must turn off Vercel Git auto-deploy on `main` first (`git.deploymentEnabled.main: false`) |
| [`image-scan.yml`](.github/workflows/image-scan.yml) | Builds the Dockerfile, exports the image as a tarball and scans it with Trivy (OS and language packages inside the image). Public repos: hosted runner. Private repos: runner `["self-hosted","linux","x64","docker"]` (rootless podman on the homelab box). `fail-on-findings: false` = report only (job summary + artifact) while a repo fixes its base image (v1.6.1). Opt-in (v1.6.0) |
| [`design-floor.yml`](.github/workflows/design-floor.yml) | ADR-0007 design floor: builds the app, then runs the pinned checker (WCAG 2.2 AA floor, Thai typography, five widths) against its `design-floor.json`; report and screenshots as an artifact. Opt-in (v1.4.0; checker 1.1.0 since v1.5.0) |

[`mobile-try/`](mobile-try/README.md) is not a reusable workflow: it builds our public mobile apps for private
testing and opens each one on an Android emulator and an iPhone simulator.

Everything runs as pinned binaries or pinned packages, without Docker, so the same workflows
run on GitHub-hosted runners and on the Railway self-hosted runner.

## Where jobs run

| Repository | `runner` input | PostgreSQL |
|---|---|---|
| Public | `'"ubuntu-24.04"'` (default) | `postgres: true` starts the VM's preinstalled server |
| Private | `'["self-hosted","linux","x64","railway"]'` | `postgres: true` runs `start-postgres` (PostgreSQL 17 baked into the runner image) |
| Private, image build/scan | `'["self-hosted","linux","x64","docker"]'` (only `image-scan.yml`) | — |

The `railway` label is a name kept from the first runner host so callers did not have to change;
those jobs no longer run on Railway. Since 2026-11-10 (owner decision: save the Railway cost) the
private runners are Docker containers on the Fedora homelab box: `ci-runner-local` and
`ci-runner-local-2` run `local-<repo>` and `local2-<repo>` (labels
`self-hosted,linux,x64,railway,local`, two jobs per repository at a time, no Docker socket, no
mount of the host's home), and a rootless-podman service runs `docker-<repo>` runners (labels
`self-hosted,linux,x64,docker`) for image builds and scans. The Railway service `runner-multi`
is stopped and its `railway-*` runners are offline; it is a manual fallback
(`railway redeploy -s runner-multi`) if Fedora is down, otherwise jobs wait in the queue.

The hosted image is pinned to `ubuntu-24.04` rather than `ubuntu-latest`, which GitHub moves to
Ubuntu 26 from 2026-10-19; moving to a newer image is a deliberate change here, not a surprise.
Private repositories never run on the owner's workstation. The runner image, the hosts and their
pitfalls are in
[`platform-ops-cli/infra/ci-runner`](https://github.com/bookchaowalit/platform-ops-cli/tree/main/infra/ci-runner).
The `railway` runners have no Docker, so `services:` containers, Testcontainers and ZAP are
deferred to a later phase (G2; see the ADR in `architecture-docs`); image builds and scans use the
`docker` runners through `image-scan.yml`.

`ci-python` keeps the uv cache in a per-job directory (`runner.temp`) on every runner (v1.6.8; v1.6.9 skips the save when a job never called uv;
v1.6.7 turned the Actions cache off on self-hosted runners instead). A self-hosted runner otherwise
uses its persistent `/root/.cache/uv`, shared by every job and repository, so the saved cache held
every repository's packages (1–2 GB) and restoring or saving it hung for 10+ minutes.

With `postgres: true`, every job gets a fresh database `ci_<run>_<attempt>_<n>` and
`DATABASE_URL=postgresql://postgres@127.0.0.1:5432/<that database>` is exported. The database is
dropped when the job ends, and leftovers from cancelled runs are dropped at the next start (the
runner container and its PostgreSQL persist between jobs). Map it to the name your tests read inside `test-command`, for example
`CRM_TEST_DATABASE_URL="$DATABASE_URL" python -m unittest`.

## Usage

Reference the workflows by **commit SHA** with the tag as a comment; Renovate keeps both up to date.

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true
jobs:
  web:
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-node.yml@<sha> # v1.0.0
    with:
      working-directory: apps/web
      build-command: npm run build
  api:
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/ci-python.yml@<sha> # v1.0.0
    with:
      working-directory: services/api
  security:
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/security.yml@<sha> # v1.0.0
```

For a private repository add `runner: '["self-hosted","linux","x64","railway"]'` to every job.
A personal-account private repository needs its own runner service in the Railway
`ci-runners` project first. Because one repo-scoped runner takes one job at a time, jobs queue
on it rather than running in parallel.

### `auto` defaults

Each step's command input defaults to `auto`, which detects the tool from the files in
`working-directory`; pass a command to override it, or `""` to skip the step.

- **pnpm**: the version comes from `packageManager` in `package.json`, or the `pnpm-version` input.
- **Node lint**: `biome ci .` when `biome.json(c)` exists, else the `lint` script, else skipped with a warning.
- **Node format**: the `format:check` script when there is one (v1.9.0).
- **Node typecheck**: the `typecheck` script, else `tsc --noEmit` when `tsconfig.json` exists.
- **Python install** uses `uv sync --locked --all-extras` when the checkout has `uv.lock`.
  CI stops if the lockfile no longer matches the project metadata. Update it with `uv lock`.
  With a requirements file, the workflow uses `uv pip install -r`. For a package without
  those files it uses `uv pip install -e ".[dev]"`.
- **Python lint**: `ruff check` and `ruff format --check` (`format-check: false` turns off the latter).
  A `ruff.toml` / `[tool.ruff]` in the repository decides the rule set.
- **Python typecheck**: mypy when `[tool.mypy]` / `mypy.ini` exists, pyright when
  `[tool.pyright]` / `pyrightconfig.json` exists, else skipped with a warning.
- **Python tests**: `python -m pytest -q`.

A tool installed in the project's own environment wins over the pinned default, so a repository can pin its own Ruff.

### Tests and coverage gate (TDD standard)

Both gates are **off by default**, so existing callers do not change. Turn them on per repository
as it adopts the TDD + SDD standard (ADR-0004 in `architecture-docs`).

| Input | Workflow | Effect |
|---|---|---|
| `require-tests: true` | `ci-node` | With `test-command: auto`, `package.json` must have a `test` script. This also applies when coverage runs Vitest or Jest directly. (pytest already fails when it collects no tests.) |
| `coverage-threshold: "80"` | `ci-node` | Runs `vitest run` (needs `@vitest/coverage-v8` or `-istanbul`; Vitest wins when both are listed) or `jest` directly with coverage. The gate compares the proportion of covered **lines** with the threshold. The json-summary percentage must agree with the counts within 0.01 percentage points. If the `test` script adds flags, env or a wrapper (`--project`, `NODE_OPTIONS`, dotenv), pass a custom `test-command` that writes `coverage/coverage-summary.json` (json-summary reporter). Set `test.coverage.include` (Vitest) or `collectCoverageFrom` (Jest), or files no test imports are left out of the total |
| `coverage-threshold: "80"` | `ci-python` | Runs `pytest --cov` (installs pinned `pytest-cov` if missing) and gates **total** coverage with `coverage report --precision=2 --fail-under`. At an 80% threshold, 79.5% fails and 79.996% rounds to 80.00% and passes. A 100% threshold requires full coverage. Set `[tool.coverage.run] source` so only your code is measured and unimported files still count. A custom `test-command` must leave `.coverage` data. Run `coverage combine` after `coverage run -p` |
| `max-skipped: "0"` | both | The most tests that may be skipped (v1.9.0). More fail the job, and so does a run whose result cannot be read (pytest, unittest, Vitest, Jest, `node --test` and Playwright are; in a command that starts several runners, one whose result cannot be read is not noticed; a command that runs Playwright more than once should use the same reporters each time, or the count can be off). Without it the job only says how many were skipped |

Without any input, a run in which **every** test was skipped fails, and each run writes
`test-evidence: passed=… failed=… skipped=…` to its log and summary. The hub's `quality_matrix.py` reads that line.

Both workflows reject a coverage threshold paired with an empty `test-command`.

The threshold is a number from 0 to 100. Coverage files left in the checkout are deleted before
the tests run, so only this run's data counts. Each run writes a coverage table to the job summary,
and when coverage is 2 or more points above the threshold the job adds a notice to raise it
(the ratchet rule of ADR-0004); the notice never fails the job.
Choose the starting threshold just below the repository's current coverage, then raise it; never
lower it without a recorded exception.

### Security policy

| Scanner | Fails when | Scope |
|---|---|---|
| Gitleaks | any secret | PR: the PR's commits. Push: the pushed range. Otherwise: full history. Merge-commit diffs included |
| Semgrep CE (`p/default`) | PR: a finding the PR introduces (only new findings are reported). Full scans on `main`: every finding reported, not failing unless `semgrep-block-full-scan: true`. Parse errors/timeouts raise a warning. uv (setup and runs) ignores the checkout's `uv.toml`, `pyproject.toml`, `.python-version` and `.venv` (v1.6.6) | whole checkout |
| OSV-Scanner | any known vulnerability, or a lockfile it could not parse | every lockfile / manifest |
| Trivy fs | fixable `HIGH`/`CRITICAL` vuln or misconfiguration. The vulnerability DB is downloaded in its own step (3 tries; skipped when `vuln` is off; one cache entry per DB build), so a slow cold download on a shared runner host cannot time out the scan, which gets `--timeout 10m` (v1.6.4) | whole checkout, minus `node_modules` and `.venv`. The checkout's `trivy.yaml` is never read (the DB download too since v1.8.3); on a pull request `.trivyignore(.yaml)` comes from the base commit, so a PR cannot suppress its own findings (v1.6.13; `image-scan.yml` too since v1.8.3) |

Every scanner uploads its SARIF report as a workflow artifact, kept 14 days in a public repository
and 3 in a private one (design-floor reports: 14 and 7), because private repositories share a small
storage quota. A report that cannot be stored is a warning; the scan step alone decides the job. Code-scanning upload is
not used, because private repositories on the free plan cannot receive it.

Suppress a finding only with a written reason, in the repository's own file:
`.gitleaksignore` (fingerprint), `# nosemgrep: <rule-id>` + reason, `osv-scanner.toml`
(`[[IgnoredVulns]]` with `reason` and `ignoreUntil`), `.trivyignore.yaml` (with `statement`; on a pull
request only the base commit's file counts, so a new Trivy suppression lands in its own PR first).

## Design floor

Opt-in for user-facing apps that adopted the floor (ADR-0007 in `architecture-docs`, adoption
steps in `platform-ops-cli/architecture/design-floor/README.md`). The app keeps its `design-floor.json`; the
job installs, builds, and runs the checker vendored in [`design-floor/`](design-floor/SOURCE.md)
at the commit pinned by `FLOOR_REF`.

```yaml
  design-floor:
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/design-floor.yml@<sha> # v1.8.1
    with:
      build-command: npm run build
      # Optional: render what production renders, e.g. a consent banner behind a public flag.
      build-env: |
        NEXT_PUBLIC_ANALYTICS_ENABLED=true
        NEXT_PUBLIC_POSTHOG_KEY=phc_ci_placeholder
```

- `target.serve` in `design-floor.json` (for example `["npx", "next", "start", "-p", "4320"]`)
  runs after the build; `target.static` serves a built folder; `target.url` checks a deployed URL.
- `build-env` takes public values only. It exists because widgets that render only in production
  (banners behind a flag) are the usual cause of a floor that passes in CI and fails live.
- Still run the check against the deployed URL after a deploy (`target.url`): CI cannot see the
  edge, real environment variables or third-party widgets.
- v1.5.0 carries checker 1.1.0, whose rules are stricter than 1.0.3 (focus indicators compared
  with the resting state, off-viewport focus, focus cycles, short motion under reduced motion,
  inline Thai leading, link rows). An app that passed v1.4.x can fail on upgrade; the
  `CHANGELOG.md` of `platform-ops-cli/architecture/design-floor/` lists each change.
- Private repositories: pass the private runner (`'["self-hosted","linux","x64","railway"]'`) and
  `install-browser-deps: false`. The runner image carries Chromium's system libraries since
  2026-12-07 (`platform-ops-cli` `infra/ci-runner/Dockerfile`, pinned to the checker's Playwright),
  so the local report (ADR-0007 D-9) is no longer the only option (G3). First caller:
  `finance-suite-web`.

## Deploy (CD)

Owner decision D3 (2026-10-23, ADR-0003): production deploys start from Git after CI passes,
end with a post-deploy smoke test, and never come from a working tree. The deploy workflows
are a job **in the caller's CI workflow** that `needs:` the CI jobs, so a red CI never deploys:

```yaml
  deploy:
    needs: [api, security]
    if: github.event_name == 'push' && github.ref == 'refs/heads/main' && vars.CD_DEPLOY == 'true'
    uses: bookchaowalit/platform-ci-workflows/.github/workflows/deploy-railway.yml@<sha> # v1.2.0
    with:
      service-id: <railway service id>
      environment-id: <railway production environment id>
      health-url: https://<service>.up.railway.app/health
      commit-url: https://<service>.up.railway.app/health   # optional: JSON with "commit"
      mode: verify   # Railway deploys by itself; this job only checks (default: deploy)
    secrets:
      RAILWAY_TOKEN: ${{ secrets.RAILWAY_TOKEN }}
```

### Two modes (Railway)

| | `mode: verify` (v1.3.0) | `mode: deploy` (v1.2.0) |
|---|---|---|
| Who deploys | Railway's own branch trigger ("Wait for CI"), as before | This job, with `serviceInstanceDeployV2(commitSha)` |
| Railway settings | none change | the service's branch trigger must be removed first |
| API calls with `RAILWAY_TOKEN` | read queries only | read queries + one deploy mutation |
| A newer commit replaced this deployment (`SKIPPED`/`REMOVED`) | skip with a notice (that commit's run checks it) | failure |
| Railway never starts a deployment of the SHA | failure after `deploy-timeout-minutes` ("is the trigger on / Wait for CI stuck?") | n/a |

Railway has no read-only token type: the smallest scope is a **project token** for the one
production environment (Project → Settings → Tokens). In verify mode the job only reads with it.

What a run does, in order (each step fails the job with an `::error` annotation):

1. **Check the commit:** refuses any ref but `allowed-ref` (`refs/heads/main`); if `main` has
   already moved on, it skips (the newer commit's own run deploys it), so a slow run never
   deploys an older commit over a newer one. One deploy per service at a time (`concurrency`,
   never cancelled midway).
2. **Record the last good deployment** for the rollback hint: Railway's last `SUCCESS`, `SLEEPING`
   or `REMOVED` deployment of another commit; on Vercel, the deployment the `health-url` host
   serves now (`GET /v13/deployments/<host>`), not merely the newest `READY` build.
3. **Deploy the commit** (deploy mode): Railway `serviceInstanceDeployV2(commitSha: GITHUB_SHA)`
   (Railway builds the commit from its GitHub source) or Vercel `POST /v13/deployments` with
   `gitSource.sha = GITHUB_SHA`, `target: production`. **Find Railway's deployment** (verify mode):
   poll the service's deployments until one has `meta.commitHash = GITHUB_SHA`.
4. **Wait** until Railway reports `SUCCESS`/`SLEEPING` or Vercel `READY`; `FAILED`, `CRASHED`,
   `ERROR`, a timeout, or a deployment of any other commit fails. On Vercel, the `health-url` host
   must then serve the new deployment (`READY` is not live when auto-assign is off, e.g. after an
   Instant Rollback), so **`health-url` must be on a production domain of the project**.
5. **Smoke test:** `health-url` must answer 2xx itself, not a 3xx redirect (retried, so a sleeping
   service can wake), with
   `health-expect` in the body if set; with `commit-url`, the JSON field `commit-field` must be the
   deployed SHA or a prefix of it at least 7 characters long (apps often report the short SHA), so
   a 7-character answer is trusted as git's usual short form, not proof of the full SHA.
6. **On failure:** the job summary and an `::error` annotation give the rollback command for the
   last good deployment (`deploymentRollback(id: …)` / `vercel rollback …`).

Prerequisites per service: a Railway **project token** for the production environment (repository
secret `RAILWAY_TOKEN`; never the workspace-wide API token). Deploy mode also needs the service's
GitHub branch trigger removed, so Railway does not deploy `main` by itself; verify mode keeps it.
Pilot: `finance-accounts-api/docs/runbooks/cd-pilot.md` (verify mode). For Vercel: a token scoped to the team and
`"git": {"deploymentEnabled": {"main": false}}` in `vercel.json`. `vars.CD_DEPLOY` keeps the job
off until the owner turns it on. The runner needs `curl` and `jq` (GitHub-hosted images have both).

## Repository standard

[`standard/README.md`](standard/README.md) says how every repository is laid out: the shared files, script names,
formatters and CI. [`scripts/repo_standard.py`](scripts/repo_standard.py) checks a checkout against it
(`check`), brings one there (`apply`) and prints the commands to work with (`commands`). Tests: `tests/repo_standard_test.py`.

## Adoption report

[`scripts/adoption_report.py`](scripts/adoption_report.py) lists every call of a workflow here
(`jobs.*.uses`, with or without a `# vX.Y.Z` comment) per repository, workflow file and job, with
the `with:` / `secrets:` keys passed, resolves each pinned SHA to its release tag and says whether
the pinned workflow file differs from the latest release. Callers on an older tag whose file is
unchanged count as current. Markdown on stdout, `--json` for the full inventory.

```bash
# Offline, from the hub's clones (reads origin/HEAD of each clone; git fetch them first):
python3 scripts/adoption_report.py --clones ~/code/bookchaowalit-empire/repositories --markdown report.md
# From GitHub (token in GITHUB_TOKEN or GH_TOKEN):
python3 scripts/adoption_report.py --github bookchaowalit --github bookchaowalit-website --json report.json
```

[`adoption-report.yml`](.github/workflows/adoption-report.yml) runs it every Monday over all owner
accounts with `--public-only` and posts the result to the job summary and a 90-day artifact. This
repository is public, so that report names public repositories only; private ones are counted,
never listed. It needs the secret `ADOPTION_REPORT_TOKEN`, a fine-grained token with "Public
repositories (read-only)" access; without it the job skips with a notice.

The full inventory, private repositories included, comes from the `--clones` command above on the
owner's machine. Keep that output local: do not paste it into issues, pull requests or anything
public. `--public-only` refuses `--clones`, because a clone does not say whether its repository is
private. A repository found by both sources is counted once, from GitHub; if GitHub cannot read it,
the clone snapshot is used and the Skipped list says so. GitHub files are read at one commit (the
default branch resolved to its SHA), and a workflow file that is not UTF-8 is listed as skipped.
The summary counts untagged pins both per repository and per call. Tests:
`tests/adoption_test.py` (self-test job `adoption-tests`).

## Versioning

- Tags `v1.x.y` are immutable; `v1` moves to the latest `v1.x.y`. Callers pin a SHA.
- Every action is pinned by SHA. Security binaries are pinned by version **and** SHA-256. After
  Renovate bumps a `*_VERSION`, run `scripts/tool-checksums.sh` and paste the new `*_SHA256`.
- Release downloads for Gitleaks, OSV-Scanner, Trivy and actionlint retry transient HTTP errors and
  timeouts up to three times. An attempt is capped at 90 seconds, with retries allowed to start
  within 180 seconds of the first attempt. The workflow checks SHA-256 before making the tool
  available. The [loopback tests](tests/tool_download_test.py) cover recovery, permanent errors,
  the retry limit and a checksum mismatch after a retry.
- [`self-test.yml`](.github/workflows/self-test.yml) runs actionlint, shellcheck and the security
  scan on this repository, calls `ci-node` / `ci-python` / `design-floor` on the fixtures in `tests/fixtures/`, and
  runs [`tests/gates_test.py`](tests/gates_test.py), which executes the gate and Test step scripts
  against crafted inputs to prove the failure paths (below threshold, missing or stale data,
  zero lines, invalid percentages and thresholds, `require-tests`). The OSV exit tests check that a
  checkout failure cannot be reported as a repository without dependencies.
  [`tests/trivy_scan_test.py`](tests/trivy_scan_test.py) runs the Trivy scan step with a stub `trivy`
  (no `trivy.yaml`, base-commit ignore files on pull requests). It also runs [`tests/deploy_test.py`](tests/deploy_test.py),
  which runs every deploy step script against a local stub of the GitHub, Railway and Vercel APIs
  (refused ref, stale commit, failed or wrong-commit deployment, smoke failures, rollback hint, and
  verify mode: waiting for Railway's deployment, superseded, never started, read-only calls).
