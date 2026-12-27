# One Agency TUI with a Forge workspace

> **Status update 2026-12-27** - T00 only per this plan's own record; the unified
> TUI modules meanwhile exist in code behind the same opt-in switch
> (`agency.ui.launcher` / `agency.tui.shell`) as the unified Mission Control shell.
> T01–T13 remain open. See the plan audit in `gaps.md` (2026-12-26).

**Implementation plan for Flash · 17 December 2026 · Proposed, no runtime changes**

## Decision and first milestone

Use one Textual application, one event loop and one navigation history. Keep Agency and Forge as separate services with separate permissions. Keep both installed console scripts. A developer starting in Forge gets a focused factory workspace immediately and can switch to Tasks or Butler without launching another process.

First demonstrate this with a disposable account and no real build. Launch directly into Forge, inspect job B while A is first in the queue, open B's evidence, return to the same attempt and scroll position, switch to Butler, then switch profiles while a slow response is pending. No other profile's text can appear. No navigation action can submit a build.

**Success criteria**

* One command opens the intended workspace. One shortcut returns to the previous context. A failed service leaves the rest of the shell usable within its existing permissions.
* Only one interactive app runs. No nested app, embedded shell command runner, second queue, independent terminal identity database or local model fallback.
* The terminal and Mission Control agree on stable task IDs, job IDs, attempt numbers, candidate revisions, checks and receipts. A shared appearance never grants shared authority.
* An incomplete API yields a useful unavailable state. No fabricated counters, completion percentages, worker names, approvals or repository data.
* Existing noninteractive command behavior, stdout, stderr, JSON formats and exit codes remain compatible. Explicit exceptions for unsafe interactive behavior are listed below.

## Paste into Flash

> Work in The-Agency. Read agents.md, the current gaps.md handoff and docs/plans/2026-12-17-unified-agency-forge-tui.md. Pick the first unfinished T task whose prerequisites are satisfied. Read its named code and the linked plan section. Write a failing test first, make the smallest change, rerun the focused tests and adjacent regressions, and record results in gaps.md. Work on one T task per session. Preserve unrelated local edits. Use temporary databases, fake credentials and offline runners only. Never invoke a real worker, send a message externally, change a production binding or release anything. Keep the new entry gated until T13. If blocked, document the exact missing capability and next independent task. Do not silently weaken a check, invent an endpoint or mark a mock as integration proof.

## What exists today

Baseline inspected on local main `16fb805` with uncommitted changes. Recheck before editing. Paths are relative to the repository root. In the task list, **UI** means `src/agency/tui/`, **CLI** means `src/agency/cli/main.py`, and test names are under `tests/`.

| Current implementation | Consequence for the migration |
|---|---|
| [Console scripts](../../pyproject.toml) install both `agency` and `forge`. [Agency CLI](../../src/agency/cli/main.py) handles bare interactive startup and `agency tui`. [Forge CLI](../../src/agency/forge/cli.py) delegates named automation commands and otherwise starts its own app. | Cover both real entry functions. Typer tests alone miss pre-parsing, TTY behavior and environment changes. |
| [BaseTUI](../../src/agency/tui/base.py) creates a Brain, stores Forge draft state, and writes strings to a markup-enabled log. [AgencyApp](../../src/agency/tui/agency_app.py) inherits ordinary chat, uses raw HTTP reads and prints instructions when given /forge. | Split rendering, command routing and authenticated clients. Remove implicit model construction from the unified entry. |
| [ForgeApp](../../src/agency/tui/forge_app.py) treats ordinary text as spec intake. A passing spec writes `.forge-spec.md` and calls the build path. Its separate /pipeline turns tests off. | Never mount this handler in the shared shell. Reuse the deterministic [spec rules](../../src/agency/tui/spec_rules.py) where safe. A local spec check cannot demonstrate approval, test execution or delivery. |
| [TUI exports](../../src/agency/tui/__init__.py) eagerly import both apps. Existing tests exercise local modes and a fake worktree build. | Preserve callable compatibility during migration. Prove importing a screen never starts an agent, initializes a model or opens a data store. |
| [Butler server](../../src/agency/butler/server.py) has message, request status and cancellation routes. [Gateway bridge](../../src/agency/gateway/bridge.py) handles scope, receipts and decisions. | A terminal profile contract and durable asynchronous admission must be demonstrated before enabling profile-based chat. A cancellation request does not prove the worker stopped. |
| [Forge API](../../src/agency/prototype/forge_api.py) and [records API](../../src/agency/prototype/forge_records_api.py) are owner-facing. Dispatch takes an empty body and operates on the queue. | Use these services behind authorized server adapters. Never map “Dispatch next” to the highlighted job. Do not send an owner credential to every endpoint. |

