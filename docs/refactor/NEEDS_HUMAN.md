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
