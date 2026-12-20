# STATE.md

Updated: 2026-12-21 (Phase 0 session)

- Current branch: `refactor/kiss-yagni`
- Baseline commit: `b372fb8` (tag `baseline-pre-refactor`)
- Current phase: Phase 0 - discovery and baseline (analysis complete; remaining baseline runs pending)
- Current wave: none (no production change started)
- Current module: none
- Last locally verified commit: `b372fb8` (Ruff lint PASS, Node UI tests 85/85 PASS, pytest collection PASS). CI on `b372fb8` is RED (run 50691027097).
- Verification status: PARTIAL - full pytest, mypy, GUI build/e2e, CI status and packaging are still unrun
- Worktree: `C:/Users/PC/The-Agency-worktrees/kiss-yagni`
- Canonical checkout: `C:/Users/PC/The-Agency` (DIRTY with unrelated in-flight work - do not touch)

## Blockers

1. Full Python suite runtime (~23 min historically) and `.env` interference: run with the developer `.env` hidden.
2. Pre-existing Ruff format failures: `src/agency/orchestrator.py`, `tests/test_forge_worktree.py`.
3. CI on `b372fb8` is RED (run 50691027097): Lint (Ruff), Mission Control browser tests and 12+ Python test shards failed. Pre-existing; must be classified in Phase 1.
4. Push/PR authority for this session is unconfirmed.

## Active human decisions

See `NEEDS_HUMAN.md` (baseline choice, in-flight work, CI branch, push authority, protected specs).

## Next five tasks

1. Run full `pytest tests/` with `.env` hidden in the baseline worktree; record passed/skipped/failed.
2. Run `mypy src/`, GUI `npm ci && npm run build`, Playwright e2e; re-check CI on `b372fb8`.
3. Write and validate `scripts/verify.sh` (`--fast`, `--full`, `--changed`, `--bench`).
4. Complete feature inventory rows and the Feature ID -> tests mapping.
5. Produce `WASTE_REPORT.md` v1 (dead code, duplication, YAGNI/KISS) ranked by LOC x confidence / risk.
