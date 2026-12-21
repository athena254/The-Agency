# X02 - Adoption fixture evidence (inspect_repository / detect_revival_mode)

Date: 2026-12-21. Worktree `forge-a01` (branch `forge-a01`, base `ccbb254`).
Method: four disposable fixtures under `%TEMP%` (never the owner's project), each a real git
repo. Every file (path + sha256, including `.git`) was snapshotted immediately before and after
`inspect_repository`; all four trees were byte-identical afterwards. `detect_revival_mode(draft)`
was also called directly and agreed with `draft.revival_mode` in all four cases.

## Results

| Fixture | Languages / framework | Dependency evidence | Checks (test / lint / CI) | History | Gaps | revival_mode |
|---|---|---|---|---|---|---|
| healthy | `python`; framework not detected | none reported | `python -m pytest` / `python -m ruff check .` / CI yes | 0 days (HEAD log) | none | **false** |
| stale | `python`; framework not detected | none reported | none / none / CI no | 300 days (HEAD log) | README, CI, test command | **true** |
| no-CI | `python`; framework not detected | none reported | `python -m pytest` / none / CI no | 0 days (HEAD log) | CI, lint command | **false** |
| broken-build | `python`; framework not detected | none reported | `python -m pytest` / none / CI yes | 0 days (HEAD log) | broken build not detected (see below) | **false** |

Snapshot equality: healthy 38 files, stale 31, no-CI 31, broken-build 38 - zero added, removed or
modified after inspection. Evidence strings per draft: `files_scanned=N`, plus
`test_config:pyproject.toml`, `lint_config:pyproject.toml`, `ci:present`, `readme:present`,
`activity:HEAD_log` where applicable.

The broken-build fixture really is broken: `python -m pytest` in it fails with
`tests/test_app.py::test_add - assert -1 == 5` (exit 1), and the healthy fixture passes
(1 passed). Inspection still reports `revival_mode=false` for broken-build because it never
executes a build or test - it is a bounded read-only inventory, so build health is a gap that
must be established by the recovery baseline, not by inspection.

## Gaps recorded

- **No framework detection**: `adoption.py` derives languages from file extensions only;
  `project_adapters.py` only delegates to `adapter_for(language)` (`PythonAdapter`, `NodeAdapter`,
  else no-op) to expose dependencies in an isolated worktree. No framework is named anywhere.
- **No dependency inventory**: config contents are read only for test/lint signals; declared
  dependencies (`pyproject.toml` dependencies, `requirements.txt`, `package.json` deps) are not
  parsed or reported.
- **No build-health detection**: a failing build reads exactly like a healthy one
  (`broken-build` above); the failing/passing baseline belongs to the recovery work order.
- History is inferred from the HEAD reflog, falling back to file mtimes; a shallow clone or a
  copied tree without `.git` changes what it can see.

No production change is proposed: inspection is read-only by design and all of this is
documented behavior, not a demonstrated defect. No new test was added (the existing
`tests/test_ideal_adoption.py` already covers purity, caps, no forbidden calls and no secret
leakage).

## Commands

- `& $py -m pytest -q tests/test_ideal_adoption.py tests/test_ideal_adopt_cli.py` -> **13 passed**.
