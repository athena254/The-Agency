# Forge integration with The Agency — implementation plan

**Goal** — A requester asks Butler for a software change, reviews Blacksmith’s proposal, authorizes a bounded build and receives the correct tested artifact with evidence. Shipping requires a separate decision.

**Architecture** — Butler authenticates, routes and delivers. The Agency orchestrator tracks the assignment. Blacksmith plans and manages Forge workers. The Forge job ledger owns execution state. The gateway owns requester permissions and receipts. Other specialists contribute through ordinary Agency tasks.

**Stack** — Existing Python, FastAPI, SQLite, pytest, BlacksmithOps and Git worktrees. Start with one private host and disposable repositories. No live deployment, merge, push or release is part of this plan.

**Status** — Open. Assessment baseline `7cb971a`, 16 December 2026. Read [the gap register](../../gaps.md), [production readiness](2026-12-16-production-readiness.md) and [channel identity and delivery](2026-12-16-one-butler-many-channels.md) first. Preserve the [remote operation gates](../SPEC_FORGE_GATED_REMOTE_OPS.md). This plan covers the handoff to Forge, with the production plan governing release.

## What the review established

| Observation | Consequence |
|---|---|
| [Agency submission](../../src/agency/orchestrator.py#L2105) discards the submitted job and uses [dispatch_next](../../src/agency/forge/orchestration.py#L1411). A temporary two-job probe selected A after B was submitted. | Queue order is valid. Treating A's result as B's result is unsafe. The probe reproduced selection, not an actual disclosure. |
| The direct path passes title, description, repo and tests. The probe stopped at an unpromoted apprentice. Code also needs an approved contract. [Pilot admission](../../src/agency/prototype/forge_api.py#L234) already derives scope and checks authorization. | Reuse admission. Keep promotion and contract checks intact. Confirm the real application injects the required dependencies. |
| [Butler confirmation](../../src/agency/butler/service.py#L408) is called directly by tests. No production caller was found. [The bridge](../../src/agency/gateway/bridge.py#L407) can submit a draft. | Prove the user-facing route through the actual HTTP application. Job submission, dispatch and release are separate steps. |
| [CLI defaults](../../src/agency/cli/main.py#L1141), [pilot data directory](../../src/agency/prototype/pilot_launcher.py#L983) and [Butler configuration](../../src/agency/butler/config.py#L97) can point to different databases. MCP reported zero jobs. | Verify the resolved deployment explicitly. The empty queue gives no coding quality estimate. |
| [Pipeline](../../src/agency/forge/pipeline.py#L138) permits PASS without all checks running. | Preserve optional diagnostics and require positive evidence for mandatory build and release checks. |

**F01 verified on local main `16fb805`** — The three failures from the earlier 19-file run now pass. The pipeline fixture uses an external version 3 baseline and the fencing fixtures use promoted workers. The focused run included malformed-baseline and unpromoted-worker denials (10 passed). Keep the F01 commands below for regression checks.

**F02 is partial in the working tree.** The orchestrator now uses transactional submission and job-specific dispatch. Continue with [Flash task 02](2026-12-16-flash-production.md) for pending work recovery and owner isolation. F05 still needs an authorized end-to-end demonstration.

## Instructions for the implementing agent

The [unified terminal plan](2026-12-17-unified-agency-forge-tui.md) consumes these contracts in T07–T10. Keep submission, dispatch, review and delivery distinct. Reuse the server ledger and authorization checks across the web and terminal clients.

Take one ID at a time, in order. Each bullet is a separate test-first change. Run from the repository root. Use temporary databases, fake providers, fixture credentials and offline repositories. Never edit real promotion records, trust a user-supplied digest, relax gates or use production data to get a green test.

1. Read the named files and find the current symbols. Record baseline failures.
2. Add one failing assertion. Run the named test with `& $py -m pytest -q $case -x --tb=short` and confirm the intended failure.
3. Make the smallest change that passes. Rerun the test and adjacent regression files. Keep unrelated work intact.
4. Record the task ID, changed paths, test counts and unresolved evidence in the [gap register](../../gaps.md). Close only the verified task. If commits are authorized, commit that task separately. Stop before the next ID.

### F01 · P0 · Reproduce the three failures

```powershell
$py = '.\.venv\Scripts\python.exe'
$cases = @(
  'tests/test_forge_pipeline.py::test_pipeline_security_baseline_allows_adjudicated_finding',
  'tests/test_forge_fencing.py::test_submit_derives_code_scope_for_web_app_and_blocks',
  'tests/test_forge_fencing.py::test_contract_digest_is_bound_to_work_order_and_evidence'
)
& $py -m pytest -q @cases --tb=short
```

* Compare the baseline fixture with the schema and trust requirements in `src/agency/forge/security_scan.py`. Inspect the rejection reason. Test a valid adjudication and a changed or invalid record. Only the valid case may be accepted. Fix the fixture if obsolete, or the implementation if it violates the documented rules.
* In `tests/test_forge_fencing.py` use the promotion fixtures from `tests/test_forge_promotion_wiring.py` where appropriate. Exercise the contract gate with a genuinely eligible test worker. Keep a separate test proving an unpromoted apprentice is blocked. Verify the approved digest reaches the work order and evidence.
* Exit when all three pass with their original safety intent and the added denial cases pass. If any already pass, record the revision and preserve coverage.

### F02 · P0 · Bind each Agency task to exactly one Forge job

Change `src/agency/orchestrator.py` and `src/agency/forge/orchestration.py`. Create `tests/test_agency_forge_correlation.py`. Use `tests/test_gateway_forge_atomicity.py` as a reference.

* First regression — queue A, then submit B through the real Agency execution path. Make A finish and leave B queued. Assert B's state, audit, events and output contain no A identifier, report, artifact or failure. Repeat with two owners and reverse completion order.
* Use the existing submit_once transaction with a stable request key scoped to organization, principal, task and approved draft revision. Fingerprint immutable authorized inputs. Same key and input must return the same job. Changed content must conflict. Record the returned job_id durably before observing progress. Recover after an interrupted write by replaying that key.
* Leave dispatch_next to the queue consumer. Read only the linked job with get(job_id) after checking ownership. Never use the next completed job or an unscoped title lookup. Pending work stays pending. Release the executor while waiting or use a bounded observation deadline and resume from the ledger.
* Test two concurrent submissions, duplicate callbacks, restart between submission and receipt, stale worker attempts and mismatched results. Require one execution per authorized request and no cross-task audit entries.

### F03 · P0 · Resolve one deployment configuration

Create `src/agency/forge/runtime_config.py` and `tests/test_agency_forge_config.py`. Wire `src/agency/butler/config.py`, `src/agency/butler/server.py`, `src/agency/prototype/pilot_launcher.py`, `src/agency/cli/main.py` and `src/agency/forge/mcp_server.py` one consumer at a time.

* Resolve absolute approved repository and job database paths once per deployment. Keep the gateway ledger separate. Preserve explicit isolated test and standalone CLI overrides. In integrated mode report conflicts or missing configuration before opening a new empty queue. Do not merge databases automatically.
* Verify one fixture job appears through authorized CLI, pilot, Butler and MCP reads even when their working directories differ. Compare opaque deployment identifiers and job IDs. Check isolated deployments remain separate. Do not expose filesystem paths to ordinary users.
* Exercise real startup composition with fake runners. Assert that a Forge assignment can reach the configured service. An unconfigured service returns explicit unavailability and makes zero model calls.

### F04 · P0 · Reuse authorized submission and worker selection

Change `src/agency/prototype/forge_api.py`, `src/agency/gateway/bridge.py` and `src/agency/orchestrator.py`. Create `src/agency/forge/admission.py` and `tests/test_agency_forge_admission.py` if extraction is needed.

* Extract shared server-side validation from ForgeGateway.submit without importing the prototype HTTP layer into the orchestrator. Route all integrated submissions through it and preserve F02's idempotent mapping.
* Derive code scope from the real request and repository. Verify the approving principal, revision, acceptance criteria and test paths. Compute or verify the digest server-side. Reject forged criteria, changed repository, missing authorization and a code request labeled as documentation.
* Resolve an eligible worker using the existing assignment policy and promotion ledger. Record role, identity and attempt. Missing qualification returns a specific blocked reason. Never switch roles just to pass a gate.
* Prove one authorized code request reaches the fake worker with matching digest and one unauthorized request executes zero times. Run the promotion, fencing and atomicity suites.

### F05 · P0 · Complete the Butler conversation

Change `src/agency/butler/server.py`, `src/agency/butler/service.py`, `src/agency/gateway/bridge.py` and `src/agency/gateway/contract.py`. Extend `tests/test_butler_gateway_http.py` and `tests/test_butler_forge_draft.py`.

* First test uses only HTTP requests. Ask for a small change, inspect the proposal, reject it, create a fresh revision, approve that revision twice and restart. Expect zero jobs for the rejection and one for the approval. Direct calls to confirm_forge_draft cannot satisfy this test.
* Have Blacksmith prepare scope, repository, acceptance checks, expected costs and proposed changes. Butler presents these and an opaque draft reference. Add an authenticated decision endpoint such as `POST /v1/forge/drafts/{ref}/decision` with decision, revision and expected digest. Derive the principal from authentication. Validate current thread, origin, role, expiry, exact event and draft fingerprint before recording the decision.
* A bare “yes” with ambiguous context must request clarification. Reject expired, altered, cross-thread, revoked and unauthorized external-agent decisions. Persist the decision and recover interrupted submissions via F02. A build approval cannot authorize publication.
* Keep model calls, planning, approval decisions and shipping out of Butler. Retire its inline shortcuts only after the replacement path passes. Enable conversational controls only on channels with verified bindings.

### F06 · P1 · Report progress, cancellation and delivery

Change `src/agency/gateway/bridge.py`, `src/agency/gateway/contract.py` and `src/agency/prototype/forge_api.py`. Create `tests/test_agency_forge_delivery.py`. Reuse the channel plan's receipt and delivery work when available. Do not create a parallel queue.

* Project QUEUED, DISPATCHED, BLOCKED, FAILED, UNCERTAIN, PASSED and AWAITING_HUMAN into accurate requester status. AWAITING_HUMAN means approval pending. PASSED alone never means shipped. Retrieve live state on replay instead of returning a permanently queued receipt.
* Support authorized status and cancellation by reference. Cancel queued work atomically before claim. Mark running cancellation requested until the worker acknowledges. Fence late attempts, suppress cancelled delivery and reconcile uncertain effects before any retry.
* Bind report, diff, artifact digest and acceptance results to the exact task, job and attempt. Recheck access on every retrieval and send. Test lost acknowledgements and an offline client. Retry delivery without rerunning the build. Test the TUI first, then each approved messaging or external-agent channel separately.

### F07 · P1 · Make quality and release evidence explicit

Change `src/agency/forge/pipeline.py`, `src/agency/forge/evidence.py` and `src/agency/forge/ship.py`. Extend `tests/test_forge_pipeline.py`, `tests/test_forge_release_binding.py` and `tests/test_forge_smoke_ship.py`.

* Record each required inspection, scan, test, review and functional acceptance check as passed, failed, skipped or not run. Read requirements from the approved contract. Show missing evidence in CLI, MCP and pilot output. Keep diagnostic runs available.
* A skipped mandatory check, outdated evidence, modified artifact or missing independent release approval prevents promotion. Test an approved build changed after review. Verify denial even if the old report said PASS. Verify a fully evidenced fixture can reach approval without publishing anything.

### F08 · P1 · Demonstrate collaboration and measure actual coding quality

Create `tests/test_agency_forge_journey.py` and `docs/forge-qualification.md`. Exercise `src/agency/orchestrator.py` and the real gateway with a disposable repository.

* Send a feature request through Butler. Have an authorized research specialist supply requirements, Blacksmith prepare a work order and a separate reviewer evaluate the patch. Check the approved inputs, handoff IDs, limits and provenance. The worker must not approve its own release.
* Run the changed behavior in an isolated fixture, inspect the diff and retrieve the artifact as the original requester. Demonstrate rejection, worker failure, restart, duplicate request, concurrent unrelated job and revoked access. Require zero unauthorized sends, duplicate effects or mixed receipts.
* Separate deterministic integration tests from real worker evaluation. Benchmark a bug fix, a new feature, a multi-file refactor, a failing-test repair and a small application against independent acceptance tests. Record provider, model, commit, repetitions, pass counts, first-pass success, rework, time, cost and human interventions. State untested cases. Do not infer coding quality from unit-test counts.

### F09 · P2 · Qualify organization isolation and distributed workers

Create `tests/test_agency_forge_tenants.py` and extend `docs/forge-qualification.md`. Treat this as a deployment gate before enabling shared cloud service.

* Run two organizations with repeated local IDs, independent budgets, repositories, credentials, workers and artifact stores. Test denied cross-organization reads, decisions, cancellation and delivery. Verify isolation of worktrees, caches, logs and subprocesses on the intended host.
* Exercise lease expiry, worker loss, duplicate delivery, concurrent consumers, backup restoration and rollback. Reconcile uncertain jobs without duplicate effects. Require independent review of real isolation and shared storage before widening access. Keep deployment approval separate from test completion.

## Regression and completion

**Windows cleanup** — The timeout failure at `16fb805` passed in the local fix run. Repeat `tests/test_forge_external_agent.py::test_agent_timeout_kills_process_tree` and the block below on the release candidate.

Run this block after the focused tests. It includes the original 19 files plus new Agency–Forge tests. Run additional tests touched by the task and the [full release matrix](2026-12-16-production-readiness.md) before promotion.

```powershell
$py = '.\.venv\Scripts\python.exe'
$names = @(
  'butler_forge_draft','butler_gateway_http','gateway_bridge',
  'forge_route_wiring','gateway_forge_atomicity','owner_pilot_forge_api',
  'forge_pipeline','forge_orchestration_wiring','forge_human_gates',
  'forge_mcp','forge_release_binding','forge_external_agent',
  'forge_smoke_ship','forge_tui_build','forge_fencing','forge_worker_pool',
  'forge_evidence','forge_plan_enforcement','forge_reviewer',
  'forge_promotion_wiring','forge_promotion_rungs','forge_security_scan'
)
$files = @($names | ForEach-Object { "tests/test_$_.py" })
$files += @(Get-ChildItem tests/test_agency_forge_*.py -File | Select-Object -ExpandProperty FullName)
& $py -m pytest -q @files --tb=short -rs
if ($LASTEXITCODE -ne 0) { throw 'Forge regression failure' }
git diff --check
```

Require zero unexpected failures, inspect skips and retain evidence against the tested revision. For rollback disable new intake, preserve the ledgers and reconcile in-flight operations before retrying. Never erase jobs or overwrite approval history.

**Next coding task**

> Read gaps.md and the Flash runbook. Verify the local changes with task 01 and continue F02 with task 02. Preserve authorization gates. Record the regression results and stop before F03.
