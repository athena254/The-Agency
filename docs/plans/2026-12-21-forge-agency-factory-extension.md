# The Agency Forge | Full software factory implementation companion

**Goal** — Carry a human-owned product goal through repository adoption, independent verification, controlled delivery, operation and learning. Preserve work already started in the [44-card Flash plan](2026-12-21-forge-level-4-flash.md).

**Architecture** — Butler receives requests. Agency dispatch connects approved tasks to Blacksmith. Blacksmith owns Forge jobs. Apprentice and Striker execute bounded work. Independent checks evaluate artifacts. Existing approval and release boundaries decide what can leave the machine. The 54 roles below describe responsibilities across this system.

**Stack** — The Agency at ccbb254 plus local edits observed on 2026-12-21. Python 3.12 development environment, Pydantic, SQLite, Git worktrees, pytest and existing CLI, TUI and MCP surfaces. Recheck the active branch on every handoff.

## Resume here

At inspection, branch `forge-a01` had new tests in `tests/test_forge_external_agent.py` for child placement and refusal of the main checkout. That observation does not establish test success. Keep those edits. Read the latest handoff and Git history before choosing the next card. If A01 is still active, finish its existing cases and record proof. If completed, follow the table from the latest proven result. Never recreate a worktree or reset completed cards from this snapshot.

**Naming** — “Card A01” means the original child-directory test. “Role A01” means the orchestrator. “X01” always means an extension card. Preserve original card IDs, branch names and evidence. These additions refine phase exits and order. They supersede the original start-at-A01 instruction and linear predecessor only at the insertion points below. The original test-first recipe, cost limits and handoff record apply to every X card. The technical baseline remains authoritative for supported interfaces. Resolve conflicts with the stricter existing permission or verification rule.

| Finish | Insert in order | Resume | Required evidence before advancing |
|---|---|---|---|
| A01–A12 | X01–X04 | B01 | Recoverable smoke build, route inventory, working and stale repository fixtures |
| B01–B02 | X05–X07 | B03 | Owner intent, challenged spec, design and protected test recipe |
| B03–B05 | X08–X11 | B06 | Ordered tasks, valid handoffs, role binding, risk and permission proof |
| B06 | X12 | C01 | One approved task crosses the real queue boundary exactly once |
| C01–C06 | X13–X14 | C07 | Independent critics, audit and relevant specialist evidence |
| C07–C08 | X15 | D01 | Recorded escalation and approval binding |
| D01–D08 | X16–X17 | E01 | Integrated candidate and traceable release packet |
| E01–E03 | X18–X19 | E04 | Staging and rollout drills with separate simulated and live statuses |
| E04 | X20 | F01 | Qualified workload and observed feedback signal |
| F01–F03 | X21–X22 | F04 | Deduplicated maintenance and end-to-end repair proposal |
| F04–F05 | X23 | F06 | Independent evaluation of improvement and reversion |
| F06 | X24 | Owner review | Seven-day record and separate verdicts for each capability |

For a stream already past an insertion point, retain its previous evidence. Run missing X checks against the current candidate before promoting that capability. Reopen an earlier card only for a demonstrated regression. A missing production grant blocks live delivery only. Offline engineering and drills can continue. A12 is a disposable worker smoke test, not a shortcut around adoption for customer repositories.

### Flash session prompt

```text
Read AGENTS.md, gaps.md, the linked base plan and this companion.
Read the last handoff. State the branch, base, current card and exact case.
Use only that card's source, nearest tests and necessary callers. Trace the route.
Write a short plan and one negative test. Run it. Explain the observed failure.
Make the smallest compatible fix, run the positive control and existing tests.
If already implemented, demonstrate it through the caller. Do not duplicate it.
Do not turn on live operations. Report skipped proof and stop after this case.
Return card, case, requirement, role, base, diff, test results, evidence,
simulation or live status, blockers, rollback and next eligible case.
```

### How to execute each extension card

Each numbered case is a separate red–green–review cycle. Do not implement every case in a card in one edit. Use one source and one test file at a time. The files are investigation starting points. For a missing connection, test the caller and modify that caller only after a passing unit contract. Record the actual path if a symbol moved. Do not add another dispatcher, registry, approval engine, database or top-level CLI.

From the active checkout, set `$py` as in the base plan. If its worktree has no venv, use the prepared Agency interpreter and verify imports resolve to this worktree before running tests.

