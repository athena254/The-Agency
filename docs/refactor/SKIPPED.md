# SKIPPED.md

Candidates skipped during this refactor. None yet.

| Candidate | Original proposal | Reason skipped | Risk | Evidence | Reconsiderable |
|---|---|---|---|---|---|
| W-11 `_configured_db_path` dedup | Share the 18-line DB-path resolution between `channels_api` and `workspaces_api` | **Attempted, rejected on measurement:** net **+2 LOC** (a 30-line helper + 2 wrappers replace 36 duplicated lines). No reduction, and the duplication is small and local. | low | `git diff --cached --stat` during the attempt | yes - if a shared prototype utility module appears |
| W-12 Discord/Slack `_status` dedup | Share the status-line builder | **Attempted, rejected on measurement:** net **+11 LOC** (a 34-line helper replaces 29 lines across the two adapters). | low | `git diff --cached --stat` during the attempt | yes |
| W-14 `_grant_header` test helper | Move 8 copies into one `tests/support` helper | The 8 copies have three different shapes (mint-then-encode, encode-only, `scope` vs `task_id`); consolidating is a fixture redesign across 8 test files, not a deletion. | medium | `WASTE_REPORT.md` W-14; the 8 definitions | yes - with dedicated review |
| W-09 kernel claim pair | Extract the shared claim transaction | Fencing/leasing is concurrency-critical and the two paths have deliberate predicate differences; needs a reviewer who owns the fencing semantics. | high | `WASTE_REPORT.md` W-09 | yes - with a fencing reviewer |
| W-06 environment re-check | Recreate the venv without the 4 removed deps and run the suite | `uv sync` cannot build `yara-python` on this host (no MSVC Build Tools), so the venv was not recreated. Evidence used instead: `uv lock` resolves cleanly, the wheel builds, and its `Requires-Dist` no longer lists them; nothing imports them. | low | `4ff2cbf`; wheel METADATA | yes - on a host with MSVC |

## Phase 1 (safety net) skipped verification, not refactor candidates

| Item | Reason | Evidence | Reconsiderable |
|---|---|---|---|
| GUI Playwright e2e full run | The committed config starts ~28 uvicorn servers; this shared host has repeatedly failed such runs (memory/disk, documented in `gaps.md`). The config itself was validated: `playwright test --list` -> 604 tests in 37 files. `verify.sh --full` runs the suite only when `AGENCY_E2E=1`. | `npm --prefix gui exec -- playwright test --list`; gaps.md entries 2026-12-20 | yes - on a host with enough memory |
| Packaging installer build (PyInstaller + Inno Setup) | `packaging/Agency.spec` + `AgencySetup.iss` is a heavy Windows-only build; `verify.sh --full` runs the cheap `uv build --wheel` packaging check instead. | `packaging/README.md` | yes - before a release |
| Benchmark report (`verify.sh --bench`) | **Resolved in Phase 4**: `scripts/bench.py` now provides the harness; `--bench` runs it (exit 3 only if the harness is ever absent). | `scripts/verify.sh --bench`; `docs/refactor/PERF_BASELINE.md` | done |
| Lattice SQLite restart/durability characterization test | No reopen/restart test was found for the Lattice SQLite backend; a correct one needs the backend's fixture and schema. Documented as a P1 gap instead of inventing a weak test. | `docs/refactor/CHARACTERIZATION_MAP.md` (FI-LATTICE-000) | yes |
| Route-inventory 503 characterization | Asserting every `/v1/*` business route defaults to 503 needs the full app fixture plus owner/CSRF setup; individual routes are already pinned by existing tests. | `docs/refactor/CHARACTERIZATION_MAP.md` (FI-API-000) | yes |
