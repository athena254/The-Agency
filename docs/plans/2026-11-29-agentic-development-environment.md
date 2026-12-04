# Agency Agentic Development Environment · Final build plan

**Goal** · Turn Mission Control’s `/ide` into a development workspace where the owner can run an Agency agent or an approved external CLI, return to the same session, inspect changes, and ask Forge to verify an exact candidate.

**Decisions** · Use the existing Python/FastAPI backend, React frontend, SQLite conventions, and Forge. Start on one trusted Windows host. Use OpenCode over ACP for structured external sessions and PyWinpty/ConPTY with xterm.js for generic interactive CLIs. Use a small provider adapter seam. PyWinpty is the default to qualify first. The research records `herdr-core` as the fallback if the terminal qualification fails or live terminals across an Agency restart become a requirement. CAO is a reference for provider and terminal behavior. [Research and source comparison](../AGENTIC_DEVELOPMENT_ENVIRONMENT_RESEARCH.md)

**Ownership** · Agency owns session identity, repository scope, worktrees, authorization, output history, and evidence. The provider owns its conversation and live process state. Existing Agent Factory and runtime policy own native agent issuance and execution. Forge owns candidate verification, approvals, and delivery. Use the approved profile and manifest where the unified capability layer is wired. Reuse the current host authorization seam for the first approved connectors. [Capability plan](2026-11-29-unified-agency-capability-layer.md) · [Hierarchy plan](2026-11-29-agent-hierarchy-and-skill-loading.md)

## 1. Product design

Keep the existing Mission Control shell, visual language, and `/ide` route. The owner starts by choosing a registered repository, branch or base, and agent profile. Defaults come from that workspace. Show the resolved agent and worktree branch before the first turn. A failed preflight should name the missing dependency, login, or grant before creating a worker.

```text
Repository / branch     Active agent and mode      Session state     Stop
──────────────────────────────────────────────────────────────────────────
Sessions                 Conversation or Terminal       Changes
  New session              messages, progress, input      changed files
  Recent sessions          permissions when supported     selected diff
                            status and errors              Verify with Forge
──────────────────────────────────────────────────────────────────────────
                                                    Evidence and gate result
```

- **Desktop** · Use a session list and work area with a change inspector. The work area shows either a conversation with structured events or a terminal with input, depending on the selected profile. Keep the change inspector in the same session. **Narrow screens** · Use Sessions, Work, and Changes views with predictable focus on navigation. Preserve the selected session and file in the URL. Use opaque IDs and workspace-scoped query keys.
- **The owner’s controls** · New session, resume when supported, stop, inspect diff, and Verify with Forge. Distinguish a typed permission request from a CLI prompt the human must answer in the terminal. Show stop requested separately from stopped. Use text status, keyboard access, and screen-reader announcements for milestone changes. Keep raw terminal traffic out of live regions.
- **Day-one editing** · The browser offers read-only file and diff inspection and can point the owner to the local worktree. Direct file editing, language servers, browser previews, multi-host collaboration, and full desktop integration are later work.

| Profile | Execution path | Session behavior |
| --- | --- | --- |
| Agency Coding Agent | Existing authorized native Coding Agent and an explicitly allowed bounded native backend | Show actual Agency identity and native evidence. Support new turns where the backend supports them. Report stop truthfully while a native operation settles. |
| OpenCode | `opencode acp` over private stdio | Negotiate capabilities at initialization. Map supported messages and approvals. Resume a conversation only with the confirmed provider session ID and correct repository, account, and directory. |
| Generic CLI | Operator-approved executable and fixed launch profile in a managed PTY | Show terminal output, human input, resize, and stop. Unknown semantic status stays unknown. No automatic completion or permission inference from terminal text. |

## 2. Runtime and data design

```text
Mission Control /ide
        |
Owner/workspace authorization
        |
IDE routes and session store ── existing task and evidence references
        |
Native Agency adapter    OpenCode ACP adapter    Python PTY adapter
        |                       |                       |
Approved repository/worktree binding and process supervision
        |
Frozen candidate ── existing Forge gate runner and evidence
```