```powershell
git branch --show-current
git status --short
git rev-parse HEAD
$env:PYTHONPATH = (Resolve-Path .\src).Path
& $py -c "import agency, pathlib; print(pathlib.Path(agency.__file__).resolve())"
```

Name the new case with its ID, for example `test_x03_invalid_adapter_stops_dispatch`. Append `-k x03` to its card command to run the focused case. Expect an assertion failure before the fix, then exit 0 with tests collected. Run the full listed files and the base plan checks before recording proof. A skipped critical test is missing evidence. Do not change the live queue, publish, deploy, install services or spend money under this documentation task.

## Current implementation boundaries

| Route | Trace from the real caller | What Flash must preserve |
|---|---|---|
| Chat | `src/agency/butler/router.py`, `src/agency/butler/service.py`, `src/agency/dispatch.py`, `src/agency/orchestrator.py` | Draft and direct dispatch differ. Check docs/QUEUE_OPERATIONS.md where available. AGENCY_TASKS_FORGE and lease recovery are separate settings. A finished chat task may still need approval. |
| Queue | `orchestration.py` BlacksmithOps, `admission.py` admit_submission, `assignment_policy.py` | Preserve submit_once, assignment policy, job IDs and fencing. Check actual runner selection in each caller. The policy prefers Apprentice where eligible. A default command string alone does not prove the active runner. |
| Direct | `mcp_server.py` forge_build → `src/agency/tui/forge_app.py` build_from_spec → `external_agent.py` → `pipeline.py` | Separate from queued work. A passing direct result cannot imply approved intake, queue state, independent checks or permission to ship. |
| CLI and autonomy | `cli.py`, `src/agency/cli/main.py`, `src/agency/autonomy/loop_workers.py` | Trace each preset separately. Test the installed runner in a disposable environment before removing older isolation safeguards. Keep explicit command overrides within existing policy. |
| Shipping | `integration.py`, `merge_queue.py`, `ship.py`, `remote_merge.py`, `github_release.py`, `deployment.py` | Proposal, local fast-forward, remote write, release and deployment are distinct operations. Approval for one never implies the others. |

Unless prefixed by another path, source filenames below resolve under `src/agency/forge/`. Existing symbols identify where to inspect. No row certifies that the end-to-end behavior already works.

## Extension cards

### X01 — Trace every entry point

Inspect `orchestration.py`, `mcp_server.py`.

1. Capture worker and pipeline calls in direct, queued, CLI and Butler fixtures. Record actual model, runner, job and report IDs or explicitly absent fields.
2. Submit a draft without dispatch permission. Expect zero worker calls. Repeat with a valid local fixture and one approved dispatch. Record any route that bypasses required evidence as ineligible for delivery.

Run `& $py -m pytest -q tests/test_forge_orchestration_wiring.py tests/test_forge_mcp.py`.

### X02 — Adopt and revive repositories

Inspect `adoption.py`, `project_adapters.py`.

1. Call inspect_repository and detect_revival_mode on healthy, stale, no-CI and broken-build fixtures. Compare tree snapshots before and after inspection. Record framework, dependencies, checks, history and gaps.
2. For a stale fixture produce a separate recovery work order. Repair the build in isolation, establish a failing and passing baseline, document how to run it, then rescan. No feature work until baseline evidence exists. Missing dependencies never justify arbitrary install commands.

Run `& $py -m pytest -q tests/test_ideal_adoption.py tests/test_ideal_adopt_cli.py`.

### X03 — Bind the approved adapter

Inspect `adapter_manifest.py`, `orchestration.py`.

1. Exercise load_adapter and validate_adapter on missing, malformed, extra-field and valid .factory/adapter.yaml files. Block unconfigured managed builds before worker launch. Keep read-only adoption usable.
2. Version 1 has version, build_command, test_command, lint_command, protected_paths and skill_profile. Validate resolved commands against owner policy. Never add deploy_command to v1. Resolve deployment via trusted environment policy. Verify stale adapter changes invalidate the work order.

Run `& $py -m pytest -q tests/test_ideal_adapter_manifest.py tests/test_ideal_adopt_cli.py`.

### X04 — Curate guidance and skills

Inspect `agent_skills.py`, `work_order.py`.

