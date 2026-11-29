# First release evidence — Unified Agency capability layer (2026-11-29)

**Scope.** Tasks 1–4 of [the unified capability plan](plans/2026-11-29-unified-agency-capability-layer.md) ship as one working slice; Task 0 is the baseline. Task 5 (Tools, Workflows, Skill packs, Forge profiles, Agent teams) had **not** started when this was recorded. Build branch `feat/unified-capability-layer`, worktree `C:/Users/PC/The-Agency-worktrees/unified-capability-layer`. All runs used the repo `.venv` interpreter and local fixtures/temporary databases; no live provider or deployment.

## Commits and gates

| Commit | Change | Verification actually run |
| --- | --- | --- |
| `92a5634` | Merge `main@c27aa59` into audited hierarchy `121d7e5` | `git merge-tree` clean; auto-merged `butler/service.py` and `orchestrator.py` only |
| `ab8c20f` | Task 0 baseline; Phase 4 source integrated, tests ported at Task 3 | Task 0 suite: **173 passed, 3 failed** (all three pinned baseline failures) |
| `996b377` | `feat(capability): persist resolved Factory capability manifests` | RED 6 failed → GREEN **156 passed**; Task 0 checkpoint 178 passed with only the 3 pinned failures |
| `bbaf8e3` | `fix(factory): govern capability manifest activation and recovery` | RED 10 failed → GREEN **145 passed**; Task 1 160 passed; Task 0 **189 passed, 0 failed** (pinned trio cleared) |
| `1149527` | `feat(runtime): enforce approved capabilities for each assignment` | RED 7 failed → GREEN **85 passed**; Task 0 checkpoint 189 passed |
| `f7254e8` | `fix(console): show effective capability and executor evidence` | UI **23 passed**; Playwright **30/30**; Task 3 85 passed |
| `9f8b844` | `chore: normalize capability layer formatting and typing` | Ruff check + format clean on all changed files; mypy back to exactly the 9 pre-existing baseline errors |
| `c1e8b5d` | Governed legacy classification: API route + CLI + guards | RED `test_http_classify_binds_actor_to_principal` 405 instead of 422 → GREEN **88 passed**; combined 136 passed; Task 2 checkpoint 158; Task 0 201 passed |
| `df5db0c` | Legacy forge manifest → canonical `blacksmith` | RED `identity not admitted` → GREEN **36 passed** (identity admission + default agents) |
| `c4a1093` | Lattice roster reconciliation script + tests | **5 passed**; Ruff + format clean; `git diff --check` clean |

Exact gate commands (all from the build worktree with `$env:PYTHONPATH=src`):

```powershell
$py = 'C:/Users/PC/The-Agency/.venv/Scripts/python.exe'
& $py -m pytest -q tests/test_capability_contract.py tests/test_capability_resolver.py tests/test_capability_composition.py tests/test_agent_factory.py tests/test_agent_request_entrypoint.py tests/test_orchestrator_delegation.py   # 189 passed
& $py -m pytest -q tests/test_capability_contract.py tests/test_capability_resolver.py tests/test_capability_composition.py tests/test_agent_factory.py tests/test_factory_imports.py                                      # 160 passed
& $py -m pytest -q tests/test_agent_factory.py tests/test_factory_default_agents.py tests/test_requested_agent.py tests/test_agent_request_entrypoint.py tests/test_agent_identity_admission.py                              # 145 passed
& $py -m pytest -q tests/test_skill_registry.py tests/test_skill_executor.py tests/test_orchestrator_skills.py tests/test_orchestrator_delegation.py tests/test_hierarchy_engine_phase3.py                                     # 85 passed
& $py -m pytest -q tests/test_ui_spec_agent_capabilities.py tests/test_ui_spec_conversation_runs.py                                                                                                                     # 23 passed
& $py -m pytest -q tests/test_capability_release_gate.py                                                                                                                                                                # 5 passed
$env:AGENCY_PYTHON = 'C:/Users/PC/The-Agency/.venv/Scripts/python.exe'
npm.cmd --prefix gui run test:e2e -- e2e/butler.spec.ts e2e/collaboration.spec.ts                                                                                                                                       # 30 passed (desktop + mobile)
```

**Final gate re-run at `92943d2`** (after every release-gate commit): Task 0 201 passed,
Task 1 172 passed, Task 2 159 passed, Task 3 85 passed, Task 4 UI 23 passed, release-gate
tests 5 passed, Playwright 30/30; Ruff check/format clean on all 27 changed Python files;
`git diff --check` clean. The larger Python totals than the per-commit rows above are due to
the regression tests added by the release gate.