### Records and lifecycle

| Record | Persisted facts |
| --- | --- |
| Session | ID, owner and workspace, approved repository, base commit, worktree reference, requested profile, actual executor, connection and profile revision, adapter and version, provider session ID if issued, current generation, creation and update times. Use existing internal IDs where available. |
| Turn | Session ID, turn ID, client request ID and payload digest, admitted scope, generation, actual outcome, terminal reason, and evidence reference. At most one mutating turn or interactive terminal writer per worktree. |
| Output | Session and generation, monotonic sequence, event kind and bounded payload. Keep raw terminal history scoped, size capped and short-lived. Redact structured logs and keep raw PTY output out of application logs and shared telemetry. |
| Candidate | Repository and base, immutable candidate digest, originating session and generation, changed-file summary, snapshot reference, Forge job or report ID and the scoped verification result. |

- Separate process state (`starting`, `running`, `stopping`, `exited`, `interrupted`) from interaction (`working`, `waiting_for_input`, `idle`, `unknown`) and evidence (`pending`, `ready`, `failed`). `stopping` may become `interrupted` when cleanup cannot be confirmed. UI wording should reflect the three independent outcomes.
- Persist launch intent before starting a process and reserve a deterministic worktree reference before creating it. Deduplicate starts, turns, stops, and Forge submissions using scope, request ID, and payload digest. Return the original result for exact replay and a conflict for a changed payload under the same ID. Reconcile resources created between intent and completion after restart. A stale generation cannot publish output, settle a turn, or claim a candidate. Do not automatically run an action again if its effects are uncertain.
- Browser disconnect leaves the owned session alive. Reconnect by fetching a snapshot and events after the last sequence. If history was pruned, fetch the current snapshot and show the truncation. For v1 the Agency process owns local workers. After API restart reconcile unresolved attempts as interrupted, preserve their worktree and evidence, and offer provider-native resume as a new generation where verified. Only claim live reattachment when an identified supervisor can confirm ownership. After host restart old PTYs are gone.
- Own process groups and verified cleanup on the target host. Check Windows descendant termination with a Job Object or the qualified PTY wrapper. Closing a browser is unrelated to process termination. A timed-out native `to_thread` call remains in progress until its backend stops or settles. Forbid reassigning or cleaning the worktree until that state is known.

### Interfaces and authority

Add a narrow owner-only router under `/api/pilot/ide`. Use the existing owner and workspace checks from `src/agency/prototype/workspaces_api.py` and the application’s existing authentication and CSRF conventions. Register one allowlisted repository from host configuration for the first release if there is no authoritative repository directory on the build base. Resolve all repository roots and launch profiles on the server. Browser input supplies IDs, prompts, and bounded terminal data. It supplies no executable path, arbitrary launch arguments, environment values, or filesystem roots.

| Operation | Proposed relative route and behavior |
| --- | --- |
| Discovery | `GET /options` returns visible repository and approved profile IDs, availability reasons, and supported actions. Threads, project paths, and credentials stay scoped to their owner. |
| Sessions | `GET /sessions`, `POST /sessions`, and `GET /sessions/{id}`. Creation reserves the worktree and starts the generic PTY profile. The other profiles start execution on the first turn. The detail route returns the current state, generation, and cursor for catch-up. |
| Work and output | `POST /sessions/{id}/turns`, `POST /sessions/{id}/stop`, `GET /sessions/{id}/events?after=…`, `GET /sessions/{id}/changes`. Use bounded authenticated polling for structured events in the first slice. Use an authenticated terminal WebSocket only for the PTY path. |
| Terminal | `POST /sessions/{id}/terminal-ticket` uses existing authenticated HTTP and returns a short-lived, single-use credential bound to the owner, workspace, session, generation, and requested read or input access. `WS /sessions/{id}/terminal` checks Origin and requires the credential in its first frame before any terminal data flows. Authorize read and input separately, recheck input authority, and serialize a single writer lease. Bound authentication time, frame size, and output backlog. Revoke live input when access changes. |
| Verification | `POST /sessions/{id}/verify` requires owner/workspace authority and an expected candidate revision. Freeze the selected worktree after confirmed quiescence. Delegate verification to Forge and return its receipt or a scoped unavailable reason. |

