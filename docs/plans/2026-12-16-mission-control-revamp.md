# The Agency · Mission Control redesign for Flash

**Decision on 16 December 2026** — Redesign the first screen around the next useful decision. Keep the existing routes, permissions and receipts. A person should be able to answer “What needs me?”, open the right record, understand the evidence, and return without losing their place.

[Explore 11 screen studies](2026-12-16-mission-control-revamp.html) · [Browser findings](mission-control-revamp-baseline/results.md) · [Current dashboard](mission-control-revamp-baseline/dashboard1440.png) · [Current Threads](mission-control-revamp-baseline/threads390.png) · [Current Tasks](mission-control-revamp-baseline/tasks1440.png) · [Current Forge](mission-control-revamp-baseline/forge1440.png)

The HTML is a local, navigable design study. Its sample IDs, landscape, data, repository mode and simplified navigation are illustrative. Never import its data into the product. Follow the layout and interaction priorities below. Treat “100×” as ambition. Measure changes against the same seeded journeys.

## Paste into Flash

> Work in The-Agency. Read agents.md, the newest gaps.md handoff, this plan's common rules and the first unfinished R task. Check the linked source and run its nearest existing test first. Deliver one R task per session. Write a failing behavioral test, make the smallest implementation, verify desktop and phone with real disposable fixtures, then record paths, commands, counts, screenshots, unresolved evidence and next ID in gaps.md. Preserve unrelated local changes. If an API is missing, document the contract gap, ship only the honest available state and continue independent work. Do not loosen assertions, invent live records, grant access, run real jobs, publish, or change the default entry before R18. Leave a reproducible failing case when blocked.

Use the existing [unification plan](2026-12-16-unified-mission-control.md) for U01–U14 acceptance details, [backend map](mission-control-audit-2026-12-16/api.md) for discovery, and [production runbook](2026-12-16-flash-production.md) for release gates. This document defines visual direction and execution order. Recheck the current checkout before applying historical findings. The current app has a single route registry in `gui/src/lib/surfaces.ts`, a disabled `WORKSPACE_SHELL`, and working pieces of U01–U04. Extend those pieces. Keep React, TypeScript, React Router, Zustand and TanStack Query.

## What good looks like

| Journey | Target for the redesign |
|---|---|
| Returning owner | On an unlocked Dashboard the highest priority item and action are visible at 1366×768 and 390×844. One activation reaches its exact detail. |
| First session | One unlock, then one obvious action to start a conversation. A second credential is requested only when its separate authority is needed. |
| Resume work | In two activations or fewer, reopen a recent thread with its latest message and one composer. Back restores search, scroll, focus and draft within the same scope. |
| Diagnose a build | From a failed job reach the failing check and matching evidence in at most two activations. No unrelated report can appear. |
| Move planned work | One drag or a keyboard/touch Move menu. Both write the same versioned change. No drag required. |
| Trust | No green success for unavailable, stale, skipped, uncertain or unverified data. No private frame after a scope change. No duplicate writes on retry. |

Measure with five representative users when available. Record first action, completion without help, elapsed time and misclicks on identical tasks before and after. Aim for at least four of five unaided completions per routine journey and zero wrong approvals. Record usability as unverified until observed.

## Design decisions and research

