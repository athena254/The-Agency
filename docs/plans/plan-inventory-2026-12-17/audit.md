# Plan inventory audit - 17 December 2026

Read-only audit of every plan document in `docs/plans/*.md` (18 plans) against the
working tree (base `2428119` + uncommitted work) and the handoff log in `gaps.md`.

**Method.** Each plan was read in full and its tasks/milestones classified as
DONE / PARTIAL / OPEN / SUPERSEDED / UNVERIFIABLE. DONE requires concrete
evidence: an existing source file, an existing test, or a recorded handoff
entry. No test suite was re-run for this audit and PR/CI history is not
readable from the working tree, so a few "wave proof" items stay
UNVERIFIABLE here. Absence of evidence was never treated as done.

## Summary

| # | Plan | Status | Next action |
|---|------|--------|-------------|
| 1 | `2026-11-27-ecc-wave2.md` | PARTIAL | Wire runtime specs into adapters/runtime verification; prove wave 3 via PR/CI history |
| 2 | `2026-11-27-forge-ecc-hardening.md` | DONE | Confirm wave-3 PR/CI merge in git history |
| 3 | `2026-11-29-agent-hierarchy-and-skill-loading.md` | PARTIAL | Owner roster cleanup (LT-48); record end-to-end owner journey |
| 4 | `2026-11-29-agentic-development-environment.md` | OPEN | Start Task 1 (session store/API); no implementation exists |
| 5 | `2026-11-29-forge-repository-map.md` | PARTIAL | Run the comparative value study; record real-attempt release proof |
| 6 | `2026-11-29-mission-control-ux-repair.md` | SUPERSEDED | Carry only still-wanted items (Calculator page, workspace sessions UI, capability mutations) into the successor |
| 7 | `2026-11-29-mission-control-ux.md` | SUPERSEDED | Same successor note; scoped record picker is MC-P1b |
| 8 | `2026-11-29-single-host-daily-driver.md` | PARTIAL | Durable scheduled briefing, standing-policy contract, Lattice escalation slice |
| 9 | `2026-11-29-unified-agency-capability-layer.md` | PARTIAL | Task 5 items: tool provenance bug, workflow pinned run, skill-pack acceptance, Forge profile fence |
| 10 | `2026-12-16-flash-production.md` | PARTIAL | 05 worker cancellation; 07 requalification; 08 owner gates |
| 11 | `2026-12-16-forge-agency-integration.md` | PARTIAL | F03-F09 (deployment config, admission, Butler decision, delivery, evidence, journey, tenant isolation) |
| 12 | `2026-12-16-one-butler-many-channels.md` | PARTIAL | Channels 07-15 (style, TUI client, Telegram poller + qualification, Slack/Discord/WhatsApp, controls, handoff, acceptance) |
| 13 | `2026-12-16-production-readiness.md` | PARTIAL | §1A crash-lease recovery, §1C Telegram, §2 journeys, §3 owner pilot gates |
| 14 | `2026-12-16-unified-mission-control.md` | PARTIAL | U04 remaining, U05 (next), U06, U07-U14 |
| 15 | `2026-12-16-mission-control-revamp.md` | PARTIAL | R02 (next), R03, R04-R18 |
| 16 | `2026-12-17-flash-agent-finish.md` | PARTIAL | Live release gates (owner) + LT-48 accounting; local matrix is green |
| 17 | `2026-12-17-unified-agency-forge-tui.md` | OPEN | T00 (compatibility freeze test) then T01-T13 |
| 18 | `FORGE_TO_IDEAL_FACTORY.md` | PARTIAL | Phase 5 backpressure in `forge run`, worker-seam metering, quarterly audit |

Totals: **1 DONE, 13 PARTIAL, 2 OPEN, 2 SUPERSEDED, 0 NO-TASKS.**

Release stays **NO-GO**: the live gates in
`docs/plans/flash-agent-finish-a5/release-gates.md` are NOT STARTED.

## Release-blocking cluster (work these first)

- Owner gates and live qualification: `2026-12-16-production-readiness.md` §3,
  `2026-12-16-flash-production.md` 08, `2026-12-17-flash-agent-finish.md` A5 -
  supervised owner trial, release approval, seven-day reliability, live
  governance, Telegram qualification, clean-host verification.
- Worker cancellation: `2026-12-16-flash-production.md` 05 - durable flag and
  claim CAS exist; a dispatcher/orchestrator cancel API is still missing.
- LT-48 roster discrepancy - 13,432 AGENT nodes, 5,131 removable duplicates;
  cleanup proposal prepared (`docs/plans/flash-agent-finish-a3/`), nothing applied.

