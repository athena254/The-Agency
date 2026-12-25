# Worktree and branch consolidation — 2026-12-24

Status: local consolidation complete; no push.

Repository: `C:\Users\PC\The-Agency` (branch `main`).
Consolidation base: `e34f46bf` (`main` before the merge wave).
Last code commit before this ledger: `54ded912` (`fix: clear strict mypy errors across consolidated tree`).

## Constraints

- Consolidate locally only. No push, rebase, squash, or force history rewrite.
- Preserve history with merge commits or fast-forwards.
- Lose no code. Archive every discarded branch, stash, scratchpad or detached tip before
  pruning, and keep a bundle plus patch backups outside the repository.
- Keep unreferenced generated JavaScript out of `main`, but retain it in the backup.
- Leave the running Agency stack and `.env` untouched.

## Branch integration

| Source | Tip | Integration |
| --- | --- | --- |
| `integration/batch4` | `80e76bea` | merged at `0e787fb7` (`merge: integrate batch4`) |
| `board/task2` | `86666ba9` | merged at `7f663220` (`merge: integrate board handoff, queue recovery and memory hardening`) |
| `forge-a01` | `bba0e03e` | merged at `d9990c51` (`merge: integrate forge qualification, improvement and audit branch`) |
| `refactor/kiss-yagni` | `e1d09d8d` | merged at `3001f1fb` (`merge: consolidate kiss-yagni refactor on integrated main`) |
| `fix/ci-green` | `9c69a5a9` | already an ancestor of `main` at `20332e09`; verified merged |
| `lane/noncoding-sandbox` | `acb04fd0` | already an ancestor of `main` at `4560b6c5`; verified merged |

First-parent sequence around the merge wave:

`e34f46bf` → `2373f418` (docs alignment) → `0e787fb7` (batch4) → `7f663220`
(board) → `d9990c51` (forge) → `3001f1fb` (kiss-yagni) → `b9bd1a4a` →
`e5448b7b` → `54ded912` → this ledger commit.

### Merge reconciliation and post-merge fixes

- `src/agency/dispatch.py`: kept one rich cancellation method,
  `async def cancel(task_id, *, reason="cancelled by owner", remote_known=True) -> Task | None`,
  removing the duplicate legacy boolean-returning variant.
- `b9bd1a4a`: updated stale expectations in `tests/test_forge_fallback.py` to match
  the merged failure classifier from `45fd8e8d`. Production classifier behavior was
  not weakened or changed.
- `e5448b7b`: reconciled post-merge formatting, fixtures, docs and dispatch/orchestrator
  edits; rebuilt GUI assets were renormalized with no content diff.
- `54ded912`: cleared strict mypy errors in 11 source files with annotations, type
  guards and explicitly typed nested functions only. No behavior change intended.

## Working trees, untracked work and temporary checkouts

- Canonical tracked WIP files called out in `docs/refactor/NEEDS_HUMAN.md`
  (`butler/service.py`, `dispatch.py`, `forge/local_runner.py`,
  `forge/orchestration.py`, `orchestrator.py`, `tests/test_service_forge_dispatch.py`,
  `tests/test_task_dispatcher.py`) were verified present in the consolidated tree.
