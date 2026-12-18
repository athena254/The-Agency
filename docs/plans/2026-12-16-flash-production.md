# Flash runbook for The Agency private owner release

**Goal** — One private owner can submit a task, get a durable receipt, stop or resume safely, and recover after restart. Keep public access, additional channels, unattended release and untrusted execution disabled. The [production plan](2026-12-16-production-readiness.md) governs release.

## Paste this into Flash

> Work in The-Agency. Read agents.md, the current handoff in gaps.md and this runbook. Pick the first unfinished numbered task. Read only its named files and the linked plan section. Write a failing test, run it, implement the smallest fix, then rerun the test and its neighbors. Never weaken tests or bypass a gate. Record changed paths, test counts, remaining risk and next ID in gaps.md. Stop after one numbered task. On failure, give the exact failing test and diagnosis. Do not commit, deploy, run a live provider or approve anything.

## Start here

Local main at `16fb805` has **uncommitted** changes. Preserve them, including new files `src/agency/core/windows_job.py` and `tests/test_agency_forge_correlation.py`. Leave the unrelated untracked `channel_bindings.db` alone. No production database or credential is needed. Use a fresh PowerShell session in the repository root.

```powershell
git status --short
git rev-parse HEAD
$py = '.\.venv\Scripts\python.exe'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:LOCALAPPDATA = & $py -c 'import tempfile; print(tempfile.mkdtemp())'
if ($LASTEXITCODE -ne 0) { throw 'Temporary directory creation failed' }
function Invoke-AgencyCheck {
    $base = Join-Path $env:LOCALAPPDATA ([guid]::NewGuid().ToString())
    & $py -m pytest -p no:cacheprovider --basetemp=$base -q --tb=short -rs @args
    if ($LASTEXITCODE -ne 0) { throw 'Inspect failures before continuing' }
}
```

Use a new base directory every run. Pytest clears its base directory. For an expected red test, inspect the exception and verify the assertion failed for the intended reason.

## Work queue

### 01 · Recheck the candidate before editing

Check the previous full run's XML in the location recorded in gaps.md if available. A missing or partial report proves nothing. Run these checks on the current tree.

```powershell
Invoke-AgencyCheck tests/test_agency_forge_correlation.py tests/test_forge_routing.py tests/test_audit_fail_closed_beta.py tests/test_gateway_forge_atomicity.py tests/test_forge_fencing.py
Invoke-AgencyCheck tests/test_forge_external_agent.py tests/test_desktop_app.py
```

Require zero failures. If Windows timeout cleanup fails, inspect `src/agency/core/windows_job.py` and `src/agency/forge/external_agent.py`. Verify job assignment, descendant exit, bounded wait and actual removal of the disposable worktree. Preserve the timeout and elapsed-time assertions. Record any full-suite failures separately with exact node IDs.

### 02 · Finish Forge job recovery (F02)

Read [F02](2026-12-16-forge-agency-integration.md) and `tests/test_agency_forge_correlation.py`. Existing work uses `submit_once` and `dispatch_submitted`. Do not put `dispatch_next()` back in the task path.

1. Add a test where a second controller already claimed the linked job. Finish it after the Agency sees DISPATCHED. Restart the observer. Assert the Agency task eventually becomes terminal exactly once, with the linked report only.
2. Trace `src/agency/orchestrator.py::_execute_forge`, `src/agency/dispatch.py` and `src/agency/forge/orchestration.py`. Add bounded observation and durable recovery for pending jobs. Preserve lease fencing and audit failure handling. Avoid blocking the event loop while waiting.
3. Test two owners completing in reverse order, mismatched job IDs and stale worker results. Bind verified organization, principal and approved revision where available. Never treat the assigned agent ID as proof of owner identity. Deny ambiguous shared access.

Repeat 01. Exit only when output, audit and evidence agree after restart and the runner executed once per authorized job.

### 03 · Keep queued requests cancellable

