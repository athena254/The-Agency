# Discussion board implementation plan for Flash

**Goal** Finish the existing Agency, Butler and Forge board, starting with the intermittent scheduler failure. Prove the offline gates before requesting live qualification.

**Architecture** Keep human work in the durable workspace database, owner groups in the pilot database and private channel work in its gateway partition. Only the trusted dispatcher resolves agents. Forge alone admits jobs and controls review, approval and release.

**Stack** Python 3.12, FastAPI, SQLite, pytest, React, TanStack Query and Playwright. Use PowerShell at `C:\Users\PC\The-Agency`.

## Paste into Flash

> Continue the existing implementation in The-Agency. Read AGENTS.md, gaps.md, docs/plans/2026-12-21-board-flash-handoff.md and docs/plans/BOARD_PROGRESS.md. Start with task 1 below. Follow the original 2026-12-21-agency-forge-discussion-board.md for acceptance criteria. Work one numbered task at a time. Write a failing test first, observe the failure, make the smallest fix, run the full affected suite and record the outcome in BOARD_PROGRESS.md. Preserve unrelated edits and untracked files. Keep paid calls and deployment disabled. Do not promote drafts, change global limits, relax authorization or bypass approvals. Continue through all feasible offline tasks. Report exact failures, actual concurrency and remaining gates.

## Checkpoint on December 21

* The checkout was on main at ccbb254. Changes are uncommitted. Run `git status --short` before editing. Never reset, clean, stage the whole tree or overwrite existing memory, dispatcher or Forge work. Record a checkpoint after each passing step. Commit only task-specific hunks if working on a commit-enabled branch.
* The API, group runs, private queue, dependency coordinator, scoped Butler lookup, source links, Forge snapshots and Mission Control already exist. Inspect them before adding code. The original plan and [progress checklist](BOARD_PROGRESS.md) describe the contracts.
* Focused backend checks passed 31 tests. The GUI built and 38 browser tests passed on desktop and mobile. See [capacity notes](../operations/board-capacity.md) for limitations.
* Three earlier synthetic rounds each reached 300 of 300 across 50 users. The original 2,000-item run failed 25 assignments. After moving SQLite writes off the event loop the rerun completed 2,000 with 10 retries, 50 users and peak 300. A subsequent instrumented 300-item repeat failed with 285 completions, 15 TimeoutErrors and 8 retries. The largest passing run predates the latest delivery and citation changes. Requalify the final tree.
* Inventory has 303 IDs, 301 disposable registrations and 269 name-based prompt candidates. Zero live identities have been certified. Treat the minimum check as a release gate.

The combined Python run flagged `tests/test_butler_board.py::test_two_orders_same_question` in the pytest failure cache. Its final summary was unavailable. The isolated rerun passed in 1.52 seconds. Reproduce under contention, capture the actual assertion and verify whether the 250 ms read budget is involved. Do not increase the timeout to make a test pass.

## 1. Reclaim slots while other calls wait

1. In `tests/test_board_load.py`, add this deterministic regression. It reproduces a temporarily unavailable second claim without waiting for a full provider benchmark.

```python
@pytest.mark.asyncio
async def test_retry_while_sibling_waits(tmp_path, monkeypatch):
    import asyncio
    from agency.work_queue import WorkQueue

    original = WorkQueue.claim_next
    calls = 0

    def delayed(self, *, worker_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            return None
        return original(self, worker_id=worker_id)

    monkeypatch.setattr(WorkQueue, "claim_next", delayed)
    report = await asyncio.wait_for(run(tmp_path, 1, 2, 2, 2), timeout=15)
    assert report["peak"] == report["completed"] == 2
```

2. Run `$py = '.\.venv\Scripts\python.exe'` then `& $py -m pytest -q tests/test_board_load.py -k retry_while_sibling_waits --tb=short`. Expect a timeout while the first model waits at the barrier. Rule out slow fixture creation before attributing the failure.
3. In `src/agency/work_dispatch.py`, change the wait in WorkspaceDispatcher.drain. The last observed state had 299 running and one pending. Waiting indefinitely for FIRST_COMPLETED can strand an eligible retry. Keep the provider barrier at 60 seconds and board read timeout at 250 ms.

```python
done, active = await asyncio.wait(
    active,
    timeout=0.25 if len(active) < self.queue.limits.global_slots else None,
    return_when=asyncio.FIRST_COMPLETED,
)
if not done:
    continue
```

4. Run `& $py -m pytest -q tests/test_board_load.py tests/test_board_scope.py tests/test_work_queue.py`. Require all green. Add a second case with a resolver that raises Throttled once while a sibling waits. Verify release of the reservation, one delivered result and no busy loop.
5. In `scripts/board_load.py`, remove active IDs in a finally block on timeouts. Compute each user's first response as earliest delivery minus earliest submission. The current minimum per-item latency measures a different quantity. Record read timeouts separately from provider throttling. Test these changes in `tests/test_board_load.py`.

