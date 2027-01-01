# Discussion board qualification

## Decision

Keep the deployment disabled. This is a single-host pilot. No paid provider, real Forge worker or live account was used to qualify capacity.

## What the counts mean

The December 21 inventory contained 303 distinct manifest IDs. The governed installer accepted 301 into a disposable kernel registry. Two entries were unclassified. Of the remainder, 18 departmental entries lacked matching prompts and 14 had unpublished prompts. The 269 candidates matched published prompts by name. A name match alone cannot authorize a model call. The audit did not observe live registration, active grants, healthy routes or active calls. It certified zero live identities. The minimum-300 check therefore exits nonzero.

Use the governed installer to resolve exact, versioned prompt references. Owners must review draft content, classify unknown identities and grant appropriate capabilities before activation. Do not automatically publish drafts, grant capabilities to departments or infer authority from display names.

## Pilot operation

* The default API setting is off. Set `AGENCY_BOARD_ENABLED=1` on a test server to enable authenticated board routes. A legacy group uses its authorized thread ID as its work key. A signed-in human uses the separate workspace cookie, a private thread and the work ID returned by admission. A follow-up supplies a verified parent request ID. No owner credentials are borrowed.
* To run human work, pass `workspace_dispatcher=WorkspaceDispatcher(store, resolve, limits, plan=plan)` to `create_app`. Use the durable WorkspaceStore for that server. The application lifespan runs the dispatcher. Without a dispatcher, human submissions stay disabled. Keep one application authority per store because the workspace session and membership caches are process-local.
* The trusted resolver receives a binding and, for planned nodes, a specific agent ID. It must revalidate registry identity, immutable prompt, capability, health, budget and tenant credentials and return an Executor with an async text-only metered model, agent ID, provider pool and reservation. A trusted planner may return a bounded list of WorkNodes. Never accept these objects from a client. Leave the planner unset to avoid automatic fan-out. The default pool has two slots. Restrict the pool to safe replayable text calls. Do not attach repository writers or irreversible external effects.
* The human queue has its own assignment table, claim generation and outbox in the workspace database. This keeps unscoped legacy workers out. A single transaction settles a claim and records delivery intent. A second transaction checks the recipient, publishes any attributed post, updates the response and acknowledges delivery. Deferred joins consume no slot. The board never authorizes a tool or starts a task by posting.
* With `AGENCY_BOARD_FORGE=1` and an owner Forge repository configured, an owner can submit a reviewed excerpt through existing Forge admission. Editing the excerpt changes the submission fingerprint. Committed states are reconciled on topic detail reads with a durable cursor. The pilot displays only system evidence because the external runner provides no trusted individual identity. All review, testing, human approval and release gates remain in Forge.
* To roll back, stop new admissions, drain outstanding claims and deliveries or fence them, turn off Forge projection and disable board retrieval. Restart with the switches unset. Preserve receipts and tables to support reconciliation.

## Reproduction

Run from the repository root with the checkout virtual environment. Tests use disposable accounts, temporary databases and an in-process ASGI transport. The fake provider checks a unique marker inside the prompt, waits for all expected concurrent entrants, and returns a structured finding. The harness checks answer delivery, post counts and cross-user searches. The initial barrier measures peak overlap. Later waves run without a barrier. Queue time includes sequential fixture admission before workers start. Model time includes the deliberate barrier wait. These measurements cannot forecast live latency.

```powershell
.\.venv\Scripts\python.exe scripts/board_readiness.py --minimum 300
.\.venv\Scripts\python.exe scripts/board_load.py --provider fake --users 50 --items-per-user 6 --agents 300 --slots 300 --rounds 3
.\.venv\Scripts\python.exe scripts/board_load.py --provider fake --users 50 --items-per-user 40 --agents 2000 --slots 300 --rounds 1
```

## Live gates