## Detail

### 2026-11-27-ecc-wave2 - PARTIAL

- Wave 2 "runtime specs into adapters and runtime verification": only
  `external_agent.py:896` uses `spec_for`; `adapters.py`, `project_adapters.py`
  and `runtime_verify.py` never import it. Either wire the seam or record why
  the runner is the only seam.
- Wave 3 proof (PR, CI, merge after green gates): UNVERIFIABLE from the tree.
- Evidence: all 7 modules exist with `test_forge_ecc2_*.py`; `ci.yml`
  `timeout-minutes: 20`.

### 2026-11-27-forge-ecc-hardening - DONE

- All modules (`quorum`, `gold_set`, `handoff`, `regression_first`,
  `parallel_gates`, `diff_budget`, `escalation`, `loop_metrics`, `adapters`,
  `scheduler`) exist with slice tests and `test_forge_ecc_wiring.py`.
- Only wave-3 PR/CI history is unverifiable from the tree.

### 2026-11-29-agent-hierarchy-and-skill-loading - PARTIAL

- Release gate: owner roster not reduced; 13,432 AGENT nodes, cleanup
  proposal unexecuted, LT-48 open.
- End-to-end owner journey proof (§4.3): not recorded.
- Cutover gaps from old `gaps.md` entries (requested-agent parent resolution,
  admission/dispatch, skill evidence): likely closed by the now-green full
  suite - re-verify each before marking.
- Evidence: typed role/parent contract in `kernel/identity.py`,
  `identity_admission.py`, role-matrix tests in `test_agent_factory.py`,
  approved skill profiles in `requested_agent.py`.

### 2026-11-29-agentic-development-environment - OPEN

- Tasks 1-6 absent: no `src/agency/ide/`, no `prototype/ide_api.py`, no
  `gui/src/api/ide.ts`, no pywinpty/xterm dependencies. Start at Task 1.
- Only the pre-existing `/ide` surface exists (`gui/src/routes/Ide.tsx`,
  `gui/e2e/ide.spec.ts`).

### 2026-11-29-forge-repository-map - PARTIAL

- §6.1 comparative value study: `DEPLOYMENT.md:143` says not measured.
- §6.3 release proof (real Forge attempt, readable after restart): no
  recorded real-attempt evidence; the qualification test is env-gated.
- §6.2 "opt-in first rollout": ships ON by default (`DEPLOYMENT.md:94`) -
  confirm the deviation is intentional.
- Evidence: six `repository_map*.py` modules, five test files, API at
  `forge_records_api.py:612`, pinned `graphifyy 0.9.123`.

### 2026-11-29-mission-control-ux-repair - SUPERSEDED

