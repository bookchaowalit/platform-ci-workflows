# 01 — Business process (As-Is / To-Be)

platform-ci-workflows คือชุด reusable GitHub Actions workflows (`workflow_call`) ที่ repository ของ owner เรียกใช้โดย pin commit SHA เพื่อได้ CI, security scan, deploy verification และ design-floor check ชุดเดียวกัน แทนการ copy CI ไปทุก repo; client repositories ไม่ใช้

Last reviewed: 2026-12-07 · base commit `52e4166`

## As-Is (จากโค้ดวันนี้)

```mermaid
flowchart TD
  CALLER["caller repo CI (push / PR)"] -->|"uses: ...@sha # v1.x.y"| PICK{"jobs ที่ caller เลือก"}
  PICK --> NODE["ci-node.yml: install (lockfile), lint, typecheck, tests, coverage gate (opt-in), build"]
  PICK --> PY["ci-python.yml: uv install, ruff, mypy/pyright, pytest, coverage gate (opt-in)"]
  PICK --> SEC["security.yml: Gitleaks, Semgrep CE, OSV-Scanner, Trivy fs"]
  PICK --> IMG["image-scan.yml (opt-in): build Dockerfile, Trivy image scan"]
  PICK --> FLOOR["design-floor.yml (opt-in): build app, vendored checker at FLOOR_REF"]
  NODE --> RES["job summary + SARIF / report artifacts"]
  PY --> RES
  SEC --> RES
  IMG --> RES
  FLOOR --> RES
  RES --> TRIG["Railway branch trigger + Wait for CI (verify mode): Railway deploys main itself when CI is green; vars.CD_DEPLOY does not stop it"]
  RES --> GREEN{"caller's deploy job runs? (needs: CI jobs; if: push to main and vars.CD_DEPLOY == true)"}
  GREEN -->|"a CI job failed"| NOCI["no deploy job; verify mode: Railway 'Wait for CI' holds its deploy too, so nothing ships"]
  GREEN -->|"PR or another branch"| NOMAIN["no deploy job, nothing ships"]
  GREEN -->|"CD_DEPLOY not true"| NOCD["no deploy job, no check; verify mode: Railway still deploys main when CI is green"]
  GREEN -->|yes| CHECK{"Check the commit: run ref = allowed-ref, and main's tip = this SHA?"}
  CHECK -->|"ref not allowed (or bad mode)"| REFUSE["::error Deploy refused, job fails"]
  CHECK -->|"main already has a newer commit"| SKIP["job ends skipped: no deploy, no wait, no smoke; the newer commit's run checks"]
  CHECK -->|"tip = SHA"| DEP{"deploy job"}
  DEP --> RAIL["deploy-railway.yml: verify (wait for Railway's own deploy) or deploy (serviceInstanceDeployV2 at SHA)"]
  TRIG -.->|"deployment that verify mode finds"| RAIL
  DEP --> VER["deploy-vercel.yml: REST gitSource at SHA (callers: web-starter template, web-starter-trial)"]
  RAIL --> WAIT["wait for the deployment record: SUCCESS / READY and its commit = SHA"]
  VER --> WAIT
  WAIT -->|"verify mode: SKIPPED / REMOVED (a newer deployment replaced it)"| SKIP
  WAIT -->|"ok, Railway"| SMOKE["smoke test: health-url 2xx itself (3xx fails); only with commit-url: commit-field = SHA or its 7+ char prefix"]
  WAIT -->|"ok, Vercel"| SERVE{"production host of health-url serves the new deployment?"}
  SERVE -->|yes| SMOKE
  SERVE -->|"no (e.g. auto-assign off)"| RB
  WAIT -->|"FAILED / ERROR / timeout / wrong commit"| RB
  SMOKE -->|fail| RB["::error + job summary; rollback command when a last good deployment was recorded"]
  SELF["self-test.yml on this repo: actionlint, fixtures, gates_test.py, deploy_test.py, checker typecheck"] --> TAG["semver tag v1.x.y (v1 moves)"]
  TAG -->|"Renovate bumps SHA in callers"| CALLER
```