1. Derive proposed AGENTS.md and CLAUDE.md changes from repository facts and tests. Preserve existing owner guidance. Repeat with unchanged input and expect an empty second diff.
2. Use skill_for and inspect src/agency/factory/skill_profile.py. Select approved stack and task skills only. A UI change gets visual and accessibility guidance. A backend change gets contract and data checks. Unknown or conflicting skill instructions cannot expand permissions. Never bulk-import the source collection.

Run `& $py -m pytest -q tests/test_ideal_agent_skills.py tests/test_forge_work_order.py`.

### X05 — Preserve human ownership of requirements

Inspect `spec_gate.py`, `planning.py`.

1. Use specs/<feature>/PRD.md as the owner-approved input. Missing goals, non-goals, acceptance or unresolved business decisions return a draft question. Preserve the original request and source revision. Flash may organize answers but cannot invent product intent.
2. Compare PRD.md with the original request in a separate critic context. Write assumptions, counterexamples and resolution to challenge.md. A shopping list requiring offline use must fail if its spec silently assumes a server. Reapprove changed scope and high-risk specs.

Run `& $py -m pytest -q tests/test_ideal_spec_gate.py tests/test_forge_plan_quality.py`.

### X06 — Design before dividing tasks

Inspect `spec_plan.py`, `spec_gate.py`.

1. In architecture.md trace each requirement to UI journey or API contract, types, modules, call flow, storage, error behavior, accessibility, performance target and reversal as relevant. Record privacy, trust boundaries, abuse cases and a decision rationale. Surface unresolved trade-offs.
2. Use tasks.md headings such as ## Wave 1: Storage. read_task_waves reads ordered waves. Verify dependencies separately before claiming graph validation. Block cycles, missing prerequisites and overlapping open changes. A vertical slice must deliver a testable behavior.

Run `& $py -m pytest -q tests/test_ideal_spec_plan.py tests/test_ideal_spec_wiring.py`.

### X07 — Freeze independent acceptance tests

Inspect `spec_gate.py`, `holdout.py`.

1. Before implementation, role B03 links every requirement ID in coverage.md to public checks and independent evaluator references. Freeze the five existing spec files and test recipe in a reviewed revision. Reject an uncovered requirement, even if all filenames exist.
2. Trace check_spec_gate and holdout_scenarios. Keep .factory/holdout discovery in the trusted environment. Verify the builder cannot list, read or change the private answers through its checkout, parent Git objects or tools. Use a separate sanitized workspace if necessary. A wrong implementation passing public tests must fail independent replay.

Run `& $py -m pytest -q tests/test_ideal_spec_gate.py tests/test_forge_holdout.py`.

### X08 — Use the existing handoff contract

Inspect `handoff.py`, `work_order.py`.

1. Round-trip make_handoff, validate_handoff and render_work_order using the example below. Preserve parent, requirement IDs, model revision, budget and artifact references across two hops.
2. Reject missing producer, unknown task, wrong spec revision and substituted artifact at consumption. Persist observed evidence through existing report stores. Reconstruct an attempt after a restart without trusting builder prose.

Run `& $py -m pytest -q tests/test_forge_ecc_provenance.py tests/test_forge_work_order.py`.

### X09 — Bind specialist responsibilities to real workers

Inspect `assignment_policy.py`, `routing.py`.

1. Use the role table below to select approved context, model and checks. Route an eligible tiny edit to the internal Apprentice. Test an explicitly requested or policy-permitted external Striker. Preserve promotion requirements and pin model versions.
2. Attempt an external Apprentice, internal Striker or C02 as a runtime worker identity. Require rejection with zero operations. If the chosen model becomes unavailable, log fallback and recompute independence, budget and permissions before launch.

Run `& $py -m pytest -q tests/test_forge_assignment_policy.py tests/test_forge_route_wiring.py`.

### X10 — Classify risk twice

Inspect `human_gates.py`, `protected_paths.py`.

1. Evaluate intended scope at intake and the complete observed diff before integration. Use the stricter result. Test a docs-labelled task changing payments, a renamed permission file, a sensitive operation in an innocuous filename and a migration.
2. required_human_gates inspects a bounded prefix. Place a sensitive path at position 257. Detect overflow before truncation and hold or validate the complete list in bounded batches. A missing diff, conflicting classification or unknown effect cannot lower risk.

Run `& $py -m pytest -q tests/test_forge_human_gates.py tests/test_forge_factory_safety.py`.