* [Microsoft dashboard design](https://learn.microsoft.com/en-us/power-bi/create-reports/service-dashboards-design-tips) guides the hierarchy. Reserve the best space for one decision. Put system diagnostics behind a status link.
* [T3 Code threads](https://github.com/pingdotgg/t3code/blob/main/docs/user/thread-sidebar.md) and [diff review](https://github.com/pingdotgg/t3code/blob/main/docs/user/README.md) inform Coding. Follow one agent assignment through its changes. Keep concurrent checkouts visibly distinct.
* [VS Code workbench](https://code.visualstudio.com/docs/editing/getting-started/userinterface) informs IDE. Give the file most of the screen, with a collapsible explorer and bottom panel.
* [Jira columns](https://support.atlassian.com/jira-software-cloud/docs/configure-columns/) inform Tasks. Map a column to a real workflow state. [GitLab pipeline graphs](https://docs.gitlab.com/ci/pipelines/) inform Forge. Show actual attempts and only proven dependencies.
* [ChatGPT mobile history](https://help.openai.com/en/articles/20001723-using-the-new-experience-in-the-chatgpt-mobile-app), [conversation management](https://help.openai.com/en/articles/8809935-deleting-and-archiving-chats-in-chatgpt) and [Dots](https://help.openai.com/en/articles/6825453-chatgpt-release-notes) inform Threads. Keep conversation primary, show who is working and hide occasional actions in a named menu. Use an original Agency identity.
* Apply [WCAG 2.2 AA](https://www.w3.org/TR/WCAG22/) throughout, especially visible labels in accessible names, unobscured focus, target size and non-drag alternatives.

## Common rules for every task

**Visual language.** Keep dark slate, Inter for reading and JetBrains Mono for code and identifiers. Use the existing tokens in `gui/src/index.css`. Proposed foundations are canvas `#101722`, surface `#182333`, raised `#223247`, text `#EEF3FB`, secondary `#AEBFD2`, action `#89EADF` on `#092A33` and attention `#FFCF87`. Test actual state pairs. Use 15–16 px body, 14 px metadata, 20 px section headings, 32–40 px hero. Use 4/8/12/16/24/32 spacing. Remove repeated page headings, tiny uppercase prose, wallpaper grids and redundant warning paragraphs. Use space and dividers for grouping. Keep safety consequences next to the action. One dominant action per work area.

**Shell.** Desktop ≥1200 px uses a 216 px collapsible rail, a 56 px contextual header, flexible work area and optional 360 px inspector. At 768–1199 use a compact rail and overlay inspector. Below 768 use one pane at a time, explicit Back and a bottom-safe composer. Switch at content limits when zoomed. Group Dashboard, Threads, Tasks, Calendar and Agents under Work. Group Coding, IDE and Forge under Build. Group Memory, Skills and Inventory under Knowledge. Group Evidence, Lattice, Observability and Settings under Operations. Preserve existing URLs and test IDs. Keep one Butler entry. Hide the floating launcher while its composer is present. Search can offer routes and authorized loaded results, with the scope stated.

**Data contract.** Give every list a named source, scope, total or window, loaded time, stable ID and discoverable refresh. Use source timestamps when supplied and label client fetch time separately. Successful empty, loading, signed out, denied, unavailable, partial, stale and error are different states. Never count an absent source as zero. Show stale content only within the same authorized session. Reject wrong job, attempt, thread or workspace before rendering. Omit private content from URLs, screenshots, logs and analytics. All writes require visible progress, duplicate prevention, server confirmation and durable readback. Preserve request IDs on ambiguous retry. Recheck permissions on the server. Never restore private state after sign-out.

**Button proof.** R00 creates a living table at `gui/e2e/control-contracts.md`. Use one row per distinct action and state. Columns are route, accessible name and role, fixture, enabled rule, request or local transition, expected result, reload proof, denied/error case, keyboard and phone result, test file and remaining gap. Include menus, icons, links, pagination, filters, disabled states, keyboard shortcuts and drawers. Match controls by role and accessible name. For repeated rows test first, middle and last with different IDs. For read-only views assert no mutation. Never click every control blindly. For irreversible actions use a disposable fixture and test cancellation first.

## Flash work queue

Paths below are relative to `gui/src` unless prefixed by `gui/`, `src/agency/` or `tests/`. All new spec names go in `gui/e2e`. A screen is complete only after its control table and its negative cases pass.

### R00 · Establish a reliable baseline

Read the linked browser findings. Create the control table and a disposable fixture catalogue with empty, populated, restricted, expired, offline and slow cases. Seed named records with known IDs and different titles, two owners, two workspaces and two similar jobs. Keep the original baseline. Reproduce each failed browser case in isolation on a fresh port, then repeat in suite order. Inspect the trace, actual response, selected ID and accessibility tree before assigning cause. Fix test setup only when evidence shows it is wrong. Treat skipped tests as explicit coverage gaps.

### R01 · Repair broken journeys before restyling

Use `routes/Calendar.tsx`, `routes/Dashboard.tsx`, `routes/Threads.tsx`, `components/Butler/` and the failing specs. Fix Calendar visible label and accessible name mismatches. In the account test prove the marker is present under its original scope before switching. A missing precondition cannot prove isolation. In the continuity test capture the admitted task and thread IDs, compare the messages API to the selected transcript and open the task by ID. Verify one durable turn after reload and reauthentication. Follow the linked findings for any other failures. Each distinct failure can take one session. Keep timeouts and accessibility rules intact.

### R02 · One unlock and safe scope switching (U05)

Work in `stores/auth.ts`, `api/client.ts`, `components/Butler/queries.ts`, `routes/Settings.tsx` and `routes/Locked.tsx`. Use a dedicated unlock view and return to the requested route on verified capabilities. Never equate an owner token with a workspace session or governance grant. On lock or switch, cancel old queries, invalidate private caches, reset selections, previews and drafts, ignore late writes and report any unresolved server logout. Add `unified-access.spec.ts`. Race a slow GET and a mutation against lock and switching. Assert no old content ever renders, including browser Back.

### R03 · Navigation and work area (remaining U04)

Use `App.tsx`, `lib/surfaces.ts`, `components/Sidebar.tsx`, `components/workspace/WorkspaceShell.tsx`, `components/Butler/ButlerHost.tsx` and `components/ui.tsx`. Implement the common shell behind the existing switch. Add a typed selection and shared inspector with focus restoration. Deep links must open a specific authorized record or explain why it cannot open. Verify all 15 routes, old query strings, Back, Forward, refresh, 200% zoom, Escape and focus return in `unified-navigation.spec.ts` and `shell.spec.ts`. No second main landmark, navigation registry or composer.

### R04 · Dashboard as hero

Start with `routes/Dashboard.tsx`, `api/observe.ts`, `api/pilot.ts` and `api/planning.ts`. Build the priority function separately from JSX. Derive the hero from existing attention records, using the real capability for each action.

| Available state, in priority order | Hero and primary action |
|---|---|
| Locked | “Unlock your workspace” and the existing verified unlock flow |
| Uncertain outcome or failed delivery | Actual record title and “Check outcome”. Never encourage resubmission. |
| Decision awaiting an authorized reviewer | Candidate name, attempt, reported checks and “Review candidate”. Open exact detail without approving. |
| Blocked or failed work | Plain-language reason and “Inspect failure” |
| Work in progress | Latest active title, agent and last observed event with “Follow work” |
| Recent conversation | Title and “Continue conversation” |
| All required sources loaded and empty | “What should the Agency work on?” and “Start a conversation” |
| No usable source | “Couldn’t load your workspace” with Retry and source details |

Deduplicate only identical source and ID. Tie-break by latest valid timestamp and stable ID. Never use a bounded window as a global total. Show any source failure alongside the hero. Replace the empty four-panel wall with **Continue working** and **What changed**. Show up to three meaningful rows each and collapse empty groups. Move runtime, environment and freshness into the header. The optional line illustration in the study is decorative, hidden from assistive technology and removed on phones. Never imply measured activity with a decorative graph.

Add `dashboard-hero.spec.ts`. Seed all priority states, equal timestamps, duplicate records, missing time, one unavailable source and 51 tasks. Check the chosen CTA and exact destination. Include capabilities in manual refresh or explicitly explain cached scope. A dashboard finding currently links to the generic evidence page. Add a validated finding selection or label it “Browse evidence” until exact selection exists. Validate readiness with the browser Back action and an expired token.

### R05 · Threads as the conversation home (U06)

Use `routes/Threads.tsx`, `components/Butler/{ThreadDirectory,ConversationView,Transcript,Composer,ButlerHost}.tsx`, `api/conversation.ts`. Make a 280–320 px searchable directory and a centered 68–76 character conversation. One New conversation action. Put infrequent filters and channel diagnostics in disclosures. Always show active recipient, privacy and any destination warning before send. On mobile open the conversation full width, Back to the filtered directory. Show one small identity mark per author and a labelled work indicator when the server reports activity. Keep user authorship distinct from the executor. Render typed receipts with expandable details.

Use a keyboard-accessible ⋯ menu named for the thread. Only offer supported actions, such as copy link or view linked work. Require backend support and confirmation before destructive actions. Keep return-to-latest, stable scroll on older pages, Enter vs Shift+Enter, IME composition, retry and draft recovery. Verify 100 messages, delayed reply, denied turn, group attribution, channel destination, calculator and one composer in `butler.spec.ts`, `channels.spec.ts`, `collaboration.spec.ts` and `unified-core.spec.ts`. Keep both product entries until Pilot parity is proven.

### R06 · Tasks as a Jira-inspired board

Use `routes/Tasks.tsx`, `api/planning.ts`, `api/intake.ts`, `api/pilot.ts` and `operate.spec.ts`. Make Execution, Planning and Incoming distinct data scopes. Board/List is a separate presentation toggle. Bring back the last authorized choice. Show one search and a filter drawer with applied chips. Preserve `?scope=planning&task=…`. Keep filters when the inspector closes.

Map planning to Backlog, Ready, In progress and Done. Cards show a human title, priority, planned agent, due date with timezone context and linked source. Drag only planning items when allowed. Use the same mutation for Move to and drag, sending the last observed `version`. On conflict restore the server position, explain what changed and preserve edits for review. Execution states come from the worker. Never drag an execution to Completed. Distinguish Stop requested from Stopped. Incoming retains its own authorized decisions. On phones use a status selector and list with counts and an explicit Move action.

Add `tasks-board.spec.ts`. Create two similarly titled items and move only the second, reload, simulate a second editor changing it, verify no overwrite, then check search by ID, zero results, clear filters and Back. Compare count to the filtered loaded window and test limited results. Verify a planning edit never dispatches a job.

### R07 · Forge as the software factory

Use `routes/Forge.tsx`, `api/forgeRecords.ts`, `api/pilot.ts` and the existing Repository Map. Replace the static arrow legend with a selectable line of stations. Keep the queue visible below and open the work order form only on request. Preserve deep links, attempts, repository view and keyboard graph controls. At 390 px, render a vertical ordered timeline with the same labels and selections. A text/list view is always available.

| Station | What earns its displayed state |
|---|---|
| Intake | Accepted work order and scope. Draft stays draft. |
| Queue | Actual job ID and recorded queue state. Label Dispatch next as queue-wide. Never promise it selects the inspected row. |
| Build | Attempt number, worker if supplied, candidate SHA and recorded events. No invented percentages. |
| Verify | Matching candidate checks with pass, fail, explicitly not run and unknown shown separately. |
| Review | Exact approval record with actor and scope. Show unavailable if the projection is absent. |
| Delivery | Matching destination and delivery receipt. Approval or a passing check alone never lights this station. |

Use a restrained connector line, glyph, text and timestamp. Highlight only the selected job's current recorded stage. Treat failed, blocked and uncertain as outcomes with a reason, never ordinal progress. If only recent jobs are available, label the window. Link evidence with both job and evidence IDs. Hide non-publishable worktree references. Preserve a separate explicit review step before any authorized write.

Add `factory-flow.spec.ts`. Run two jobs out of order and two attempts of one job. Switch mid-fetch. Inspect matching timeline, check, approval and receipt. Test absent data and stale SHAs. Confirm submitting, inspecting and refreshing produce no implied dispatch, approval or release. Rerun `operate.spec.ts` and `ux-executor.spec.ts`.

### R08 · Coding as a T3 Code-inspired agent workspace

Use `routes/Coding.tsx`, `api/pilot.ts`, `api/useTaskSettle.ts` and `components/Butler/`. Left column shows authorized coding sessions when available. Middle shows the task brief, working agent, events, follow-up and receipt. Right shows changed files, diff and checks only when supplied. Mobile switches Brief / Change / Receipt with a persistent task title. Do not create a second chat backend.

**First usable slice.** In the current literal-assignment profile, give a short explanation of the single-file restriction, authorized thread picker, scoped request editor and one Submit. Display task, request, objective status, reason, tests run, release authorization, binding and abbreviated hashes with full accessible values. Never reconstruct diff text from a digest. For unavailable coding, lead with the reason and an appropriate Settings or Threads link. Put configuration details behind disclosure.

**Separate dependency.** Before enabling repository sessions, require authorized list, stable session and repository IDs, base and candidate revisions, read-only file/diff projections, linked run events and persistence. Test two concurrent checkouts. Keep unsupported controls absent. Start `coding-workspace.spec.ts` with unavailable, accepted, failed objective, no tests, partial receipt, ambiguous retry and reauthentication. Ensure the returned task and thread match the selection.

### R09 · IDE as a VS Code-inspired workbench

`routes/Ide.tsx` currently hosts an isolated chat fallback. Build file inspection first. Audit available file APIs with the backend map. If the only data is Repository Map metadata, offer a labelled repository overview with authorized links to Forge, Coding and Threads. Do not render an empty editor with inert Save, Run or Terminal actions.

After a reviewed read contract exists, implement Explorer, breadcrumb, editor tabs, line numbers, find, selected revision and a collapsible Checks/Output panel. Preserve keyboard navigation, Ctrl/Cmd+P inside the IDE with an accessible alternative, close tab focus and return to the exact coding attempt. Phone uses Files → Preview → Checks. Use a lazy-loaded editor only after measuring bundle and keyboard impact.

The server must resolve an authorized workspace and revision, constrain paths, bound response sizes and reject unsupported files. Test unavailable, removed, binary, large, unauthorized and stale files. Editing is a separate version-checked write contract with conflict handling, unsaved-change protection and durable readback. Terminal and arbitrary execution stay out of this phase. Extend `ide.spec.ts` and add `ide-files.spec.ts` only for supported modes.

### R10 · Memory as a searchable notebook

`routes/Memories.tsx` and `api/memory.ts`. Put search and type filters above a results list. Show the selected Markdown record with scope, source, revision and a compact history where available. Separate proposal, correction, withdrawal and export preview into named actions. Use labelled confirmation for withdrawal. A proposal cannot appear as accepted knowledge.

Extend `memory.spec.ts`. Seed two similar records and one in another workspace. Compare record ID, revision and Markdown with the authorized response. Test next page, index degraded, empty search, stale `expected_revision`, proposal persistence, withdrawal and export scope. Verify owner switch erases the prior preview.

### R11 · Skills as a capability catalogue

`routes/Skills.tsx` and `api/observe.ts::fetchObserveSkills`. Add searchable name and status filters with a detail drawer showing full description, stable skill ID, version, lifecycle, provenance and permissions when supplied. Preserve a metadata-only mode. Never present published as runnable. Show long descriptions without hover.

Add `registry-data.spec.ts`. Seed two versions, a restricted record, a long name, empty and unavailable sources. Match ID and version, count the loaded set, clear search, retry and verify refresh makes no write. Inspect an eligibility denial without inventing a Run action.

### R12 · Inventory as a registry explorer

`routes/Inventories.tsx` and `api/inventories.ts::fetchInventory`. Use Blueprints / Prompts / Workflows with separate counts only for loaded sources, a compact table and a metadata inspector. Show state, version and provenance, preserving kind and search when returning. A missing registry needs a plain explanation and Retry. Hide raw service codes in Details.

Extend `registry-data.spec.ts`. Return different records with similar IDs across the three kinds. Switch tabs mid-request, then compare visible IDs and versions to the selected response. Test unavailable Blueprints alongside working Workflows. Assert no prompt or workflow body is fetched, shown or exported.

### R13 · Evidence as traceable proof

`routes/Evidence.tsx`, `api/observe.ts`, `api/forgeRecords.ts`. Separate findings from build receipts. Use a time-ordered list with source, verification kind and risk labels. Open exact evidence via `/evidence?job=…&evidence=…`. Show provenance, candidate, checks, freshness and return link. An indicative risk score cannot confer authority.

Add `evidence-links.spec.ts`. Test a known finding, two exact receipts, missing half of a link, unknown ID, revoked access, wrong job, check not run, offline source and a limited window. Show no unrelated fallback. Compare the selected evidence and candidate against Forge after reload. A successful empty response and an unavailable source must read differently.

### R14 · Lattice as a decision inbox

`routes/Lattice.tsx`, `api/governance.ts` and `governance.spec.ts`. Show proposals ordered by deadline with affected parties, required quorum, votes recorded, evidence and expiry. Present the exact proposal and signing payload before any vote. Keep grant entry separate and preserve external signing. Do not infer quorum from a vote count alone. Only a recorded server verdict can change the displayed outcome.

Exercise no grant, expired grant, denied, proxy down, upstream error, open, empty, closed and changed proposal. On a disposable fixture verify the exact envelope and proposal ID, cancellation without submission, duplicate prevention, rejected signature and readback. Never request a private signing key.

### R15 · Complete the supporting screens

Take one route per session. **Agents** needs searchable, paged results, separate lifecycle and current activity, readable touch targets and eligible Message actions. **Calendar** uses an agenda on phones, date and timezone on every edit, and distinguishes planned dates from confirmed bookings. **Observability** summarizes failed components before opening logs, separates read-only health from availability and reports last success. **Settings** groups connection, workspace, integrations and advanced diagnostics. Show what each sign-out clears and protect minted secrets. Verify with `operate.spec.ts`, `workspaces.spec.ts`, `ux-token.spec.ts` and `revamp-a11y.spec.ts`. Preserve every capability exposed in the old entries.

### R16 · Prove button and data coverage

Generate a rendered inventory in `gui/e2e/control-inventory.spec.ts` for every registry route and seeded state. Traverse menus and dialogs explicitly. Match each action to R00 by route, role, name and state. Require zero unmapped visible actions and no controls with missing accessible names. Report counts separately for exercised, disabled-by-design, unsupported and unverified. Disabled controls need a nearby explanation and a test that no request fires. Never claim full coverage by counting loci alone.

For each data screen capture sanitized fixture facts, request method and resource ID, server fields, visible fields, transition and readback. Exercise slow responses in reverse order, 401/403, 404, 409, 429, outage, empty response and stale cache where applicable. A screenshot or HTTP 200 alone does not prove mapping. Require zero cross-scope results, duplicate submissions or false success messages.

### R17 · Accessibility, responsiveness and performance

Test 320, 390, 768, 1024, 1366 and 1920 px, 200% zoom, reduced motion, long content, virtual keyboard and screen-reader navigation. Use 44 px touch targets as the design goal. Check WCAG minimum size and spacing exceptions individually. Verify contrast, visible focus, label matching, keyboard drag alternative, modal Escape and restored focus, announced errors and status changes. Run axe on each key state, including open dialogs. Manually sample NVDA or VoiceOver. Record omissions.

Measure cold and warm navigation, JS transferred per route, long tasks, request counts and scroll stability with 500 tasks, 1,000 messages and 100 jobs. Set a baseline first. Aim for interaction feedback within 200 ms on the reference device. Investigate regressions over 10% in initial bundle or median navigation time across five matching runs. Pause hidden polling, cancel outdated reads, reuse scoped queries and lazy-load heavy editor/graph code. Never drop history for speed.

### R18 · Release and rollback

Rebuild the served bundle, run the commands below, reconcile every skip, archive sanitized screenshots and compare the 15-route registry with the coverage table. Verify old entry links, one active composer, action parity, upgrade, cold restart and rollback with the feature switch off. Rehearse owner journeys on the release artifact. Do not replace Pilot or change defaults until the owner accepts U14 and the production gates. No publication is authorized by this plan.

## Verification recipe

Use a fresh PowerShell session in The-Agency and a disposable checkout for builds. Preserve the prior generated bundle. Use unused loopback ports for all eight servers. The Playwright config allows reuse, so verify no other listener occupies the range. Confirm the echo fixture is active. The production Vite build replaces `src/agency/prototype/static/mission-control`. Review generated changes and avoid hand-editing assets.

```powershell
$ErrorActionPreference = 'Stop'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:AGENCY_PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
$run = & $env:AGENCY_PYTHON -c 'import tempfile; print(tempfile.mkdtemp())'
if ($LASTEXITCODE -ne 0) { throw 'Cannot create temporary test space' }
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:LOCALAPPDATA 'ms-playwright'
$env:LOCALAPPDATA = $run
$env:AGENCY_E2E_PORT = '18951'
$env:AGENCY_E2E_MOBILE_PORT = '18952'
$uiFiles = (Get-ChildItem tests/test_ui_spec_*.py -File).FullName
& $env:AGENCY_PYTHON -m pytest -p no:cacheprovider --basetemp="$run/pytest" -q tests/test_unified_ui_contract.py tests/test_owner_pilot_api.py @uiFiles
if ($LASTEXITCODE -ne 0) { throw 'UI backend checks failed' }
Push-Location gui
try {
  npm.cmd run lint
  if ($LASTEXITCODE -ne 0) { throw 'Lint failed' }
  npm.cmd run build
  if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
  $env:PLAYWRIGHT_JSON_OUTPUT_FILE = "$run/ui.json"
  node node_modules/@playwright/test/cli.js test --workers=2 --output="$run/artifacts" --reporter=json
  if ($LASTEXITCODE -ne 0) { throw "Review $run/ui.json and traces" }
} finally { Pop-Location }
git diff --check
```

During development run the relevant spec after rebuilding, for example `node node_modules/@playwright/test/cli.js test e2e/unified-core.spec.ts --workers=1` from gui. Confirm both intended device projects were discovered. Use the full unfiltered command at R18. Record the environment, revision, changed files, tests executed, unverified states and next R ID. A failed, skipped or missing branch remains an open item.
