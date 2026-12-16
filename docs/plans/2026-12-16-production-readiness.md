# The Agency production readiness implementation plan

**Goal** — Make one private installation dependable for its owner, then qualify governed execution for production v1.

**Architecture** — Butler receives requests and selects specialists. The API manages tasks and evidence. The owner pilot serves a separate console with quotas and receipts. Forge runs coding jobs in worktrees. Lattice records activity. For v1, independent peers must authorize consequential actions before an executor can perform them.

**Stack** — Python, FastAPI/Uvicorn, SQLite, browser UI, configurable model providers, Git, uv and Node.

## Decision on 16 December 2026

Keep access local and supervised. Three processes respond, but the release cannot yet be reproduced from one tested revision. Use the owner's Windows PC as the first qualification target. Public access, unattended changes and additional channels need separate approval and evidence. This plan updates the execution order in [the existing release plan](../PRODUCTION_READINESS_PLAN.md). Preserve [the owner decisions](../OWNER_DECISIONS_D01_D05.md).

## What I verified

| Observation | What it establishes |
|---|---|
| API 127.0.0.1:8000/v1/health returned 200, version 0.3.7, six components true | API is alive |
| Butler 127.0.0.1:8001/v1/health returned 200, version 0.3.7, 308 agents | Registry is populated. Individual agent quality remains unmeasured |
| Pilot 127.0.0.1:47110/readyz returned 200, console, stores and provider configuration true | Pilot can initialize. A paid or live model response remains unverified |
| Forge status for the checkout's forge_jobs.db returned zero jobs | This queue was empty. Worker execution needs a separate trial |
| Main 024bce1, 127 commits ahead of local origin/main, 47 worktrees, changing local edits | A moving snapshot. No remote fetch or revision check of running binaries |
| Ruff lint passed and format checked 987 files. Core smoke passed isolation, skill lifecycle, workflow, denial and restart | Useful offline baseline |
| First pytest run 88 passed, one failed. Second run 35 passed. After a concurrent edit, all 21 Forge and Codex cases in the focused rerun passed | The original failure cleared. Runs overlap and span different working states. Full CI, packaging, live providers and deployment remain unverified |

[The project log](../../gaps.md) LE-18 through LE-21 records routing and recall failures, improved results on a temporary Butler at port 8011, a pilot launched from a separate worktree and a rolling quota snapshot of 13 completed and 7 failed attempts. Those records do not establish today's live success rate. Inspect the failure causes individually. Preserve the quota and use synthetic fixtures until slots are available.

## 1. Stabilize one candidate before restarting anything

1. Record current process launchers, data paths, build IDs and configuration names privately. Preserve ongoing Codex work in a reviewed branch with its tests. Keep .env, local databases, logs and tool state out of Git. Do not reset the active checkout. Record a recoverable copy of local commits and verify it opens independently.
2. Preserve the concurrent correction to `tests/test_forge_route_wiring.py::test_repo_env_discovered_and_provider_recorded`. The old assertion expected a temporary test value to persist in the parent process. The updated test checks the captured worker environment and parent cleanup. The restore in `src/agency/forge/external_agent.py` is intentional. Keep explicit environment precedence, provider identity and report redaction assertions.
3. Run the focused tests again. Add an exception and overlapping-job case with distinct synthetic values. If global environment restoration loses a concurrent change, pass review settings explicitly per job. Require no cross-job values or parent changes on success or failure. Commit the tested correction independently.

```powershell
.venv\Scripts\python.exe -m pytest -q tests/test_forge_route_wiring.py::test_repo_env_discovered_and_provider_recorded
.venv\Scripts\python.exe -m pytest -q tests/test_forge_route_wiring.py tests/test_forge_env_scrub.py tests/test_codex_subscription.py
```

4. In a separate integration worktree based on the reviewed candidate, check ancestry and integrate the following in order. Skip commits already included. Resolve overlaps in `src/agency/butler/service.py` and `src/agency/llm/adapter.py` with both provider paths covered by tests.

| Branch at inspection | Required behavior |
|---|---|
| ecc/le13-fixes 6ea9347 | Accurate recall and explicit failures |
| ecc/routing-fix e2e7df8 | Correct specialist selection and follow-ups |
| ecc/google-dispatch 3d2d8fc | Correct provider binding alongside Codex |

```powershell
uv run --no-sync pytest -q tests/test_butler_routing_le18.py tests/test_le13_recall_failure.py tests/test_beta_failure_integrity.py tests/test_autonomy_context_propagation.py tests/test_owner_provider_binding.py tests/test_owner_service.py
```

Run after frozen dependency installation below. Require zero failures. Record the candidate commit and artifact digest, then expose a build identifier in service diagnostics. The same package version can describe different source trees.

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