Coordinate with [channels 01–07B](2026-12-16-one-butler-many-channels.md), [Forge F02–F07](2026-12-16-forge-agency-integration.md), [production §§1–5](2026-12-16-production-readiness.md) and the [Mission Control interaction plan](2026-12-16-mission-control-revamp.md). Implement each shared backend capability once. Channel 07A keeps the old Forge behavior isolated while the shared shell is built. This plan replaces its interactive launcher only after parity review.

## Proposed user contract

These are target commands. They are not all installed today.

| Invocation | Result after cutover |
|---|---|
| `agency` with a TTY, `agency tui` | Dashboard, or profile selection when required |
| `agency tui chat --profile work` | Butler with the authorized work profile and a visible recipient |
| `agency tui tasks` | Tasks workspace |
| `agency tui forge`, `agency forge tui`, `forge`, `forge tui` | Same application with Forge selected |
| `agency tui forge --job ID --attempt N` | Verify access, load exactly that job and attempt. Unknown or denied IDs never silently select the first row. |
| `agency forge …` and `forge …` automation commands | Existing handlers, including jobs, status, approvals, verify, dispatch and MCP. No TUI import needed for automation. |

Preserve help and version behavior. Add `dashboard, chat, agents, tasks, forge, memory, skills, evidence, lattice, settings` as validated start destinations. Require a job for an attempt. Reject stray options and incompatible combinations with usage and exit 2. In pipes, keep the existing bare Agency behavior and never start an interactive loop. Explicit TUI requests without a usable terminal explain the scriptable alternative. Do not let a misspelled automation command become chat.

**Compatibility choices to review at T00.** Treat `--server-url/-u` as the existing administration setting. Resolve `BUTLER_SERVER_URL` separately, defaulting to loopback port 8001. Never forward credentials across origins. Require authenticated secure remote transport. The legacy `--repo/-r` path cannot authorize server filesystem access. Offer a verified repository selector when supported and otherwise explain the migration. Reject `--model/-m`, `--yolo`, `-yolo`, `/model` and `/yolo` in unified interactive mode before either launcher mutates the environment. Ignore inherited bypass flags. Do not silently change automation semantics.

## Layout and controls

Illustrative terminal view with fixture data only.

```text
Agency   /   Operations   /   Work                Butler online    Forge online
 Dashboard | Job queue                        | F-218  Attempt 2   Review
 Butler    | Filter  All                      | Rate correction
 Agents    | F-217  Receipt export   Queued   | Intake   accepted
 Tasks     | F-218  Rate correction  Review   | Build    candidate  8947c2a
>Forge     | F-219  Retry policy     Blocked  | Checks   18 passed, 1 not run
 Memory    |                                  | Review   awaiting decision
 Skills    |                                  | Delivery no receipt
 Evidence  |                                  | [Open evidence] [Attempts]
 Lattice   |                                  |
 Settings  | Last refresh 14:32 EAT           | Read only
 F1 Help    F2 Go to    F3 Butler    F4 Forge    Enter Open    Esc Back
```

* At 120×32 or larger use rail, list and inspector. At 80×24 use a compact header, list and a separate detail screen. At 60×18 or smaller retain a single scrollable surface with visible scope, Back and Help. Never hide a warning, crop a confirmation target or require a mouse.
* Preserve F1 Help, Ctrl+L local clear and Ctrl+C quit. F2 opens workspace selection. F3 opens Butler. F4 opens Forge. Tab and Shift+Tab move focus. Arrows select. Enter opens a row or activates an explicitly focused control. Escape closes the topmost overlay, then returns to the prior location. Warn on unsaved edits. Quitting leaves server work intact.
* Only the focused Butler composer sends chat. Forge draft fields accept literal text and Enter inserts a newline. Other workspaces use explicit search or command mode. Never treat a pasted paragraph as a series of commands. Use a single command registry for keyboard actions, slash aliases, help text and capability requirements.
* Support `/help`, `/status`, `/status REF`, `/cancel REF`, `/profiles`, `/use work`, `/dashboard`, `/chat`, `/tasks`, `/agents`, `/forge [JOB]`, `/memory QUERY`, `/skills`, `/evidence`, `/lattice`, `/settings`, `/clear`, `/quit`. Keep /h and /exit. /memory without a query opens search and never submits the current hardcoded “test” query.
* In Forge, /spec opens a draft, /tools opens authorized metadata, /inspect opens recorded inspection, /pipeline opens recorded checks. Label the changed meaning in migration help. Preserve a deliberate separate route to approved local developer tooling where required. No automatic inspect, command execution or file writes.
* Show focused controls with a marker and text, support monochrome and ASCII fallbacks, wrap long names and expose full IDs on demand. Keep logs bounded and literal. Pin auto-scroll only while already at the end. Show a new-event count while the reader is scrolled up.

