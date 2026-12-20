# BASELINE.md - The Agency pre-refactor baseline

Captured: 2026-12-21. Repository: https://github.com/athena254/The-Agency
Baseline commit: `b372fb8` ("merge: meter-producer", 2026-12-21 01:51:05 +0300)
Baseline tag: `baseline-pre-refactor` -> `b372fb88f36e478b86926af73ea1d5aad4161f01`
Refactor worktree: `C:/Users/PC/The-Agency-worktrees/kiss-yagni` (branch `refactor/kiss-yagni`)
Canonical checkout: `C:/Users/PC/The-Agency`

## Repository state at capture

- `main` == `origin/main` == `b372fb8`. Clean commit as the authoritative baseline.
- The canonical checkout is DIRTY with in-flight work that is NOT part of this baseline and must not be touched:
  - Modified: `src/agency/butler/service.py`, `src/agency/dispatch.py`, `src/agency/forge/local_runner.py`,
    `src/agency/forge/orchestration.py`, `src/agency/orchestrator.py`, `tests/test_service_forge_dispatch.py`,
    `tests/test_task_dispatcher.py`
  - Untracked: `docs/QUEUE_OPERATIONS.md`, `forge_jobs.db-shm/wal`, `reports/live/mut-2026-12-17.{json,md}`,
    `reports/live/ro{,2,3}-2026-12-17.{json,md}`, `tests/test_dispatch_recovery.py`, `tests/test_seed_job_isolation.py`
- Other worktrees: `C:/Users/PC/lane-ci-green` (fix/ci-green), `D:/lane-quant/checkout` (lane/noncoding-sandbox), `mc-u08`.
- Existing tags include `v0.1.1`, `v0.2.0`, `v0.3.0`, `v0.3.6`, `v0.3.7`, `test-v0.3.5-rc1/2`,
  `pre-restore-20261123`, `preserve/*`, `resi/*`. No prior `baseline-pre-refactor` tag existed.

## Tooling

- git 2.55.0.windows.5; Python 3.12.15 (`C:/Users/PC/The-Agency/.venv`); Node v26.13.0.
- `cloc`, `tokei`, `jscpd`, `vulture` are NOT installed. LOC uses a reproducible PowerShell pass instead.

## Counting methodology

Tracked files only (`git ls-files`), physical lines via `Get-Content | Measure-Object -Line`.
Text extensions only (`.py .md .ts .tsx .json .mjs .js .yml .yaml .html .css .toml .txt .sh .ps1 .spec .iss .csv .example .lock .gitignore .dockerignore`).
Binaries (59 png, 43 woff, 40 woff2) are excluded. No blank/comment exclusion (not cloc-equivalent), so absolute
numbers are higher than cloc would report; the SAME method must be used for after-measurements.
Lockfiles and generated reports are counted but flagged, never treated as production source.

## Size metrics (tracked text files)

Total tracked files: 1,724. Text files measured: 1,579. Total text LOC: 398,212.

| Extension | Files | Lines |
|---|---:|---:|
| .py | 1081 | 268,389 |
| .md | 274 | 37,012 |
| .json | 50 | 25,848 |
| .ts | 74 | 21,881 |
| .tsx | 48 | 20,967 |
| .lock (uv.lock) | 1 | 5,670 |
| .yaml | 4 | 4,781 |
| .mjs | 8 | 3,262 |
| .js | 3 | 2,701 |
| .txt | 3 | 2,015 |
| .toml | 4 | 1,916 |
| .css | 4 | 1,719 |
| .yml | 7 | 749 |
| .html | 5 | 332 |
| .ps1 | 2 | 219 |
| .csv | 1 | 193 |
| .sh | 2 | 131 |
| .example | 3 | 128 |
| remaining | 12 | 539 |

By top-level area:

| Area | Files | Lines | Notes |
|---|---:|---:|---|
| src/ | 553 | 138,379 | production package (approx. all Python) |
| tests/ | 557 | 131,172 | Python suite + 4 Node `.mjs` suites (1,464 lines) |
| gui/ | 136 | 48,917 | TypeScript/React + lockfile + e2e docs |
| docs/ | 221 | 38,587 | specs, plans, archive |
| reports/ | 24 | 15,317 | generated evidence |
| scripts/ | 35 | 8,463 | ops/deploy/smoke scripts |
| uv.lock | 1 | 5,670 | lockfile (not source) |
| data/ | 3 | 4,324 | agent registry data |
| agents.toml | 1 | 1,818 | agent registry |
| gaps.md | 1 | 2,640 | gap ledger |
| config/, ops/, packaging/, .github/ | 33 | 2,150 | configuration and CI |
| root docs (README, MISSION, CLAUDE, FACTORY_RULES, GLOSSARY, CHANGELOG) | 6 | 336 | |

Largest source files:
`src/agency/orchestrator.py` 3,247; `src/agency/cli/main.py` 2,895; `src/agency/butler/service.py` 2,502;
`src/agency/forge/orchestration.py` 2,213; `src/agency/prototype/static/pilot.js` 2,125;
`gui/src/routes/Tasks.tsx` 1,904; `gui/src/routes/Settings.tsx` 1,726; `src/agency/factory/service.py` 1,653;
`src/agency/lattice/backends/sqlite.py` 1,421; `tests/test_agent_factory.py` 1,419;
`src/agency/admission/service.py` 1,413; `src/agency/gateway/contract.py` 1,380.