Superseded by `2026-12-16-unified-mission-control.md` ("Do not resume old
worktrees"). Items with no successor coverage, carry only if still wanted:
Calculator page (`gui/src/routes/Calculator.tsx` absent), workspace sessions UI,
capability mutations HTTP lifecycle, Forge evidence deep link, UI-spec
inventories test, Calendar record picker (tracked as MC-P1b).

### 2026-11-29-mission-control-ux - SUPERSEDED

Declared "background" by the unified plan. §3.2 scoped record picker remains
MC-P1b; §2.3 launcher reserve/axe, §4.2 Forge retry and §4.3 Agents reason
translation were not re-verified. Its e2e acceptance cases were repaired under
the revamp R01 (full UI suite green).

### 2026-11-29-single-host-daily-driver - PARTIAL

- §2 durable scheduled briefing: no scheduler under `src/agency/admission/`,
  no `tests/test_owner_scheduled_briefing.py` (backlog Wave 3 R-2).
- §4 standing-policy contract: no fixture/policy integration test; owner
  decision pending.
- §5 Lattice escalation slice: `tests/test_owner_lattice_escalation.py` absent.
- §6 settlement/operator views, §7 peer/resource staging proof, §3.3 workflow
  owner wiring (C-2), §8 expansion table, §9 release gates: open.
- Evidence: healthz/readyz split, CometBFT local staging, packaging docs.

### 2026-11-29-unified-agency-capability-layer - PARTIAL

- 5.1 Tools: same-name/different-digest provenance bug still open.
- 5.2 Workflows: registry wiring exists; no pinned run/recover acceptance.
- 5.3 Skill packs: bundles tests exist; exact acceptance not shown as run.
- 5.4 Forge profiles: profile-to-attempt-fence binding for one Apprentice +
  one Striker fixture not verified.
- 5.5 Agent teams: resolver rejects `agent_team`; recommended to stay rejected.
- Tasks 0-4 shipped with saved journey evidence (FIRST_RELEASE_EVIDENCE.md).

### 2026-12-16-flash-production - PARTIAL

- 05: worker cancellation unimplemented (durable flag + claim CAS only).
- 07: matrix passed provisionally, but cold restart, backup restore, rollback,
  alert injection and user journeys NOT EXERCISED; requalify after changes.
- 08: owner gates NOT STARTED.
- 01-04 and 06 recorded PASS in `gaps.md`.

### 2026-12-16-forge-agency-integration - PARTIAL

- F03 deployment configuration (`forge/runtime_config.py` absent), F04 authorized
  admission (`forge/admission.py` absent), F05 Butler decision endpoint absent,
  F06 delivery tests absent, F07 evidence unproven, F08 journey/qualification
  absent, F09 tenant isolation tests absent.
- F01 verified at `16fb805`; F02 recorded PASS (zombie-finalizer residual risk).

### 2026-12-16-one-butler-many-channels - PARTIAL

- 01-06 recorded PASS (`channel_keys/profiles/ingress/jobs` + tests).
- Open: 07 style, 07A TUI client, 07B context switch, 08 Telegram poller +
  qualification (NOT STARTED), 09 demonstration, 10-12 Slack/Discord/WhatsApp,
  13 controls, 14 cross-channel handoff, 15 acceptance runbook.
- Channel routes stay off by default; specialist-side tool-memory isolation
  risk open.

### 2026-12-16-production-readiness - PARTIAL

- §1A boundary contract: passes, but a crash mid-turn leaves the gateway row
  `running` with no lease recovery.
- §1B migration: Pilot admission/dedupe closed, but measured success/latency/
  cost ranking is not implemented; native coding keeps separate admission.
- §1C Telegram restore/qualify: OPEN, launcher tree pins still differ.
- §2 journeys: cold restart, backup restore, rollback, alert injection NOT
  EXERCISED.
- §3 private pilot operability: supervised deployment, restore rehearsal and
  the 7-day/50-task trial not run.
- §4 governed execution: restore/rollback set passed; deployed-entry exercise,
  independent review, named approval pending.
- §5 release evidence: matrix green; NO-GO pending owner gates.

### 2026-12-16-unified-mission-control - PARTIAL

- U01-U03 done. U04 remaining (`Inspector.tsx`, selection/legacy links;
  `WORKSPACE_SHELL = false`). U05 next (unlock/scope switch, `Lock all`,
  `unified-access.spec.ts` absent). U06 composer parity absent. U07-U13 feature
  specs absent. U14 cutover absent; default entry unchanged.

### 2026-12-16-mission-control-revamp - PARTIAL

- Position R02 (next). R03 needs the shell enabled; R04-R18 have no
  plan-named specs yet; R18 release/rollback not started.
- R00 artifacts in `mission-control-revamp-r00/`; R01 green (UI suite 188/4/0).
- Explicit coverage gaps: four E2E skips (ThreadVisibility share grant,
  duplicate drawer pin), owner-token expiry.

### 2026-12-17-flash-agent-finish - PARTIAL

- Local matrix green: A0-A5 PASS, follow-up made `mypy src/` clean (460 files)
  and closed the mid-task revocation risk via per-call re-resolution.
- Open: all live gates (owner actions), LT-48 accounting, A3 cleanup proposal
  owner review. Release NO-GO by the plan's own rule.

### 2026-12-17-unified-agency-forge-tui - OPEN

- T00 compatibility freeze test (`tests/test_tui_entrypoints.py`) does not
  exist; T01-T13 have no implementation files (`src/agency/tui/` holds only the
  7 legacy files). `AGENCY_UNIFIED_TUI` switch absent. Start at T00.

### FORGE_TO_IDEAL_FACTORY - PARTIAL

- Phase 5 item 2: load-harness backpressure imported only for `forge load`,
  not `forge run`.
- Phase 5 item 3: cost/token metering at the worker seam unverified
  (`forge/cost.py` is capture-only).
- Phase 6 quarterly audit: ongoing process. Phases 0-5 otherwise have their
  modules and tests (test pass state not re-run here).

## Caveats

- Statuses come from source/test presence and recorded handoffs, not fresh test
  runs. Items marked UNVERIFIABLE need a run or an owner/PR check.
- `docs/plans/*.html`, `FORGE_TO_IDEAL_FACTORY.md` companions and the artifact
  directories (`flash-agent-finish-a2/a3/a5`, `mission-control-*`) were treated
  as artifacts of their parent plans, not separate plans.