## Implementation boundaries

Use the existing Textual stack. Start with a small number of files and split only when a screen needs its own state.

```text
agency CLI / forge CLI
        -> UI/launcher.py       parse and validate one launch request
        -> UI/agency_app.py     one AgencyApp, focus, navigation and lifetime
           UI/base.py           presentation and shared key bindings
           UI/session.py        verified scope, generation and pending references
           UI/screens/          dashboard, chat, tasks, forge and record readers
           UI/butler_client.py  authenticated profile, request, status and cancel
           UI/forge_client.py   typed client for scoped Forge projections
        -> authenticated Butler boundary
           -> existing dispatcher, Forge admission, job ledger and evidence services
```

The server owns identity, repository mapping, authorization, request deduplication, work, approval and delivery. The client holds the active view, local draft and references. Keep credentials out of arguments, history, exception text, screenshots and plain configuration. Use existing protected credentials or show signed out. A selected profile is a handle, never proof of identity. Do not give the terminal adapter credentials or direct access to production SQLite files.

**Connection lifecycle.** Use bounded background Textual workers and a reusable async transport per authorized service. Cancel superseded reads, close clients on quit and use bounded backoff for repeatable reads. A write timeout becomes uncertain. Look up the existing receipt before retrying, preserve the original immutable payload and request key, and never automatically retry queue dispatch. When switching profiles clear private views, suggestions, drafts, clipboard previews and notifications. Tag each request with a generation. Compare it on result, error and completion callbacks, even after A → B → A. Cancel view subscriptions without cancelling submitted work. Reauthorize before any resumed read.

**Use existing contracts first.** The following names describe server behavior, not permission to expose internal routes.

| Need | Integration and proof |
|---|---|
| Terminal profile and request | Implement or reuse channel 07A's proposed `GET /v1/tui/profiles` and `POST /v1/tui/requests`. Accept a permitted profile handle, random client request ID and text. Bind the remaining identity server-side. Return an immediate durable reference and later fetch the same result. |
| Lifecycle | Reuse scoped `GET /v1/requests/{id}` and `POST /v1/requests/{id}/cancel` if they validate the terminal binding. Otherwise add thin scoped routes sharing the same ledger. Keep queued, working, requested cancellation, terminal cancellation, failed and uncertain distinct. |
| Forge reads | Reuse service semantics behind `/api/pilot/forge/status`, `/jobs`, `/jobs/{id}`, `/jobs/{id}/attempts/{n}`, `/jobs/{id}/approval`, `/jobs/{id}/delivery` and `/evidence/{id}`. Require the exact job association. Add only missing authorized projections. Label recent windows and unavailable projections. |
| Forge writes | Reuse the existing strict job input, server-derived contract and owner approval checks. A submitted job returns its own ID. Queue dispatch is a separate authorized operation. Approval, integration and release remain distinct. |
| Other records | Use authenticated, scoped task, agent, memory, skills, evidence and governance readers. Disable unsupported reads with a reason. Do not reuse the current unscoped raw GET helper for profile data. |

## Execution order

T00 → T01 → T02 → T03 produces a safe navigable prototype. T04–T05 connect Butler. T06–T07 deliver the first read-only pilot. T08–T10 add governed Forge work. T11–T13 verify, cut over and retire duplicate code. A blocked server dependency permits offline view work only. Report it as blocked until the real contract passes.

### T00 · Freeze compatibility and decide migration exceptions

