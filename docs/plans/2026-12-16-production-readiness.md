# The Agency production readiness implementation plan

**Goal** — Butler is the only external gateway for humans and external agents. It accepts, routes, tracks and returns requests. All substantive work belongs to Agency agents.

**Architecture** — A Telegram adapter, web client or authenticated external agent enters the same Butler boundary. Butler selects an eligible agent and submits an assignment to the internal dispatcher. The assigned agent or planner performs the work and returns an attributable result. Butler delivers it only to the original authorized requester.

**Stack** — Python, FastAPI/Uvicorn, SQLite, Telegram long polling, browser UI and internal agent workers.

## Release decision at `16fb805` on 16 December 2026

**NO-GO.** [LE-24 and the current handoff](../../gaps.md) supersede the earlier remediation list. Butler queues work when a worker is unavailable and directs Forge turns to the gateway. Telegram uses the gateway client. Request status and cancellation are scoped to the caller. Verify that cancellation actually stops active work and that retries preserve the original receipt.

For §1B, trace Pilot's local `AgencyOrchestrator` and `ButlerService` construction in `src/agency/prototype/pilot_launcher.py`. Compare its user-task path with Telegram and external clients before claiming one gateway. Check specialist eligibility and ranking separately. For §1C, both launcher tree pins still differ. Follow §1C.4 before polling. The earlier service probes and test counts below apply only to their original revision. Sections 2–5 remain release gates.

## Historical baseline on 16 December 2026

Verified main 1347daf, one registered worktree, clean before this assessment, 140 commits ahead of the local origin/main reference. No fetch performed. [LE-22](../../gaps.md) records the completed Codex, recall, routing and Google provider integration and service restarts. Retire the prior merge checklist. Preserve this single checkout and use disposable test data for qualification.

* API 8000 and Butler 8001 returned HTTP 200 on /v1/health, version 0.3.7. Butler reported 308 registered agents. Pilot 47110 returned 200 on /readyz. Keep these listeners private. A healthy service does not prove a particular revision or an agent's competence.
* 396 tests passed across the Telegram suites plus Butler routing, recall, Forge wiring and owner provider binding. Full release CI, live messaging and deployed peer enforcement remain unverified.
* Telegram authenticated @dahlia_agency_bot, one allowlisted private chat resolved, no webhook, zero pending updates. No matching local poller found. Another host's polling state is unknown. The canonical launcher refused this source. Both approved tree hashes differ from HEAD. Keep the guard active.
* Use [the release plan](../PRODUCTION_READINESS_PLAN.md) and [owner decisions](../OWNER_DECISIONS_D01_D05.md) for the broader product gates. Qualify the private owner first. Expose only Butler through approved transports. Keep the internal API, pilot administration, workers, Forge, databases and Lattice unreachable from outside.

## 1. Establish a single gateway before opening channels

### A. Define the contract and write boundary tests first

Create tests/test_butler_gateway_boundary.py. Run the new tests first against current behavior, then after each migration. Capture a trace for one human and one external agent sharing identical text but distinct identities.

1. Authenticate at ingress. Derive requester type, principal, channel, tenant, thread and permitted reply destination from trusted bindings. Ignore caller-supplied sender or callback overrides. Scope request IDs and deduplication keys to the verified principal and channel. Reject reused keys with changed content.
2. Persist a receipt and enqueue exactly once. Include task ID, assigned agent, permitted context, deadline and cancellation state. A retry returns the existing receipt. Separate task execution from response delivery.
3. Allow Butler only protocol work such as authentication, routing, acknowledgements, request status, clarification of destination and delivery. No generated answers, persona rewrites, research, task planning, tool calls, code generation, approval decisions or release execution. Even greetings and recall go to agents. When unavailable return an explicit status, never fabricate an answer.
4. Accept a result only from the assigned worker for the matching task and scope. Preserve content, provenance, artifacts and failure state. Return transport-safe text to the originating private conversation or a structured result to the calling agent. Recheck authorization on retrieval. Never reroute another user's result. Retry delivery without repeating execution.
5. Assert zero direct worker, model, tool or Forge execution calls from Butler and adapters. Simulate a forged sender, cross-thread access, duplicate update, late result, revoked requester, cancellation, worker crash and delivery timeout.

