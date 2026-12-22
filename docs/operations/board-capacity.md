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

## 2026-12-22 — Batch 4 offline integration

The isolated `integration/batch4` checkout at `D:/agency-b4` combines Forge through `c4ac012` with the December 22 main and board/task2 working copies. Later in-progress edits are outside this snapshot. Main has not been merged or deployed.

434 backend tests and 10 focused fault checks passed in separate, overlapping runs. The GUI built. Browser results across desktop and mobile were 58 passed and two viewport-specific skips after correcting the test server setup. All 2,900 synthetic assignments completed across four runs with peak 300 across 50 users each time, no retries, duplicate deliveries or foreign markers. The 2,000-item run measured 242.71 s p95 queue wait including sequential setup.

**Live qualification remains blocked.** The inventory CLI verified 0 of the required 300 identities. It lacks live registration, grant, model and health evidence. Keep the Butler incident and Forge X03 gates open.

| Round | Completed | Peak | Users | Seconds | Retries | Read p95 ms | Write p95 ms | First response p95 s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 300 | 300 | 50 | 67.65 | 0 | 6.78 | 52.7 | 41.22 |
| 2 | 300 | 300 | 50 | 59.73 | 0 | 5.6 | 67.59 | 49.00 |
| 3 | 300 | 300 | 50 | 60.22 | 0 | 6.07 | 66.89 | 48.57 |
| 4 | 2000 | 300 | 50 | 314.79 | 0 | 6.31 | 64.7 | 162.66 |

[Raw synthetic results](batch4-load.json) include per-user waits. All rounds used the two fake-provider commands in the [handoff](../plans/2026-12-21-board-flash-handoff.md). They ran serially after the suites. Each passed the outbox uniqueness, marker, exact reply and foreign search checks with zero read timeouts and provider throttles. Overlap is measured at a synthetic barrier. Requests are submitted before draining starts. These times include setup and do not estimate live Butler latency.

The 17 handoff backend files ran with the Butler resolver, ideal spec gate and plan, Forge holdout, service dispatch, candidate and worker command tests. The separate targeted run covered slow users, revocation, restart, throttling and read timeout classification in the board scope, load and queue suites. Faults were tested separately from the load runs.

The GUI build warned about chunks over 500 kB. With a single browser worker, 42 checks passed in the four requested suites. The filename filter also matched tasks-board. Its 16 checks initially hit connection refusals because the temporary config omitted the Tasks servers. All 16 passed with those servers running. Two viewport-specific cases skipped as designed.

## Batch 4 live preflight — 2026-12-22

**Hold live traffic.** The offline inventory command below ran against the main checkout's manifest and local catalogs with the integrated readiness code. It exited 1. There were 303 installed IDs, 301 disposable registrations and 269 name matches. Two roles were unclassified, 18 prompts were missing and 14 were unpublished. No identity met all verification requirements.

```powershell
$root = "$HOME\The-Agency"
& "$root\.venv\Scripts\python.exe" scripts/board_readiness.py --manifest "$root/data/agents/agents.yaml" --prompts-db "$root/data/prompts.db" --factory-db "$root/data/factory.db" --repo-root $root --minimum 300
```

The CLI does not supply live registry, model availability, health or grant evidence. Its zero result means that executable capacity has not been established. Repeating this command alone cannot clear the gate.

1. Resolve role and published prompt IDs through the governed catalog. Require an approved prompt binding for each identity. A name match alone is insufficient.
2. From the trusted registry and policy service, supply current registered IDs, model availability, health and grant expirations to `evaluate_readiness` in `scripts/board_readiness.py`. Reject expired grants and recheck authorization at dispatch. Keep credentials out of reports.
3. Verify private retrieval, scoped Butler citations and two independently authorized agents exchanging a unique marker. Revoke one and verify denied reads and writes after restart. Confirm a trusted Forge event returns to the same topic and no foreign records appear across 50 users. Clear the separate Butler memory and provider incident gates first.
4. Record the authorized budget, account references, model quotas, sandbox limits, owner of the stop control and a successful abort rehearsal. Keep admissions disabled until these are recorded.
5. At 2, 10, 50, 100 and 300 concurrent calls, record UTC start/end, provider request IDs, simultaneous distinct authorized agents and users, latency percentiles, per-user waits, retry counts, billed tokens and cost including Butler. Stop on any foreign marker, duplicate effect, expired permission, quota breach or budget exhaustion. Stop new admissions, drain or cancel pending work and retain receipts. Report only the highest measured passing level.
