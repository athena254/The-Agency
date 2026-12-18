# Tool execution matrix - A2

17 December 2026. Candidate: local base `2428119` plus the uncommitted working tree.
Fresh evidence from this session only - earlier runs are not reused.

## Column meaning

| Column | Meaning |
|---|---|
| Registered | The tool exists in the process `ToolRegistry`. |
| Advertised | The tool appears in the prompt's `AVAILABLE TOOLS` (allowlist ∩ registry). |
| Authorized | Policy accepted the call (allowlist, beta, owner or assignment gate). |
| Executed | The tool actually ran and returned a result. |
| Denied | The call was refused with an error (no side effect). |
| Evidence | The passing test that proves the cell. A tool name in a prompt alone proves nothing; every attempted action needs a matching tool result and audit row. |

Rows marked **suite-level** are evidenced by a whole suite file, not by a per-tool
assertion - do not read them as per-tool proof.

## Matrix

| Identity source | Domain | Tool | Registered | Advertised | Authorized | Executed | Denied | Evidence |
|---|---|---|---|---|---|---|---|---|
| Default factory agent (x5) | coding, personal, work, business, research | calculator | yes | yes | yes | yes | - | `test_agent_tool_execution.py::test_default_agent_executes_local_tools_with_scoped_context` (5 params) |
| Default factory agent (x5) | same | utc_time | yes | yes | yes | yes | - | same test |
| Default factory agent | research | memory_query, memory_write | yes | yes | - | registry-level | legacy agent_id rejected | `test_tools_memory.py` (roundtrip, legacy agent_id rejection) |
| Default factory agent | research | web_search, web_fetch | yes | yes | - | local fixture | provider failure, DNS timeout | `test_tools_web.py` (local transport fixtures; `test_slow_resolver_times_out_closed`) |
| Default factory agent | research | agency_skill | yes | yes | pin + grant only | yes | unpinned / instruction-only pin / revoked | `test_orchestrator_skills.py` (`test_ordinary_agent_tool_loop_can_invoke_only_pinned_skill`, `test_instruction_pin_is_scoped_context_and_not_callable`, `test_skill_revoked_after_assignment_refuses_dispatch`) |
| Default factory agent | research | delegate_task, list_agents | yes | yes | depth-guarded | yes | unknown target, depth, expired lease | `test_orchestrator_delegation.py` (`test_delegate_task_executes_child_on_target_agent`, `test_delegation_depth_guard`, `test_delegated_result_is_recorded_on_the_parent_task`) |
| Default factory agent | research | forge_read | no (service registry) | no | - | - | not advertised | `test_default_agent_executes_local_tools_with_scoped_context` (asserts absence) |
| Default factory agent | research | sandbox_exec | yes (legacy registry) | no | - | - | yes - not provisioned | `test_matrix_denials_carry_audit_evidence` |
| Default factory agent | research | unknown tool | - | - | - | - | yes - unknown tool, audited | `test_matrix_denials_carry_audit_evidence` |
| Default factory agent | research | calculator (malformed args) | yes | yes | - | - | yes - invalid args, audited | `test_matrix_denials_carry_audit_evidence`, `test_tools_base.py::test_call_wrong_type` |
| Beta principal | research | utc_time | yes | yes | yes | yes | - | `test_beta_principal_restricts_tools_to_the_safe_pair` |
| Beta principal | research | memory_write | yes | yes | no | no | yes - beta policy, audited | same + `test_tools_driver.py::test_beta_principal_cannot_run_on_legacy_open_registry` |
| Beta principal | - | any non-safe tool | - | - | fail closed | - | strict policy or suspension | `test_beta_tool_boundary.py`, `test_audit_fail_closed_beta.py` (suite-level) |
| Owner Pilot | - | owner-granted tools | yes | yes | owner policy + budget | suite-level | forbidden / quota | `test_owner_tools.py`, `test_owner_budget.py`, `test_owner_policy.py` (suite-level) |
| Forge worker | - | forge tools | gateway-composed | - | - | suite-level | - | `test_forge_agent_skills.py`, `test_owner_pilot_forge_api.py` (suite-level) |
| Approved specialist | - | blueprint tool_requirements | must be installed | must be allowed | - | - | - | `test_default_blueprints_require_only_installed_tools` (requirements ⊆ installed ∩ allowed for all five defaults) |
| Sandbox worker | - | sandbox_exec (opt-in local) | yes | only when enabled | disposable sandbox | yes | no manager | `test_tools_sandbox.py` (`test_exec_echo_code_returns_stdout`, `test_exec_with_no_manager_is_not_ok`) |
| Worker with disposable worktree | - | opt-in local tools | only when enabled | only when enabled | worktree-scoped | suite-level | default off | `test_external_tools.py`, `test_safe_local_tools.py`; flag gating `test_agent_tool_execution.py::test_disabled_service_utilities_are_not_advertised` |

## Edge cells

| Case | Status | Evidence |
|---|---|---|
| Unknown tool | PROVEN | `test_matrix_denials_carry_audit_evidence`, `test_tools_base.py::test_call_unknown_tool` |
| Malformed input | PROVEN | `test_matrix_denials_carry_audit_evidence`, `test_tools_base.py::test_call_missing_required` / `test_call_wrong_type` / `test_call_unknown_extra_property` |
| Timeout | PROVEN at tool layer | `test_tools_base.py::test_call_timeout`, `test_tools_web.py::test_slow_resolver_times_out_closed` |
| Budget | Suite-level | `test_owner_budget.py`, `test_beta_budget_store.py`, `test_owner_spending*.py` |
| Provider failure | PROVEN | `test_tools_web.py::test_search_network_error_is_not_ok` / `test_search_http_error_is_not_ok`, `test_tools_driver.py::test_llm_raises` |
| Replay | PROVEN | `test_orchestrator_delegation.py::test_replayed_delegation_yields_one_child_and_one_outcome` / `test_delegation_replay_after_restart_yields_one_child` / `test_grant_replay_produces_one_terminal_outcome` |

## Unproven cells (explicit)

* Owner Pilot, Forge and beta rows are suite-level only - no per-tool matrix assertions.
* A worktree-capable tool executed by a dispatched worker end to end (the tool is covered, the dispatched-worker path is not).
* Live agent qualification of any row - nothing here is live-provider evidence. Release stays NO-GO.

## Suite run

70 files (tool, owner, beta, skill, delegation families), isolated pytest configuration:
**1612 passed in 521.58s**, exit 0. Run dir `%TEMP%\tmp4zky8cg0`,
XML `42bd7e98-66e8-4f83-8027-6f7a6b9886db.xml`.
