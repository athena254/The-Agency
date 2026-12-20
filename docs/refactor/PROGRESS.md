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
| 2026-12-21 | Ruff lint (baseline) | PASS |
| 2026-12-21 | Ruff format check (baseline) | FAIL pre-existing: 2 files |
| 2026-12-21 | Pytest collection (baseline) | 8,434 collected |
| 2026-12-21 | Node UI tests (baseline) | 85 pass / 0 fail |
| pending | Full pytest | not run |
| pending | Mypy | not run |
| pending | GUI build / e2e | not run |
| 2026-12-21 | CI run 50691027097 on `b372fb8` | FAILED (pre-existing: Lint, browser tests, 12+ Python shards) |

## Remaining risks

- Full-suite baseline may be red for environmental reasons (`.env`, timing-sensitive tests).
- CI on `b372fb8` may be red for reasons recorded in `gaps.md`; must be rechecked before classifying as current.