### B. Migrate existing paths in this order

| Location | Change | Proof |
|---|---|---|
| src/agency/butler/router.py and service.py | Filter by required capability, authorization, provider policy, availability and remaining budget. Rank eligible specialists by measured success on comparable tasks, then latency, cost and load. Use stable ties. Delegate ambiguous classification to an internal routing specialist if needed | Labeled routing cases, unavailable top choice, no eligible worker, and an auditable selection reason |
| src/agency/butler/service.py | Keep submission and result collection. Remove direct execute_task fallback, inline Forge draft/release work and persona.frame rewriting. Move business logic to internal agents. A planner owns multi-agent decomposition | Worker disabled means queued or unavailable. Successful result matches worker output |
| src/agency/butler/server.py and src/agency/gateway/ | Reuse principal binding and thread checks. Add durable request lookup and a scoped result channel. Require distinct external agent identities, never a shared owner key | Two clients cannot read or redirect each other's receipts |
| src/telegram_bot.py and src/agency/telegram/handler.py | Replace the second in-process Butler and orchestrator with a client of the existing authenticated gateway. Route /research, agent listings, health and Lattice requests through it. Remove production demo fallback | Telegram works without importing or starting a worker. Gateway outage produces explicit unavailability |
| src/agency/prototype/pilot_launcher.py and browser clients | Send user tasks through the same gateway. Keep local administrative endpoints separate | Same policy and task trace across Telegram, UI and external agent entry |

### C. Restore and qualify Telegram

Run from the project root in PowerShell. The first command makes read-only Telegram calls. Exit 0 means the checked prerequisites passed, 1 means configuration or API failure, 2 means a launcher or webhook conflict. It never consumes updates or proves delivery.

```powershell
.venv\Scripts\python.exe scripts/check_telegram_connection.py
.venv\Scripts\python.exe scripts/run_telegram_bot.py --check
$telegramTests = (Get-ChildItem tests/*telegram*.py).FullName
.venv\Scripts\python.exe -m pytest -q @telegramTests tests/test_butler_routing_le18.py tests/test_le13_recall_failure.py tests/test_forge_route_wiring.py tests/test_owner_provider_binding.py
```

1. Enforce private chat and matching allowlisted sender before command parsing, typing indicators or task admission. Reject groups and unbound senders. Keep beta disabled. Avoid logging credentials, chat identifiers and message bodies.
2. Use one supervised long poller with persistent data/telegram_poll.db and a single-instance lock. Confirm no competing host. Preserve pending updates. Store the incoming update durably before advancing its cursor. Enforce idempotency by bot and update ID. Handle reconnects, rate limits and conflicting consumers explicitly.
3. Acknowledge long tasks with a reference. Support status and cancellation scoped to the sender. Split long responses safely, track delivered parts and preserve reply threading. A failed send must not re-run a job. Treat ambiguous send outcomes as uncertain.
4. Run the full release gates in section 5 on the final source and tests. Record evidence, then update VERIFIED_SRC_TREE and VERIFIED_TESTS_TREE in scripts/run_telegram_bot.py to the tested Git tree IDs and replace its historical evidence comment. Review the launcher separately. Never auto-approve HEAD. Repeat preflight and require exit 0.
5. Start the canonical launcher under supervision after approval. Use an authorized private test exchange and verify a real request, worker receipt and matching Telegram reply. Restart during a long job, replay the update and confirm one execution. Confirm group denial and an external agent's inability to claim the reply. Stop polling on misdelivery or identity mismatch. Preserve the cursor for recovery.

## 2. Prove the user journeys on that candidate

Use a clean installation with separate test data. Start all three services from the same artifact. Check the three endpoints above and verify each build identifier. Repeat after a cold restart. Use deterministic providers first, then one approved synthetic live request per supported provider within budget. Record request ID, selected agent, actual provider/model, duration, cost, terminal state and receipt with sensitive content removed.