Use the existing worktree helper where its lifetime matches the session. Some native Forge backends create their own worktree. In that case use the registered development worktree as the actual authorized candidate location through a narrow adapter, or expose the actual frozen backend candidate and report its identity and changes correctly. Verify the mapping in tests. A path appearing in provider output is never proof of ownership. If the native backend cannot expose a candidate through its supported interface, report the integration blocker before presenting it as supported.

For Forge, materialize a disposable verification snapshot from the exact approved file selection. Use existing protected-path, snapshot, and evidence checks. Test that unapproved untracked files, links outside the root, and local credentials are excluded. The digest covers the exact bytes the gate reads. Refuse submission when the candidate changed from the owner’s expected revision. Existing `submit_once` is a job submission seam. Wire an explicit verification path that consumes the frozen candidate. A fresh coding job cannot verify earlier interactive edits by regenerating them. [Worktree helper](../../src/agency/forge/worktree.py) · [Forge pipeline](../../src/agency/forge/pipeline.py) · [Attempt records](../../src/agency/prototype/forge_records_api.py)

## 3. Build order for Flash

Use a clean worktree and record its base SHA. The research reviewed `c27aa59` on `main`. Check current history and existing implementations before naming new files. Integrate applicable committed hierarchy and capability changes if your base already depends on them. Preserve the work already in progress in the repository map and hierarchy branches. Run each slice in this order. Write the regression, show it fail for the stated reason, implement the slice, show it pass, run `git diff --check`, and commit only that slice.

```powershell
$py = 'C:/Users/PC/The-Agency/.venv/Scripts/python.exe'
$env:PYTHONPATH = Join-Path $PWD 'src'
```

Use the checkout’s environment if the path above differs. Run the existing baseline checks before editing. Keep the isolated chat test while the old path is available. After cutover, cover the new IDE flow in `ide.spec.ts` and retain API coverage for isolated chat where it is still mounted.

```powershell
& $py -m pytest -q tests/test_owner_pilot_coding_api.py tests/test_agency_coding_agent.py tests/test_acp_runtime_binding.py tests/test_forge_worktree_pool.py tests/test_forge_release_binding.py
npm --prefix gui run test:e2e -- e2e/ide.spec.ts
```