Read both entry points, UI exports, `test_tui.py`, `test_forge_tui_build.py` and `test_forge_orchestration_cli.py`. Create `tests/test_tui_entrypoints.py`. Intercept launcher functions and use fake TTYs. Capture current bare, help, automation, flag and unknown-command behavior. Inventory every delegated command from the real Forge CLI allowlist, including MCP. Record the existing behavior and target behavior in one table. Keep old behavior tests in the legacy suite until the switch.

**Pass** — entry tests exercise both actual main functions and Typer dispatch, including pipes, without starting Textual, creating files or invoking real services. Record explicit breaking changes for interactive auto-build and bypass options.

**Recorded 17 December 2026 (T00).** Existing behavior is frozen by `tests/test_tui_entrypoints.py` (55 cases). Class: **Preserved** = unchanged contract; **Replaced** = same entry, new unified shell; **Breaking** = interactive behavior deliberately removed; **New** = entry does not exist today.

| Entry | Existing behavior (frozen) | Target behavior | Class |
|---|---|---|---|
| `agency` (TTY) | Opens legacy AgencyApp chat | Dashboard, or profile selection when required | Replaced |
| `agency` (pipe) | Typer help, exit 2 | Same — no interactive loop in pipes | Preserved |
| `agency --help` | Typer help, exit 0 | Same | Preserved |
| `agency tui` | Opens AgencyApp (TTY not required) | Dashboard | Replaced |
| `agency tui -u/--server-url` | Forwarded to AgencyApp | Administration setting; `BUTLER_SERVER_URL` resolved separately (loopback 8001); no credential forwarding across origins | Preserved, narrowed meaning |
| `agency tui -m/--model` | Forwarded to Brain | Rejected in unified interactive mode | Breaking |
| `agency tui -yolo/--yolo` | `main()` strips the flag, sets `AGENCY_YOLO=1`, launcher still gets `yolo=False` | Rejected before environment mutation; inherited bypass flags ignored | Breaking |
| TUI `/model`, `/yolo` | Mutate Brain / PermissionPolicy at runtime | Rejected in unified interactive mode | Breaking |
| `agency bogus` | Usage error, exit 2 | Same — a misspelled command never becomes chat | Preserved |
| `forge` (TTY or pipe) | Opens ForgeApp | Same application with Forge selected | Replaced |
| `forge` ordinary text | Spec intake auto-builds when the spec passes | Draft → review → submit; no auto-build | Breaking |
| `forge --help/-h/help` | Static help text, no TUI | Accurate help preserved | Preserved |
| `forge <allowlisted command>` (36 names, including `mcp`) | Delegates to `agency forge ...` Typer | Same handlers; no TUI import for automation | Preserved |
| `forge --model/-m` | Forwarded to ForgeApp | Rejected in unified interactive mode | Breaking |
| `forge --repo/-r` | Forwarded repo path to ForgeApp | Cannot authorize server filesystem access; verified selector or migration message | Breaking |
| `forge -yolo/--yolo` | Sets `AGENCY_YOLO=1`, TUI `yolo=True` | Rejected; inherited bypass flags ignored | Breaking |
| `forge <unknown>` | Falls into ForgeApp chat | Error — never chat | Breaking |
| `forge --repo r status` | Flag before command → TUI | Interactive intent parsed before legacy flag stripping; `status` stays automation | Breaking |
| `forge tui` | Not allowlisted → ForgeApp | Same application with Forge selected | Replaced |
| `agency forge tui` | Typer: no such command, exit 2 | Same application with Forge selected | New |
| Forge UI `/spec` | Intake and auto-build | Draft only | Breaking |
| Forge UI `/pipeline` | Runs the pipeline with tests off | Recorded checks view; changed meaning labeled in migration help | Changed |
| Console scripts | `agency` and `forge` both installed | Both kept | Preserved |
| `agency.tui` exports | Eager imports of both apps and helpers | Callable compatibility kept during migration; import starts no agent, model or store | Preserved |

### T01 · One launch request, multiple entry points

Depends on T00. Add UI/launcher.py, adapt CLI and `src/agency/forge/cli.py`, and cover the target command table in `test_tui_entrypoints.py`. Use a single temporary rollout switch, proposed `AGENCY_UNIFIED_TUI=1`, default off before T13. Parse interactive intent before legacy flag stripping or environment mutation. Treat invalid values as a configuration error. Never store secrets in a launch request. Route direct Forge entry to the same launcher. Preserve existing help text compatibility where accurate.

