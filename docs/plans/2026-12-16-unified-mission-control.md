# Unified Mission Control and Pilot implementation plan

**Goal** — One browser workspace where a person can delegate work, follow it to completion, inspect a result, make an authorized decision and resume later without switching applications or re-entering context.

**Architecture** — Keep the React Mission Control application, the existing FastAPI owner service and durable Pilot records. Move Pilot's remaining actions into the shared workspace. Use one focused work area with contextual tools. Keep the underlying APIs, authorization boundaries and audit records intact.

**Stack** — React, TypeScript, React Router, TanStack Query, Zustand, existing Tailwind tokens, FastAPI, SQLite, pytest, Node tests and Playwright with axe. No new state framework or second chat backend.

**Status update 2026-12-27** - The unified shell has since shipped behind the opt-in switch (`src/agency/ui/launcher.py`, default off); U01–U03 landed, U04 partial, U05–U14 open. This line predates that landing — see the plan audit in `gaps.md` (2026-12-26).

**Status** - In progress on 16 December 2026. The [browser audit](mission-control-audit-2026-12-16/audit.md) and [backend operation map](mission-control-audit-2026-12-16/api.md) describe the original baseline at `7cb971a`. See [gaps.md](../../gaps.md) for the work committed in `fc88037` and `16fb805`. U04 is partial. Do U05 next, then finish U04. Keep both entries until parity and cutover are verified.

## Product decision

Use **Mission Control** as the name and `/mission-control` as the canonical document. “Owner pilot” describes an operating mode in the account menu. Preserve `/pilot` and old deep links. A single page means one mounted workspace, one session and one selection history. Never mount all 15 old pages at once. Users should see the current assignment and its next action before seeing system details.

This plan supersedes the additive-only navigation and copy constraints of the [November repair plan](2026-11-29-mission-control-ux-repair.md) for the unified UI. Retain verified features, permissions, accessibility improvements and the intent of existing regression tests. The [earlier UX plan](2026-11-29-mission-control-ux.md) is background. Do not resume old worktrees or assume their branch names are current.

### First reviewable slice

Open the old Pilot link, authenticate once, submit a calculation, send a normal follow-up, see the request before the response, inspect the independent verdict and return to the same draft. Reload, unlock and recover the same task. Complete this on desktop and phone before redesigning secondary tools. Do not switch the default entry until all parity checks pass.

## Interaction design

