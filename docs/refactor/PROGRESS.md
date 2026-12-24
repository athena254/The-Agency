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

### After-measurement (same method, 2026-12-21 on `3fb7f16`)

Tracked text files only, `git ls-files` + `Get-Content | Measure-Object -Line`:

| Extension | Baseline | After | Delta |
|---|---:|---:|---:|
| .py | 268,389 | 266,562 | **-1,827** |
| .ts + .tsx | 42,848 | 42,821 | -27 |
| .lock (uv.lock) | 5,670 | 5,333 | -337 |
| .json | 25,848 | 22,496 | -3,352 |
| .md | 37,012 | 37,625 | +613 (the refactor docs) |
| Total text LOC | 398,212 | 393,555 | **-4,657** |

The per-area rows above are not re-measured individually: the baseline's counting script was never committed, and the method (which turns out to drop blank lines, despite the "physical lines" wording) is only reproducible as extension totals. Production reductions from the commit diffs: **-425** (Waves A+B) and **-2,067** (addons) = **-2,492 production LOC**, plus 133 retired test lines, 4 runtime dependencies (+6 transitive), 350 lock lines and 340 KB of repo bloat.

## Waves

| Wave | Status | Commits | Notes |
|---|---|---|---|
| A - safe deletion | **DONE** | `1bf878d` `f4480bf` `dc7ed9b` `58caf96` `3734483` | W-01..W-05; **-370 production LOC**; each item gated by `verify.sh --changed` |
| B - deduplication | **DONE** | `30d94fd` `e272cd0` `5c7cad0` `054af55` | W-07, W-08, W-10, W-13; **-55 production LOC**. W-11 (+2) and W-12 (+11) attempted and rejected on measurement; W-09 and W-14 deferred (see `SKIPPED.md`) |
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
| 2026-12-21 | Wave A (W-01..W-05) | 5 commits, **-370 production LOC** (300 LLM providers, 32 GUI exports, 17 prototype helper, 10 agent method, 11 consensus helper). Scoped gates: 157 llm / GUI build + 85 node / 58 prototype / 104 agents / 101 consensus tests, all PASS. |
| 2026-12-21 | `verify.sh --changed` fail-open fix | `0b4f390` - a scoped run with no runnable path now FAILs instead of PASSing |
| 2026-12-21 | Wave B (W-07, W-08, W-10, W-13) | 4 commits, **-55 production LOC**. Gates: 1591 forge / 30 stop+loopback / 71 intake+planning / 223 lab tests, all PASS. W-11 (+2) and W-12 (+11) rejected on measurement. |
| 2026-12-21 | W-06 dependency cleanup | `4ff2cbf` - 4 unused runtime deps removed (+6 transitive), `uv.lock` **-350 lines**; wheel `Requires-Dist` verified. Post-removal venv re-sync not provable on this host (MSVC/`yara-python`), recorded in `SKIPPED.md`. |
| 2026-12-21 | Phase 4 perf baseline | `28c625a` `scripts/bench.py` (+ `verify.sh --bench`) and `PERF_BASELINE.md`: 8 targets measured with 2 warmups + 7 trials (median/p95). cli-startup 2.31 s import / 2.96 s `--help`, dispatch 264 ms, sqlite 117 ms, memory 25.7 ms, butler-message 3.88 ms, tool 0.18 ms, serialization 0.04 ms, gui-build 9.66 s. 5 targets NOT MEASURED with reasons. Load caveat recorded. |

## Remaining risks

- Full-suite baseline may be red for environmental reasons (`.env`, timing-sensitive tests).
- CI on `b372fb8` may be red for reasons recorded in `gaps.md`; must be rechecked before classifying as current.