## Backend subsystem sizes (`src/agency/*.py`)

| Subsystem | Files | Lines |
|---|---:|---:|
| forge | 96 | 22,838 |
| prototype | 21 | 12,847 |
| butler | 13 | 6,850 |
| factory | 15 | 6,240 |
| gateway | 16 | 6,086 |
| tools | 22 | 5,282 |
| admission | 12 | 5,258 |
| lattice | 14 | 5,224 |
| consensus | 22 | 4,921 |
| (package root) | 5 | 4,840 |
| memory | 20 | 4,799 |
| agents | 36 | 4,722 |
| autonomy | 17 | 3,741 |
| peers | 18 | 3,721 |
| kernel | 10 | 3,207 |
| cli | 2 | 2,907 |
| capability | 10 | 2,835 |
| lab | 3 | 2,547 |
| api | 12 | 2,513 |
| telegram | 9 | 2,489 |
| llm | 14 | 2,423 |
| addons | 9 | 1,802 |
| ui | 13 | 1,616 |
| bridges | 11 | 1,371 |
| ide | 5 | 1,336 |
| workflows | 5 | 1,309 |
| ops | 4 | 1,304 |
| security | 12 | 1,278 |
| tui | 8 | 943 |
| search | 6 | 711 |
| risk | 5 | 646 |
| config | 4 | 616 |
| skills | 4 | 591 |
| evidence | 5 | 565 |
| acp | 5 | 432 |
| core | 6 | 298 |
| a2a | 3 | 288 |
| selfimprove | 3 | 228 |
| voice | 1 | 138 |

## Public surface counts (first pass)

- CLI: 78 commands (`agency` + groups `capability agent task memory evidence risk forge loop bridge governance`, plus `start/stop/status`). `forge` is a second console script.
- HTTP: 133 route decorators across 25 files (20 in `prototype/pilot.py`); `/v1/*` business routes return 503 by design until peer authority exists.
- Configuration: 128 unique `AGENCY_*` environment variables referenced in `src/agency`.
- GUI: 19 route files, 82 TS/TSX/CSS source files (React 19 + Vite 8 + Tailwind 4).
- Agent registry: `data/agents/agents.yaml` (188,726 bytes, 4,276 lines) and `agents.toml` (1,818 lines).
- Specs: 49 protected `docs/SPEC_*.md`.
- Tests: 545 Python test files, 4 Node `.mjs` test files.

## Verification metrics at baseline

| Check | Command | Result |
|---|---|---|
| Ruff lint | `ruff check src/ tests/` | PASS ("All checks passed") |
| Ruff format | `ruff format --check src/ tests/` | FAIL pre-existing: `src/agency/orchestrator.py`, `tests/test_forge_worktree.py` (2 files; 1,091 formatted) |
| Pytest collection | `pytest tests -q --collect-only` | 8,434 tests collected in 78.33s (1 collection warning: `TestReport` in `forge/test_runner.py:152`) |
| Pytest full run | `pytest tests/` | NOT RUN in this capture (historically ~23 min; must run with the developer `.env` hidden) |
| Node UI tests | `node --test tests/*.test.mjs` | 85 pass, 0 fail, 0 skipped (2.16s) |
| Mypy | `mypy src/` | NOT RUN in this capture |
| GUI build | `cd gui; npm ci; npm run build` | NOT RUN in this capture |
| GUI e2e | `npm run test:e2e` (Playwright) | NOT RUN in this capture |
| CI | GitHub Actions on `b372fb8` | NOT re-checked; repo docs record main CI red 2026-12-09..2026-12-19 and a local `fix/ci-green` branch exists |
| Packaging | hatchling wheel / Inno Setup | NOT RUN in this capture |

## Caveats affecting measurement

- `docs/CURRENT_STATE.md` is explicitly a stale body plus addenda; `gaps.md` is the current ledger. Historical docs are not acceptance evidence.
- A developer `.env` exists in the canonical checkout. `CURRENT_STATE.md` records that it makes `test_beta_demands_poll_db_path` fail environmentally. Baseline test runs must hide `.env`.
- The dirty canonical checkout is excluded from all measurements above.
- The brief estimated ~144,000 lines; the measured tracked text total is 398,212 lines (268,389 Python, of which 131,172 lines are tests). The estimate is stale, not a contradiction: verify, do not assume.

## CI state at baseline (2026-12-21)

`gh run list --branch main` + `gh run view 50691027097` against `b372fb8` (remote main confirmed at the same SHA by `git ls-remote`):

- CI run for `b372fb8` ("merge: meter-producer"): **FAILURE**, 14m17s, 2026-12-20T22:51Z.
- Failing jobs: `Lint (Ruff)`, `Mission Control browser tests`, and Python test shards on ubuntu-24.04 and windows-latest, Python 3.11 and 3.12 (shards 1, 3, 4 and shard 3 part 2 - at least 12 test jobs).
- Observed failing test example: `tests/test_channel_acceptance.py::test_runbook_lists_every_gateway_adapter`.
- The immediately preceding main runs also failed; a merge of `fix/ci-green` was cancelled.
- Consequence: the baseline is CI-RED BEFORE any refactor. Phase 1 must classify these as pre-existing and must never "fix" them by disabling tests. Local full-suite results on this host are the comparison point available here.
