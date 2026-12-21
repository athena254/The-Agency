# STATE.md

Updated: 2026-12-21 (Phase 1 session)

- Current branch: `refactor/kiss-yagni`
- Baseline commit: `b372fb8` (tag `baseline-pre-refactor`)
- Current phase: Phase 1 - safety net (verification, `verify.sh` and characterization map done; commit pending)
- Current wave: none (no production change started)
- Current module: none
- Last locally verified tree: branch head `54542e2` (Phase 0 docs) plus this phase's added test files and `scripts/verify.sh`
- Verification status: **FULL** - the full Python suite was run to completion (52.7 min wall on this host)
- Worktree: `C:/Users/PC/The-Agency-worktrees/kiss-yagni`
- Canonical checkout: `C:/Users/PC/The-Agency` (DIRTY with unrelated in-flight work - do not touch)

## Phase 1 verification results (2026-12-21)

| Check | Command | Result | Time |
|---|---|---|---|
| Python env | canonical-checkout venv, read-only (`AGENCY_PYTHON`); no worktree `.env` | OK - `uv sync` cannot build `yara-python` without MSVC Build Tools | - |
| Ruff lint | `python -m ruff check src/ tests/` | **PASS** (all checks passed) | < 1 min |
| Ruff format | `python -m ruff format --check src/ tests/` | **FAIL pre-existing**: `src/agency/orchestrator.py`, `tests/test_forge_worktree.py` (2 files, 1091 formatted) | < 1 min |
| Mypy | `python -m mypy src/` | **PASS** - no issues in 497 source files | 6.06 min |
| Pytest (full) | `python -m pytest tests/ -q -p no:cacheprovider` | **2 failed, 8334 passed, 103 skipped** in 3110.63s (includes the 5 new characterization tests) | 51:50 |
| Node UI | `node --test tests/*.test.mjs` | **PASS** - 85 pass, 0 fail, 0 skipped | ~2.5 s |
| GUI deps | `npm --prefix gui ci` | **PASS** (lockfile present; 1 pre-existing critical audit advisory) | ~2 min |
| GUI build | `npm --prefix gui run build` (`tsc -b && vite build`) | **PASS** - built in 5.02s (writes the tracked bundle; restored afterwards) | 35.9 s |
| GUI e2e | `npm --prefix gui exec -- playwright test --list` | config enumerates **604 tests in 37 files**; full run **SKIPPED** (28-server config, shared-host limits; `AGENCY_E2E=1` enables it) | - |
| Packaging | `uv build --wheel` (in `verify.sh --full`) | **PASS** (wheel built) | 10 s |
| Verify script | `scripts/verify.sh --full` | exit 1 with only the documented pre-existing failures (format + 2 tests); all other checks PASS, gui-e2e SKIP | 2825 s |
| Bench | `verify.sh --bench` | **not available** - no benchmark harness exists (exit 3) | - |

## Pre-existing failures (baseline is NOT green; none were disabled)

1. `tests/test_channel_acceptance.py::test_runbook_lists_every_gateway_adapter` -
   `adapter(s) on disk without a runbook row: ['lease_recovery']`. Also recorded as a CI failure on `b372fb8`
   in `BASELINE.md`.
2. `tests/test_tui_entrypoints.py::test_forge_allowlist_matches_the_typer_registry` -
   `forge_app` registers `build-tool`, `tune-tool`, `shared-tools`, which `FORGE_DELEGATED_COMMANDS` lacks.
3. Ruff format on the 2 files above.

Both test failures reproduce on the unmodified baseline (no production code was changed in this phase),
so they are classified **pre-existing**, not new and not environmental.

## Blockers

1. Baseline is red by design of the current tree: 2 failing tests + 2 format failures. Do not "fix" by disabling.
2. CI on `b372fb8` is RED (run 50691027097): Lint (Ruff), Mission Control browser tests and 12+ Python test shards.
3. Full Playwright e2e cannot run on this shared host (documented in `SKIPPED.md`).
4. Push/PR authority for this session is unconfirmed.

## Active human decisions

See `NEEDS_HUMAN.md` (baseline choice, in-flight work, CI branch, push authority, protected specs, target reduction,
`.env` procedure, pre-existing failures).

## Next five tasks

1. Phase 2: owner sign-off on the language/architecture report (`LANGUAGE_ARCHITECTURE_REPORT.md`).
2. Phase 3: produce `WASTE_REPORT.md` v1 (dead code, duplication, YAGNI/KISS) ranked by LOC x confidence / risk.
3. Phase 4: performance baseline (startup, Butler path, dispatch, tool execution, memory retrieval, SQLite, GUI load).
4. Wave A: safe deletion, gated by `scripts/verify.sh --changed` per module.
5. Keep `PROGRESS.md` and this file current after every wave.