- Main-checkout untracked reports were backed up to
  `D:\agency-merge-backups\2026-12-24\main-untracked-reports\` (22 files) and are not
  committed; `main` has no untracked files.
- `D:\agency-b4` untracked artifacts were backed up to
  `D:\agency-merge-backups\2026-12-24\b4-untracked\`. The two unreferenced generated
  JavaScript bundles (`index-D2C7hWAL.js`, `index-D7kyqL06.js`) were intentionally
  excluded from `main`. The tracked qualification spec is present as
  `gui/e2e/board.qualify.spec.ts` (identical to `gui/e2e/board.spec.ts`); the older
  untracked backup copy is retained under `b4-untracked`.
- `D:\agency-head` was detached at `ccbb2546` (archived as
  `refs/archive/2026-12-24/agency-head`). Its untracked `pilot.js` (98,657 bytes,
  SHA-256 `F64312CC54F31BFA33C0885882797CE48ACDFAEB62CDD14C53AD84D87E016467`) was
  backed up as `D:\agency-merge-backups\2026-12-24\agency-head-untracked-pilot.js`
  and matched the original hash before removal.
- `C:\Users\PC\scratchpad\agency-temp-copy` (a separate checkout of
  `adb98789`, branch `forge-coding-agent`, plus its `feat/improve-docstring-4`
  worktree) was archived at `refs/archive/2026-12-24/scratchpad-forge-coding-agent`.
  All 146 refs in that temporary repository were checked and found present in the
  current repository or in the backup bundle. The old temporary copy was pruned.

## Stashes and old WIP

All four stash commits were mirrored under `refs/archive/2026-12-24/` and exported
as patches in `D:\agency-merge-backups\2026-12-24\stashes\`.

| Stash | Commit | Backup | Analysis / outcome |
| --- | --- | --- | --- |
| `stash@{0}` | `b12f5e1c` | `stash-0.patch` | `pre-consolidation 2026-11-23`; superseded by evolved merged code, not applied |
| `stash@{1}` | `92807fb0` | `stash-1.patch` | `pre-final-merge-backup-2026-11-21`; superseded by evolved merged code, not applied |
| `stash@{2}` | `e4472795` | `stash-2.patch` | incomplete stray `DelegateTaskTool` registration from an older dispatcher workstream; superseded, not applied |
| `stash@{3}` | `86431b30` | `stash-3.patch` | `prompts WIP preserved 2026-11-20`; original dispatcher/TaskStore WIP landed and evolved in `main`, not applied |

The scratchpad `coding.py` draft (3,829 bytes) and its patch were saved under
`D:\agency-merge-backups\2026-12-24\scratchpad\`. It is an older draft lacking the
protected-path guardrail already present in `main`'s evolved
`src/agency/agents/coding.py`; it was not applied.

## Verification evidence

- `git diff --check`: clean.
- `ruff check src/ tests/`: all checks passed.
- `ruff format --check src/ tests/`: 1,115 files already formatted.
- `mypy src`: `Success: no issues found in 501 source files`.
- Node UI tests (`node --test tests/*.test.mjs`): 85 passed, 0 failed.
- GUI build (`npm run build`): passed; generated assets renormalized with no content diff.
- Focused post-merge Python regression run covering board, butler, Forge orchestration,
  gateway bridge, work queue, durable workspaces and workspace permissions:
  225 passed, 1 warning in 94.02s.
- `tests/test_forge_fallback.py` after expectation update: 16 passed.
- Initial full pytest before the stale fallback expectation update:
  8,897 passed, 2 failed, 101 skipped. The two failures were stale fallback
  expectations, fixed in `b9bd1a4a` without changing the classifier.
- Final full pytest on the consolidated tree (`54ded912`): **1 failed, 8,897 passed,
  102 skipped in 57m13s**. The single failure,
  `tests/test_forge_tui_build.py::test_valid_spec_invokes_fake_agent_and_surfaces_verdict`
  (`spec_passed` False under full-suite load), passes in isolation — its file reran
  20 passed, and the target test plus `tests/test_forge_fallback.py` reran 17 passed.
  Recorded as a load-dependent flake (same class as Q9 in `NEEDS_HUMAN.md`), not a
  green full run.

Not rerun in this pass (still documented as open/skipped in the repository):
`AGENCY_E2E=1` full Playwright suite, the heavy Windows packaging installer build,
and any live/provider qualification runs.

## Pruning performed after verification

All of the following had their commits preserved by `main` history and/or archive refs
before removal:

- Worktrees removed or de-registered via `git worktree remove` / `git worktree prune`:
  `C:\Users\PC\lane-ci-green`,
  `C:\Users\PC\The-Agency-worktrees\board-task2`,
  `C:\Users\PC\The-Agency-worktrees\forge-a01`,
  `C:\Users\PC\The-Agency-worktrees\kiss-yagni`, `D:\agency-b4`, `D:\agency-head`,
  `D:\lane-quant\checkout`. Two empty directory shells (`kiss-yagni` and stale
  unregistered `mc-u08`) are locked by an unidentified host process and remain on
  disk with zero files; they are not registered worktrees and contain no git data.
- Merged local branches deleted with `git branch -d`: `board/task2`, `fix/ci-green`,
  `forge-a01`, `integration/batch4`, `lane/noncoding-sandbox`, `refactor/kiss-yagni`.
- Local stash entries cleared; the four stash commits remain at their archive refs.
- Old temporary copy `C:\Users\PC\scratchpad\agency-temp-copy` and
  `C:\Users\PC\scratchpad\agency-temp-copy-worktrees` removed after archive check.
- Final `git worktree list` leaves only `C:\Users\PC\The-Agency`; `main` is the only
  local branch; `git stash list` is empty; working tree is clean.

## Archive and backups

- Backup bundle:
  `D:\agency-merge-backups\2026-12-24\The-Agency-all-2026-12-24.bundle`
  (17,127,540 bytes; SHA-256
  `3D645DDAAAEFD511687FBFBF0D2AF67D6BB3FF1E63F803B39C50751666DC8537`);
  bundle contains 136 heads.
- Archive refs under `refs/archive/2026-12-24/`: `agency-head`, `board-task2`,
  `fix-ci-green`, `forge-a01`, `integration-batch4`, `lane-noncoding-sandbox`,
  `main`, `refactor-kiss-yagni`, `scratchpad-forge-coding-agent`, `stash-0`,
  `stash-1`, `stash-2`, `stash-3`.
- Stash patches, scratchpad backup, untracked artifacts and logs remain under
  `D:\agency-merge-backups\2026-12-24\`.

## Open gates and known gaps (not cleared by consolidation)

- `docs/plans/BOARD_PROGRESS.md`: board tasks 06, 07, 08, 10d and 11 remain open or
  partially qualified. Live qualification is blocked pending verified identities,
  grants, model/health evidence and an approved test budget; the readiness inventory
  verified 0 executable identities against the live target.
- `docs/refactor/NEEDS_HUMAN.md`: push/PR authority (Q4) was not exercised — no push
  was performed; protected specifications (Q5) were not changed. Other open questions
  remain as recorded in that file.
- `docs/refactor/SKIPPED.md`: skipped refactor candidates W-11, W-12, W-14, W-09 and
  W-06 remain skipped; the full GUI Playwright run and packaging installer remain
  host/opt-in items.
- `gaps.md`: live release blockers and open incident/qualification findings remain as
  recorded there, including cross-owner memory isolation, provider credential
  boundary confirmation, Butler provider routing/incident follow-up and Forge X03
  managed-build/adapter proof. This consolidation did not rotate keys or close those
  live gates.
