# Agent hierarchy and Factory skill-loading plan

**Goal** · Admit only the owner-defined agent roles and load an explicit, authorized skill set for each issued agent or Forge assignment.

**Architecture** · Keep the existing kernel `Agent`, Agent Factory blueprints, Skill Registry, capability resolver and Forge assignment lifecycle. Put role and parent validation at issuance and enforce the same relationship again at routing and dispatch. Use trusted, versioned definitions to provision skills and permissions.

The role vocabulary is in the [glossary](../../GLOSSARY.md). This plan records the target and the implementation work. The current runtime still admits other shapes of agent.

## Allowed roles and who may issue them

| Role | Parent, lifetime and creation | Where it receives work |
|---|---|---|
| **Butler** | One logical gateway for the owner service, configured at startup. The service identity can be audited and shown in the UI. | Owner requests, triage, status and routing to approved Domain Agents or Forge intake. |
| **Domain Agent** | Durable Factory identity for one explicitly approved domain. Start with Coding, Personal, Work, Business and Research. The owner can approve further domains without adding a role type. | Owns its domain's assignment and can route work to its approved Specialized Agents. |
| **Specialized Agent** | Durable Factory identity under exactly one active Domain Agent, in the same owner scope. The Domain Agent can propose a blueprint, and the existing approval authority authorizes issuance. | Work from its Domain Agent. Any direct UI request must resolve through that domain's admission and record the actual executor. |
| **Subagent** | Temporary identity under one active Specialized Agent, bound to one parent assignment. Issued from an approved profile with a deadline and a finite budget. | Its one assigned task. Returns result and evidence to its parent and expires on terminal outcome or deadline. |
| **Blacksmith** | One logical Forge manager per configured Forge service. Provisioned through the trusted Forge configuration. | Forge work orders, dispatch, verification coordination and evidence. Release decisions remain with the existing human authority. |
| **Striker** | External worker bound by Blacksmith to an attempt, using a configured and approved connection. | Only the assigned Forge work with its explicit scope and policy. |
| **Apprentice** | Internal Forge identity or profile with the approved capability level. Blacksmith binds it to an attempt. | Only the admitted Forge assignment and permitted tools for that level. |

**Implementation assumptions.** Subagents are leaves, with one temporary delegation level below Specialized Agents. The initial five domains are configurable startup defaults. Unclassified requests stay with Butler for clarification or explicit routing. The existing `general` identity can be retired once that flow works. A current `security` identity needs an explicit owner mapping, such as a defensive code-review specialty under Coding, or approval as a Domain Agent. `demo` is fixture-only. Planner, executor and verifier remain runtime functions. An external requester or connector is a principal and becomes a Striker only through a separate Forge assignment.

## What the current Factory does