### X11 — Constrain tool access and cost

Inspect `tool_catalog.py`, `assignment_policy.py`.

1. Give one attempt only allowed paths, tool IDs, network destinations, time and spend. Exercise an out-of-scope tool request and a credential in the parent environment. Verify no invocation and no secret in reports.
2. Use disposable grants for tests. Expire or withdraw access on completion, timeout, cancellation and worker crash. A worktree alone provides no process containment. If grant enforcement is unavailable, mark unattended work blocked.

Run `& $py -m pytest -q tests/test_forge_shared_tools.py tests/test_forge_env_scrub.py`.

### X12 — Prove a complete task crossing

Inspect `orchestration.py`, `admission.py`.

1. Using temporary stores, trace approved Butler intake to one job, validated work order, attempt, report and returned approval_required status. Check feature-bound spec enforcement in BlacksmithOps and deliberately omit the feature on a managed request. Missing identity cannot bypass qualification.
2. Replay the same task after a simulated lost reply. Expect one durable job. Reconcile a stale worker as UNCERTAIN where its outcome is unknown. Preserve task, job and report IDs separately. Compare direct-build evidence and reject any claim of queue completion from that path.

Run `& $py -m pytest -q tests/test_service_forge_dispatch.py tests/test_gateway_forge_atomicity.py`.

### X13 — Require independent reviewers

Inspect `critic_providers.py`, `risky_review.py`, `quorum.py`.

1. Inspect AGENCY_CRITIC_FAMILIES, configured_critic_families, build_live_critics and apply_risky_review. Feed only spec, diff, test evidence and sanitized context. Confirm the external and internal paths and direct delivery enforce the required reviewer policy.
2. For high risk reject the same family under two aliases, a missing second critic, or a builder acting as critic. Use independent families including a reviewer outside the builder family. For disagreement run a permitted independent adjudicator. Unresolved disagreement goes to a named human. No synthetic scores.

Run `& $py -m pytest -q tests/test_ideal_critic_providers.py tests/test_ideal_critic_wiring.py`.

### X14 — Verify specialist evidence

Inspect `security_audit.py`, `runtime_verify.py`, `review_loop.py`.

1. Connect the existing six-phase run_security_audit report to the trusted delivery decision. Verify all required phases completed and findings have independent evidence. A heuristic pass has limited scope. Test missing audit, unresolved finding and unavailable reviewer using inert fixtures.
2. For changes requiring specialist checks attach dependency origin and license inventory, performance results, resilience, browser and accessibility evidence or relevant device review. Check consolidation, drift and documentation claims. For the five-point review policy require a real 5/5 and zero actionable findings. At the cap stop and report actual score.

Run `& $py -m pytest -q tests/test_ideal_security_audit.py tests/test_ideal_review_loop.py`.

### X15 — Escalate with a decision packet

Inspect `approvals.py`, `gate_attestation.py`.

1. Trigger each mandatory human category below. Return context, evidence, options, recommendation, deadline and default hold. Reject silence, generic agent identities, wrong environment and reused evidence.
2. Verify expiry, revocation and changed candidate invalidate authorization at consumption. approval_grants.py is shadow-only. Show that a would-grant event cannot approve shipping. A human decision cannot supply a missing required test.

Run `& $py -m pytest -q tests/test_forge_approvals.py tests/test_forge_release_binding.py`.

### X16 — Integrate without damaging main

Inspect `integration.py`, `merge_queue.py`.

1. Use propose_integration and evaluate_merge on two disjoint candidates and two conflicting candidates. Check open pull requests and protected paths. Missing overlap evidence blocks unattended integration. Rebase or resolve in isolation and rerun checks on the actual combined tree.
2. Exercise ship_branch only on disposable repositories. Verify stale base, dirty main, target checked out elsewhere and missing approval fail safely. Keep local opt-in behavior explicit. A local merge does not authorize remote writes.

Run `& $py -m pytest -q tests/test_forge_merge_queue.py tests/test_forge_smoke_ship.py`.

### X17 — Package evidence for review

Inspect `remote_merge.py`, `github_release.py`.

1. Generate a draft PR and release packet with spec revision, exact base and candidate, evidence links, dependency inventory, changes, user-visible before/after, rollback owner and manual actions. Use CLI output pairs or screenshots as appropriate. Reject a stale or unsigned artifact where signing is required.
2. Use fake remote adapters. Check dry-run defaults, named approver, remote allowlist, destination and immutable candidate binding. Missing authorization produces zero network writes. Validate the integrated candidate again before packaging and preserve it through cleanup.