Sources: `.github/workflows/ci-node.yml`, `.github/workflows/ci-python.yml`, `.github/workflows/security.yml`, `.github/workflows/image-scan.yml`, `.github/workflows/design-floor.yml`, `.github/workflows/deploy-railway.yml`, `.github/workflows/deploy-vercel.yml`, `.github/workflows/self-test.yml`, `tests/gates_test.py`, `tests/deploy_test.py`, `design-floor/SOURCE.md`, `renovate.json`, `README.md`

ข้อเท็จจริงจากโค้ดและ README:

- ทุก workflow รับ input `runner` (JSON `runs-on`): public ใช้ `ubuntu-24.04`, private ใช้ label `self-hosted,linux,x64,railway` ซึ่งตั้งแต่ 2026-11-10 รันบน container ใน Fedora homelab (`local-*`, `local2-*`); Railway `runner-multi` หยุดไว้เป็นทางสำรอง; งาน image ใช้ label `docker` (`docker-*`, rootless podman บน Fedora) (ยืนยันจาก runner ที่ลงทะเบียนใน GitHub 2026-12-07, G5)
- `image-scan.yml` บน private ใช้ label `["self-hosted","linux","x64","docker"]`: runner `docker-*` (rootless podman บน Fedora) online เมื่อ 2026-12-07
- `vars.CD_DEPLOY` เปิด/ปิดแค่ job deploy ใน CI ของ caller; ใน `mode: verify` ผู้ deploy คือ branch trigger ของ Railway ("Wait for CI") เอง การปิด `CD_DEPLOY` จึงปิดแค่การตรวจ ไม่ได้หยุด production deploy (`README.md` §Deploy (CD), ตาราง Two modes)
- commit ถูกตรวจจาก deployment record (Railway `meta.commitHash`, Vercel `meta.githubCommitSha`) ในทุก run ที่ไม่ถูกข้าม: ถ้า `main` มี commit ใหม่กว่าแล้ว (step Check the commit) หรือใน verify mode Railway เปลี่ยน deployment เป็น `SKIPPED` / `REMOVED` เพราะมีตัวใหม่กว่า job จบแบบ `skipped` โดยไม่ตรวจและไม่ smoke แล้วให้ run ของ commit ใหม่ตรวจแทน (output `skipped`); การถาม endpoint ของแอปที่รันอยู่ทำเฉพาะเมื่อ caller ส่ง `commit-url` (G8)
- ทาง "ไม่มี deploy job" มีสามกรณีที่ผลต่างกัน: CI ไม่ผ่าน = ไม่มีอะไรขึ้น production (verify mode: "Wait for CI" ของ Railway ก็รอ CI เหมือนกัน); PR หรือ branch อื่น = ไม่มีอะไรขึ้น; `CD_DEPLOY` ไม่เป็น `true` = ไม่ตรวจ แต่ verify mode ยัง deploy เมื่อ CI ผ่าน (G7)
- step `Rollback hint` รันเมื่อ job ล้มเหลวที่ step ไหนก็ได้หลัง Check the commit (รวม deploy `FAILED`/`ERROR`/timeout ก่อนถึง smoke test) และให้คำสั่ง rollback เฉพาะเมื่อพบ deployment ก่อนหน้าที่ดี ไม่พบก็บอกให้ไปดู dashboard
- deploy workflow ไม่เก็บ secret เอง: caller ส่ง `RAILWAY_TOKEN` / Vercel token ผ่าน `secrets:`
- release ล่าสุดที่เห็นใน tag: `v1.6.11` (`v1` ชี้ตัวนี้)

## To-Be (`PRODUCT.md` §Measures, §Capabilities; `README.md` ส่วนที่บอกว่ายังไม่ทำ)

