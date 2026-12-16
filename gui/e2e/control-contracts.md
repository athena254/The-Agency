# Control contracts

Living table of every distinct Mission Control action and the state it acts on.
One row per action+state. R00 seeds it from the specs that exist today; each R
task adds its rows; R16 proves the rendered inventory has zero unmapped
controls. Matching is by role **and** accessible name, never by CSS alone.

Legend: `unverified` = no evidence yet, never a pass. `GAP:` = a reproduced
defect or missing contract. Fixture names refer to `fixtures.md`.

Columns follow the Flash plan: route, control, fixture, enabled rule, request or
local transition, expected result, reload proof, denied/error case, keyboard,
phone, test file, remaining gap.

| Route | Control (role, accessible name) | Fixture | Enabled rule | Request / transition | Expected result | Reload proof | Denied / error case | Keyboard | Phone | Test file | Remaining gap |
|---|---|---|---|---|---|---|---|---|---|---|---|
| all routes | link "Skip to content" | none | always | focus `#main-content` | main receives focus | n/a | n/a | first Tab stop | unverified | `shell.spec.ts:23` | none |
| all routes | button "Open navigation" | none | only while rail collapsed | opens drawer | primary nav links visible | n/a | n/a | Enter opens, Escape restores trigger | at 390 required before nav links | `operate.spec.ts:925` | Drawer state is not asserted before links are clicked (`shell.spec.ts:56`). |
| all routes | link per surface (nav "Primary") | none | always | client route | level-1 heading of the surface | same URL after reload (deep link) | n/a | links are tabbable | links live inside the drawer | `unified-navigation.spec.ts:39` | 15-route registry parity only; per-link old query strings unverified. |
| `/tasks?task=legacy-task-0001` | link/page deep link | legacy task ID | always | renders Tasks | URL preserved, no bounce | URL stays after settle | n/a | unverified | unverified | `unified-navigation.spec.ts:64` | Selection of the legacy ID is not asserted. |
| `/*` unknown | link "Back to Dashboard" | none | always | route to `/mission-control` | Dashboard heading | n/a | n/a | unverified | unverified | `shell.spec.ts:29` | none |
| `/settings` | textbox "Owner pilot bearer token" + button "Save" | owner token | token accepted while valid | capabilities read with bearer | "Token set for this session" or return to remembered route | token is memory-only: reload drops it by design | Rejected token: `#mc-owner-token-error`, `aria-invalid=true`, focus stays on field | invalid field takes focus | works at 390 | `operate.spec.ts:51`, `revamp-a11y.spec.ts:395` | Expiry untested (fixture bearer never expires). |
| `/settings` | button "Clear" (owner token) | owner token | when token set | drops token, rotates session ID, cancels queries | no private content renders | stale response after switch never paints | Held 200 from old session is discarded | unverified | unverified | `revamp-a11y.spec.ts:441` | R01: positive control asserts the overview window at the API (the Dashboard renders only the newest five). Full suite green 2026-12-17. |
| `/settings` | textbox "Human ID", textbox "Secret", button "Sign in to workspaces" | `e2e-admin` | always | workspace sign-in | "Signed in as e2e-admin", selector renders | cookie session survives reload (unverified) | Wrong secret: "Sign-in was rejected", no session | unverified | works at 390 | `workspaces.spec.ts:14,58` | Reload persistence unverified. |
| `/settings` | button "Sign out of workspaces" | signed-in human | when signed in | revokes cookie session | sign-in form returns, selector gone | n/a | n/a | unverified | unverified | `workspaces.spec.ts:52` | None. |
| `/settings` | table capabilities table | owner token | after unlock | reads capabilities | honest states, bearer never displayed | unverified | unverified | unverified | unverified | `operate.spec.ts:876` | None. |
| any route | button "Butler" (launcher) | none | always | opens `butler-window` | window visible | unverified | n/a | focus target ≥ 44×44 px | same control | `operate.spec.ts:943`, `ux-executor.spec.ts:78` | One composer unverified. |
| Butler window | textbox composer + button send | selected thread | composer only with a selected thread | `POST /api/pilot/tasks` | receipt 200/202 with `task_id` | message durable in Threads after reload | Denied turn unverified | Enter vs Shift+Enter, IME, draft recovery unverified | works | `unified-core.spec.ts:78` | R01: runs on dedicated core-desktop/core-mobile servers; 60 s transcript wait. Group attribution and channel destination unverified. |
| `/tasks` | searchbox "Search title, excerpt or ID" | admitted task | always | filters tasks | exactly one card for the task ID | unverified | Zero results unverified | unverified | unverified | `unified-core.spec.ts:114` | Planning vs execution scope and limited windows unverified. |
| `/forge` | button "Dispatch next" | queued job | disabled when no eligible queued jobs or a dispatch runs | claims next queued job | "Dispatch receipt" with "Claimed job:" | unverified | Disabled reason text shown | unverified | unverified | `pages.spec.ts:61` | Never proves dispatch selects the inspected row. |
| `/forge` | form "New work order": textbox Title, Task, Acceptance criteria; button "Submit work order" | none | submit disabled until Title and Task | creates work order | job appears in queue | unverified | unverified | unverified | unverified | `pages.spec.ts:72` | Submit is asserted enabled but never clicked in the baseline. |
| `/forge` | region "Forge jobs" / region "Forge jobs table" | populated queue | always | none (read) | queue + nested table readable | unverified | n/a | unverified | fixed: exact outer name, nested table asserted only when populated | `pages.spec.ts:57` | No deterministic seeded Forge job yet (fixture gap). |
| `/calendar` | button "New event" | owner token | when authorized | opens dialog "New event" | dialog visible | n/a | Locked state unverified | unverified | unverified | `operate.spec.ts:405` | none |
| `/calendar` dialog | textbox "Title" + button "Create event" | none | title required | creates planned event | event row + day count update | unverified | Missing title: `#event-title-error`, `aria-invalid`, focus field | verified | unverified | `operate.spec.ts:405`, `revamp-a11y.spec.ts:407` | Edit/delete covered in same journey; reload proof missing. |
| `/calendar` | day button "D, Month YYYY, N entries" | day with entries | always | selects day | agenda for date | n/a | n/a | unverified | unverified | `operate.spec.ts:913` (axe) | R01 fixed: the aria-label contains the visible titles and the More caption; the axe loop seeds one dated entry so the case is deterministic. >3 entries and long titles unverified. |
| `/calendar` | `[data-testid="calendar-event"]` row | deadline on another day | n/a | opens entry | planning item link | n/a | n/a | unverified | unverified | `operate.spec.ts:349,441` | R01: waits for the calendar view, selects the due day in month view; phone agenda lists entries directly. |
| `/` | button "Refresh dashboard" | owner token | always | refetch overview | status updates | unverified | unverified | unverified | unverified | `operate.spec.ts:481` | Cached scope and manual refresh unverified. |
| `/` | link "view evidence" | none | always | route to Evidence | Evidence page | n/a | n/a | unverified | unverified | `shell.spec.ts:65` | GAP: generic evidence page; exact finding selection planned R04. |
| `/` | link "Settings" | none | always | route to Settings | Settings page | n/a | n/a | unverified | fixed: drawer opened first at 390 | `shell.spec.ts:38` | Keyboard and touch return path still unverified. |
| `/lattice` | button "Refresh proposals" | owner grant | with grant | reads proposals | proposal list or honest state | unverified | No grant / proxy down / upstream error states | unverified | unverified | `governance.spec.ts` | Votes, quorum and signing payload unverified in the table. |