### Desktop at 1280px and above

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│ Mission Control   Workspace ▾    Search work…       Decisions 2   Account ▾ │
├──────────────────┬─────────────────────────────────────┬────────────────────┤
│ + New work       │ Weekly operations brief             │ Task details     × │
│                  │ Private · Butler → Research         │ Running            │
│ Work             │                                     │ Last update 10:32  │
│ Schedule         │ You                                 │                    │
│ Agents           │ Prepare a brief from these notes.   │ Timeline           │
│ Build            │                                     │ Outputs            │
│ Library          │ Research                            │ Checks and review  │
│                  │ Working on the brief…               │ Usage              │
│ Recent           │                                     │                    │
│ Weekly brief     │ View task   Request cancellation    │ Related work       │
│ Budget check     ├─────────────────────────────────────┤                    │
│                  │ To Butler ▾    Tools ▾              │                    │
│ System           │ Ask or follow up…            Send   │                    │
└──────────────────┴─────────────────────────────────────┴────────────────────┘
```

Illustrative labels and counts only. Render real data or omit. Use one header, a 224–248px rail, flexible main column and optional 320–380px inspector. Hide the inspector until selection. Don't leave blank sidebars. Keep transcript line length near 70 characters while letting tables and code use the available width. Give the main column min-width zero. Put scrolling on the transcript or active list with its own labelled region. Keep the composer in normal grid flow at the bottom and never overlay the last message.

* **First visit** — Show an inline unlock form and meaningful access choices. Never populate the work area with repeated locked cards. Separate owner token and human workspace sign-in. Opening an authorized human workspace must not imply owner authority.
* **First authorized visit** — Show “What would you like the Agency to do?” with an immediately usable composer, relevant examples and at most three recent items if available. Enter sends, Shift+Enter inserts a line, composing text through an input method never submits. Avoid a mandatory title dialog for a simple Butler request.
* **Returning user** — Resolve an authorized deep link first. Otherwise resume a valid selection for this scope or open Work. Highlight blocked work and real decisions. Keep the composer available in place, never a second floating copy over the thread.
* **New work** — Default to Butler. Explicit alternatives are plan only, scheduled event, direct specialist, group collaboration, calculation and build proposal. Each shows what will happen before commit. Creating a plan or event cannot silently run it. Advanced options appear only when applicable.
* **Work list** — One search field and filters for type, state, assignee, source and time. Recent, Active, Needs me and History are filtered views. If search covers loaded items only, label that scope. Rows lead with a meaningful title or safe excerpt, then state, agent, origin and time. IDs belong in copyable details. Preserve board and list as equivalent views.
* **Inspector** — One selected entity at a time. Put status, next action and latest update first. Expand timeline, result, artifacts, independent checks, approvals, cost and technical identifiers in that order. A linked job or source opens in the same inspector with Back. Never reset the conversation or discard a draft.
* **Decisions** — Distinguish intake authorization, memory publication, Forge proposal approval, shipping and governance ballots. Each decision displays the exact subject, scope, requester, consequence and provenance. Never offer a generic “Approve all”. Missing permission explains the next legitimate step.
* **Command search** — Optional Ctrl/Cmd+K with a visible button. Search only authorized indexed resources and available actions. Never treat search results as approval. Escape closes the newest layer and restores focus.

### Smaller screens and visual hierarchy

| Width | Layout | Acceptance |
|---|---|---|
| 1024–1279 | Compact rail, flexible main, details in a dismissible sheet when space is tight | At least 520px for writing when details sit beside it |
| 768–1023 | Collapsed navigation, one working pane, optional full-height details | Selection and scroll survive sheet open and close |
| 320–767 | Single active pane. Bottom navigation for Work, New, Decisions and More. Replace bottom navigation with composer while writing. | Back returns to the originating row. Composer and send action remain above keyboard and safe area. |

Use the existing Inter body and JetBrains Mono for code, amounts and IDs. Establish 16px body and input, 14px secondary copy, 12px minimum for short metadata, 20–24px headings. Use a 4px spacing scale with 16–24px panel padding. One primary action per active region. Reduce heavy grid backgrounds, nested cards, uppercase paragraphs and repeated page titles. Preserve the dark theme and teal accent. Use neutral surfaces, amber for action required and red for failure, always with text. Keep system endpoints, JSON and deployment instructions behind operator-only details. Do not hide essential context in hover-only tooltips.

Target 44px touch actions, visible focus, sufficient contrast, reduced motion and forced colors. Ensure meaningful text reaches 4.5:1, large text and necessary non-text cues 3:1. Support 200% text and 400% zoom, keyboard-only and screen-reader use. Use semantic lists or tables. A wide table may scroll inside a named region. The page and main pane must fit. Give long IDs and URLs wrap or accessible copy controls. Escape should never silently discard an unsaved form.

### Workflow examples for designers and testers

| Situation | What the person sees | Expected next step |
|---|---|---|
| Task accepted | “Queued” with one reference and time | Continue writing or open details |
| Execution finished, arithmetic inconclusive | “Completed · Couldn’t verify the answer” | View expected and observed results |
| Connection lost after submission | “We couldn’t confirm receipt” | Check status or retry the same request where supported |
| Cancel accepted without terminal acknowledgement | “Cancellation requested” | Keep checking. Do not offer a second build |
| No authority to release | “Build ready for review” with authorized reviewer information if available | Inspect evidence. No release control |
| Quota exhausted | Which quota, reset time with zone if supplied | Keep draft and allow editing. Never imply automatic retry |
| Source unavailable | “Evidence unavailable · Retry” with last successful time if known | Retry that source only |
| Channel visibility unknown | “Audience unconfirmed” | Block new sharing until verified. Preserve permitted local reads |
| Session expires | Single unlock surface. Private data cleared | Reauthorize and reopen allowed resource without resubmission |

## Backend alignment rules

The [API inventory](mission-control-audit-2026-12-16/api.md) is the baseline for the coverage test. It covers 97 explicit method and path pairs, including machine-only and prototype-only operations. Exposure means every supported human action has an appropriate entry point. Never put a machine key, unrestricted backend console or raw administrative endpoint into the owner chat.

1. **Authority** — Read /api/session for CSRF and /api/pilot/capabilities for authenticated owner availability. Reuse [owner auth](../../gui/src/stores/auth.ts), [workspace requests](../../gui/src/api/conversation.ts) and [scope guards](../../gui/src/components/Butler/queries.ts). Owner bearer, human cookie, signed governance grant and machine identity are independent. Keep secrets out of paths, query keys, storage, telemetry and errors. An owner-only response must never be relabeled as workspace data. Verify the selected resource on every backend read and write.
2. **Feature matrix** — Drive each visible action from the active session, server subsystem availability, permission and resource state. Capability present does not authorize a write. Missing data means unknown. Unsupported features belong under System → Availability with a reason. If the server lacks a needed flag, extend the existing capability response and test it before exposing the control. No unconditional enabled defaults.
3. **Resource model** — Retain distinct thread, message, request, owner task, run, planning item, calendar event, external receipt, Forge job, attempt and evidence IDs. Model a typed selection. Join only on documented links. Never join by title, timestamp or list position. Maintain server order within transcripts and explicit dependencies within work.
4. **State** — React Router owns validated navigation, TanStack Query owns server data and Zustand owns ephemeral UI state. Reuse scopeKey and include identity generation, authorized workspace, resource kind, ID and relevant filters. Cancel in-flight reads and discard stale responses on scope changes. Partition drafts by scope, thread and recipient. Clear them on lock. Preserve non-secret deep-link intent only. Never persist transcripts or tokens to recover UX state.
5. **Writes** — Generate an idempotency key once per intent where the contract supports it. Freeze the exact payload for ambiguous retries. Changed input creates a new intent after reconciliation. A 202 is admission. Never infer completion, verification or release. For non-idempotent operations with uncertain results, re-read authoritative state before another action.
6. **Refresh** — One query per resource and scope. Share useTaskSettle or its successor across surfaces. Poll active records only with bounded backoff, explicit timeout and manual refresh. Pause hidden views. On completion invalidate linked thread, task, receipt and usage queries. Never re-run work because delivery or polling failed. Require the selected record to match any response before rendering.
7. **Partial failures** — Model loading, ready, empty, partial, stale, locked, forbidden, unavailable and error separately. Respect availability fields inside HTTP 200. Only show totals when all named sources and pages are complete. Otherwise show “N shown” with scope and missing sources. Keep usage estimates, attempts, prices and actual spend distinct. Never convert missing values to zero.
8. **Compatibility** — Keep existing Pilot endpoints and tests. Preserve old route IDs and query parameters through an allowlist. Reuse actual workflow components inside a persistent shell. Start no new public listener. Avoid bringing the raw /v1 business API into the browser. Match the same-origin deployment and dev proxy behavior with tests.

## Coding-agent work packages

Read [AGENTS.md](../../AGENTS.md). Work on one ID at a time. **G** means `gui/src/`, **E** means `gui/e2e/`, **P** means `src/agency/prototype/`. Names under tests/ are rooted at the repository. Suggested new filenames identify where to put tests and small components. Existing files retain their current responsibilities until replacements pass.

For each numbered ID, start with the first failing assertion under **Proof**. Confirm the intended failure, make one small change, rerun the named test, then repeat for remaining cases. Use the commands below. Capture desktop and mobile evidence for visual changes. Update the handoff in gaps.md with the ID, files, tests, screenshots, remaining risk and next ID. Keep unfinished behavior away from the default route. No live approvals, external sends or real spending during development.

### U01 · P0 · Establish a coverage and navigation baseline

**Files** — Create `tests/test_unified_ui_contract.py`, **E**`unified-core.spec.ts` and **G**`lib/surfaces.ts`. Read **P**`app.py`, **G**`App.tsx` and **G**`components/Sidebar.tsx`.

* Turn the operation map into a small machine-readable fixture under `tests/fixtures/unified_ui_operations.json`. Each entry carries method, normalized path, access type, UI destination or exclusion reason, client function and test. Compare against mounted FastAPI routes including routes excluded from OpenAPI. Exclude framework, static and E2E-only handlers explicitly. Resolve intentional differences with an explanation.
* Inventory every existing deep link and search parameter used by components and tests. Capture screenshots of locked, empty, populated, failed and pending states with deterministic fixture IDs. Add a real Pilot → Mission Control continuity test before changing routing.

**Proof** — A missing route classification or orphan visible action fails. The same fixture conversation and task appear in both current clients. No browser request uses /api/agent-intake/v1. Never assert that a hard-coded count alone proves parity.

### U02 · P0 · Correct transcript order, authorship and calculation records

**Files** — **G**`components/Butler/Transcript.tsx`, `components/Butler/labels.ts`, `api/conversation.ts`, **P**`pilot.py`, `collaboration.py`, **E**`unified-core.spec.ts` and `tests/test_ui_spec_conversation_runs.py`.

* Pin a user message ID starting with z and its reply with a, with identical timestamps. Keep ordered server pages. Replace the ID tie-break with stable deduplication in page order. Check channel history separately if its paging direction differs. Add a server sequence only if the existing order cannot be preserved.
* Render the user's name on their own message. Show assigned agent and execution provenance only on appropriate response rows. Handle missing execution attribution honestly. Keep group handoffs and reply links.
* Expose authorized structured calculator metadata on the linked task or receipt if absent. Render expression and independent verdict from that record. Store the original response unchanged. Never parse arbitrary text beginning with a special marker into a trusted card.

**Proof** — Owner precedes assistant across refresh, pagination, duplicate page overlaps and delayed replies. No “Handled by” on the owner. A plain message pretending to be a calculation stays plain. A completed task with an inconclusive verdict remains inconclusive.

### U03 · P0 · Correct service and permission signals

**Files** — **P**`app.py`, `pilot.py`, `observe.py`, **G**`api/governance.ts`, `routes/Lattice.tsx`, `routes/Dashboard.tsx`, `components/Sidebar.tsx`, `gui/vite.config.ts`, **E**`unified-access.spec.ts` and `tests/test_unified_ui_contract.py`.

* Stop gating Lattice solely on GET /v1/health. Report actual proxy configuration and capability from the backend. Check the authorized operation's own response. Present missing grant, denial, proxy unreachable and empty proposals separately. Do not add a blanket proxy.
* Share one presentation of the hosting mode and effective Butler readiness. Label registered agents separately from runtime agents. Mark stale samples. Check incoming review, Forge, task and memory sources before claiming complete attention counts. If counts cannot be proven, group by source and show partial coverage.
* Test the committed same-origin bundle and a development server pointed to the correct prototype origin. Remove hard-coded startup advice that assumes an incorrect service layout.

**Proof** — A missing /v1/health route cannot hide an otherwise usable authorized governance transport. An HTTP 200 unavailable source cannot produce a clean bill of health. No permission comes from a healthy process.

### U04 · P0 · Build the persistent workspace and single navigation registry

**Files** — **G**`App.tsx`, `components/Sidebar.tsx`, `components/Butler/ButlerHost.tsx`, `lib/lastRoute.ts`, `lib/surfaces.ts`, `index.css`. Create **G**`components/workspace/WorkspaceShell.tsx`, `components/workspace/Inspector.tsx` and **E**`unified-navigation.spec.ts`.

* Introduce the new shell behind a reversible deployment switch. A single registry supplies labels, icons, destinations, permitted contexts, availability explanations and old route mappings. Derive desktop navigation, mobile navigation and search actions from it. Load secondary tools on demand with local error boundaries.
* Implement one validated selection, with a discriminated kind and ID for the selected item. Keep workspace authority in authenticated state. A URL expresses intent only. Preserve Back, Forward, scroll anchors, drafts and focus. Support old links such as /tasks?scope=planning&task=…, /threads?thread=… and /forge?job=… under the existing basename.
* Convert the floating Butler entry into focus or return-to-conversation. Never maintain two transcripts, two textareas or competing send handlers for one thread. Preserve the sidebar skip link, escape behavior, route titles and focus restoration.

**Proof** — Every old route resolves to its documented home or an explicit access explanation. One main landmark, one active composer and one selection. Changing panels does not reload the document. Invalid links do not disclose another user's record or silently select another task.

### U05 · P0 · One unlock and scope boundary

**Files** — **G**`stores/auth.ts`, `routes/Settings.tsx`, `routes/Locked.tsx`, `components/Butler/WorkspaceSelector.tsx`, `components/Butler/queries.ts`, `api/client.ts`, **E**`unified-access.spec.ts`.

* Extract the verified owner unlock into the empty shell. Use the existing capabilities check before showing connected status. Keep workspace credentials separate. Show which authority is active and what each sign-out clears. A deliberate “Lock all” must clear local owner and grant state and explicitly close the human session or report an unresolved server sign-out.
* Restore only an authorized selection after reauthentication. Remove private cached results, stale error details, in-flight mutations' UI callbacks, clipboard previews and drafts when switching scope or locking. Preserve legitimate pending jobs server-side.

**Proof** — Test signed out, wrong token, owner only, workspace viewer, admin, both sessions, expired session, revoked share and two users with the same display name. A slow response from workspace A cannot appear after switching to B. No bearer, grant or transcript in URLs, browser storage or traces retained for publication.

### U06 · P0 · Complete Pilot parity in one composer and receipt

**Files** — Read **P**`static/pilot.html`, `static/pilot.js` and `pilot.py`. Modify **G**`api/pilot.ts`, `api/conversation.ts`, `api/useTaskSettle.ts`, `components/Butler/Composer.tsx`, `components/Butler/ConversationView.tsx`, `routes/PilotOverview.tsx`. Create **G**`components/workspace/TaskReceipt.tsx` and **E**`unified-pilot.spec.ts`.

* Port capabilities, reported limits, allowed tools, disabled tools, spending refresh, thread creation, paging, task submission, recent tasks, refresh, explicit cancellation and independent verification. Show usage on demand. Do not hard-code the old Pilot list of allowed tools.
* Add a typed calculator operation for POST /api/pilot/calculator-tasks. Match the actual request schema in Pilot and validate using the same limits. No client eval. Show the result, execution state, checker verdict, expected, observed, method and response binding separately. Guard against a previously selected task's verification arriving late.
* Preserve direct, group, reply, collaboration and verified-channel routing. A fresh Butler request may create a thread automatically with a safe title. Use separate stable IDs for thread and task creation. Reuse the existing thread if only the second request fails. Show one safe recovery action after ambiguous admission.

**Proof** — Run the first reviewable slice. Exercise ordinary message, invalid arithmetic, valid arithmetic with inconclusive echo result, cancellation while active, a completed result, delayed verification after switching, quota denial, Unicode and a dropped response. Assert exactly one durable task per intent. Keep legacy Pilot tests passing until cutover.

### U07 · P1 · Work, plans, calendar and external requests

**Files** — **G**`routes/Tasks.tsx`, `routes/Calendar.tsx`, `routes/Dashboard.tsx`, `api/planning.ts`, `api/calendar.ts`, `api/intake.ts`, **E**`unified-work.spec.ts`.

* Merge timelines visually with type badges and filters while preserving distinct task, run, plan, event and intake contracts. Put status and next action on each row. Use labels such as “Save plan”, “Create event” and “Send to Butler”. Separate planned deadlines from confirmed scheduled occurrences. Show timezone, duration and recurrence only where supported.
* Support plan create/edit, authorized event create/update/delete, task cancellation and run cancellation through the correct handlers. Preserve the board as an option with a keyboard-equivalent list. Keep existing scope, filters, selection and date on return.
* Incoming machine requests show calling identity, authorized scope, request summary and available decision. Pull from /api/pilot/incoming. Use the scoped decision endpoint and re-read the record. Never expose machine credentials to the owner UI.

**Proof** — Saving a plan creates zero execution tasks. Test date boundaries with a fixed clock and timezone, concurrent edits, expired decisions, partial feed and interrupted submission. Never show a loaded page as the total backlog.

### U08 · P1 · Directory, delegation and collaboration

**Files** — **G**`routes/Agents.tsx`, `api/agentCapabilities.ts`, `components/Butler/NewConversation.tsx`, `components/Butler/StartCollaboration.tsx`, `components/Butler/ThreadDirectory.tsx`, **P**`pilot.py`, **E**`unified-agents.spec.ts`.

* Search by name, domain or capability. Offer lifecycle, runtime freshness and eligibility filters. Use a bounded initial list of 25 and explicit pagination with search over all authorized entries. Prefer server pagination if supported. Otherwise window the complete permitted result and label its limits.
* An agent profile shows purpose, specialist capabilities, current availability, trust, provenance and permitted actions. Support direct request, prepare a Butler draft and group run only where allowed. A draft does not send. Keep unsupported actions read-only.
* Preserve participant selection, recipient, reply context, handoffs, collaboration status and cancellation. Display the actual executor separately from the requested specialist. Never substitute an available worker silently.

**Proof** — In the 306-row fixture the last agent remains searchable without 306 focus stops. Unknown, stale and revoked states stay distinct. Test keyboard selection, grant withdrawal, agent unavailable and collaboration results.

### U09 · P1 · Build, review and delivery

**Files** — **G**`routes/Forge.tsx`, `routes/Coding.tsx`, `routes/Ide.tsx`, `api/forgeRecords.ts`, `api/pilot.ts`, **E**`unified-build.spec.ts`.

* Use one Build area with queue, review, attention and history filters. Open the new work-order form intentionally. Generate request IDs internally. Show acceptance criteria and tests before submission. Distinguish queue-wide Dispatch next from any selected job. Never imply it will execute the selected row.
* Show job, attempts, repository map, diff or artifact when available, verification evidence, actual approval and delivery receipts. A read endpoint does not imply a write. Keep proposal, build, review, shipping and delivery separate. Pending or skipped checks cannot be presented as released.
* Redirect owner IDE intent to the conversation. Keep isolated prototype chat and the single-file coding sandbox clearly scoped to supported modes. No empty primary destinations for disabled executors.
* Block conversational job linkage and approvals until [Forge F02–F06](2026-12-16-forge-agency-integration.md) prove identity and correlation. Never invent a job-to-thread join.

**Proof** — Queue two unrelated jobs and inspect B while A runs. No A result appears as B. An unavailable coding executor leads to an available next action. Test stale and missing attempts, replay and a read-only reviewer. The E2E fixture cannot prove a real release.

### U10 · P1 · Library and knowledge controls

**Files** — **G**`routes/Memories.tsx`, `routes/Inventories.tsx`, `routes/Skills.tsx`, `api/memory.ts`, `api/inventories.ts`, **E**`unified-library.spec.ts`.

* One searchable Library with filters for memories, decisions, checkpoints, documents, skills, workflows, prompts and blueprints. Keep metadata-only registries read-only. Show scope, source, revision and permissions before content actions.
* Separate propose, revise, approve and withdraw actions. Require review of import preview before applying. Distinguish export manifest from exported content. Surface index health and Markdown conflicts without raw stack traces. Drafting a request about a record must not share it beyond its permitted audience.

**Proof** — Demonstrate a private record, an authorized shared record, denied access, stale revision, conflicting import and withdrawal. Verify hidden resources do not appear in search previews in another scope.

### U11 · P1 · Decisions, evidence and diagnostics

**Files** — **G**`routes/Lattice.tsx`, `routes/Evidence.tsx`, `routes/Observability.tsx`, `api/observe.ts`, `api/governance.ts`, **E**`unified-decisions.spec.ts`.

* Provide a scoped decision list linking back to the exact source object. Keep the human-signed ballot workflow separate. Show exact proposal, affected parties, evidence, signed-envelope submission and returned verdict. No signing keys or default vote in the GUI. Keep local risk estimates distinct from peer decisions.
* Display evidence adjacent to work when linked. Keep an independent searchable evidence view. Group runtime, tasks, tools, audit, memory and local diagnostics by service, time and availability. Start with exceptions and offer details. Do not fetch every raw record until opened.

**Proof** — Exercise absent grant, expired grant, unavailable evidence inside HTTP 200, empty results, partial outages and retry of one source. Other panels and the composer remain usable and retain their state.

### U12 · P1 · Workspace, integrations and channels

**Files** — **G**`routes/Settings.tsx`, `api/agentConnections.ts`, `api/conversation.ts`, `components/Butler/ChannelNotice.tsx`, `components/Butler/ThreadVisibility.tsx`, **E**`unified-workspace.spec.ts`.

* Split settings into account, workspace access, agent connections, channels, usage and diagnostics within one inspector. Retain authorized human session, member, share, resource and agent connection controls. Explain workspace persistence from actual deployment capabilities. Hide credentials after display. Confirm destructive actions with the affected resource named.
* Keep verified browser and Telegram channel visibility, origin, message history and relay permissions. Show the intended audience before relay. Block unverified destinations. Expose new TUI, Slack, Discord and WhatsApp profiles only after [the channel contracts](2026-12-16-one-butler-many-channels.md) are implemented and verified. Do not let a tone preference change permissions or memory scope.

**Proof** — A viewer cannot perform admin actions. Test revoked member, foreign deep link, relay to an unbound channel, expired external connection and workspace switch during a write. A channel cannot read another channel's private transcript.

### U13 · P1 · Responsive layout, accessibility and performance

**Files** — **G**`index.css`, `components/ui.tsx`, `components/Sidebar.tsx`, affected workspace panels, **P**`static/pilot.html` and `static/pilot.css` while maintained. Create **E**`unified-a11y.spec.ts`.

* Fix both Pilot axe findings while fallback is available. Test interactive states with axe, keyboard and accessibility snapshots. Perform manual screen-reader passes on Windows with NVDA and on a phone with VoiceOver or TalkBack. Record the device and flow. Automated checks alone do not close this task.
* Test at 320×844, 390×844, 768×1024, 1024×768, 1366×768 and 1920×1080, enlarged text and zoom. Open Settings and System with long labels, mixed scripts and 128-character IDs. Check each visible pane, overlays and controls. Example assertion for the active main pane follows.

```ts
const main = page.getByRole('main')
await expect(main).toBeVisible()
expect(await main.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
```

* Walk sign-in → start work → result → verification → return using keyboard only. Test menu Escape, focus return, route announcements, live status deduplication, inline validation, error focus, touch, virtual keyboard, reduced motion and forced colors. Keep focus on the active task after refresh. Do not auto-scroll a person reading history.
* Measure network requests and large-list rendering before and after. Close hidden polling, avoid per-message requests for offscreen rows, deduplicate identical capability queries and lazy-load heavy inspectors. Test a long conversation, 300+ agents and 100 tasks. Under a fixed local fixture, require no duplicate submissions, no repeated polling after terminal state and no additional background requests for unopened inventories.

**Proof** — Zero critical or serious automated violations and resolve all confirmed A/AA failures in changed flows. No page or main horizontal overflow. No obscured send, close or review buttons. Record actual keyboard and assistive-technology outcomes separately.

### U14 · Release · Prove parity and switch the entry

**Files** — **P**`app.py`, deployment-specific entry routing in `pilot_launcher.py` if required, `gui/vite.config.ts`, `gui/playwright.config.ts`, `gui/README.md`, `tests/test_owner_pilot_api.py`, **E**`unified-cutover.spec.ts`.

1. Test both switch positions. Preserve the original entry behavior when disabled. With the switch enabled, route configured / and /pilot to the canonical workspace using a reversible temporary redirect. Keep standalone non-pilot root behavior. Preserve authorized legacy links and clear unknown query parameters. No secret-bearing redirects.
2. Run parity tests against the built static assets served by FastAPI. Verify direct load, refresh, asset paths, old bookmarks, Back and Forward, cached prior client behavior and downtime. Do not edit generated JavaScript by hand. Verify the asset diff after the approved build.
3. Before changing defaults, perform usability sessions with a first-time owner, a regular operator and a workspace viewer. Ask them to delegate work, find a previous result, explain why a check failed, identify who can see a thread and distinguish a build from a release. Record wrong turns, time, completion and prompts. Any mistaken authorization, wrong-recipient action or inability to retrieve a result blocks cutover.
4. Obtain owner acceptance on the isolated build. Roll out privately first. On lost records, wrong scope, duplicate submission, broken legacy link or inaccessible primary action, disable the switch, preserve durable jobs and reconcile outstanding requests. Do not replay writes. Retire duplicated Pilot rendering only after the rollback window and replacement coverage are agreed.

## Verification commands

From the root in PowerShell, use isolated temporary data and a clean candidate checkout. Check that the chosen Playwright ports are unused because the repository config allows server reuse. Its test servers use an echo provider and the committed static bundle. The build **replaces** the generated assets in src/agency/prototype/static/mission-control. Review git status before and after. Never run a deployment from this checklist.

```powershell
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
$env:AGENCY_CHANNEL_BINDINGS_DB = Join-Path $env:TEMP ("ui-test-" + [guid]::NewGuid() + ".db")
$specs = (Get-ChildItem tests/test_ui_spec*.py).FullName
& $py -m pytest -q @specs tests/test_owner_pilot_api.py tests/test_owner_pilot_forge_api.py tests/test_owner_pilot_coding_api.py tests/test_unified_ui_contract.py --tb=short
if ($LASTEXITCODE -ne 0) { throw "Backend UI tests failed" }
Remove-Item Env:AGENCY_CHANNEL_BINDINGS_DB
node --test tests/pilot_ui.test.mjs
if ($LASTEXITCODE -ne 0) { throw "Pilot regression" }
npm --prefix gui run lint
if ($LASTEXITCODE -ne 0) { throw "Lint failed" }
npm --prefix gui run build
if ($LASTEXITCODE -ne 0) { throw "Build failed" }
$env:AGENCY_PYTHON = $py
$env:AGENCY_E2E_PORT = '18211'
$env:AGENCY_E2E_MOBILE_PORT = '18212'
npm --prefix gui run test:e2e -- e2e/unified-core.spec.ts --project=desktop --project=mobile
if ($LASTEXITCODE -ne 0) { throw "Unified core failed" }
npm --prefix gui run test:e2e
if ($LASTEXITCODE -ne 0) { throw "Browser regression" }
git diff --check
git status --short
```

Use a fresh PowerShell session for these temporary environment overrides. The new U01 files must exist before running the block. Substitute the active spec during development. Confirm expected tests were discovered for every project. Review skipped tests, warnings, screenshots, generated assets and exit codes. Never update screenshots or loosen assertions merely to clear failures.

## Completion and handoff

| Milestone | Required evidence |
|---|---|
| U01–U06 · Core | Working private workspace, correct message order and parity for every Pilot action. Old default still recoverable. |
| U07–U12 · Feature coverage | Every operation in the inventory classified and tested or explicitly excluded. No enabled action without a working authorized path. |
| U13 · Usability | Phone and desktop evidence, keyboard, screen-reader and accessibility results, measured data-loading behavior. |
| U14 · Cutover | Old links tested, owner walkthrough accepted, rollback demonstrated. [Production gates](2026-12-16-production-readiness.md) still apply. |

**Next coding task**

> Read gaps.md and U04–U05. Implement U05 with disposable fixtures. Begin with unified-access.spec.ts covering scope switches and Lock all. Verify that private data stays cleared when requests finish late. Keep the workspace shell disabled, record the results and leave the remaining U04 work for the next task.