- `PRODUCT.md` §Measures: `self-test.yml` เขียวบน `main` เสมอ; callers อยู่บน release ล่าสุดของแต่ละ workflow ที่ใช้
- `PRODUCT.md` §Product Purpose: release ใหม่ต้องไม่ทำ caller พังเงียบ ๆ
- `README.md`: `deploy-vercel.yml` อนุมัติ 2026-11-28 สำหรับ web-starter; caller ที่ v1.6.6 (gate ด้วย `vars.CD_DEPLOY`) อยู่บน `main` ของ web-starter แล้ว (0b39fba, 2026-12-06) ยังไม่มี repo ที่ deploy ผ่านมันจริง; `services:` containers, Testcontainers และ ZAP บน runner ที่ไม่มี Docker "deferred to a later phase"; design floor ของ private repo รอให้ runner image มี library ของ Chromium

ไม่มี To-Be diagram ของกระบวนการทั้งหมดที่เขียนไว้ เป้าข้างบนเป็นรายการ ไม่ใช่ flow ใหม่

### To-Be: adoption report และเกณฑ์ออก v2 (G6, owner อนุมัติ 2026-12-06)

> **Approved by the owner 2026-12-06.** ร่างตาม owner decision 2026-11-28; สร้าง adoption report ได้ การออก v2 แต่ละครั้งยังต้องให้ owner อนุมัติตามข้อ 5

**1. Adoption report: แต่ละ workflow มี caller กี่ repo และอยู่ release ไหน**

- อ่านจาก commit ปัจจุบันของ default branch ของทุก repo (`git show origin/HEAD:...` ใน clone ของ hub หรือ GitHub API) ไม่ใช่ไฟล์ใน checkout ที่อาจอยู่ branch อื่น: parse YAML ทุกไฟล์ใน `.github/workflows/` แล้วเอา `jobs.*.uses` ที่ขึ้นต้นด้วย `bookchaowalit/platform-ci-workflows/.github/workflows/` (ไม่พึ่ง comment `# <tag>` เพราะบาง caller ไม่มี)
- แยก workflow กับ SHA จาก `uses` แล้ว resolve SHA กับ release tag ของ repo นี้ (`git tag --points-at`); SHA ที่ไม่ตรง tag ใด = "untagged pin"
- เก็บ inventory ต่อจุดเรียก: repo, ไฟล์ workflow, job ID ของ caller, workflow ที่เรียก, SHA, release, และ key ใน `with:` / `secrets:` ที่ส่ง เพื่อให้รู้ว่า caller ไหนได้รับผลจากการเปลี่ยน input หรือ default
- นับต่อ workflow: จำนวน repo, จำนวนต่อ release, กี่ repo pin SHA ที่ไม่มี tag และแยกสองคำถาม: (ก) tag ห่างจากล่าสุดกี่ release (ข) ไฟล์ workflow นั้นต่างจากล่าสุดหรือไม่ (`git diff <sha> <latest> -- <wf>`) caller ที่ไฟล์เหมือนล่าสุดไม่นับว่าค้างอัปเดต
- ออกเป็น Markdown + JSON รายสัปดาห์ (รันใน CI ของ repo นี้หรือ `platform-ops-cli`) แทนรายงาน R4 ที่ครอบคลุมแค่ design-floor; ตัวเลข "callers on the latest release" ใน `PRODUCT.md` §Measures มาจากรายงานนี้ (ปิด G4 ได้)

ภาพแรกจาก clone ในเครื่อง 2026-12-06 (นับครั้งเดียวด้วย grep รวม pin ที่ไม่มี comment, ยังไม่ใช่รายงานอัตโนมัติ, release ล่าสุด `v1.6.9`):

| workflow | repo ที่เรียก | release ที่ใช้มากสุด | tag ล่าสุด? | ไฟล์ต่างจาก v1.6.9? |
|---|---|---|---|---|
| `security.yml` | 328 | v1.6.6 (325 จุดเรียก) | ไม่ | ไม่ต่าง |
| `ci-node.yml` | 170 | v1.1.1 (167) | ไม่ | ไม่ต่าง |
| `ci-python.yml` | 123 | v1.1.1 (128); v1.6.9 (19) | ส่วนน้อย | ต่าง (แก้ uv cache ใน v1.6.7–v1.6.9) |
| `image-scan.yml` | 55 | v1.6.3 (54) | ไม่ | 1 repo ต่าง |
| `design-floor.yml` | 11 | v1.5.11 | ไม่ | ไม่ต่าง |
| `deploy-railway.yml` | 2 | v1.3.0 | ไม่ | ไม่ต่าง |