First verify two independently authorized agents exchanging evidence, a real Forge round trip and private delivery under revocation. Require an approved cost ceiling, quotas, test accounts, sandbox capacity and an abort switch before any paid benchmark. Ramp through 2, 10, 50, 100 and 300 with sustained mixed traffic, provider-side start and end times, per-user fairness, retry cost and separate Butler capacity. Estimate requests per minute as 60 times concurrency divided by mean service seconds, then multiply by measured tokens per request. Stop on isolation failures, duplicate effects or exhausted budgets.

Keep SQLite local. For multi-host operation, move leases, authorization, receipts, accounting and outbox to one transactional backend such as PostgreSQL with skip-locked claims. Test two replicas, worker death, rate limits and reconciliation before raising the ceiling. A 2,000-item catalog with 300 slots demonstrates no more than 300 simultaneous calls.

## Results on December 21

The GUI built successfully. The four selected browser suites passed 38 checks across desktop and mobile. A focused backend run passed 31 tests. Three initial 300-assignment runs each reached peak 300 across 50 users. The first larger attempt completed 1,975 and failed 25. Following the dispatcher changes, 2,000 synthetic assignments completed at peak 300 across 50 users with 10 retries. Read p50/p95/p99 was 4.54/15.43/31.86 ms and write p50/p95/p99 was 74.17/146.57/213.69 ms. Queue p95 was 484.28 seconds including sequential setup. A separate repeat under contention had 285 successes, 15 timeouts and 8 retries. Repeatability remains an open gate. See [the Flash plan](../plans/2026-12-21-board-flash-handoff.md).

## Requalification after the handoff (December 22, `board/task2`)

Same script, same machine, run serially with nothing else executing. The final tree is the snapshot worktree `C:/Users/PC/The-Agency-worktrees/board-task2`, not the canonical checkout.

- **Backend matrix** (the 17 files listed in the handoff): 285 passed in 8m01s. The first run had one intermittent failure in `test_newer_failing_evidence_supersedes_accepted_answer` (`Board status unavailable.`). Root cause: the 250 ms board-read budget was lost to thread/loop scheduling under host load, not the SQLite read - 200 direct reads of the same fixture measured p50 2.0 ms, p95 4.8 ms, max 25.9 ms. The content tests now call `reader.read(...)` and a new deterministic test covers the budget path (slow read reports unavailable and reauthorizes twice). `test_butler_board.py` was 0 failures in 10 consecutive runs afterwards.
- **GUI**: build OK; `board.spec.ts collaboration.spec.ts workspaces.spec.ts unified-navigation.spec.ts --workers=1` -> 58 passed, 2 skipped (the existing viewport-gated drag cases).
- **300 agents / 300 slots / 50 users / 3 rounds**: every round 300/300 completed at peak 300, 0 failures, 0 provider throttles, retries 1/2/0 from read timeouts. Round read p50/p95/p99: 6.09/13.84/22.73, 6.45/37.18/58.25, 6.33/26.38/49.19 ms; write: 54.13/137.11/201.84, 48.77/71.92/127.34, 53.59/112.59/181.15 ms; queue: 31.5/56.7/61.1 s, 26.4/43.3/46.6 s, 32.4/55.5/59.2 s.
- **2,000 items / 2,000 agents / 300 slots / 50 users**: 2000/2000 completed at peak 300, 0 failures, 2 retries, 2 read timeouts, 0 provider throttles, elapsed 415.0 s. Read p50/p95/p99 6.17/26.68/64.77 ms; write 56.4/92.95/155.96 ms; queue 185.6/312.1/343.0 s; first response 127.2/219.2/227.5 s.
- **Fault run** (`board_load.py --faults`, final tree): 10 users x 3 items, 30 agents / 30 slots -> terminal outcomes **completed 27, blocked 3** (all for the revoked user), uncertain 0, failed 0; **30 retries, 30 provider throttles, 0 read timeouts, 1 mid-run restart**; outbox **30 rows / 30 delivered / 0 stranded**; **0 foreign markers**. The fault plan injects throttling on every call, two slow users, a session revocation after two completions and a dispatcher restart against the same store. The harness has no separate live fault mode; this is the synthetic fault run the plan asked for.

