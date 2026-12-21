# SKIPPED.md

Candidates skipped during this refactor. None yet.

| Candidate | Original proposal | Reason skipped | Risk | Evidence | Reconsiderable |
|---|---|---|---|---|---|
| - | - | - | - | - | - |

## Phase 1 (safety net) skipped verification, not refactor candidates

| Item | Reason | Evidence | Reconsiderable |
|---|---|---|---|
| GUI Playwright e2e full run | The committed config starts ~28 uvicorn servers; this shared host has repeatedly failed such runs (memory/disk, documented in `gaps.md`). The config itself was validated: `playwright test --list` -> 604 tests in 37 files. `verify.sh --full` runs the suite only when `AGENCY_E2E=1`. | `npm --prefix gui exec -- playwright test --list`; gaps.md entries 2026-12-20 | yes - on a host with enough memory |
| Packaging installer build (PyInstaller + Inno Setup) | `packaging/Agency.spec` + `AgencySetup.iss` is a heavy Windows-only build; `verify.sh --full` runs the cheap `uv build --wheel` packaging check instead. | `packaging/README.md` | yes - before a release |
| Benchmark report (`verify.sh --bench`) | No benchmark harness exists in the repository yet (Phase 4 will create one). `--bench` prints "not available" and exits 3 instead of faking numbers. | `verify.sh --bench` -> exit 3 | yes - after Phase 4 |
| Lattice SQLite restart/durability characterization test | No reopen/restart test was found for the Lattice SQLite backend; a correct one needs the backend's fixture and schema. Documented as a P1 gap instead of inventing a weak test. | `docs/refactor/CHARACTERIZATION_MAP.md` (FI-LATTICE-000) | yes |
| Route-inventory 503 characterization | Asserting every `/v1/*` business route defaults to 503 needs the full app fixture plus owner/CSRF setup; individual routes are already pinned by existing tests. | `docs/refactor/CHARACTERIZATION_MAP.md` (FI-API-000) | yes |