| `deploy-vercel.yml` | 0 ตอนร่าง; 1 (web-starter) ตั้งแต่ 2026-12-06 | v1.6.6 | ใช่ | ไม่ต่าง |

รันอัตโนมัติครั้งแรกด้วย `scripts/adoption_report.py --clones` 2026-12-06: 329 repo; `ci-python.yml` 106 จาก 123 repo รันไฟล์ที่ต่างจาก v1.6.9 (ยังไม่ได้ fix uv cache ของ v1.6.7–v1.6.9); `ci-node.yml` 3, `image-scan.yml` 1, `security.yml` 1 repo ต่าง

**2. เกณฑ์ออก v2**

ออก `v2.0.0` ได้เฉพาะเมื่อมีการเปลี่ยนที่ทำ caller พังหรือเปลี่ยนผลโดยไม่ต้องแก้ caller อย่างน้อยหนึ่งข้อ:

- ลบหรือเปลี่ยนชื่อ input, secret หรือ output; เพิ่ม input หรือ secret ที่ `required: true`; เปลี่ยน input หรือ secret ที่ไม่บังคับให้บังคับ; เปลี่ยนชนิด input
- เปลี่ยนค่า default ที่ทำให้ gate เข้มขึ้นหรือหลวมลง (เช่น coverage threshold, runner default, `allowed-ref`)
- ลบหรือเปลี่ยนชื่อ workflow หรือ job ภายในที่สร้าง check ที่ caller เห็น (ชื่อ check ที่ branch protection หรือ ruleset ของ caller อาจบังคับ)

และต้องผ่านเงื่อนไขทั้งหมด:

1. adoption report ข้างบนรันอัตโนมัติแล้ว จึงรู้ว่ากี่ repo ได้รับผลกระทบ
2. ประกาศล่วงหน้าอย่างน้อย 30 วัน: เปิด issue ในทุก repo ที่ inventory ระบุว่าได้รับผลกระทบเสมอ (caller ที่ pin SHA เก่าไม่เห็น warning จาก release ใหม่) และใน v1.x ถัดไปให้ workflow พิมพ์ `::warning` เมื่อ caller ใช้ input / secret ที่จะหาย หรือทุก run ถ้าการเปลี่ยนไม่ได้ลบอะไร
3. migration note ใน `README.md` (ก่อน/หลัง ต่อ input) และ `self-test.yml` เขียวทั้ง v1 และ v2
4. v1 ได้ security fix ต่ออีก 90 วันหลังออก v2
5. owner อนุมัติการออก v2 แต่ละครั้ง

การเปลี่ยนอื่น (เพิ่ม input แบบ optional, แก้ bug, อัปเดต tool) อยู่ใน v1.x ตามเดิม

```mermaid
flowchart TD
  CH["proposed change"] --> BRK{"removes/renames input, secret, output; new or newly required input or secret; changed default; removed/renamed caller-visible check?"}
  BRK -->|no| V1["release v1.x (minor / patch)"]
  BRK -->|yes| REP["inventory: which callers (repo, job, keys) are hit"]
  REP --> DEP[">= 30 days notice: issue in every affected repo + v1.x ::warning"]
  DEP --> MIG["README migration note + self-test green on v1 and v2"]
  MIG --> OK{"owner approves?"}
  OK -->|no| HOLD["keep v1 only"]
  OK -->|yes| V2["tag v2.0.0; v1 security fixes for 90 days"]
```

## Gap