These remain synthetic-provider numbers on one host with 300 slots: they prove queue and isolation behavior, never 2,000 simultaneous live calls. No live identity is certified and the board stays disabled by default.

### Final tree after the hardening wave (December 22)

The hardening wave changed the queue's claim snapshot and budget accounting, so both runs were repeated on the final tree (the same tree passed the 309-test backend matrix and 58 Playwright checks).

- **300 agents / 300 slots / 50 users / 3 rounds** (last run, after the final read-path slice): every round 300/300 at peak 300, **0 failures**, retries 0/0/1 from one read timeout, 0 provider throttles. Round read p50/p95/p99: 4.76/7.55/8.54, 4.96/6.97/8.10, 5.12/7.19/7.97 ms; write: 50.99/71.86/82.05, 33.92/51.85/65.81, 35.26/53.37/62.83 ms; queue: 22.4/39.9/42.6 s, 18.0/30.9/33.1 s, 20.5/34.3/37.0 s.
- **2,000 items / 2,000 agents / 300 slots / 50 users** (last run): 2000/2000 at peak 300, **0 failures, 0 retries, 0 read timeouts, 0 provider throttles**, elapsed 302.8 s. Read p50/p95/p99 5.13/7.07/8.11 ms; write 34.41/52.06/57.38 ms; queue 142.9/234.8/257.4 s; first response 84.6/144.2/150.0 s.
- **600 agents / 600 slots / 50 users** (intermediate capacity step, 600 items): 600/600 at peak 600, **0 failures, 0 retries, 0 read timeouts, 0 provider throttles**, 83.7 s. Read p50/p95/p99 4.24/6.06/6.68 ms; write 33.66/47.32/51.56 ms; queue 30.0/50.9/55.4 s; first response 46.3/65.6/67.4 s. This doubles the proven overlap (300 -> 600); the plan's 2,000-slot target still requires a provisioned deployment.

The read/write and retry improvements over the pre-hardening run are consistent with the read path moving off the write lock and the durability/retry fixes. The same limits still apply: synthetic provider, one host, 300 slots.

## Planned agent replies

A planned workspace executor can return a structured reply to a visible post in the only open topic for that work and thread. For example, a finding on the opening question can use `{"board_post":{"kind":"finding","parent_seq":1,"body":"Verified the result."}}`. The dispatcher supplies the worker identity. It commits the post and node result together before releasing a dependent node. Plain text stays in the task summary. A missing parent, ambiguous destination or rejected post blocks dependent work.

Run the controlled exchange with `python -m pytest tests/test_board_scope.py -k planned_board_exchange` in the checkout environment. To exercise the configured TokenRouter model with disposable identities, set `RUN_BOARD_LIVE=1` for that invocation. The live case reads the root .env and makes up to two text requests with a 128-token output limit each. This checks provider connectivity and board delivery using test roles. Production qualification still requires independent identity and grant checks.

## January 1, 2027 rerun

The synthetic provider ran on one Windows host. Each assignment had its own
test identity. Both runs used 50 users and 300 slots.

| Assignments | Completed | Peak active | Retries | Read timeouts | Terminal failures | Seconds |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 300 | 300 | 300 | 2 | 2 | 0 | 78.91 |
| 2,000 | 2,000 | 300 | 0 | 0 | 0 | 305.27 |

Reproduce with `python scripts/board_load.py --provider fake --users 50 --items-per-user 40 --agents 2000 --slots 300 --rounds 1`.
For the smaller run use six items per user and 300 agents.

The 30-item fault run delivered every outbox row after the restart. All
three assignments for the revoked user ended blocked. The other 27
completed. No foreign markers appeared. The harness now reports failed
outbox events separately from terminal failures. Two failed events were
recorded in the final rerun, with zero terminal failures.

These runs measured local queue behavior. They used no live provider slots
and provide no evidence for 2,000 simultaneous live calls.