Mypy reports **9 pre-existing errors** in memory-service wiring (`memory/service/store.py`, `orchestrator.py`, `butler/service.py`, `api/server.py`) — identical to the baseline at `92a5634`; no new mypy error was introduced.

## Saved journey evidence (controlled echo provider + temporary DBs)

- Manifest digest: `sha256:8a34d9e419cd0e869f466a2b3f38121b163f4da27af3180af7170eea56ccda9e`
- Assignment digest: `sha256:fdc2bb22eb29b07169b47100443e8711c49aa93c2523638013bba5308e2767dd`
- Task refs: Butler `9d747366133e4bdeba8f4b1c0cde79c7`, parent/root `ed4453c6-5469-4d5f-95f4-ff06d0507527`, frontend `delegation-fc44b3e94fe66bfc43279a2bb303140d`, Subagent `delegation-3a356d950f4ea74b2b0f348acc5f5ae1`
- Executor: `frontend-specialized`; one harmless executable pin `e2e-count@1.0.0` ran **once**; optional pin `e2e-optional@2.0.0` reported `skill_retired`
- Reload: digests, task refs, provenance, actual executor and `operation_calls = 1` identical after page reload
- Expiry: expired Subagent refused further work (`subagent lease expired; fresh work refused`), tasks before/after both `3`; durable identities remained in the roster

## Release-gate inventory and reconciliation

Dry-run at `9f8b844` via Hermes one-shot (`hermes -z`, explicit read-only prompt) and `audit_active_identities(..., quarantine=False)`:

- Three-store audit (kernel/runtime/router): `admitted=[]`, `quarantined=[]`, `orphans=[]`
- Factory `data/factory.db`: **0 blueprints / 0 events** — no stored manifest digests to reconcile
- Installed manifests (`data/agents/agents.yaml`): `coding-agent`, `auto-71b41d6dd48dc58e`; both untyped; the second was aliased to canonical `blacksmith` in `df5db0c`
- Lattice agent nodes at inventory: **1149 active** — research 706, work 117, coding 77, personal 77, business 77, general 53, memory 36, test 3, forge 3

`AgentFactory.classify()` was hardened (`c1e8b5d`): an ACTIVE typed blueprint cannot be reclassified, duplicate singletons per owner are refused, revoked/expired parents are refused, a stale live kernel/runtime identity is reconciled in place, and actor/evidence/`agent.classify` authorizer remain mandatory. The production caller is `POST /v1/agents/classify` (actor bound to the bearer principal) plus `agency agent classify`.

Lattice reconciliation (`scripts/capability_release_gate.py`, owner-approved bucket policy):

- Policy: research/work/coding/personal/business → `reconciled_to=<type>-agent`, active; forge → `reconciled_to=blacksmith`, active; general/memory/test → `status=quarantined`, `decision=historical-only`
- `--dry-run` at `df5db0c`: 1184 active agent nodes (count had grown from 1149 through intervening test/e2e fixture runs), 1184 pending updates
- `--write` with actor `owner` and evidence `first-release gate 2026-11-29: owner-approved bucket reconciliation (plan line 82)`: **1184 audited `node_updated` events**, each with `prior_state`
- Post-write state: **1091 active mapped + 93 quarantined** (54 general, 36 memory, 3 test); rerun `--dry-run` reports **0 updates** (idempotent)
- The data file is local runtime state and was not committed

## Deviations and honest limits

- Task 1 added a cross-owner blueprint-ID guard in `kernel/registry.py`; Task 2 made newer `activate` delegate to atomic `reversion`; Task 3 used `ProfileRegistry.resolve_assigned_pins` rather than calling `resolve` directly; Task 4 added a test-only quota reset endpoint and `workers: 1` in Playwright config. All were required for the stated gates.
- A Hermes one-shot for classification timed out after writing partial source/tests; the diff was reviewed and completed directly before commit. No partial commit was made.
- One mobile Playwright receipt test flaked on a first independent full run; it passed in isolation and in the two subsequent full runs (30/30 each).
- The full-repo suite is blocked by `test_forge_repository_map.py` importing the untracked `forge/repository_map_adapter.py` on `main`; that file was intentionally left untouched.
- No version was cut, so `CHANGELOG.md` was not changed. This evidence does **not** prove live-provider model quality, production deployment, real-PKI peer certificates, or enforcement for existing deployments. The Lattice reconciliation is a data-state action in the build worktree, not a production cutover.