| ID | As-Is → To-Be | Status | Owner | Evidence |
|---|---|---|---|---|
| G1 | `deploy-vercel.yml` มีแล้วแต่ยังไม่มี caller ใช้ → owner อนุมัติใช้ภายใต้ D9; owner ตัดสิน 2026-11-28: อนุมัติให้ใช้ เป็นตัว gate deploy หลัง CI ผ่านของ web-starter (G2 ที่นั่น); ก่อนใช้ต้องปิด Vercel Git auto-deploy ของ `main` (`git.deploymentEnabled.main: false` ใน `vercel.json`) ไม่งั้น push เข้า `main` ยัง deploy ก่อน CI ผ่านและอาจ deploy ซ้ำ (ตาม `deploy-vercel.yml:7-8`) | done | claude | web-starter `.github/workflows/ci.yml` job `deploy` (`needs: [web, security, design-floor]`, gated by `vars.CD_DEPLOY`) + `vercel.json`; `README.md` deploy-vercel row (web-starter main 0b39fba, CI run 47673725629: deploy-config + deploy skipped as designed, 2026-12-06) |
| G2 | runner ของ private repo ไม่มี Docker: `services:` containers, Testcontainers, ZAP ยังไม่รองรับ → เฟสถัดไป | todo | owner | `README.md` §Where jobs run; ADR-0003 ใน architecture-docs |
| G3 | design floor ของ private repo ยังรันแบบ local report (runner image ไม่มี library ของ Chromium) → รันใน CI ด้วย runner self-hosted และ `install-browser-deps: false` → แก้แล้ว 2026-12-07: image ของ runner บน Fedora มี library และฟอนต์ของ Chromium (`platform-ops-cli` `ce8ea0c`, `playwright install-deps chromium` pin 1.61.0 ตามตัวตรวจ); finance-suite-web รัน design floor ใน CI ด้วย `install-browser-deps: false` ได้แล้ว | done | claude | `README.md` §Design floor (Private repositories) |
| G4 | ยังไม่รู้ว่า callers ทุกตัวอยู่บน release ล่าสุดหรือไม่ จาก repo นี้ → callers อยู่บน release ล่าสุดของแต่ละ workflow | doing | claude | `PRODUCT.md` §Measures; adoption report (`scripts/adoption_report.py`) วัดได้ทุก workflow แล้ว 2026-12-06: ครั้งแรก `ci-python.yml` 106 repo รันไฟล์เก่า (§To-Be); รันใหม่ 2026-12-07 เทียบ `v1.6.11` (334 repo): `security.yml` 1, `ci-node.yml` 3, `ci-python.yml` 106, `image-scan.yml` 1, `deploy-railway.yml` 2, `design-floor.yml` 0, `deploy-vercel.yml` 0 repo ต่าง; owner เลือก 2026-12-07 ย้ายเฉพาะ 7 repo ที่ขาดการแก้ที่มีผลจริง → ย้ายไป `v1.6.11` แล้ว 2026-12-07: content-photo-api (security uv-trust, uv cache บน self-hosted), content-news-scraper และ finance-accounts-api (smoke 3xx, G11), book-storybook (tag/artifact ชนกัน), platform-mcp-remote-worker และ workplace-nodal (ปัดเศษ coverage gate), platform-security-signals; CI ผ่านทั้ง 7 repo; content-photo-api ต้องแก้สองอย่างก่อน: เพิ่ม runner บน Fedora ให้ repo นี้ (`platform-ops-cli` `infra/ci-runner/local/runners.txt` และ `runners-docker.txt`, owner อนุมัติ 2026-12-07; run ค้างคิวมาตั้งแต่ 2026-11-29) และให้ test รันด้วย user `nobody` เมื่อ job เป็น root เพราะ `initdb` ของ PostgreSQL ชั่วคราวใน cellkit ไม่ยอมรันเป็น root (`scripts/ci-test.sh`); book-storybook, platform-mcp-remote-worker, workplace-nodal ต้องอัปเดต dependency (cross-spawn, glob, minimatch, ws) ก่อนเพราะ osv-scanner เจอ advisory ใหม่ ไม่เกี่ยวกับ pin; ที่เหลือราว 100 repo เป็น `ci-python.yml` `v1.1.1` บน runner ของ GitHub ซึ่งต่างแค่ตั้งค่า uv cache ที่มีผลเฉพาะ self-hosted จึงไม่เร่ง: ย้ายเมื่อ repo นั้นมีงานอื่นอยู่แล้ว |
| G5 | README ยังอธิบาย runner บน Railway ขณะที่ `PRODUCT.md` พูดถึง self-hosted pool → เอกสารตรงกับ runner ที่ใช้จริง → แก้แล้ว 2026-12-07: README บอกว่า label `railway` เป็นชื่อเดิม runner จริงอยู่บน Fedora (`local-*`, `local2-*`, `docker-*`) ตั้งแต่ 2026-11-10 และ Railway `runner-multi` หยุดไว้เป็นทางสำรอง; `PRODUCT.md` ตรงกัน (ตรวจจาก runner ที่ลงทะเบียนใน GitHub และ `platform-ops-cli/infra/ci-runner/README.md`) | done | claude | `README.md` §Where jobs run; `PRODUCT.md` §Positioning |
| G6 | ไม่มี To-Be ของกระบวนการ (เช่น adoption report ครบทุก workflow, เกณฑ์ปล่อย v2) → owner กำหนด; owner ตัดสิน 2026-11-28: claude ร่าง To-Be (รายงานว่าแต่ละ workflow มี caller กี่ repo, เกณฑ์ออก v2) แล้ว owner อนุมัติ; owner อนุมัติร่าง 2026-12-06 (§To-Be); adoption report สร้างแล้ว 2026-12-06 (`scripts/adoption_report.py`, `tests/adoption_test.py`, `.github/workflows/adoption-report.yml` รายสัปดาห์); job รายสัปดาห์รายงานเฉพาะ public repo (`--public-only`) เพราะ repo นี้ public; inventory ครบรวม private รันจาก clone ในเครื่อง owner ไม่เผยแพร่; เหลือ owner ตั้ง secret `ADOPTION_REPORT_TOKEN` (fine-grained, Public repositories read-only) | doing | claude | ไม่มีใน `PRODUCT.md` / `README.md` |
| G7 | ทาง `no` ใน As-Is รวม CI ไม่ผ่าน, รันนอก `main` และ `CD_DEPLOY` ไม่เป็น `true` ไว้ด้วยกัน แต่ผลต่างกัน (เปิด Wait for CI แล้ว CI ไม่ผ่าน Railway ไม่ deploy) → แยกกรณีเมื่อแก้ diagram (Codex review 2026-11-28, จดไว้แทนการวาดใหม่ตามที่ owner สั่ง) → วาดแล้ว 2026-12-07: As-Is แยก CI ไม่ผ่าน / PR หรือ branch อื่น / `CD_DEPLOY` ปิด และเพิ่มทาง Check the commit ที่ปฏิเสธ ref | done | claude | As-Is ข้างบน; `.github/workflows/deploy-railway.yml` |
| G8 | As-Is บอกว่าตรวจ deployment record "ทุก run" แต่ถ้า branch tip เปลี่ยนแล้ว ทั้ง Railway และ Vercel จบด้วย `skipped` โดยไม่ตรวจหรือ smoke → เขียนให้ตรง (Codex review 2026-11-28, จดไว้แทนการวาดใหม่ตามที่ owner สั่ง) → วาดแล้ว 2026-12-07: As-Is มีทาง `skipped` (main มี commit ใหม่กว่า, หรือ Railway verify ได้ `SKIPPED` / `REMOVED`) และข้อเท็จจริงเขียนว่าตรวจทุก run ที่ไม่ถูกข้าม; เพิ่มขั้นยืนยัน production host ของ Vercel (G10) ด้วย | done | claude | As-Is ข้างบน; `.github/workflows/deploy-railway.yml`; `.github/workflows/deploy-vercel.yml` |
| G9 | smoke test ใช้ `curl -fsS` จึงรับ redirect (302) ได้ถ้าไม่ตั้ง `health-expect` และ `commit-url` รับ SHA prefix 7 ตัว (P3) → อธิบายตามจริง (Codex review 2026-11-28, จดไว้แทนการวาดใหม่ตามที่ owner สั่ง) → ส่วน 3xx: แก้ใน `v1.6.11` 2026-12-07 (probe ต้องได้ 2xx เอง ทั้ง Railway/Vercel); ส่วน SHA prefix: คงพฤติกรรมเดิม (แอปมักรายงาน short SHA) แต่เขียนตามจริงใน README, input `commit-url` ของทั้งสอง workflow และแผนภาพนี้ว่ารับ SHA เต็มหรือ prefix 7 ตัวขึ้นไป + เทสต์ว่า prefix 6 ตัวล้ม 2026-12-07 | done | claude | `.github/workflows/deploy-*.yml` |
| G10 | `deploy-vercel.yml` smoke test ตรวจแค่ `health-url` ตอบ 2xx ไม่ได้ยืนยันว่า production domain ชี้ deployment ใหม่ เมื่อ Vercel ปิด auto-assign (เช่น หลัง Instant Rollback) deploy ใหม่ READY แต่ domain ยังเสิร์ฟของเก่าและ job ยังเขียว → ตรวจ alias ของ production domain ว่าเป็น deployment ID ใหม่ก่อนรายงานผ่าน (Codex review 2026-12-06) → แก้ใน `v1.6.11` 2026-12-07: step ใหม่ Confirm production serves it ถาม `GET /v13/deployments/<health host>` จนได้ ID ใหม่ ไม่งั้นล้มพร้อมคำสั่ง `vercel promote` | done | claude | `.github/workflows/deploy-vercel.yml` step Confirm production serves it |
| G11 | smoke test ใช้ `curl -fsS` ซึ่งไม่ล้มกับ 3xx เมื่อไม่ตั้ง `health-expect` (ซ้ำกับ G9 ฝั่ง Vercel) → ตรวจ status 2xx โดยตรงหรือ `--location` แล้วตรวจปลายทาง (Codex review 2026-12-06) → แก้ใน `v1.6.11` 2026-12-07: probe อ่าน status code เอง 3xx = ล้ม (`HTTP 302 from …`) ทั้ง Vercel และ Railway | done | claude | `.github/workflows/deploy-*.yml` step Smoke test |
| G12 | step Record the live deployment เอา production `READY` ล่าสุด ซึ่งอาจเป็น build ที่ staged แต่ไม่เคยรับ traffic → rollback hint ควรชี้ deployment ที่ production domain ชี้อยู่จริง (Codex review 2026-12-06) → แก้ใน `v1.6.11` 2026-12-07: บันทึก deployment ที่ host ของ `health-url` เสิร์ฟอยู่จริง (404 = deploy แรก) | done | claude | `.github/workflows/deploy-vercel.yml` step Record the live deployment |
| G13 | `deploy-vercel.yml` สร้าง deployment ผ่าน `POST /v13/deployments` โดยไม่ส่ง `projectSettings` จึงได้ HTTP 400 `missing_project_settings` กับ project ที่ยังไม่เคย deploy (เจอใน web-starter-trial 2026-12-07; แก้ชั่วคราวโดยตั้ง framework ของ project) → ส่ง `skipAutoDetectionConfirmation=1` ทุกครั้ง (project ที่บันทึก settings แล้วยังใช้ของตัวเอง); แก้บน `main` 2026-12-07 พร้อมเทสต์ใน `tests/deploy_test.py`; ออก release `v1.6.10` (`4a28c02`, self-test run 47785902936 ผ่าน) 2026-12-07; caller ย้ายไป pin เองตาม Renovate / web-starter G5 | done | claude | `.github/workflows/deploy-vercel.yml` step Deploy the commit |

## Open questions

- มีรายงานรวมว่า caller กี่ตัวอยู่บน release ล่าสุดของ `security.yml`, `ci-node.yml`, `ci-python.yml` หรือไม่ (นอกจาก R4 ที่ครอบคลุม design-floor)
