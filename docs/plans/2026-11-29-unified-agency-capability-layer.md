# Unified Agency capability layer implementation plan

**Goal** · Give Agency one way to discover, approve, activate, upgrade, and inspect a versioned combination of capabilities. Prove it first with one owner request that uses an approved skill through the agent hierarchy.

**Architecture** · Extend `agency.capability` using its existing contract, resolver, adapters, index, and attestations. Keep authoritative records in the native registries. The Factory issues identities, the orchestrator owns task and delegation admission, the workflow executor owns run recovery, and Blacksmith owns Forge assignment and attempt fencing. Each reads the approved capability manifest and checks live state at its own execution seam.

**Implementation** · Python, SQLite, pytest, and the existing Mission Control React and Playwright setup. Use one change per commit. Start each task with its failing regression, confirm the stated failure, implement the smallest fix, rerun the affected tests, and run `git diff --check` before committing.

## 0. Establish the build baseline

1. Read [the hierarchy plan](2026-11-29-agent-hierarchy-and-skill-loading.md), [the audit](../../gaps.md#agent-hierarchy-and-capability-lifecycle-audit--2026-11-29), [MISSION.md](../../MISSION.md), and [GLOSSARY.md](../../GLOSSARY.md). Work in a clean branch and worktree. Record the base SHA and the commits it actually contains.
2. The reviewed hierarchy revision is `0f83aba` on `agency/hierarchy-role-contract`. The implementation worktree had uncommitted Phase 4 skill-profile changes during this review. Check the branch again before editing. Reuse its committed profile code once available. Check whether `121d7e5` (Subagent parent-task binding) and `cf30d8c` (Forge lease fencing) are already present or superseded. Integrate applicable fixes in the build branch with their regression tests. The Mission Control capability projection was in the main working tree during review. Confirm its source and tests are present before starting Task 4.
3. From the build worktree, set `$py` to a Python interpreter with the project's dependencies installed. For the existing Windows setup, use the commands below. Run the same suite again after Task 3. The audit found three requested-agent entry-point failures on `0f83aba`. Record the failures observed on your actual base and track them separately from new regressions.

```powershell
$py = 'C:/Users/PC/The-Agency/.venv/Scripts/python.exe'
$env:PYTHONPATH = Join-Path $PWD 'src'
& $py -m pytest -q tests/test_capability_contract.py tests/test_capability_resolver.py tests/test_capability_composition.py tests/test_agent_factory.py tests/test_agent_request_entrypoint.py tests/test_orchestrator_delegation.py
```

## Contract and ownership

- A **capability definition** is an existing `CapabilityRef` plus its immutable content digest. The native registry owns the content and lifecycle. Human-readable names and the search index are for discovery.
- A **capability manifest** is an immutable, approved revision of an owner-scoped agent or worker profile. It records its profile ID and version, eligible role and domain or specialty, direct pins, resolved transitive pins and graph digest, which pins are required, instruction or operation use where relevant, and the maximum requested permissions. Its canonical digest covers those fields. Approval evidence and the approver are bound to that digest through the existing approval and attestation mechanisms.
- **Activation** selects a manifest revision. Prepare and validate a replacement before changing the active pointer. Use the currently active revision as the expected value when changing it. Repeating the same activation must produce the same identity and outcome. Recover the active revision after restart. Rollback selects a previously approved revision after checking its current eligibility, permissions, and dependencies.
- **Assignment** uses the active manifest and existing task or Forge attempt records. Persist the selected manifest digest, actual executor, and effective pins or their evidence reference. Resolve optional unavailable entries explicitly. A required unavailable pin blocks fresh work. Calling a skill, tool, or workflow requires both a selected executable pin and the current intersection of identity grants, task scope, parent assignment, and operation requirements. A manifest requests permissions. Existing authorities grant them.
- **History** retains prior manifests and receipts. Revocation or digest drift stops fresh assignments and subsequent affected calls. Use the runtime's existing cancellation and uncertain-outcome handling for work already underway.

## 1. Persist a resolved manifest in the Factory profile path

**Depends on** · Task 0. **Files** · `src/agency/capability/contract.py`, `src/agency/capability/composition.py`, `src/agency/capability/resolver.py`, `src/agency/factory/service.py`, and `src/agency/factory/skill_profile.py` if present on the baseline. Tests in `tests/test_capability_composition.py` and `tests/test_agent_factory.py`.

- [ ] Add a case using the real composer and a temporary Factory DB. Resolve one published skill with a transitive dependency. Reload the saved profile and assert both exact pins and the canonical digest survive. Add a blocking compatibility case and verify it produces no approvable profile.
- [ ] Run the command below. The new cases should expose missing persisted transitive pins or unenforced compatibility on the audited baseline.
- [ ] Extend the existing profile persistence. Reuse `CapabilityRef`, `ResolvedCapabilityGraph`, `validate_graph`, `canonical_sha256`, and `AttestationStore` where applicable. Persist the resolved pins alongside the existing direct refs through an additive migration. Use deterministic ordering. Keep build dependencies injected so capability and Factory modules stay importable in either order. Keep legacy rows readable and require explicit approval to adopt a manifest for a legacy identity.
- [ ] Rerun the command and confirm both exact round-trip and blocked composition behavior. Commit `feat(capability): persist resolved Factory capability manifests`.

```powershell
& $py -m pytest -q tests/test_capability_contract.py tests/test_capability_resolver.py tests/test_capability_composition.py tests/test_agent_factory.py tests/test_factory_imports.py
```

## 2. Activate, recover, and roll back a manifest revision

**Depends on** · Task 1. **Files** · `src/agency/factory/service.py`, `src/agency/factory/default_agents.py`, `src/agency/factory/requested_agent.py`, `tests/test_agent_factory.py`, and `tests/test_agent_request_entrypoint.py`.

- [ ] Add regressions for a required pin retired after approval, a replacement interrupted during activation, a stale concurrent activation, and recovery or rollback with a revoked dependency. Include a pre-upgrade active default and a requested specialty under a Domain Agent after version replacement.
- [ ] Run the command below and record the first failing lifecycle transition for each case.
- [ ] Use one revalidation path for approval, activation, recovery, and rollback. Preserve the old active revision until the replacement has passed checks and its activation can be committed or recovered through the existing Factory lifecycle. Bind it to the stable owner and parent identity. Resolve requests through the current approved Domain Agent, with the canonical domain normalized before lookup. Route legacy records through the hierarchy plan's roster reconciliation and classification path. Preserve one active revision per owner and logical profile. Cover the existing startup and API entry points.
- [ ] Rerun the command. Require clean restart, one active revision, and the expected old revision after failed replacement. Commit `fix(factory): govern capability manifest activation and recovery`.

```powershell
& $py -m pytest -q tests/test_agent_factory.py tests/test_factory_default_agents.py tests/test_requested_agent.py tests/test_agent_request_entrypoint.py tests/test_agent_identity_admission.py
```

## 3. Enforce the same manifest at assignment and invocation

**Depends on** · Task 2 and the typed hierarchy from the hierarchy plan. **Files** · `src/agency/orchestrator.py`, `src/agency/skills/tool.py`, `src/agency/skills/executor.py`, `tests/test_orchestrator_skills.py`, and `tests/test_orchestrator_delegation.py`. Use the Phase 4 profile resolver and existing task evidence fields.

- [ ] Add regressions for a missing required skill, an optional unavailable skill, a revoked skill after dispatch, an executable skill requiring a grant absent from the parent task, and a documentation-only skill. Include direct targeting of an expired Subagent and replay after restart. Assert refused work produces zero skill calls and replay yields one child.
- [ ] Run the command below. Verify where the current runtime allows work or loses the effective profile.
- [ ] Resolve the manifest at assignment, persist the actual selection with the task, and make dispatch use the same role, lease, digest, and authorization rules for every assignment entry point. Reuse the existing task store for durable delegation replay. Pass trusted task and assignment context through `agency_skill` and revalidate live grants and pins at call time. Render instruction-only skills as scoped context and offer callable operations for authorized executable pins. Return a bounded reason for each optional unavailable pin.
- [ ] Rerun the command. Add the full Task 0 suite for the checkpoint. Commit `feat(runtime): enforce approved capabilities for each assignment`.

```powershell
& $py -m pytest -q tests/test_skill_registry.py tests/test_skill_executor.py tests/test_orchestrator_skills.py tests/test_orchestrator_delegation.py tests/test_hierarchy_engine_phase3.py
```

## 4. Project effective capabilities and prove the first owner journey

**Depends on** · Task 3 and the committed Mission Control baseline from Task 0. **Files** · `src/agency/prototype/agent_capabilities_api.py`, `gui/src/api/agentCapabilities.ts`, `gui/src/routes/Agents.tsx`, `tests/test_ui_spec_agent_capabilities.py`, `tests/test_ui_spec_conversation_runs.py`, and `gui/e2e/collaboration.spec.ts`.

- [ ] Add an API regression using actual Factory identity metadata and a persisted assignment. Assert that the view shows the published pin, provenance, actual executor, and optional unavailability. Add a browser fixture for one Butler → Coding → Frontend → Subagent accessibility task with a finite lease and one harmless executable operation. Check the evidence after reload and the Subagent's expiry.
- [ ] Run the commands below. The real pin case should expose the existing `skills` versus `skill_refs` mismatch on the audited UI baseline.
- [ ] Read the canonical profile and saved assignment projection used by dispatch. Show the blueprint and manifest version, parent, actual executor, effective skills, provenance, and unavailable reason using existing UI fields where possible. Keep the view owner and workspace scoped.
- [ ] Rerun both commands. Verify the approved operation ran once, the expired Subagent receives no further work, and durable identities remain available. Commit `fix(console): show effective capability and executor evidence`.

```powershell
& $py -m pytest -q tests/test_ui_spec_agent_capabilities.py tests/test_ui_spec_conversation_runs.py
npm --prefix gui run test:e2e -- e2e/butler.spec.ts e2e/collaboration.spec.ts
```

**First release** · Tasks 1–4 ship as one working slice. Run the roster dry-run from the hierarchy plan and reconcile legacy identities before enabling enforcement for existing deployments. Save the commit, test totals, manifest digest, task and executor references, and expiry result. This checkpoint uses one real application journey with controlled model and operation fixtures.

## 5. Extend the same contract to the next capability types

Start after the first release proof. Land each row independently using the same test, reproduce, implement, verify, and commit sequence. Keep the public interface centered on resolving a profile and checking eligibility so adding a type does not require a second catalog.

| Order | Implementation and test files | Regression and acceptance |
| --- | --- | --- |
| **5.1 Tools** | `src/agency/autonomy/forge_auto.py`, `src/agency/tools/importing.py`, `src/agency/tools/registry.py`, `src/agency/capability/adapters.py`, `tests/test_tool_import.py`, `tests/test_capability_tool_adapter.py` | Import two harmless implementations with the same name. A same-digest replay returns the existing tool. A different digest must either activate an explicitly approved revision or report a conflict, leaving the old artifact and its provenance intact. Assert actual executed behavior, active digest, and recorded provenance agree across restart before marking the adapter eligible for governed composition. Run `& $py -m pytest -q tests/test_tool_import.py tests/test_capability_tool_adapter.py`. |
| **5.2 Workflows** | `src/agency/workflows/registry.py`, `src/agency/workflows/executor.py`, `src/agency/capability/adapters.py`, `src/agency/api/server.py`, `tests/test_workflow_registry.py`, `tests/test_workflow_recovery_portability.py`, `tests/test_capability_startup.py` | Wire publication and the native executor into the normal service. Pin one approved two-step workflow. Run and recover it through its normal entry point. A revoked or drifted pin blocks new work, and recovery preserves the existing rules for uncertain side effects. Run `& $py -m pytest -q tests/test_workflow_registry.py tests/test_workflow_recovery_portability.py tests/test_capability_startup.py`. |
| **5.3 Skill packs** | `src/agency/capability/contract.py`, `src/agency/capability/resolver.py`, `src/agency/capability/composition.py`, `tests/test_capability_composition.py`, `tests/test_capability_resolver.py` | Version a reusable manifest of existing pinned skills and optional prompts. Resolve it into the consuming profile through the existing graph checks. Prove transitive digest enforcement, bounded resolution, and explicit pack upgrades. Existing prompt pack imports can continue producing drafts. Run `& $py -m pytest -q tests/test_capability_resolver.py tests/test_capability_composition.py`. |
| **5.4 Forge profiles** | `src/agency/forge/agent_skills.py`, `src/agency/forge/assignment_policy.py`, `src/agency/forge/orchestration.py`, `src/agency/forge/work_order.py`, `tests/test_forge_assignment_policy.py`, `tests/test_forge_fencing.py` | Attach approved attempt profiles to one internal Apprentice fixture and one external Striker fixture. Bind the selected profile and actual connector to the attempt fence before launch. Deny missing, unavailable, or wrong-kind workers before any start. Verify stale attempts cannot publish a receipt or change a successor. Run `& $py -m pytest -q tests/test_forge_assignment_policy.py tests/test_forge_fencing.py tests/test_forge_work_order.py`. |
| **5.5 Agent teams** | `src/agency/capability/contract.py`, `src/agency/capability/resolver.py`, `src/agency/orchestrator.py`, `tests/test_capability_resolver.py`, `tests/test_orchestrator_delegation.py` | Start when a named workflow needs a reusable team. Pin approved members and a coordinator in a manifest. Use existing work assignment and evidence paths. Test cross-owner membership, revoked members, and expiry before making `agent_team` resolvable. Run `& $py -m pytest -q tests/test_capability_resolver.py tests/test_orchestrator_delegation.py`. |

## Handoff for Flash

> Implement Tasks 0–4 in order. Use the committed hierarchy and Phase 4 work already available on your build baseline. Start each task with the regression in the plan and keep the change to the listed runtime seams. Use local fixtures and temporary databases. After each commit report its SHA, exact tests and outcomes, and any baseline or integration blocker. Move to Task 5 only when the first owner journey has saved evidence and the migration checks pass.
