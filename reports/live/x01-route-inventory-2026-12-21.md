# X01 - Route inventory (worker and pipeline calls per entry point)

Date: 2026-12-21. Worktree `forge-a01` (branch `forge-a01`, base `ccbb254`).
Method: source trace plus capturing-runner probes (direct, MCP boundary, queued, CLI) and the
cited hermetic tests (Butler). No secrets and no prompt bodies are recorded; models are free-tier
identifiers already public in the repo.

Production runner identities are named where the probe injected a fake. All IDs below are from
one probe run and are illustrative; they are regenerated per run.

## Inventory

| Route | Fixture / test used | Worker command / model | Runner identity | Job ID | Report ID | Pipeline call |
|---|---|---|---|---|---|---|
| Direct: `forge_build` -> `build_from_spec` | probe: `build_from_spec` with capturing runners; `tests/test_forge_mcp.py::test_forge_build_dispatch_reaches_the_shared_build`, `test_forge_build_timeout_*` | `["opencode","run","--auto","--model","probe/model"]`; MCP boundary default model `opencode/muse-ember-1.1-free`, `agent_timeout_s=600` | `external_agent.run_external_agent` (production default; fake injected in probe/tests) | absent - not produced on this route | `ExternalAgentReport.report_id` inside the runner; not a boundary field | `run_pipeline(root=<worktree>, changed=[...], run_tests_flag=True)` - captured |
| Queued: `BlacksmithOps.submit` / `dispatch_next` | probe: capturing runner; `tests/test_forge_orchestration.py::test_dispatch_pass_lands_in_merge_queue`, `::test_one_job_per_dispatch_and_queue_order`; `tests/test_forge_orchestration_wiring.py::test_dispatch_job_targets_exact_submitted_job` | `["opencode","run","--auto","--model","opencode/muse-ember-1.1-free"]`; branch `blacksmith-<job8>-a1` | `external_agent.run_external_agent` (production default; fake injected) | `a0a3a008-c953-4b89-a12d-3c6b62e03f3c` (ledger UUID) | produced by the runner report and recorded on the job (probe log: `forge.evidence_saved report_id=edb190b1-...`) | absent as a separate call - the runner report carries inspection/security/tests gates |
| CLI: `forge code` | probe: `CliRunner(app)` with `run_external_agent` captured (exit 0); `tests/test_forge_orchestration_cli.py::test_forge_code_passes_the_shared_supported_argv` | `["opencode","run","--auto","--model","fixture/model"]`; task `sort lines` | `agency.cli.main.run_external_agent` (captured) | absent - `forge code` does not queue | produced by the runner report | absent as a separate call - gates are in the runner report |
| CLI: `forge dispatch` | `tests/test_forge_orchestration_cli.py::test_dispatch_command_is_registered` | same `BlacksmithOps` default as the queued row | `external_agent.run_external_agent` (default) | queued row's ledger UUID | queued row | queued row |
| Butler draft (no dispatch permission) | `tests/test_butler_forge_draft.py::test_draft_intent_directs_to_gateway_and_submits_nothing`, `::test_draft_turn_directs_to_gateway_without_ledger_append`, `::test_gateway_draft_then_confirm_queues_exactly_one_forge_job` | absent - not produced on this route | absent - no worker runs | absent - `forge.list_jobs()` is empty before approval | absent | absent |
| Butler approved -> dispatch | `tests/test_butler_forge_draft.py::test_gateway_draft_then_confirm_queues_exactly_one_forge_job` (exactly one job; replay returns the same ID); `tests/test_service_forge_dispatch.py::test_service_forge_keeps_loop_live_and_persists_report` | queued row's default command; the service test injects its runner | `external_agent.run_external_agent` via the dispatcher (injected fake in the service test) | present (UUID; one job per approval, replay-safe) | present - `final.output["report_id"]` persisted by the service dispatch | queued row (gates in the runner report) |

Butler draft surface fields that do exist: `request_id`, `revision` (decision sequence), `digest`
(draft fingerprint). Approving queues at most one job; it never authorizes publication.

## Draft-without-permission and approved-dispatch cases

- Draft without dispatch permission -> zero worker calls: proven by the three Butler draft tests
  above (`jobs == []`, no `DECISION_NEEDED`/queued event appended, `task_id is None`,
  `forge_draft is None` on the chat turn). No new test was needed.
- One approved dispatch -> exactly one worker call: composed from
  `test_gateway_draft_then_confirm_queues_exactly_one_forge_job` (approval queues exactly one
  job, double confirm replays the same job) + `test_one_job_per_dispatch_and_queue_order` and the
  wiring test's `len(seen) == 1` (one dispatch claims one job) + `test_service_forge_dispatch`
  (the dispatcher runs the worker and persists its report). The code job in the Butler test then
  blocks at dispatch for a missing contract - it must never run as a docs job. No new test was
  needed.

## Delivery ranking

| Route | Rank | Why |
|---|---|---|
| Direct `forge_build` | Eligible for **candidate** delivery only | Gate + preserved candidate (A11); no queue admission and no ship authority. |
| Queued `BlacksmithOps` dispatch | Eligible for review; merge still gated | Admission + assignment policy + merge queue with `merge_allowed=False` until human approval. |
| CLI `forge code` | **Ineligible for delivery** (local report only) | Reaches a worker with only the runner report: no durable candidate (base/digest), no queue admission. Use `forge_build` when the result must survive cleanup. |
| Butler draft | Not applicable | No worker is reached before an explicit decision. |
| Butler approved | Eligible for the queue path; delivery still gated | Gateway admission -> one job -> dispatcher; publication/merge stays behind human approval. |

No route was found to reach a worker while bypassing its required evidence check. The CLI
`forge code` row is a ranking (its output is not a deliverable), not a bypass: it is an
explicit owner-invoked local command. No production change is proposed.

## Commands

`& $py -m pytest -q tests/test_forge_orchestration_wiring.py tests/test_forge_mcp.py` -> **37 passed**
(14.10 s). Supporting hermetic runs: `tests/test_butler_forge_draft.py tests/test_service_forge_dispatch.py`
-> **40 passed** (26.78 s). No files outside this report changed.
