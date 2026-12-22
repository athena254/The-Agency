# Agency, Butler and Forge Discussion Board — Progress Checklist

Plan: `docs/plans/2026-12-21-agency-forge-discussion-board.md`
Started: 2026-12-21

## 2026-12-22 — Batch 4 offline integration

The isolated `integration/batch4` checkout at `D:/agency-b4` combines Forge through `c4ac012` with the December 22 main and board/task2 working copies. Later in-progress edits are outside this snapshot. Main has not been merged or deployed.

434 backend tests and 10 focused fault checks passed in separate, overlapping runs. The GUI built. Browser results across desktop and mobile were 58 passed and two viewport-specific skips after correcting the test server setup. All 2,900 synthetic assignments completed across four runs with peak 300 across 50 users each time, no retries, duplicate deliveries or foreign markers. The 2,000-item run measured 242.71 s p95 queue wait including sequential setup.

**Live qualification remains blocked.** The inventory CLI verified 0 of the required 300 identities. It lacks live registration, grant, model and health evidence. Keep the Butler incident and Forge X03 gates open. See [capacity results and live preflight](../operations/board-capacity.md).

[Flash handoff](2026-12-21-board-flash-handoff.md)

## Baseline (measured before edits)

- Repository: `C:\Users\PC\The-Agency`
- Python: `Python 3.12.15` (`.venv\Scripts\python.exe`)
- Unrelated dirty files preserved (not modified by this task unless strictly required & additive):
  - `gaps.md`, `src/agency/butler/service.py`, `src/agency/dispatch.py`, `src/agency/forge/local_runner.py`, `src/agency/forge/orchestration.py`, `src/agency/orchestrator.py`, `tests/test_service_forge_dispatch.py`, `tests/test_task_dispatcher.py`
- Baseline workspace tests: `tests/test_workspace_permissions.py tests/test_durable_workspaces.py` -> **8 passed** (12.08s)
- Installed agents manifest (`data/agents/agents.yaml`): **303 total / 303 distinct IDs** (283 specialized, 18 domain, 2 unclassified). `.agent-prompts/` contains 3 markdown files.

## Phase Checklist (exact plan dependency order)

- [x] **00 · Identity and work boundaries** (`board_scope.py`, `board_store.py`, `work_api.py`, `workspaces_api.py`, `pilot.py`, `app.py`, `bridge.py`, `tests/test_board_scope.py`) — verified
- [x] **01 · Closed inputs and safe text** (`prototype/board.py`, `tests/test_discussion_board.py`) — verified
- [x] **02 · SQLite schema and atomic creation** (`collaboration.py`, `board.py`, `tests/test_discussion_board.py`) — verified
- [x] **03 · Replies, replay and state** (`board.py`, `collaboration.py`, `tests/test_discussion_board.py`) — verified
- [x] **10a Inventory audit**. 303 distinct IDs, 301 trial registrations, 269 name matches to published prompts. Live readiness remains unverified.
- [x] **10b Fair scheduling on a single host**. WorkQueue claims in its own SQLite transaction. Human work never enters the legacy owner dispatcher.
- [x] **10c Fan-out and join**. WorkspaceDispatcher accepts a trusted planner and scoped executor resolver. Tests cover failure, lease expiry, replay, cancellation and session revocation.
- [x] **04 Board API and search**. Separate pilot and human routes with literal search, pagination and authorization.
- [x] **05 Scoped retrieval**. Bounded evidence, 250 ms deadline, status isolation and optional same-thread saved excerpts.
- [ ] **06 Butler**. Scoped workspace calls and citations, owner groups, explicit private gateway continuations and caller-context stripping are implemented. End-to-end channel delivery and full conflict resolution need qualification.
- [ ] **07 Executors**. Fenced group posts and workspace outbox exchange passed with controlled executors. Two independently authorized live agents still required.
- [ ] **08 Forge**. Reviewed excerpts enter the normal owner submission path. Committed states return as system evidence. No human workspace to repository grant or attested worker author is configured.
- [x] **09 Mission Control**. Board, search, post lifecycle, scoped work selector and reviewed excerpt preview. Desktop and mobile coverage is described in the capacity report.
- [ ] **10d Capacity**. See [capacity evidence](../operations/board-capacity.md).
- [ ] **11 Live release**. Blocked pending verified identities, grants and an approved test budget.

## Honesty Notes

- Installed agents, executable agents, concurrent workers, and simultaneous live model calls are tracked separately.
- Simulated (`--provider fake`) benchmarks never represent live provider capacity. No paid live benchmarks are run without explicit authorization.