Run `& $py -m pytest -q tests/test_forge_remote_merge.py tests/test_forge_github_release.py`.

### X18 — Prove staging and recovery

Inspect `deployment.py`, `rollback_plan.py`.

1. Read plan_deployment, execute_deployment_step and run_staged_dry_run. Use a disposable service and an injected runner. Deploy A, stage B, run smoke checks, break readiness, restore A and confirm fixture data. Capture actual observed version and restoration time.
2. Test invalid rollback plan and rollback failure. Hold further promotion and escalate. Never mark a rehearsal from a plan alone. For an authorized staging target repeat with the same immutable artifact and environment-specific evidence. Keep simulated and observed records separate.

Run `& $py -m pytest -q tests/test_ideal_deployment.py tests/test_ideal_rollback_plan.py`.

### X19 — Control progressive delivery

Inspect `deployment.py`, `smoke.py`, `slo_halts.py`.

1. Define environment-owned rollout stages, sample window, minimum sample size, error and latency limits and stop action before the trial. Simulate healthy, insufficient, stale and degraded telemetry. Insufficient data holds. A regression stops exposure and invokes the approved recovery path.
2. Test normal, canary and slow-canary paths against the risk table. Production requires explicit current authority, staging evidence and rehearsed recovery. With no authorized live runner report LIVE_UNPROVEN. Never implement a production switch to pass this test.

Run `& $py -m pytest -q tests/test_forge_deployment_proof.py tests/test_ideal_slo_halts.py`.

### X20 — Close the feedback loop

Inspect `maintenance.py`, `ci_feedback.py`.

1. Inject redacted CI, error-rate, usage and support fixtures with stable source IDs, deployment revision and timestamps. Use parse_ci_failures and plan_maintenance. Reject stale or untrusted input. Link symptoms to the affected release and owner.
2. Duplicate events produce one ranked candidate. A severe incident follows the incident runbook and escalation first. Preserve timeline, mitigation, restoration check and postmortem. No automatic customer communication. A real source requires observed delivery evidence before claiming monitoring.

Run `& $py -m pytest -q tests/test_ideal_maintenance.py tests/test_forge_ci_feedback.py`.

### X21 — Schedule maintenance safely

Inspect `scheduler.py`, `trigger_runner.py`.

1. Exercise daily dependency, defensive security and telemetry checks, weekly duplication, dead-code, performance, documentation and UI review, and event-driven CI or issue intake. Test UTC boundaries, duplicate webhook, missed tick, disabled owner and full queue.
2. Use evaluate_trigger and DurableScheduler separately. Verify a due decision does not imply installed scheduling. Require trusted event identity, bounded catch-up and stop checks. A stale repository re-enters X02. Do not install a host timer as part of a test.

Run `& $py -m pytest -q tests/test_forge_durable_scheduler.py tests/test_ideal_trigger_runner.py`.

### X22 — Process one maintenance request end to end

Inspect `maintenance_bridge.py`, `improvement_bridge.py`, `self_improve.py`.

1. Transform an approved, deduplicated proposal using adapt_proposals and existing issue/job bridges. Process one local ticket through builder, QA, review and handoff. Preserve originating signal and verify the next observation resolves the problem. If it recurs, reopen the same cause with new evidence.
2. Repeat with a dependency upgrade, a docs mismatch and a UI defect as separate cases. Require relevant tests, updated documentation and visual checks. Never send a ticket externally by default. Draft a reusable lesson after each verified fix.

Run `& $py -m pytest -q tests/test_ideal_maintenance_wiring.py tests/test_forge_self_improve.py`.

### X23 — Improve under independent evaluation

Inspect `gold_set.py`, `audit_replay.py`, `promotion_ledger.py`.

1. Keep owner-curated known answers outside the improvement worker. Compare current and proposed model, skill or prompt under identical budgets and cases. Include a deliberately wrong canary and an apparent cost win that loses correctness. Reject either regression.
2. Shadow-run a fallback, check quality and cost coverage and require recorded approval before any promotion. Rehearse withdrawing the change. Preserve Apprentice promotion semantics separately from model or policy changes. A change to a guardrail needs independent evaluation and a named human.