In `tests/test_gateway_bridge.py` use `EchoButler(status="queued")`. Assert the receipt and replay retain the task ID, show queued progress and accept a cancellation request. Currently `src/agency/gateway/bridge.py::admit_turn` maps queued to uncertain and emits a blocked event. Update the state mapping and `src/agency/gateway/contract.py`. Check the HTTP response in `src/agency/butler/server.py`. Preserve genuine timeout uncertainty.

```powershell
Invoke-AgencyCheck tests/test_gateway_bridge.py tests/test_gateway_contract.py tests/test_gateway_longtask.py tests/test_butler_gateway_http.py
```

Exit when replay creates no second turn and cancellation intent survives reopening SQLite. Report actual worker cancellation separately.

### 04 · Bind receipts to installations

Follow [channels 01–03](2026-12-16-one-butler-many-channels.md) one ID per session. In `tests/test_gateway_bridge.py` use two installations sharing owner, account, thread and native update ID. Verify independent keys and denial of cross-installation replay, status, cancel, delivery acknowledgement and draft approval. Revoke a binding and retry with the cached object.

Persist verified installation identity in `gateway/contract.py` under `src/agency`. Use an additive migration. Preserve old records and deny ambiguous ownership. Recheck binding and thread permission in `gateway/bridge.py` before reads and decisions. Repeat 03 and run `Invoke-AgencyCheck tests/test_channel_keys.py tests/test_gateway_telegram_adapter.py tests/test_butler_forge_draft.py`. Keep other providers disabled.

### 05 · Prove cancellation and delivery

Trace the gateway cancellation flag through the dispatcher and worker. Add tests in `tests/test_gateway_longtask.py` for cancellation before claim, during work, after completion and after restart. Require no execution after pre-cancel, truthful in-flight status, durable final state and no repeat charge or work on delivery retry. Repeat 03 plus `Invoke-AgencyCheck tests/test_telegram_gateway_plan1c.py tests/test_durable_channels.py`.

### 06 · Qualify the private entry points

Follow production §1B one row per session. Start with `prototype/pilot.py` → `admission/service.py` → `butler/service.py::handle_owner_message` → `orchestrator.py::execute_owner_request` under `src/agency`. Pilot currently has its own admission and execution path. Preserve budget, owner grant, thread and verification checks. Compare the same synthetic request across Pilot, Telegram fixtures and authenticated HTTP. Require one receipt, one execution and identical scope checks. Run `Invoke-AgencyCheck tests/test_owner_pilot_api.py tests/test_butler_gateway_boundary.py tests/test_butler_gateway_http.py`.

Complete [Forge F03–F05](2026-12-16-forge-agency-integration.md) before advertising conversational builds. Keep the current UI entry until [U05, remaining U04 and U06](2026-12-16-unified-mission-control.md) pass. Do one ID per session. Leave unsupported features disabled.

### 07 · Qualify a clean release candidate

Follow production §§2–5. Use a clean disposable candidate with all intended files included. Run the full CI matrix, including the frozen dependency sync, and the following local checks. Check each exit code and stop on failure.

```powershell
.\.venv\Scripts\ruff.exe check --no-cache src/ tests/
.\.venv\Scripts\ruff.exe format --no-cache --check src/ tests/
& $py -m mypy --cache-dir=$env:LOCALAPPDATA/mypy src/
Invoke-AgencyCheck tests/ --junitxml=$env:LOCALAPPDATA/results.xml
& $py scripts/agency_core_smoke.py
node --test (Get-ChildItem tests/*.test.mjs -File).FullName
git diff --check
```

Record revision, artifact digest, skips, cold restart, backup restore, rollback, alert and journey evidence. Requalify after changes. A passing targeted run alone cannot authorize release.

### 08 · Owner gates

Keep **NO-GO** until the owner approves the candidate, spending and latency limits, monitoring destination, service registration and live trial. Follow §1C for separate Telegram tree review and supervised exchange. Never update pins automatically. Record seven consecutive days and at least 50 representative tasks against the agreed §3 targets. Require all planned denials, no duplicate or unauthorized effects, successful recovery, governed execution evidence and named release approval. Stop intake on any §5 stop condition.
