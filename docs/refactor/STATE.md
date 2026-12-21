# STATE.md

Updated: 2026-12-21 (Wave B session)

- Current branch: `refactor/kiss-yagni`
- Baseline commit: `b372fb8` (tag `baseline-pre-refactor`); baseline fixes: `95672f2`
- Current phase: Wave B - COMPLETE (4 consolidations kept, -55 production LOC; 2 rejected on measurement); Wave C/D decisions next
- Current wave: B - COMPLETE
- Current module: none
- Last locally verified tree: `054af55` (every kept Wave B item gated by its scoped tests); the full matrix last ran on `95672f2`
- Verification status: SCOPED gates PASS for every kept item; a full `verify.sh --full` re-run is due before the final report
- Worktree: `C:/Users/PC/The-Agency-worktrees/kiss-yagni`
- Canonical checkout: `C:/Users/PC/The-Agency` (DIRTY with unrelated in-flight work - do not touch)

## Phase 1 verification results (first baseline run, before `95672f2`)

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

## Baseline status after `95672f2` (2026-12-21)

The three pre-existing failures were fixed in one reviewed commit (`95672f2`), not disabled:

1. `test_channel_acceptance.py` - `lease_recovery` classified as gateway infrastructure (a lease sweeper, not a channel adapter) and listed in the runbook's shared-infrastructure line.
2. `test_tui_entrypoints.py` - the frozen forge allowlist synced with the typer registry (`build-tool`, `tune-tool`, `shared-tools`; 37 -> 40).
3. Ruff format applied to `src/agency/orchestrator.py` and `tests/test_forge_worktree.py` (formatting only, no behavior change).

Full `scripts/verify.sh --full` re-run on `95672f2`: ruff-check PASS, ruff-format PASS (1095 files), mypy PASS (497 files, 21 s), node-ui PASS, gui-build PASS, gui-e2e-config PASS, gui-e2e SKIP, packaging PASS; pytest **8 failed, 8331 passed, 103 skipped** in 6067 s (101 min).

The 8 pytest failures are **load-dependent flakes, not regressions**: all 8 pass in isolation on the same commit (5.72 s). They are `test_beta_failure_integrity.py::test_butler_handle_message_failed_task_is_explicit_error`, `::test_butler_completed_task_control`, `test_beta_tool_boundary.py::test_beta_cancellation_keeps_pending_intent_and_suspends_work`, 4x `test_channel_discord.py::test_usage_errors_are_private_and_create_nothing[...]`, `test_orchestrator_specialist_dispatch.py::test_classic_planning_does_not_block_event_loop`. The run took 101 min vs 52 min earlier - heavy host load.

They were then hardened in `bbe38cf` (owner decision, no assertion weakened): the Butler deadline tests use the 60 s production default, the Discord provider fixture uses a 60 s handling timeout, and the event-loop test asserts a causal tick handshake instead of a wall-clock gap. The 8 tests passed 5/5 consecutive runs afterwards.

## Blockers

1. The suite has load-dependent flakes (8 in the 101-minute run; all pass isolated). Not caused by any change here; `--changed` gates per wave stay reliable.
2. CI on `b372fb8` is RED (run 50691027097): Lint (Ruff), Mission Control browser tests and 12+ Python test shards - pre-existing, independent of this branch.
3. Full Playwright e2e cannot run on this shared host (documented in `SKIPPED.md`).
4. Push/PR authority for this session is unconfirmed.

## Active human decisions

See `NEEDS_HUMAN.md` (baseline choice, in-flight work, CI branch, push authority, protected specs, target reduction,
`.env` procedure, pre-existing failures).

## Next five tasks

1. Wave C/D owner decisions: `W-15` (addons, 1,802 L), `W-06` (4 unused deps), `W-17` (env knobs), `W-19`/`W-20`/`W-21` (committed evidence/archives).
2. Phase 4: performance baseline (needs a quiet host; startup, Butler path, dispatch, tool execution, memory retrieval, SQLite, GUI load).
3. Full `scripts/verify.sh --full` re-run before the final report.
4. Re-measure the `PROGRESS.md` metrics table with the exact `BASELINE.md` rules.
5. Keep `PROGRESS.md` and this file current after every wave.