Run `& $py -m pytest -q tests/test_ideal_audit_replay.py tests/test_forge_promotion_wiring.py`.

### X24 — Audit the complete factory

Inspect `audit_replay.py`, `metrics.py`.

1. Select one real run and trace owner intent, spec, independent checks, assignments, tool grants, attempt costs, candidate, release status, monitored outcome and follow-up. Remove one evidence link in a copy. Replay must identify the exact missing step.
2. Report the six capability verdicts below and map every role to demonstrated evidence or explicit unavailability. Run the two frozen rounds and seven-day protocol in the base plan only once per eligible candidate. Never count a fixture, local seed or dry-run as live success.

Run `& $py -m pytest -q tests/test_ideal_audit_replay.py tests/test_forge_metrics.py`.

## Worked handoff for X08

The source design uses nested objects and extra statuses. Forge currently expects string references, a string producer, integer budget values and draft, ready, accepted or rejected. Preserve the richer details in linked records. An escalation belongs in the approval workflow. Do not pass the design YAML straight to Pydantic. Use existing money units at the cost boundary and avoid rounding a fractional dollar amount down to an integer.

```python
from agency.forge.handoff import make_handoff, validate_handoff

packet = make_handoff(
    task_id="job-17/attempt-1/review",
    parent_id="job-17/attempt-1",
    from_="striker",
    to="reviewer",
    spec_ref="specs/list@fixture-v1",
    producer="striker/fixture-model@v1",
    risk_class="medium",
    artifacts=("candidate:fixture-17",),
    acceptance=("REQ-01",),
    budget={"tools": 4, "minutes": 5},
    evidence=("tests:fixture-17",),
    status="ready",
)
wire = packet.model_dump(by_alias=True)
assert validate_handoff(wire).ok
assert "no_evidence" in validate_handoff({**wire, "evidence": []}).findings
assert "self_handoff" in validate_handoff({**wire, "to": "striker"}).findings
```

This example validates structure. A separate consumer must resolve each reference and bind it to the expected task and exact candidate. WorkOrder currently derives a draft task identifier from the title prefix and attempt. Test two identical prefixes in distinct jobs. Use existing job and attempt identity for durable correlation. Never use a display title as the sole replay key.

## Risk, independence and human authority

Use the source routing matrix as the target for managed work. Job classes trivial, standard and risky currently map to low, medium and high in work_order.py. A critical envelope needs at least the high controls. Enforce stricter existing gates. An approval cannot override a failed mandatory check.

| Risk | Required role checks | Delivery boundary |
|---|---|---|
| Low | D01, D02, A11 for docs, formatting and narrow changes with passing tests | Eligible for existing explicitly authorized low-risk automation only. Preserve default human approval. |
| Medium | Low checks plus D03 where relevant, D04, D05, D06, D08 for features and dependencies | Record evidence or a trusted applicability decision for each. Require canary proof. |
| High | Medium checks plus D07 and independent cross-family review | Auth, payments, permissions, cryptography, factory policy, safety and destructive work require F01. Use slow canary only after approval. |

The source risk table treats reversible migrations as medium while its independence rules flag migration paths high. Use high for migration paths until the owner resolves the conflict. Never allow the builder to downgrade risk. X10 must test both classifications.

Mandatory human decisions cover irreversible data actions, identity and access changes, payment and cryptographic changes, spend beyond policy or new vendors, legal and compliance attestations, safety-critical sign-off, incident communications and edits to factory safeguards, budgets, critic rules or permissions. No production action without independent verification. Escalate unresolved drift, reviewer disagreement, budget exception, significant incident, missing attestation evidence or requests outside a tool grant. Silence holds the task.

Apply additional independence checks where relevant. Require a separate architecture family and high-risk human design review, user evidence for UX and brand decisions, reconciliation counts and shadow reads for data changes, independent evaluation datasets for AI work, specialist review for domain packs, policy and independent plan checks for infrastructure, explicit thresholds for rollout, a second decision-maker for serious incident mitigation and sampled support QA with a human appeals path. Physical tests, professional certification and external communications remain with the appropriate humans.

## Responsibility map

The 54 identifiers below come from the original role specification. The X column gives the first relevant proof to inspect. It does not certify implementation. For each applicable role record the assigned existing service, eligible worker or named person, the input and output references, independent verifier and verdict. Use the source specification for detailed inputs and destinations. Do not register these codes as new Forge worker identities. Where the source names only C01–C10 in its diagram, retain C11–C15 as optional specialist packs. An unavailable required specialist blocks that domain.