| Trial | Required result |
|---|---|
| Ask about Japan, request a Python reverse function, explain the sky, greet Butler, draft an email | Research, coding, explanation, greeting and usable draft respectively. Inspect routing and response content |
| Ask about Kyoto, follow up about months, ask what came first | Correct context and recall. Another owner's session cannot retrieve it |
| Submit a coding request with an intentionally failing check | Explicit coding_failed receipt with objective and failed check. No publication |
| Run a permitted one-file change in a disposable repository | Review the diff, execute the changed behavior, reject once, then approve a fresh trial. Only the approved artifact can advance |
| Simulate quota exhaustion, timeout, provider failure, cancellation and restart during work | Bounded retries, truthful status, no duplicate charges or work, recoverable history |
| Reload the console, inspect receipts and retry a failed task | UI agrees with durable state and shows the next action. Check Unicode text and keyboard navigation |

Test each advertised channel separately. Keep unsupported channels off. A successful model reply alone cannot qualify tool execution.

## 3. Make the private pilot operable

* Use [the deployment guide](../DEPLOYMENT.md) to document a repeatable start, stop and upgrade procedure. Run under a dedicated low-privilege identity with loopback binding, supervised startup, bounded restart attempts and log rotation. Verify startup after reboot without a developer terminal.
* Inventory every actual SQLite path, workspace, receipt store and required configuration. Take consistent SQLite backups, protect keys separately and restore into an isolated directory. Follow [local recovery](../SPEC_LOCAL_RECOVERY_V1.md). Verify thread history, permissions, audit continuity and pending jobs. Rehearse rollback with a compatible data snapshot before migration.
* Track task completion by provider, latency, queue age, stuck jobs, quota use, disk space and backup age. Inject a failed provider and overdue backup to verify alerts. Give the operator a pause control and a recovery checklist.
* Proposed owner acceptance targets are seven consecutive days, at least 50 representative tasks, at least 95% correct completion of expected successes, all planned denials correct, zero unauthorized or duplicated effects, at most 24 hours of data loss and restoration within 60 minutes. Count unexpected quota failures. Report deliberate negative tests separately. Agree on response-time and spending limits before the trial.

## 4. Qualify full governed execution

Keep protected legacy routes closed. Trace one real action from authenticated proposal through affected-party input, peer decision, durable record, executor and receipt. Test missing authority, revoked identity, replay, changed payload, peer outage and a crash between action and acknowledgement. Require denial without valid authority and exactly one observable effect after retry. Exercise this through the deployed entry point as well as unit tests.

```powershell
uv run --no-sync pytest -q tests/test_peer_authority.py tests/test_peer_envelope.py tests/test_consensus_actuator.py tests/test_lattice_actuator_bridge.py tests/test_local_recovery_v1.py
```

Before widening access, verify owner separation, credential handling, provider data terms, network restrictions and actual worker isolation on the target OS. Keep untrusted code execution disabled until containment is demonstrated. Record residual single-host risks and obtain independent review and named human release approval.

## 5. Release evidence and stop conditions

Run in a clean candidate checkout with test-only configuration. Repeat on each candidate using [the CI matrix](../../.github/workflows/ci.yml). Inspect the tested installer or image on a clean target machine.

```powershell
uv sync --frozen --extra dev
uv run --no-sync ruff check src/ tests/
uv run --no-sync ruff format --check src/ tests/
uv run --no-sync mypy src/
uv run --no-sync pytest tests/ -q
uv run --no-sync python scripts/agency_core_smoke.py
node --test (Get-ChildItem tests/*.test.mjs -File).FullName
```

Require all commands to exit zero, review skips and archive results against the release digest. Start with the owner only. Stop expansion on failed authorization, missing receipts, duplicate effects, loss of data, unexpected spend or failed restore. Pause intake, preserve evidence, restore the previous verified build and compatible state, reconcile in-flight jobs before retrying and repeat affected gates. Promote only the artifact that passed.
