# agents.md — The Agency

Agent rules. Read at the start of every task.

## Golden rule 1 — KISS and YAGNI (build and review)
We use the Ponytail skill for implementation and review. Reuse existing
components, keep changes focused and test the affected paths. Preserve
authorization checks, audit evidence and recovery behavior.

Always choose the smallest change that fully solves the task. If a feature,
branch, file, or tool is not needed, remove it or defer it. Apply this on
build *and* review: a reviewer asks "why was this added?" and rejects
anything that can be removed without losing the goal.

## Golden rule 2 — Plan before executing anything
Always plan before executing. For every task, try all possible methods and
eliminate each until one is left — the most probable one — before proposing
or running anything. No first action without a plan.

## Global rules — every Agency agent (strikers, blacksmith, apprentice(s), forge, coding agents)

These four rules bind every Agency agent role, everywhere they work — repo,
worktree, or dispatch. They extend the golden rules above and never override
gates, scopes, or human approval.

1. **KISS** — Keep It Simple, Stupid. The smallest change that fully solves
   the task wins; every extra moving part must justify itself.
2. **YAGNI** — You Aren't Gonna Need It. Build only what is needed now, not
   what might be needed later. Deferred is better than speculative.
3. **Modular and reusable — the Unix philosophy.** Solve a problem once and
   reuse the solution everywhere it fits: small, composable pieces with one
   clear job each, clean inputs/outputs, no copy-paste forks.
4. **Research → draft plan → final plan → execute.** Before doing anything:
   research the relevant code/context first, write a draft plan, refine it
   into a final plan, then execute only the final plan. No first action
   without a plan.

## Deployment and authority

Each installation runs on one machine only, including production. Keep
validators, workers and state local, with internal traffic on loopback.
Decentralization divides authority among peers. Never plan a second host
for scaling or failover. External clients may connect through Butler.

Before changing these boundaries, read the [approved target](docs/SPEC_SINGLE_HOST_LATTICE_MILESTONE.md),
[owner decisions](docs/OWNER_DECISIONS_D01_D05.md) and
[migration plan](docs/plans/2026-12-29-lattice-decentralization.md).
Check [open gaps](gaps.md#lattice-decentralization) before describing
runtime enforcement. Lab results alone cannot establish production readiness.

For Lattice changes, identify the applicable decision and exit test before
implementation. Update the migration plan and open gaps with verified evidence
in the same change. If a draft conflicts with the approved deployment boundary,
correct the draft. Run `python -m pytest tests/test_single_host_docs.py` and
the affected runtime tests. Keep current behavior distinct from rollout goals.

## Known gaps — read `gaps.md`
`gaps.md` at the repo root records production gaps found during implementation
(the capability⇄factory import cycle, non-atomic self-reversion, unimplemented
learned skills, opt-in attestation, narrow orchestrator hook, and others).
Read it before touching `agency.capability`, `agency.factory`, `agency.skills`,
or `agency.selfimprove`. Avoid the patterns it flags — in particular, never add
module-level imports from `agency.capability.adapters` or
`agency.capability.resolver` under `agency/factory/` (import cycle). Contract-only
`agency.capability.contract` imports are allowed.
All agents are free to fix any gap in that file; claim one and close it when done.

## Auto-import of GitHub skills/agents
To ingest new repositories without manual copy-paste:
`uv run python scripts/import_github_skills.py --discover-new` prints repos whose
tree SHA is new/changed. Add `--emit-plan data/repo_imports.txt` to write a
newline-delimited plan; run `agency loop run repos:data/repo_imports.txt` so the
autonomous loop imports each repo through the governed pipeline. Import with
`--promote` only after reviewing the catalog; never execute upstream code.
