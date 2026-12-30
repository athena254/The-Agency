# First-pass authority inventory

[Phase 1 of the Lattice migration](2026-12-29-lattice-decentralization.md)
at `a17657a1` with local edits. Paths below start at `src/agency/`.
This is a source trace of selected paths. The controls describe code branches,
not live route availability or proof of consensus. The last column lists
proposed checks for the isolated cutover fixture.

| Entry | Decision and mutation | Current control | Next check |
|---|---|---|---|
| Butler staffing | `butler/service.py` calls `orchestrator.py::submit_staffing_request`. It selects a local worker for `submit_task` or invokes `submit_autonomous_task`. | Staffing policy resolves actor and request. A missing dispatcher or incompatible local identity blocks the reuse path. | Stop Butler after admission. Another worker must finish the same request once without treating the sender as a voter. |
| Registration | A connected orchestrator checks admission and waits for a Lattice node ID before local registration and permission issuance. | Failed and cancelled Lattice writes leave no new local registration. Pre-start local registration remains available. | Reconcile a Lattice write followed by local rejection or a crash. |
| Legacy spawn | `resolve_agent_proposal` rejects unsigned spawn votes and gateway or generic user votes. The automatic issuance branch was removed. | A legacy tally cannot trigger creation through this adapter. Lower-level tallies remain advisory. | Recover an independently approved factory action from committed evidence before enabling creation. |
| Owner Pilot | `admission/service.py::_submit` calls `_gateway_admit` and `admission/store.py::admit`. Coding has a distinct `_submit_coding` → `admit_coding` path. | Ordinary turns check scope, request identity, concurrent work and uncertainty. Matching replays reuse state. | Submit the same ID via two interfaces, then change its body. Expect one admission and a conflict. Repeat for coding. |
| CLI and HTTP | `cli/main.py::task_create` posts to `/v1/tasks`. `api/routers/tasks.py::create_task` calls `kernel/tasks.py::create_task`, which inserts into the store when configured. | Intake supports bearer and scoped grant branches. It checks queue pressure and named agents, strips caller-supplied grant digests and stamps verified ones. | Compare bearer and grant paths. A forged digest must never authorize a protected write. |
| Background execution | `dispatch.py::_dispatch_next` calls `kernel/tasks.py::take_next_pending` → `claim_next_pending` on the persistent path. `_spawn` invokes the executor. | Queue claiming prevents double selection. `orchestrator.py::_execute_fenced` handles grant-bound effects separately. | Race two claimants, then revoke before execution. Prove the claimant cannot publish with stale authority. |
| Factory | `factory/requested_agent.py::request_agent` calls `factory/service.py::approve` and `activate`. Parent provisioning in `_require_domain_parent` can activate separately. | Request validation, parent checks and blueprint approval govern issuance locally. | Call both activation paths without a finalized creation grant. Require refusal and no new voting rights. |
| Skills | `skills/executor.py::SkillExecutor.run` resolves an operation and calls `fn(payload)`. | Publication, granted permissions, input type and registered implementation are checked before invocation. | Revoke a task grant after skill selection. The operation must never run, even for a published skill. |
| Forge | `forge/orchestration.py::_dispatch_job` can persist a blocked transition via `_transition` or invoke `_runner`. | Assignment policy, applicable specification checks and code adapter approval constrain dispatch. | Run a fixture through direct and queued dispatch. A stale grant must prevent runner invocation. Keep merge and release separately gated. |

## Evidence still needed

Capture the existing allow and deny results before switching each path. Use
temporary stores, a counting fixture and an explicit decision ID. Compare the
stored identities, ballots, receipts and effect count after restart. Distinguish
queue admission, authorization to perform work and permission to publish.
Extend the inventory to cancellation, direct status updates, memory disclosure,
skill promotion and release before claiming complete coverage.
