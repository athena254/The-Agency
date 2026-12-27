# Next release plan — after the 2026-12-24 consolidation

Status: plan only. No push, key rotation, live benchmark, or release cut is authorized by this document.

**Status update 2026-12-27** - Phase 0 freeze, Phase 5 verification and Phase 6
cut completed 2026-12-26 by explicit owner decision (CI 23/23 green, `v0.3.8`
tagged and released). Phases 1–4 remain open; they are the bar for the next
release, not retroactively met. See `gaps.md` (2026-12-26 plan audit).
Base: consolidated local `main` at `54ded912` (`fix: clear strict mypy errors across consolidated tree`),
ahead of `origin/main` by 56 commits. Consolidation ledger:
`docs/plans/2026-12-24-worktree-consolidation.md`.

## Goal and non-goals

Goal: cut a release from the consolidated tree that is safe to share between owners
and honest about live capability — i.e. close the P0 isolation/credential gates,
qualify live identities, prove the Forge managed-build path, and pass the full
verification matrix on the exact release candidate.

Non-goals (unchanged gates):

- No push or PR until the owner confirms authority (Q4 in `docs/refactor/NEEDS_HUMAN.md`).
- No changes to the 49 protected `docs/SPEC_*.md` files without explicit owner approval (Q5).
- No paid live benchmarks without an approved test budget.
- No inflating identity counts: no cloned IDs or auto-promoted DRAFT prompts.

## Phase 0 — Freeze the release candidate locally

1. Finish the final full pytest run on the consolidated tree and record the exact result in the ledger.
2. Confirm `git status` clean, only `main` local, archive refs and the backup bundle intact.
3. Snapshot the candidate: local tag (e.g. `rc-2026-12-24`) plus a fresh bundle, kept local until Phase 6.

Exit criteria: reproducible baseline — ruff check/format clean, strict mypy clean,
Node UI tests green, GUI build green, full pytest green (or every failure triaged as
pre-existing with a named owner decision, never silently skipped).

## Phase 1 — Close the two P0 safety gates (blocker for any shared instance)

From `gaps.md` (2026-12-21 live Butler findings, still OPEN):

1. **Cross-owner memory isolation.** Bind memory reads/writes to authenticated owner
   and workspace across shared workers: use scoped memory tools with a verified
   `ToolContext.memory_scope`, fix the orchestrator completed-task summary write, and
   exclude legacy records with no provable owner from ordinary recall. Fail closed
   without scope.
   Acceptance: two owners on one worker plus restart — authorized recall works,
   foreign markers absent from retrieval, prompts and replies.
2. **Provider credential boundary.** Rotate the affected Google key (owner action;
   agents must not handle live secrets), keep the startup probe off for the affected
   configuration until fixed, then make the probe use the selected provider's own
   transport and refuse unmatched destinations before attaching credentials.
   Acceptance: dummy-key recording-transport tests assert exact destination/auth
   scheme and zero cross-origin credential forwarding.

Exit criteria: both acceptance suites pass on the release candidate; key rotation
confirmed by the owner. Until then, keep separate customers off a shared instance.

## Phase 2 — Qualify live identities (300 verified executable)

Current measured state (`scripts/board_readiness.py --minimum 300`): 303 manifest,
301 trial registrations, 269 candidates, **0 verified executable**; 34 skipped
(14 `prompt_not_published`, 18 `prompt_not_found`, 2 `role_unclassified`).

1. Review and publish the 14 DRAFT prompts through governed workflows.
2. Create/bind approved prompts or blueprints for the 18 `*-department` agents.
3. Fix the `coding-agent` manifest entry to match its ACTIVE factory blueprint and
   resolve the legacy `blacksmith` alias.
4. Produce live registration, grant, model and health evidence per identity — the
   inventory CLI's executable count stays structurally 0 until `registered_ids`
   comes from a live source rather than the caller.

Exit criteria: readiness audit reports at least 300 verified executable identities
with evidence, not name matches.

## Phase 3 — Forge X03 and the remaining live board pieces

Open items from `docs/plans/BOARD_PROGRESS.md` (06, 07, 08) and `gaps.md`:

1. **Forge X03:** identify managed builds from trusted queue state and prove the
   approved adapter is bound before execution on the actual queue path.
2. **Board 06 (Butler):** add a channel-partition writer before wiring channel board
   evidence (today it would mint a dead binding per message); then qualify
   end-to-end channel delivery and full conflict resolution.
3. **Board 07 (executors):** run two independently authorized live agents through
   the governed exchange (controlled executors already pass offline).
4. **Board 08 (Forge):** configure a human-workspace-to-repository grant and an
   attested worker author so reviewed excerpts enter the owner submission path.

Exit criteria: each item has a live-path regression test plus dated evidence in
`BOARD_PROGRESS.md`/`gaps.md`; offline-only evidence does not close any of them.

## Phase 4 — Capacity on a provisioned host

1. Repeat the synthetic campaigns on the release candidate (300 and 2,000 items,
   300 slots, 50 users; fault mode `--faults`).
2. Run the 2,000-slot simultaneous-call campaign on a provisioned deployment —
   this cannot be proven on one shared host (10d stays open until then).

Exit criteria: published capacity report (`docs/operations/board-capacity.md`)
from the release tree, with retry/throttle/foreign-marker counts.

## Phase 5 — Full verification of the exact release candidate

1. `scripts/verify.sh --full` on a quiet host: ruff check, ruff format, strict mypy,
   full pytest, Node UI tests, GUI build.
2. `AGENCY_E2E=1` Playwright suite on a host with enough memory/disk (skipped
   locally per `docs/refactor/SKIPPED.md`; config validated by `--list` only).
3. Packaging: `uv build --wheel` plus the heavy Windows installer
   (`packaging/Agency.spec` + `AgencySetup.iss`) before release.
4. `scripts/verify.sh --bench` baseline on the candidate.

Exit criteria: every check green on the tagged candidate; any red check either
fixed or explicitly waived by the owner in `NEEDS_HUMAN.md` — never narrowed away.

## Phase 6 — Cut the release

1. Version bump, changelog and release notes naming the consolidation base
   (`e34f46bf`), the merge commits, and the verification evidence.
2. Push/PR only under the owner's Q4 decision; otherwise ship from the local tag
   and bundle, and record that choice here.
3. Rollback path: previous tag/bundle plus `refs/archive/2026-12-24/` refs remain
   the restore points; no history rewrite.

## Risks and honest limits

- Live qualification is the long pole: Phases 1–3 need owner-held secrets, governed
  prompt publication and possibly provisioned capacity — none of which consolidation
  can substitute for.
- Host limits (disk/memory) already forced e2e and installer skips; Phase 5 results
  from this host must be labelled as such.
- Known skipped refactor candidates (W-06, W-09, W-11, W-12, W-14 in
  `docs/refactor/SKIPPED.md`) stay skipped; they are not release blockers.