**Pass** — with the switch on, all supported interactive forms create the same application once with expected initial workspace, validated profile and optional job target. With the switch off the legacy path stays covered. Exercise help, malformed IDs, invalid attempts, non-TTY, environment leakage and every forwarded command. Never use the switch as an authorization decision.

### T02 · Extract the shell and safe rendering

Depends on T01. Update UI/base.py, agency_app.py and __init__.py. Isolate legacy Brain and policy initialization in the legacy path. Keep existing build helpers independently testable. Add a workspace registry, explicit navigation stack and shared status area. Use Textual screens or widgets, never mount a second App. Implement Dashboard, Butler and Forge placeholders with honest disconnected states, then key routing and contextual help. Render external text as literal text, stripping terminal control sequences while retaining ordinary Unicode and newlines.

**Pass** — `test_tui_shell.py` uses Textual `run_test()` at 120×32, 80×24 and 60×18. Exercise F1–F4, Tab, Shift+Tab, Escape, input focus, resize, back navigation and shutdown. Inject markup, long paths and multiline paste. Patch Brain construction, pipeline and local runner calls to fail on use. No hidden model initialization, file writes or duplicate composers.

### T03 · Session state and profile switching

Depends on T02. Implement UI/session.py with a fake client, then reconcile with channels 01–03 and 07B. Model signed out, connecting, ready, degraded and expired. Resolve an authorized profile before any private read. Keep service health separate from authorization. Restore selection within a permitted scope only. On lock discard local history containing sensitive text. Rate-limit notifications, show only matching-scope references and never leak background result previews across profiles.

**Pass** — `test_channel_tui_switch.py` covers two owners, two processes, a delayed A → B → A response, failed refresh, revoke during a request, reconnect, /clear and quit. Prove old callbacks cannot modify the new screen. Real profile checks require the verified server integration in T04.

### T04 · Connect Butler without a direct model path

Depends on T03 and verified channel identity and durable intake from 01–05. Implement UI/butler_client.py and the minimum server integration from 07A. Review `src/agency/butler/server.py` and `src/agency/gateway/{bridge,contract}.py`. Reuse existing authorization, task dispatcher and ledger. A profile must resolve to one principal, installation, workspace and reply destination. If missing, keep the screen signed out. Do not route ordinary messages to the old Brain or send them to an unscoped API.

**Pass** — `test_channel_tui.py` proves one admitted request, immediate visible reference, one execution and an attributed response. Test missing auth, forged profile, changed-body replay conflict, network timeout, unavailable Butler and zero local LLM calls. Run an in-process HTTP integration with real handlers and fake workers. A mocked transport alone only qualifies the client.

### T05 · Chat, resume and cancellation

Depends on T04. Build the Butler view with one composer, history, recipient, task status and references. Run network requests in background workers. Keep the prompt responsive during slow work. Implement /status REF, /cancel REF and a scoped recent-requests view for restart recovery. A confirmation shows the precise target. If the server acknowledges intent, say “Stop requested” until a final state arrives. Never cancel work merely because the user changes panels.

**Pass** — `test_tui_receipts.py` uses delayed and duplicate events, connection loss after admission, restart, two outstanding requests, a late terminal result, permission loss and a repeated cancel. Assert one durable task per request, ordered deduplicated events and matching attribution. Reopen the same task in Mission Control using test data.

### T06 · Dashboard, Tasks and Agents

Depends on T03 for layout and T04 for activation. Use scoped clients and narrow views. Dashboard prioritizes uncertain outcomes, decisions, blockers and recent work. Show one primary action, its exact resource and freshness. Display scope and partial coverage beside counts. Tasks separates editable plans from execution status and filters by ID, state and assignee. Agents separates registration, availability and actual execution. Open the correct thread, task or job by stable ID, never by title.

**Pass** — `test_tui_workspaces.py` seeds duplicate titles, missing sources, limited windows, unauthorized links and two owners. Compare displayed values with server responses. Verify refresh, filter, reset and Back. No navigation or refresh mutates server state.

### T07 · Forge queue, factory stages and evidence

