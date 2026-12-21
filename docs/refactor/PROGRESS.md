# PROGRESS.md

No production code has been changed yet. All reductions are currently 0 by construction.

| Metric | Baseline | Current | Reduction |
|---|---:|---:|---:|
| Production Python LOC (src/) | 138,379 | 138,379 | 0 |
| Production TypeScript/TSX LOC (gui/src) | 42,848 | 42,848 | 0 |
| Production JavaScript/MJS LOC | 5,963 | 5,963 | 0 |
| Production Go LOC | 0 | 0 | 0 |
| Production Rust LOC | 0 | 0 | 0 |
| Production C/C++ LOC | 0 | 0 | 0 |
| Total production LOC (src + gui/src + static JS) | 187,190 | 187,190 | 0 |
| Test LOC | 131,172 (tests/) | 131,172 | 0 |
| Agent-definition/registry LOC | 6,094 (agents.yaml + agents.toml) | 6,094 | 0 |
| Documentation LOC | 38,587 (docs/) + 336 (root) | 38,923 | 0 |
| Dependencies (Python runtime) | 20 declared | 20 declared | 0 |
| Dependencies (GUI runtime) | 10 declared | 10 declared | 0 |

Measurement method: see `BASELINE.md`. Same script and inclusion rules must be used for every after-measurement.

## Waves

| Wave | Status | Commits | Notes |
|---|---|---|---|
| A - safe deletion | NOT STARTED | none | awaits safety net |
| B - deduplication | NOT STARTED | none | |
| C - simplification | NOT STARTED | none | |
| D - performance | NOT STARTED | none | |
| E - security hardening | NOT STARTED | none | |

## Verification evidence

| Date | Check | Result |
|---|---|---|
| 2026-12-21 | Ruff lint (baseline) | PASS - all checks passed |
| 2026-12-21 | Ruff format check (baseline) | FAIL pre-existing: `src/agency/orchestrator.py`, `tests/test_forge_worktree.py` (2 files, 1091 formatted) |
| 2026-12-21 | Pytest collection (baseline) | 8,434 collected |
| 2026-12-21 | Full pytest (baseline + 5 new characterization tests) | **2 failed, 8334 passed, 103 skipped** in 3110.63s; 2 failures pre-existing (see `STATE.md`) |
| 2026-12-21 | Mypy `src/` | PASS - no issues in 497 files (6.06 min) |
| 2026-12-21 | Node UI tests (baseline) | 85 pass / 0 fail / 0 skipped |
| 2026-12-21 | GUI `npm ci` + `npm run build` | PASS - build 5.02s; tracked bundle restored afterwards |
| 2026-12-21 | GUI Playwright | config enumerates 604 tests / 37 files; full run SKIPPED on this host (`AGENCY_E2E=1` to enable) |
| 2026-12-21 | `scripts/verify.sh --full` | exit 1 with exactly the documented pre-existing failures: ruff-format (2 files) + pytest (same 2 tests). PASS: ruff-check, mypy, node-ui-tests, gui-build, gui-e2e-config, packaging-wheel (`uv build --wheel`); SKIP: gui-e2e. Total 2825s. |
| 2026-12-21 | `scripts/verify.sh --fast` | PASS |
| 2026-12-21 | `scripts/verify.sh --changed tests/test_cli_surface_characterization.py` | PASS |
| 2026-12-21 | `scripts/verify.sh --bench` | not available (exit 3) |
| 2026-12-21 | CI run 50691027097 on `b372fb8` | FAILED (pre-existing: Lint, browser tests, 12+ Python shards) |
| 2026-12-21 | Baseline fix commit | `95672f2` - `lease_recovery` classified as infrastructure, forge allowlist synced 37 -> 40, ruff format applied. No test disabled. |
| 2026-12-21 | Full pytest re-run on `95672f2` | **8 failed, 8331 passed, 103 skipped** in 6067.34s. All 8 pass in isolation on the same commit (5.72s): load-dependent flakes, not regressions. |
| 2026-12-21 | `scripts/verify.sh --full` on `95672f2` | exit 1 (pytest only). PASS: ruff-check, ruff-format, mypy (21s), node-ui-tests, gui-build, gui-e2e-config, packaging-wheel; SKIP: gui-e2e. Total 6178s. |
| 2026-12-21 | Flake hardening | `bbe38cf` - 3 timing-sensitive test files made load-independent (no assertion weakened); 8 previously flaky tests 5/5 consecutive runs passed |

## Remaining risks

- Full-suite baseline may be red for environmental reasons (`.env`, timing-sensitive tests).
- CI on `b372fb8` may be red for reasons recorded in `gaps.md`; must be rechecked before classifying as current.
