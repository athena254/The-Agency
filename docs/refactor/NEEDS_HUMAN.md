# NEEDS_HUMAN.md

Decisions that cannot safely be made autonomously. Work continues on independent items meanwhile.

## Q1 - Which revision is the authoritative baseline?

- Context: `main` is at `b372fb8` but the canonical checkout carries 7 modified files and 12+ untracked files from in-flight work.
- Options: (a) `b372fb8` committed tree; (b) include the dirty changes.
- Consequence: including uncommitted work makes the baseline irreproducible and risks destroying another developer's work.
- Recommended: (a) `b372fb8`, already tagged `baseline-pre-refactor`.

## Q2 - Should the in-flight canonical-checkout work be integrated later?

- Files: butler/service.py, dispatch.py, forge/local_runner.py, forge/orchestration.py, orchestrator.py, 2 test files + untracked tests/reports.
- Recommended: leave untouched; the owner decides whether to commit/merge it separately. The refactor proceeds from `b372fb8`.

## Q3 - CI is historically red on main; a local `fix/ci-green` branch exists.

- Options: (a) verify baseline locally and treat CI red as pre-existing; (b) merge `fix/ci-green` into the baseline first.
- Recommended: (a) for now - do not merge unrelated branches into the refactor baseline. Re-evaluate after running the full local matrix.

## Q4 - Push / PR authority

- The final deliverable requires pushing `refactor/kiss-yagni` and opening a PR, but this session's GitHub credentials/authority are unconfirmed.
- Recommended: confirm the remote account and whether the session may push; do not force-push or rewrite shared history.

## Q5 - Protected specifications

- 49 `docs/SPEC_*.md` files are protected. Any refactor that would change them needs explicit owner approval.
- Recommended: no spec changes during simplification; document conflicts instead.

## Q6 - Target reduction expectations

- The brief targets ~50% fewer production implementation lines "where safely achievable"; an honest 25-35% is acceptable.
- Recommended: owner confirms that preserving behavior and security outranks hitting 50%.

## Q7 - Full-suite environment

- The developer `.env` makes at least one test fail environmentally. Baseline runs will hide `.env`.
- Recommended: confirm that hiding `.env` is the accepted baseline procedure (it matches the hermetic-suite claim in docs).

## Update 2026-12-21 - baseline CI is red

CI run 50691027097 for `b372fb8` failed: Lint (Ruff), Mission Control browser tests and at least 12 Python test shards
(ubuntu/windows, 3.11/3.12). This is pre-existing. Q3 stands: do not merge `fix/ci-green` into the refactor baseline
without owner approval, and do not disable tests to manufacture green.

## Q8 - The local baseline has 2 failing tests and 2 format failures

- Context: full suite on the unmodified tree -> 2 failed, 8334 passed, 103 skipped. Failures:
  `test_channel_acceptance.py::test_runbook_lists_every_gateway_adapter` (`lease_recovery` adapter has no runbook row)
  and `test_tui_entrypoints.py::test_forge_allowlist_matches_the_typer_registry` (`build-tool`, `tune-tool`,
  `shared-tools` are registered but not in `FORGE_DELEGATED_COMMANDS`). Ruff format fails on
  `src/agency/orchestrator.py` and `tests/test_forge_worktree.py`.
- Options: (a) treat as pre-existing and proceed with waves (verify.sh stays fail-closed and red until they are fixed);
  (b) fix them first as a separate, reviewed baseline-green change; (c) narrow verify.sh to ignore them (NOT recommended -
  it hides regressions).
- Recommended: (a) for now; `scripts/verify.sh --changed` gates each wave on the touched module and stays green,
  while `--full` honestly reports the known red baseline. If the owner wants a green `--full`, pick (b) with a separate commit.

## Resolution 2026-12-21 - Q8 (owner chose (b))

Fixed first in one reviewed commit, `95672f2`. `verify.sh --full` then showed all checks green except pytest,
which failed 8 different timing-sensitive tests; all 8 pass in isolation on the same commit. That is tracked as Q9.

## Q9 - Load-dependent pytest flakes

- Context: the 101-minute full run on `95672f2` failed `test_beta_failure_integrity.py` (2),
  `test_beta_tool_boundary.py` (1), `test_channel_discord.py` usage errors (4) and
  `test_orchestrator_specialist_dispatch.py::test_classic_planning_does_not_block_event_loop` (1).
  The same 8 pass in isolation in 5.72 s. An earlier 52-minute run had none of them.
- Options: (a) document and proceed with waves gated by `--changed`; (b) harden the flaky tests first;
  (c) re-run `--full` on a quiet host for a cleaner baseline.
- Recommended: (a) - they are pre-existing load sensitivity, not a regression from this branch.

## Resolution 2026-12-21 - Q9 (owner chose (b))

Hardened in `bbe38cf` without weakening any assertion. The 8 previously flaky tests passed 5/5 consecutive runs.
A full `verify.sh --full` re-run on the hardened tree is optional; the next full run happens before the final report.