Tier 1 permits verified automation within scope. Tier 2 requires independent checks plus sampling or threshold approval. Tier 3 belongs to a named human. The most restrictive applicable rule wins.

| Role | Responsibility | Required output | Tier | Card |
|---|---|---|---|---|
| A01 | Orchestrator | task graph, assignments, status board | 1 | X12 |
| A02 | Context & Decision Records | per-task context packs, ADRs, pruned memory | 1 | X04 |
| A03 | Model Router | model selection, version pins, fallback chain | 1 | X09 |
| A04 | Tool & Permission Warden | scoped credentials, sandbox policy, egress rules, tool grants | 1 (3 for permission-model changes) | X11 |
| A05 | Budget Governor | spend caps, kill signals, burn reports | 1 | X11 |
| A06 | Policy & Guardrail Author | policy-as-code rules, CI checks | 2 (3 to loosen rules) | X10 |
| A07 | Provenance & Audit Logger | append-only ledger, audit evidence packs | 1 | X08 |
| A08 | Eval Engineer | scores, regression reports, factory release gate | 1 | X23 |
| A09 | Self-Improvement Agent | proposed playbook and prompt changes as tested PRs | 2 | X23 |
| A10 | Pipeline Reliability & DevEx | retries, fixes, tooling improvements | 1 | X12 |
| A11 | Drift & Hallucination Detector | drift flags, fake-package alerts, bias findings | 1 | X10 |
| B01 | Product Strategy | roadmap proposals, pricing options | 3 | X05 |
| B02 | Spec Compiler & Requirements | structured spec, assumption log, requirement IDs | 2 | X05 |
| B03 | Spec-to-Test Translator | executable acceptance tests, coverage matrix | 1 (independent of builders) | X07 |
| B04 | Regulatory & Privacy Analyst | control requirements, privacy impact assessment, draft terms | 2 (3 for legal sign-off) | X06 |
| B05 | UX Research & Design | flows, prototypes, design tokens, copy, a11y annotations | 2 | X06 |
| B06 | Architecture | architecture design, API contracts, data models, ADRs | 2 | X06 |
| B07 | Threat Modeling & Security Architecture | threat model, security requirements, abuse cases | 2 | X06 |
| C01 | Frontend Builder | UI code, component updates | 1 | X09 |
| C02 | Backend & Integration Builder | service code, SDKs, integration adapters | 1 | X09 |
| C03 | Mobile & Desktop Builder | app code, store-ready builds | 1 | X09 |
| C04 | Data & Schema Builder | schemas, migrations, pipelines, dashboards | 2 (3 for destructive changes) | X14 |
| C05 | AI / ML Builder | models, prompts, agent configs, eval results | 2 | X23 |
| C06 | Systems, Embedded & Hardware Builder | firmware, drivers, HDL, toolchain changes | 2 | X14 |
| C07 | XR & Spatial Pack | XR code, scenes, interaction systems | 2 | X14 |
| C08 | Merge & Integration Arbiter | merged main, conflict resolutions | 1 | X16 |
| C09 | Refactor, Dependency & Legacy | refactor PRs, upgrade PRs, migration plans | 1 | X22 |
| C10 | Docs & Localization | docs, API references, runbooks, translations | 1 | X22 |
| C11 | Games Pack | gameplay code, levels, tools, economy configs | 2 | X14 |
| C12 | Web3 Pack | contracts, protocol code, economic simulations | 2 (3 before mainnet deploy) | X14 |
| C13 | Fintech & Healthcare Interop Pack | ledgers, payment flows, interface mappings | 2 | X14 |
| C14 | Telecom, HPC & Simulation Pack | network functions, simulation code, HPC jobs | 2 | X14 |
| C15 | Quantum & Geospatial Pack | quantum circuits, GIS pipelines, map services | 2 | X14 |
| D01 | Code Review Critic | verdict with severity-tagged evidence | 1 (independent) | X13 |
| D02 | Test Automation | suites, results, flake reports | 1 | X07 |
| D03 | Deep Verification | fuzz findings, mutation scores, proofs, safety-case evidence | 2 | X14 |
| D04 | Performance & Resilience Tester | load results, chaos reports, compatibility matrix | 1 | X14 |
| D05 | AppSec Critic | SAST/DAST findings, triaged vulns, crypto review | 2 | X14 |
| D06 | Supply Chain & License Auditor | SBOM, provenance attestations, license verdicts | 1 | X14 |
| D07 | Adversarial Red Team | exploit reports, injection tests, attack-path evidence | 2 | X14 |
| D08 | UX & Accessibility Verifier | WCAG results, locale checks, visual diffs | 1 | X14 |
| E01 | CI/CD & Release | signed artifacts, release candidates, release notes | 1 | X17 |
| E02 | Infrastructure | IaC changes, environments, clusters, networks | 2 (3 for permission changes) | X18 |
| E03 | Rollout Governor | staged rollout, promote/hold/rollback decisions | 2 | X19 |
| E04 | Observability & SRE | dashboards, alerts, runbook actions, capacity plans | 1 | X20 |
| E05 | Incident & Recovery | mitigations, timeline, postmortem, DR drill results | 2 | X20 |
| E06 | FinOps & Sustainability | cost reports, rightsizing PRs, savings | 1 | X11 |
| E07 | Support & Trust | resolutions, triaged bugs, policy actions | 2 | X20 |
| E08 | Telemetry-to-Backlog | ranked backlog items with evidence | 1 | X22 |
| E09 | Data Governance | lineage maps, retention jobs, deletion proofs | 2 | X20 |
| E10 | Security Operations & Identity | detections, containment actions, access reviews, advisories | 2 | X11 |
| F01 | Escalation & Executive Liaison | decision packets (context, options, recommendation, deadline), recorded decisions | 3 | X15 |
| F02 | Legal, Certification & Vendor Liaison | evidence packs, vendor comparisons, filing drafts | 3 | X15 |
| F03 | Go-to-Market & Creative Liaison | launch plans, campaigns, creative briefs, sales enablement | 3 | X17 |