Depends on T02–T04. Verify F02 job correlation and F03 deployment configuration before treating cross-surface results as authoritative. Create UI/forge_client.py and UI/screens/forge.py. Obtain authorized reads through the Butler boundary or leave the view unavailable. Show queue, needs attention, review, history and job lookup. Keep stage, attempt, candidate, worker, timestamps, check results and evidence together. Derive each field from the selected job's records. Display “Not run”, “Unknown” and “Unavailable” separately. Provide paged event history, bounded logs, repository map or diff only where the service exposes them. Keep worker status and capacity unknown when absent.

**Pass** — `test_tui_forge_read.py` exercises direct entry, stale response after selection change, two concurrent jobs completing in reverse order, retries on another candidate, revoked evidence, partial history, approval unavailable and missing delivery. Project the same fixture through the web API and the terminal. No release badge from PASS alone. No writes. Run the first milestone demonstration before T08.

### T08 · Draft and validate a work order

Depends on T07. Build UI/screens/forge_draft.py around the pure parts of UI/spec_rules.py. Validate title, goal, scope, acceptance, tests and non-goals. Show missing fields with focus navigation. Never inspect an arbitrary local checkout to infer authorized repository identity. Separate local planning notes from fields the server accepts. A complete spec opens a review preview and nothing else. Any edit invalidates prior review. Discard drafts on scope change after a warning. Keep export optional and explicit with destination and overwrite checks.

**Pass** — `test_tui_forge_draft.py` exercises incomplete, corrected, replaced and pasted specs. Verify no file changes, model calls, runner calls, queue inserts or network writes on validation, preview or Escape. Preserve legacy fake build tests under the legacy entry only.

### T09 · Submit once, then track the exact job

Depends on T08, F02–F05 and the authorized admission contract. Display server-selected project, effective scope, criteria, test paths and consequences. Submission requires an explicit confirmation defaulting to Cancel. Keep code authorization separate and off by default. Pass only accepted fields of `ForgeJobRequest`. Do not send local paths, arbitrary commands, owner identities or invented contract hashes. If permission or mapping is unavailable, retain the draft and explain the missing prerequisite.

Bind one immutable payload to one request ID. Disable repeated submission while pending. Resolve an ambiguous response through the existing ledger, then replay the same key only where supported. A changed payload requires new review. Link the returned job ID to the task and navigate to that job. No dispatch or publication.

**Pass** — `test_tui_forge_submit.py` asserts cancel has zero writes, rapid double Enter produces one job, a dropped response and restart recover the same ID, changed payload conflicts, forbidden code scope stays denied, and queued job A cannot supply B's receipt. Run Forge atomicity, correlation and owner API tests together.

### T10 · Dispatch, verification and decisions

Depends on T09 and F06–F07. Enable dispatch only where authorization and deployment configuration permit. Label queue-wide dispatch explicitly. Offer job-specific actions only with verified backend support. A lost dispatch reply requires reconciliation before any further action. Show checks by attempt, precise candidate and approval binding. Keep draft acceptance, code authority, job approval, merge and release distinct. Initially use a read-only approval view with a reference to the existing authorized decision surface. No terminal shipping in the first release.

**Pass** — `test_tui_forge_decisions.py` verifies no implicit write, default Cancel, wrong owner, expired authority, changed candidate, stale evidence, uncertain dispatch and missing receipt. A review cannot transfer to a new attempt. Opening an approval never calls approve or ship. Use disposable fixtures only.

### T11 · Memory, Skills, Evidence, Lattice and Settings

Depends on T04. Implement one reader per session, sharing list, detail, search and unavailable states. Memory shows authorized records and revisions. Skills shows version, provenance and lifecycle without implying execution permission. Evidence shows source, verification kind and linked job. Lattice shows proposal, quorum, expiry and recorded ruling without collecting signing keys. Settings shows profile, connection, redacted configuration and explicit lock. Start read-only and defer unrelated editors.

**Pass** — `test_tui_records.py` verifies each populated state against known fixture fields, successful empty, unavailable, denied, pagination and cross-profile isolation. No raw credential, private record from another profile or misleading zero count.

### T12 · End-to-end acceptance and packaging

Depends on T05–T11. Add `test_tui_journeys.py`. Use the real app, temporary service stores, local echo responses and a disposable fake worker. Run the following journeys through both entry scripts.

