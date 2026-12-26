# Merge and cleanup ledger — 2026-12-25

Status: complete locally and on `origin/main` (fast-forward pushes only; no force, no history rewrite).
Base: `b856d233` (`rc-2026-12-24`, local tag kept). Final `main`: `f096ff6d`.

## Merges

| Source | Tip | Integration |
| --- | --- | --- |
| `origin/dependabot/docker/python-3.13-slim` | `3b23f023` | `291a790b` (`--no-ff`: `Dockerfile` python 3.11-slim -> 3.13-slim) |
| `origin/dependabot/pip/honcho-ai-2.11.0` | `46b3ca16` | `3b0c655a` (`--no-ff`: `pyproject.toml` honcho-ai 2.9.0 -> 2.11.0) |

Follow-up `f096ff6d` (`chore(deps): sync uv.lock with honcho-ai 2.11.0`) updates the four
`honcho-ai` lines in `uv.lock` so `uv lock --check` passes. No other dependency changed.

## Verification on `f096ff6d`

- `uv lock --check`: pass.
- `git diff --check`: clean.
- `ruff check src/ tests/`: all checks passed.
- `ruff format --check src/ tests/`: 1,115 files already formatted.
- `mypy src/`: no issues in 501 source files.
- `node --test tests/*.test.mjs`: 85 passed, 0 failed.
- Focused pytest (`tests/test_memory_factory_default.py`, `tests/test_forge_fallback.py`): 18 passed.

Limits: the ~57-minute full pytest run and a Docker image build (Python 3.13-slim base) were
not rerun here. CI static-check and test matrix remain Python 3.12 / 3.11 (`ci.yml`, `cd.yml`);
the 3.13 Docker base is not covered by that matrix and needs image-build qualification.

## Zero-loss evidence (archived before any deletion)

- Archive refs:
  - `refs/archive/2026-12-24/*` (13 refs, from the prior consolidation)
  - `refs/archive/2026-12-25/dependabot-docker-python-3.13-slim` -> `3b23f023`
  - `refs/archive/2026-12-25/dependabot-pip-honcho-ai-2.11.0` -> `46b3ca16`
- Patch backups: `D:\agency-merge-backups\2026-12-25\patches\dependabot-*.patch`
- Verified full-history bundles under `D:\agency-merge-backups\2026-12-25\`:
  - `The-Agency-all-2026-12-25.bundle` (SHA-256 `9A2DEDBE0F53CDCBCEEB8E1F68255855F7128B04758B7771DAA73115E489E766`)
  - `The-Agency-all-2026-12-25-pre-cleanup.bundle` (SHA-256 `4E5707673ED73B0E7A30C81A6C952C6EDB19F78BB331CD7A041490DCA5F6D74B`)
  - `The-Agency-all-2026-12-25-post-merge.bundle` (SHA-256 `BB2A46BA95E5548A4F78C74055E120AED1F3D7381FCC1AC656DF6374BB5DFF0F`)

Every deleted remote branch tip was proven an ancestor of `origin/main` and matched an exact
archive ref before deletion.

## Cleanup performed

- Pushed `main` fast-forward: `b856d233..f096ff6d`.
- Deleted merged remote branches: `fix/ci-green`, `refactor/kiss-yagni`,
  `dependabot/docker/python-3.13-slim`, `dependabot/pip/honcho-ai-2.11.0`.
  `origin` now has only `main`.
- `git fetch --prune origin` and `git worktree prune`: only `C:\Users\PC\The-Agency` on `main`
  remains; no local branches besides `main`, no stashes, clean working tree.
- `C:\Users\PC\The-Agency-worktrees\kiss-yagni` and `mc-u08` are empty (0 files, no `.git`)
  directory shells locked by an unidentified host process; no code is in them. They can be
  removed once the handle is released.

Out of scope (untouched): `C:\Users\PC\sentinel` is a separate repository with 21 worktrees,
13 of which have uncommitted/untracked files. Those need their own archive-first pass.

## Python 3.13 Docker base qualification (no Docker on host)

Docker CLI/daemon is unavailable on this host, so the Dockerfile path was qualified with the
installed CPython 3.13.16 in an isolated venv outside the repository
(`C:\Users\PC\AppData\Local\Temp\opencode\agency-py313-qualify`):

- `uv sync --frozen --no-dev` with `UV_PYTHON` set to 3.13.16 and
  `UV_PROJECT_ENVIRONMENT` set to the temp venv (mirrors `Dockerfile` line 33): pass,
  exact locked versions installed.
- `uv export --frozen --no-dev --no-emit-project` + `uv pip install --dry-run
  --python-platform linux --python-version 3.13`: 95 pinned runtime requirements
  resolved with 0 warnings/errors, confirming Linux 3.13 wheel/sdist availability in
  `uv.lock`.
- `uvicorn agency.api.server:app --host 127.0.0.1 --port 18765` with the Dockerfile's
  `data/` layout: startup complete; `GET /v1/health` returned `200` with
  `status=ok` and all six components `true`; `GET /v1/agents` returned `503` by design.

Conclusion: keep `FROM python:3.13-slim`. Remaining gap: an actual Linux `docker build`
and a CI Python 3.13 matrix leg (`ci.yml` currently tests 3.11/3.12) are still needed
before calling the container image production-qualified.

## Full verification on `4562074d` (2026-12-26)

`scripts/verify.sh --full` with default `C:` temp and `VERIFY_LOG_DIR` on `D:`
(`D:\agency-verify-2026-12-25\logs-final`): **RESULT: PASS**.

- `ruff-check`: pass; `ruff-format`: pass (1,115 files); `mypy`: pass (501 files).
- full `pytest`: **8,899 passed, 101 skipped, 8 warnings** (0 failed).
- `node-ui-tests`: 85 passed; `gui-build`: pass; `gui-e2e-config`: 307 tests / 39 files.
- `gui-e2e`: SKIP by design (`AGENCY_E2E` unset); `packaging-wheel`: pass
  (`dist\theagency-0.3.7-py3-none-any.whl`).

Environment notes: `C:` had reached 0 MB free during earlier runs, causing 10 disk-related
pytest failures; safe caches were cleared (4.23 GB free at rerun start) and those failures
disappeared. Redirecting `TMP`/`TEMP`/`TMPDIR` to `D:` also caused
`tests/test_forge_tui_build.py::test_valid_spec_invokes_fake_agent_and_surfaces_verdict` to
fail (drive-dependent `tmp_path`); with default `C:` temp its file passes 20/20. Full
Playwright e2e and the Windows packaging installer remain opt-in host gates, not release
evidence.