## What counts as complete

Maintain six separate verdicts. Use PROVEN, IMPLEMENTED_NEEDS_PROOF, BLOCKED or ALREADY_PROVEN with the route, commit, environment, proof type, evidence IDs, reviewer, remaining manual work and expiry conditions. For a simulated success keep live status IMPLEMENTED_NEEDS_PROOF or BLOCKED. Do not report Level 4 delivery on the strength of a green worker test.

| Claim | Minimum evidence |
|---|---|
| Repository adoption | Healthy and abandoned fixtures pass X02–X04, with observed stack and reproducible baseline |
| Governed planning | One real approved goal yields all five spec files, protected acceptance tests, evaluated risk and traceable work orders |
| Level 4 candidate | Base E04 thresholds in both frozen rounds and X08–X17 evidence on the claimed routes |
| Staged delivery | A real authorized staging deployment, smoke evidence and recovery demonstration for the exact candidate |
| Production operation | Approved release, observed rollout, monitored health and verified recovery capability for a named environment |
| Selected Level 5 capabilities | Seven elapsed supervised days, a deduplicated maintenance cycle, successful stop and independent improvement evaluation |

Rollback one capability at a time. Stop new work on its route, reconcile active attempts, preserve audit records and return to the previous reviewed configuration. Never discard the owner's work or roll back a live database to erase failed evidence. An owner reviews any requested change to production authority separately.

## Design references

- [Base execution plan and qualification protocol](2026-12-21-forge-level-4-flash.md)
- [Agency ideal factory](../IDEAL_SOFTWARE_FACTORY.md), [prior implementation roadmap](FORGE_TO_IDEAL_FACTORY.md), [qualification record](../forge-qualification.md) and [remote operations](../SPEC_FORGE_GATED_REMOTE_OPS.md)
- [Original lifecycle and repository design](file:///D:/software%20factory/DARK-FACTORY-DESIGN.md), especially sections 2–8 and 10–12
- [Original 54 role contracts](file:///D:/software%20factory/dark-factory-agent-spec-v2.md), especially sections 1–8
- [Role coverage, tiers and human decisions](file:///D:/software%20factory/sdlc-roles-v3.md), appendices A–C
- [Collected workflows and skill notes](file:///D:/software%20factory/LEARNINGS.md)

The D: references are local to the owner's machine. This companion records the decisions needed for execution when those files are unavailable. Treat the original collection as design material, never as permission to install or run unreviewed third-party code.
