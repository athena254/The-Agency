# Finish Agency agent tools and release qualification

**17 December 2026 · Local base 2428119 plus uncommitted work · NO-GO**

## Paste into Flash

> Work in The-Agency. Read agents.md, the newest gaps.md entry and docs/plans/2026-12-17-flash-agent-finish.md. Start at A0. Work through the first unfinished step, test it, record the exact paths, results and next step in gaps.md, and stop before moving to a new step. Preserve concurrent edits and untracked implementation files. Use isolated databases, a scripted model and disposable repositories. Keep existing owner, beta, grant, sandbox, tool and approval restrictions. Do not run destructive cleanup, use production credentials, publish, or enable live polling. Never report a skipped, simulated or pending check as live proof.

## What changed

* API and Butler now use `service_tool_config()` in `src/agency/orchestrator.py`. Both offer bounded calculator and UTC clock by default. Set `AGENCY_TOOLS_ENABLE_UTILITIES=0` to disable for the next service start. Separate existing opt-ins control worktree and external tools. Both services now attach their serving factories for blueprint reads where available. Review this in A1 before rollout.
* The tool resolver checks the registry before using cached permissions. `tests/test_agent_tool_execution.py` uses real issued identities and tool calls, with scripted model responses. It verifies the actual JSON tool list. A research prompt may mention a restricted tool in instructions without advertising it.
* The old provisioning acceptance fixture used the configured live reviewer. Its module setup now uses the offline provider while retaining inspection, security and subprocess tests. The observability isolation test explicitly clears its dependency on a developer token file.
* `tests/conftest.py` directs Lattice to a temporary SQLite database and resets cached configuration. The live feature script checks LT-13 for authenticated redacted rows instead of expecting a dead route. LT-48 still flags count discrepancies. Nothing in this handoff authorizes historical deletion.

## A0 · Reconcile the candidate

Run `git status --short` and `git diff --stat`. Preserve changes in the channel, gateway, Forge and UI workstreams. Include new Python modules and tests in the candidate inventory. Keep local databases, logs and live reports out of the release. Check for the previous full run at `%TEMP%\tmpmziq3hos\results.xml`. That run began before the final test correction. Treat its output as diagnostic. If absent, mark pending and avoid a competing full run. Run the seven-file check below. Reproduce any red test in isolation and suite order.

## A1 · Verify service parity and revocation

Inspect `src/agency/{api/server,butler/server,orchestrator}.py`. Expand `tests/test_factory_seed_parity.py` and `tests/test_agent_tool_execution.py`. Start both real application lifespans with the same temporary factory, task and prompt stores. Verify which process claims the task, and that both advertise the same authorized tools. Test utility flag on/off, invalid config, missing factory, revoked blueprint, mismatched runtime ID, registry failure and cached permission after revocation. Include revocation during an in-flight call. Check borrowed factory lifetime across restart. Do not accept caller-provided tool lists. Require zero unauthorized invocations and correct audit attribution. Confirm no populated cache can revive a revoked identity.

## A2 · Prove useful tool execution beyond calculator and clock

Run the tool, owner, beta, skill and delegation suites. Generate a matrix keyed by identity source, domain and tool with separate columns for registered, advertised, authorized, executed, denied and evidence. Cover the five default domains, an approved specialist, a pinned skill, a delegated child, owner Pilot, a restricted beta principal and Forge. Use local transport fixtures for web search/fetch. Verify memory read/write scope, discovery, delegation depth, denied sandbox access and a worker with an authorized disposable worktree. Test unknown tools, malformed input, timeout, budget, provider failure and replay. A tool name in a prompt proves no execution. Require a matching tool result and audit row per attempted action. Investigate missing specialist capabilities through the approved blueprint and installed registry. Never add all manifest domains to an unrestricted tool loop.

## A3 · Reconcile live roster counts safely

Review `scripts/live_feature_tests.py`, `scripts/dedupe_lattice_agents.py`, `src/agency/lattice/api.py` and `tests/test_live_roster_checks.py`. The earlier read-only inspection found 13,432 persistent agent nodes. Existing duplicate rules matched 5,131, leaving 8,301. These figures are historical. Recalculate on a consistent disposable backup. Separate active roster IDs, restart seeds, repeated test identities, revoked history and unknown nodes. Do not infer identity solely from matching names. Run the dedupe script in dry-run mode only on the copy. Verify two restarts and repeated tests add no duplicate persistent identities. Recheck LT-13 redaction and LT-48 with approved read-only access. Keep discrepancies open until accounted for. Prepare a separate owner-reviewed restore and cleanup proposal if needed. Never rewrite the audit chain.

## A4 · Finish shared execution and channel gaps

Inspect current edits first. Recheck [Forge F02–F07](2026-12-16-forge-agency-integration.md) and [production tasks 02–06](2026-12-16-flash-production.md) before repeating earlier work. Verify another controller winning a claim, owner isolation, reverse completion, replay after restart, cancelled jobs and evidence bound to the selected candidate. Follow [channel isolation](2026-12-16-one-butler-many-channels.md) for verified bindings and late responses. Keep the [TUI](2026-12-17-unified-agency-forge-tui.md) and [UI](2026-12-16-mission-control-revamp.md) plans separate from backend readiness. Leave unsupported features disabled.

## A5 · Produce fresh release evidence

Use a fresh PowerShell session at the repository root with a test-only environment. Use a clean candidate for final qualification. Save the actual run directory and exit code for every check.

```powershell
$py = (Resolve-Path .venv/Scripts/python.exe).Path
$env:PYTHON_DOTENV_DISABLED = '1'
$run = & $py -c 'import tempfile; print(tempfile.mkdtemp())'
if ($LASTEXITCODE -ne 0) { throw 'Cannot isolate run' }
$env:LOCALAPPDATA = $run
$env:LATTICE_SQLITE_PATH = Join-Path $run 'lattice.db'
$env:AGENCY_API_TOKENS = ''
Write-Output $run
function Invoke-AgencyVerification {
    $id = [guid]::NewGuid().ToString()
    & $py -m pytest -p no:cacheprovider --basetemp="$run/$id" --junitxml="$run/$id.xml" -q --tb=short -rs @args
    if ($LASTEXITCODE -ne 0) { throw "Inspect $run/$id.xml" }
}
Invoke-AgencyVerification tests/test_agent_tool_execution.py tests/test_tool_layer_wiring.py tests/test_tool_allowlist_enforcement.py tests/test_factory_seed_parity.py tests/test_tool_provisioning_acceptance.py tests/test_observability_api.py tests/test_live_roster_checks.py
```

After focused fixes run `Invoke-AgencyVerification tests/` and the [production matrix](2026-12-16-production-readiness.md) including lint, formatting, mypy, smoke, Node, clean packaging, browser regressions, restore and rollback. Verify the exact candidate on a clean host. Review skipped cases separately. Keep NO-GO until the supervised owner trial, release approval, seven-day reliability evidence, live governance and Telegram qualification are recorded. Do not change approved tree pins to make a check pass.

## Handoff record

For each step append the revision and local diff, failure reproduced, changed paths, commands and exit codes, test counts, remaining risk, external dependencies and next A ID to [gaps.md](../../gaps.md). Do not add overlapping test totals. Distinguish fresh candidate checks from earlier test runs.