| Entry point | Current behavior and gap |
|---|---|
| **Factory core** | The versioned `Blueprint` carries a string domain, capabilities and exact skill, prompt and workflow references. Create, validate, approve and activate are separate steps. Activation creates an identity and copies the skill refs into metadata. The kernel identity has no typed role or parent. Recovery and reversion also create identities and therefore need the same role policy. [Factory lifecycle](../../src/agency/factory/service.py#L286) · [Kernel identity](../../src/agency/kernel/identity.py#L95) |
| **Defaults and requests** | The Factory seed list includes `general` and `security` along with the five requested domains. Its seed definitions use prompt refs and don't supply skill refs. Butler can also seed plain legacy agents. Requested-agent creation selects published skills by purpose relevance, then prepares a prompt and blueprint. That search can suggest a candidate, but the current shape cannot enforce department-specific skill selection. [Default seed](../../src/agency/factory/default_agents.py#L42) · [Butler startup](../../src/agency/butler/service.py#L300) · [Requested Agent](../../src/agency/factory/requested_agent.py#L270) |
| **Other issuance paths** | The gated `/v1/agents` registration path, installed manifests, specialized coding bootstrap and approved Lattice spawn can enter registries directly. The autonomy engine can create a generic `spawned-*` agent from capability strings. The local delegation path verifies the target and depth but doesn't verify a Domain → Specialized → Subagent relationship. [HTTP registration](../../src/agency/api/routers/agents.py#L104) · [Manifest install](../../src/agency/agents/install.py#L101) · [Coding identity](../../src/agency/agents/coding_identity.py#L35) · [Lattice spawn](../../src/agency/orchestrator.py#L923) · [Autonomy spawn](../../src/agency/autonomy/engine.py#L109) · [Delegation](../../src/agency/orchestrator.py#L606) |
| **Skills and Forge** | `execute_skill` checks that the active identity is Factory-issued, matches the exact pin and has host authorization. Forge renders bounded role instructions from a separate helper. Its job role is still a free-form string and an unknown role can render empty instructions. The dispatch boundary needs to check role and worker eligibility before work starts. [Skill invocation](../../src/agency/orchestrator.py#L2036) · [Forge roles](../../src/agency/forge/orchestration.py#L86) · [Role instructions](../../src/agency/forge/agent_skills.py#L38) · [Work-order rendering](../../src/agency/forge/work_order.py#L147) |

## How skill loading should work

1. **Choose at approval.** Each approved profile declares exact skill IDs and versions, eligible role and specialty, required versus optional entries, and whether each entry supplies instructions or an executable operation. Reuse capability resolution to pin digests and transitive dependencies. Purpose-based search supplies suggestions for review. An imported or learned skill becomes loadable only after the existing publication checks and explicit profile approval.
2. **Resolve at activation and restart.** Resolve pins from the real Skill Registry, compare digests, and check lifecycle state, compatibility and declared permissions. Refuse activation or dispatch if a required skill is unavailable. Report an unavailable optional skill on the agent's capability view. Use the same checks for update, rollback and recovery. Preserve the old active version until an approved replacement is ready.
3. **Load for the assignment.** Apply the role's approved base instructions and only the assignment-relevant skill instructions. Expose only the corresponding executable operations. At call time require the skill's exact active pin and allow the intersection of role policy, current identity grants, parent assignment, task scope and skill/tool requirements. A parent may delegate a narrower scope. Cross-domain or higher-risk work returns to the owning domain or existing approval path.
4. **Record and enforce revocation.** Record role, target and actual executor, parent assignment, blueprint version and skill digest, effective grants, and evidence reference. Refuse fresh work and further skill calls once a required pin or identity is revoked. Keep historical receipts and provenance. Handle in-flight work through existing cancellation and uncertainty rules.

The profiles below are proposed skill intents. Provision each from an approved registry entry with verified coverage.

| Profile | Skills to provision |
|---|---|
| Butler | Owner conversation, intent triage, domain routing and status summaries. |
| Domain Agents | Delegation, acceptance and evidence review, plus domain-level skills. For Coding, requirements and repository triage. For Personal, calendar and task planning. For Work, project and meeting follow-up. For Business, business research and planning. For Research, search and source evaluation. |
| Full-stack, Backend, Frontend, DevOps and Bug Hunter | Full-stack integration and end-to-end checks. Backend contracts, data and tests. Frontend UI, accessibility and browser checks. DevOps configuration review and deployment planning. Bug Hunter defensive diagnosis, regression tests and fix verification. |
| Subagent | A minimal subset from an approved delegation profile. For example, a Frontend agent can assign checking one form's keyboard behavior, using the relevant accessibility inspection skill and a narrow workspace scope. |
| Blacksmith, Striker and Apprentice | Version the existing Forge role instructions under their approved role profiles. Blacksmith loads assignment and evidence skills. Each Striker loads work-order instructions and approved task skills through its connector. Each Apprentice loads skills for its approved level and assignment. Record the role/profile actually used independently of the worker's display name. |

## Implementation and verification order

### 1. Add the typed contract and protect issuance

1. Extend `tests/test_agent_factory.py` with a role/parent matrix. Accept the legal paths above. Reject unknown role, missing parent, wrong parent role or domain, cross-owner attachment, revoked parent, and caller-supplied role metadata or grants. Add recovery/reversion cases and prior-record migration fixtures.
2. Run `.venv/Scripts/python.exe -m pytest -q tests/test_agent_factory.py`. The new cases should fail before implementation.
3. Extend `src/agency/kernel/identity.py`, `src/agency/factory/service.py` and the existing capability projection with canonical role, owner, stable parent reference for durable identities, and a task/attempt binding for temporary identities. Add an additive migration. Keep historical records readable and require an explicit approved classification for legacy records entering the active roster. Enforce role compatibility at approval, activation, recovery and rollback. Reject typed-role mismatches at kernel/runtime admission.
4. Rerun factory, capability composition and restart cases. Verify duplicate active gateways and managers, cross-owner parents and role changes under a historical ID are refused. Verify an approved version update of the same logical domain preserves its owned specialties.

### 2. Route every creator through the right authority

1. Extend `tests/test_factory_default_agents.py` and `tests/test_requested_agent.py` with an exact startup roster and unauthorized-creation cases. Add entry-point coverage for `src/agency/api/routers/agents.py`, `src/agency/agents/install.py`, `src/agency/agents/coding_identity.py`, `src/agency/butler/service.py` and the Lattice spawn handler in `src/agency/orchestrator.py`. Enumerate active identities in the kernel, runtime directory and UI and require each to resolve to an approved role and identity source.
2. Update `src/agency/factory/default_agents.py` and Butler routing to seed and select only approved domains. Convert requested agents, manifests and imports to typed proposals or already approved activation references. Resolve legacy Coding and Blacksmith manifest entries to their canonical identities without duplicates. Keep fixtures isolated, and keep unknown legacy identities out of live routing while retaining their history. Preserve the existing authority checks on every ingress.
3. Run `.venv/Scripts/python.exe -m pytest -q tests/test_factory_default_agents.py tests/test_requested_agent.py tests/test_ui_spec_agent_capabilities.py`. Verify repeat startup and approved rollback show the same logical roster and scope.

### 3. Enforce delegation and Forge assignment before work starts

1. Extend `tests/test_orchestrator_delegation.py` with a Domain Agent handing work to its Specialized Agent, a Specialized Agent issuing one approved Subagent, and a denied extra level, cross-domain jump, revoked parent, duplicate replay and expired lease. Replace generic spawning in `src/agency/autonomy/engine.py` with a request to the governed issuance path. Check parent, actual executor, task scope and live grants at queue dispatch. Distinguish expiry from an outcome whose side effects are still uncertain.
2. Extend `tests/test_striker_apprentice_naming.py` and `tests/test_forge_apprentice_policy.py` with unknown-role, unavailable-worker and wrong-runner cases. In `src/agency/forge/orchestration.py`, `src/agency/forge/work_order.py` and the runner boundary, let authorized Blacksmith assign approved internal Apprentice or external Striker profiles. Acquire the existing attempt fence before launch. Reject the role swap before any worker starts.
3. Run `.venv/Scripts/python.exe -m pytest -q tests/test_orchestrator_delegation.py tests/test_striker_apprentice_naming.py tests/test_forge_apprentice_policy.py`. Assert zero operations for denied cases and one outcome for a replayed admission.

### 4. Lock skills and verify the owner journey

1. Extend `tests/test_skill_registry.py`, `tests/test_capability_composition.py` and `tests/test_ui_spec_conversation_runs.py` with approved profile resolution and assignment-time selection. Check an unapproved suggestion, a missing required pin, a retired or changed digest, wrong-role invocation, optional unavailable status, and a copied skill declaration with no grant. Match the failure at the correct boundary before changing runtime wiring.
2. Update `src/agency/factory/requested_agent.py`, `src/agency/skills/tool.py`, `src/agency/orchestrator.py` and `src/agency/forge/agent_skills.py` to use the approved profile and its resolved pins. Update `src/agency/prototype/agent_capabilities_api.py` and the Mission Control agent view to show role, parent, effective skills, unavailability and provenance. Carry actual executor through the saved task and transcript.
3. Run `.venv/Scripts/python.exe -m pytest -q tests/test_skill_registry.py tests/test_capability_composition.py tests/test_ui_spec_conversation_runs.py` and `npm --prefix gui run test:e2e -- e2e/butler.spec.ts e2e/collaboration.spec.ts`. Prove one owner request travels Butler → Coding → Frontend → a time-limited accessibility Subagent, returns evidence to the owner and leaves only the approved durable roster after expiry. Prove Forge reporting separately with an internal Apprentice and an approved external Striker fixture.

**Release gate** · Qualify with a dry-run inventory of blueprints, manifests, and active identities, then reconcile each ambiguous legacy entry with the owner. After cutover the owner directory, router and both registries should reject active identities outside the approved roles. Historical identities remain attached to their evidence and cannot receive fresh work.

**Baseline evidence** · The current checkout passed 135 tests across the Factory core, defaults, requested agents, skill registry, capability composition, local delegation and Forge role naming. This run establishes the behavior of the current implementation. The new role-matrix, migration and end-to-end checks above are implementation work.