| Task | Files and implementation | Check before committing |
| --- | --- | --- |
| **1. Session store and scoped API** | Add `src/agency/ide/store.py`, `src/agency/ide/service.py`, `src/agency/prototype/ide_api.py`, and `tests/test_ide_sessions.py`. Mount the router with the app’s lifespan in `src/agency/prototype/app.py`. Reuse approved workspace and repository configuration, SQLite transaction patterns and worktree utilities. Use a fake worker to qualify persistence first. | `& $py -m pytest -q tests/test_ide_sessions.py tests/test_ui_spec_workspaces.py` proves same-key replay creates one worktree and session, a conflicting replay refuses, two scopes are isolated, stale generations cannot settle, and reconnect after pruning has a bounded result. |
| **2. Native Coding Agent** | Add `src/agency/ide/native.py` and `tests/test_ide_native.py`. Trace `src/agency/agents/coding_domain.py`, `src/agency/forge/coding_router.py`, and `src/agency/admission/coding_store.py` to the real executor. Bind one bounded local task to the approved repository and accepted candidate. Use a deterministic model fixture for the first test. | `& $py -m pytest -q tests/test_ide_native.py tests/test_ide_sessions.py tests/test_agency_coding_agent.py tests/test_owner_pilot_coding_api.py` proves the native fixture makes the expected edit and records the actual identity, worktree or frozen artifact, outcome, and truthful stop state. Source checkout stays untouched. |
| **3. Structured OpenCode provider** | Add `src/agency/ide/acp_client.py` and `tests/test_ide_acp_client.py`. Run a host-configured `opencode acp` process with bounded stdio. Implement initialize, new session, prompt, updates, cancel, and negotiated resume. Keep provider stdio and diagnostics separate. Use a local protocol fixture. | `& $py -m pytest -q tests/test_ide_acp_client.py tests/test_acp_runtime_binding.py tests/test_ide_sessions.py` proves initialization errors, unknown messages, invalid payload bounds, permission decisions, cancellation, reconnect, and resume scope. Then use a pinned installed OpenCode on a disposable repo and record its actual version and result. |
| **4. Windows generic terminal** | Add `src/agency/ide/terminal.py` and `tests/test_ide_terminal.py`. Add a Windows-only PyWinpty dependency through `pyproject.toml` and `uv.lock` after verifying package availability. Host one owner-approved interactive CLI with resize, detach, and bounded buffers. Route terminal operations through the IDE session and authorization. | `& $py -m pytest -q tests/test_ide_terminal.py tests/test_ide_sessions.py` proves Unicode, paths with spaces, multi-line input, resize, slow viewers, terminal escape handling, read-only viewers, access revocation, and child termination on Windows. Test API restart and preserve the session record. If PyWinpty fails the target-host check, report the specific failure and run the same fixture against a pinned `herdr-core` adapter before switching the implementation. |
| **5. Mission Control workspace** | Replace the main `/ide` surface in `gui/src/routes/Ide.tsx`, add `gui/src/api/ide.ts` and only the needed components under `gui/src/components/Ide/`. Add the xterm.js dependency through the existing GUI package and lockfile. Wire the checked backend into `src/agency/prototype/e2e_app.py` with deterministic fixtures. Extend `gui/e2e/ide.spec.ts`. | `npm --prefix gui run lint`, `npm --prefix gui run build`, and `npm --prefix gui run test:e2e -- e2e/ide.spec.ts` prove session selection, native transcript, structured permission if advertised, terminal read/write permissions, stop state, file diff, same session after reload, and keyboard flow on desktop and narrow screens. |
| **6. Exact Forge verification** | Add `src/agency/ide/candidate.py` and `tests/test_ide_forge_handoff.py`. Reuse `src/agency/forge/pipeline.py`, the Forge evidence records, and existing owner Forge authority. Connect Verify with Forge to the frozen candidate in the IDE route and show the exact attempt evidence in the UI. | `& $py -m pytest -q tests/test_ide_forge_handoff.py tests/test_forge_release_binding.py tests/test_ui_spec_forge_records.py` plus IDE E2E. Prove owner sees a diff, freezes the exact revision, and receives a successful or failed gate report for those bytes. Mutation before freeze, lost worker, stale generation, replay, and cross-scope read must produce their expected outcomes. |

## 4. Release proof and handoff

- Run the affected API, Forge, and browser suites from a clean candidate. On the chosen Windows host, use a disposable repository to prove one native run, one real OpenCode session, and one generic interactive CLI. Report configured and actual executor for each. Distinguish fixture test coverage from live-provider results.
- For the owner journey, start a session, close and reopen the browser page, read the same output and worktree diff, settle or stop the worker, and verify the exact candidate through Forge. Check reconnect after API restart yields the documented live/interrupt behavior and produces no duplicate run. Confirm descendant cleanup, worktree retention, and cross-workspace denial.
- Save the commit SHA, host and provider versions, exact test commands and counts, session and worktree references, candidate digest, and Forge evidence ID. Record missing features explicitly by profile. Start the release on the private single-host owner surface. Decide on remote workers, multi-client editing, and additional provider integrations after that evidence.

> **Flash handoff** · Read this plan and the linked research. Implement Tasks 1–6 in order on a clean branch. Use one commit per task and report the SHA, exact verification, and any blocker. Keep the first release to the three profiles listed above. Use existing Agency identity, authorization, worktree, and Forge code. Treat a browser demo with fake workers as fixture evidence. Finish by distinguishing fixture results from the real Windows/provider journey.