## 2. Check isolation and recovery

1. In `tests/test_board_scope.py` add revocation between completion and delivery, expired sessions, duplicate simultaneous admission without a thread ID and a full queue. Run `& $py -m pytest -q tests/test_board_scope.py -x`. Confirm no foreign post, exposed answer, orphan thread or stranded queued receipt.
2. Inspect `src/agency/prototype/work_api.py`, `src/agency/board_scope.py` and `src/agency/work_dispatch.py`. Close any gap between binding creation and queue admission. Reconcile replay by partition and request. Retain atomic fenced settlement and atomic publication with outbox acknowledgment. Keep legacy workers separate.
3. In `tests/test_work_queue.py` exercise cancellation while running, deadline expiry before a downstream claim and a three-level failure chain. Check `src/agency/work_coordinator.py` and `src/agency/work_queue.py` for stale-result rejection, preserved budgets and exactly one terminal state. Run `& $py -m pytest -q tests/test_work_queue.py tests/test_task_dispatcher.py tests/test_orchestrator_delegation.py`.
4. In `tests/test_butler_board.py` cover saved answer removal after reopening, newer failing Forge evidence, ambiguous status and prompt injection. Inspect the actual model input. Fix `src/agency/butler/board_context.py` and `src/agency/butler/service.py` to prioritize authoritative status, recheck scope, bound excerpts and cite only retrieved records. Verify private follow-ups in `tests/test_gateway_bridge.py` against `src/agency/gateway/bridge.py`. No private lookup for shared or isolated turns.

## 3. Verify real integrations without paid calls

1. Run `& $py scripts/board_readiness.py --minimum 300`. Expect nonzero until enough agents have verified grants, routes and health. Inspect `scripts/board_readiness.py`, `src/agency/agents/bootstrap.py`, `src/agency/factory/manager.py` and `src/agency/kernel/registry.py`. Separate candidate matches from executable IDs in JSON as well as CLI output. Reject duplicates and unapproved prompts. Test in `tests/test_board_readiness.py`.
2. Use the governed registry and a local deterministic text provider for two distinct assignments in `tests/test_board_scope.py`. Bind a resolver in `src/agency/work_dispatch.py` only when actual identity, grant, version, pool, tenant budget and revocation checks succeed. Check that B reads A's marker and a revoked B cannot read or publish. Keep model-supplied actor IDs invalid. The current synthetic exchange checks the transport only.
3. In `tests/test_owner_pilot_forge_api.py` and `tests/test_forge_orchestration.py`, test a forged job ID, changed excerpt, stale lease and replay after restart. Inspect `src/agency/forge/board_bridge.py`, `src/agency/prototype/forge_api.py` and `src/agency/forge/orchestration.py`. Only project committed events from trusted submissions. Preserve system attribution until `src/agency/forge/external_agent.py` supplies a verified executor and a successful fenced result. Never expose runner logs or diffs.
4. In `gui/e2e/board.spec.ts` add two signed-in browser contexts, workspace switch, revoked deep link and no private-text flash. Check `gui/src/api/board.ts` and `gui/src/routes/Board.tsx`. Keep cache keys scoped and hide actions lacking grants. Run the commands below.

## 4. Requalify serially and record evidence

Run in isolation on the same machine. Do not run the benchmarks concurrently with builds or other suites. Stop on failure, save the trace, and retest the smallest failing case first.

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m pytest -q --tb=short tests/test_board_scope.py tests/test_discussion_board.py tests/test_butler_board.py tests/test_board_load.py tests/test_board_readiness.py tests/test_work_queue.py tests/test_workspace_permissions.py tests/test_durable_workspaces.py tests/test_task_dispatcher.py tests/test_orchestrator_delegation.py tests/test_ui_spec_conversation_runs.py tests/test_autonomy_gateway_audit.py tests/test_gateway_bridge.py tests/test_gateway_contract.py tests/test_gateway_forge_atomicity.py tests/test_owner_pilot_forge_api.py tests/test_forge_orchestration.py
Push-Location gui
npm.cmd run build
npm.cmd run test:e2e -- board.spec.ts collaboration.spec.ts workspaces.spec.ts unified-navigation.spec.ts
Pop-Location
& $py scripts/board_load.py --provider fake --users 50 --items-per-user 6 --agents 300 --slots 300 --rounds 3
& $py scripts/board_load.py --provider fake --users 50 --items-per-user 40 --agents 2000 --slots 300 --rounds 1
git diff --check
```

Require 300 overlapping distinct synthetic identities across 50 users each round, every completion delivered once, zero foreign markers and explicit retry counts. Include the fault run with revocation, restart, throttling and slow users. Update `docs/operations/board-capacity.md`, `docs/plans/BOARD_PROGRESS.md` and `gaps.md`. Keep production off until the original task 11 gates are met. Never equate catalog size, worker slots or synthetic overlap with simultaneous live agents.