| Journey | Required evidence |
|---|---|
| Bare launch → Dashboard → Butler → Tasks | One reference, authorized result, matching task and no duplicate send |
| Direct Forge → draft → review → submit → inspect | No auto-build, one queued ID, no implicit dispatch or approval |
| Forge attempt → evidence → Back → another attempt | Matching job and candidate, restored focus, no stale check |
| Slow work → profile switch → reconnect → restart | No old preview or data, authorized resume without a second job |
| Missing Butler, missing Forge, insufficient scope | Honest per-service error, safe retry, no credential reuse or fallback |
| Piped automation and MCP | Existing exit status and machine-readable output, zero terminal control output |

Smoke-test installed scripts on Windows Terminal and a supported POSIX terminal. Test resize, Ctrl+C, redirected streams, non-ASCII paths, monochrome, slow reads, repeated navigation and shutdown. Verify no orphan clients, tasks or fixture processes. Check that the installed package contains the new modules. Record any platform not actually tested.

### T13 · Cutover and rollback

Require passing T12, owner review of breaking changes and the production release gates. Update README, CLI help, examples, UI exports, installation docs, channel handoff and gaps.md together. Start with a private opt-in build. After acceptance, make the unified launcher the default for every supported interactive entry. Keep `run_forge_tui` as a thin forwarding wrapper for a published compatibility period. Inventory external `ForgeApp` imports before removal. Move supported build helpers out of the UI package only after import and test migration. Remove the duplicate interactive loop and temporary switch once the rollout is accepted.

Stop rollout on wrong identity, mismatched evidence, duplicate work, broken automation, lost drafts without warning or stalled terminal input. Before cutover disable the preview switch. After cutover restore the last approved package and configuration, keep server ledgers intact, reconcile pending references and retest. Never silently fall back to the previous auto-build path after an authentication or transport failure. If the prior interactive path is unsafe, disable it and retain only authorized scriptable operations.

## Verification and handoff

**Observed baseline, 17 December 2026.** The existing two TUI files passed 17 tests. The broader nine-file run passed 123 tests including those 17, with three dependency deprecation warnings. This establishes the starting behavior only. No proposed unified command, new screen, live service or release has been verified.

Use a fresh PowerShell session in the repository. The installed virtual environment contains Textual 8.2.8. Check the declared dependency range before relying on newer APIs. Use unique paths because pytest clears its base directory.

```powershell
$py = '.\.venv\Scripts\python.exe'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:LOCALAPPDATA = & $py -c 'import tempfile; print(tempfile.mkdtemp())'
if ($LASTEXITCODE -ne 0) { throw 'Could not isolate test data' }
$baseline = @(
  'tui','forge_tui_build','forge_orchestration_cli','butler_gateway_http',
  'gateway_bridge','gateway_longtask','owner_pilot_forge_api',
  'gateway_forge_atomicity','agency_forge_correlation'
)
$files = @($baseline | ForEach-Object { "tests/test_$_.py" })
$files += @(Get-ChildItem tests -File | Where-Object {
  $_.Name -like 'test_tui_*.py' -or $_.Name -like 'test_channel_tui*.py'
} | Select-Object -ExpandProperty FullName)
$base = Join-Path $env:LOCALAPPDATA ([guid]::NewGuid().ToString())
& $py -m pytest -q -p no:cacheprovider --basetemp=$base --tb=short -rs @files
if ($LASTEXITCODE -ne 0) { throw 'TUI regression failed' }
& .\.venv\Scripts\ruff.exe check --no-cache src/ tests/
if ($LASTEXITCODE -ne 0) { throw 'Lint failed' }
& .\.venv\Scripts\ruff.exe format --check --no-cache src/ tests/
if ($LASTEXITCODE -ne 0) { throw 'Format failed' }
& $py -m mypy --cache-dir=$env:LOCALAPPDATA/mypy src/
if ($LASTEXITCODE -ne 0) { throw 'Type check failed' }
git diff --check
if ($LASTEXITCODE -ne 0) { throw 'Whitespace check failed' }
```

Confirm the new test file for the current task exists and was collected. Run affected service and CLI tests outside this list as needed. Before promotion repeat the full production matrix on the candidate. Do not count skipped checks, mock-only behavior or pre-existing baseline passes as evidence for a new feature.

Append one progress entry per task to [gaps.md](../../gaps.md) with task ID, revision and local changes, failing case before the change, implementation paths, exact commands, passed/failed/skipped counts, fixture or real integration, remaining limitations and next ID. Keep earlier entries. Start with **T00**.
