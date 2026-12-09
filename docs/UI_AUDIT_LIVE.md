# UI Live Audit — Pilot workspace + Mission Control (2026-12-10)

**Mode:** AUDIT ONLY. No code edited, no services restarted, no commits, no mutating
requests sent (no pilot task, thread creation, Forge submit, calendar write, or IDE
send was performed; composers were typed into and cleared only). The owner bearer was
read locally from the pilot token file into browser memory for unlock screenshots and
is **not** reproduced anywhere in this report, filenames, or artifacts. Both token
fields are `type=password`, so capture files show masked dots only.

**Tooling (real browser):** Playwright/Chromium from the repo's own
`gui/node_modules` (`@playwright/test`, Chromium 1255), driven by Node
(`reports/ui-audit/audit.mjs`, `audit2.mjs`, `audit3.mjs`). It captured 39 surface
dumps in pass 1 + 2 follow-up passes, **46 screenshots** in `reports/ui-audit/`,
console/pageerror/request-failure logs, DOM text, disabled states, focus order,
storage keys, overflow-at-390px, and contrast samples (`audit-raw.json`,
`audit2-raw.json`, `summary.txt`, `summary2.txt` beside the PNGs).

**Method caveat, discovered live:** pass 1 "unlocked" Mission Control captures used
full-page `goto()` navigation, which reloads the SPA and drops the in-memory token —
those pages were actually locked again. They were discarded and replaced by pass 2,
which unlocks in Settings and navigates by sidebar clicks (SPA routing, no reload).
That accident is itself Finding P1-3.

## Surfaces verified first

| Surface | URL | Live behaviour | Notes |
|---|---|---|---|
| Pilot (47110) | `http://127.0.0.1:47110/pilot` | 200, dependency-free static UI, unlock works | Process PID started **2026-12-09 10:18** — backend Python is stale (predates commit `cf7f9e0`, 2026-12-09 12:08). Static files are served from disk, so the pilot frontend is current. |
| Mission Control (47110) | `http://127.0.0.1:47110/mission-control` (`/` 307→here) | 200 SPA, bundle `index-DBDmvm53.js` = current committed build (`cf7f9e0`) | Same stale backend process as above; `/api/health` unauthenticated = **401**, authenticated = `status:"starting"` (see P0-1). |
| Mission Control (8300) | `http://127.0.0.1:8300/` → `/mission-control` | 200 SPA (same bundle); `/api/health` 200 `{"status":"starting","butler":"starting","agents":3,"version":"0.3.5"}` | **e2e fixture app**, process started 2026-12-09 10:49 and still reporting "starting" >1 day later. `/pilot` also returns 200 here. Nothing on screen labels it as a fixture (P2-8). |

Docs-vs-live verdicts on the two known issues named in the task:

- **Dashboard placeholder zeros / static Activity feed — NOT reproduced; fixed.**
  Live Dashboard is `gui/src/routes/Dashboard.tsx` current source: real
  health/capabilities/overview/tasks/Forge/thread data, "Needs attention" count is
  shown as authoritative only when every contributing source succeeded
  (`Dashboard.tsx:119-122`), otherwise a warning replaces the count. No fabricated feed.
- **Unauthenticated `/api/health` + `/api/agents` in pilot mode — fixed when a token
  is set.** `gui/src/api/client.ts:41-52` attaches the in-memory bearer to `/api`
  reads; verified live (after Settings ▸ Save, health/agents/observe succeed with no
  further 401s in that SPA session). Locked (no token) polling still console-401s —
  UI copy handles it honestly, console is noisy (P2-1).

## What a user actually sees

### Pilot workspace (`/pilot`, 47110)

- **Locked (desktop + 390px):** one centred panel — "YOUR PERSISTENT TASK
  WORKSPACE", plain-language explanation that history lives on the local service, the
  bearer is tab-memory-only, and the pilot is not production-ready/decentralized.
  One password field + Unlock. Topbar badge "Locked / Request protection ready."
  (`01-pilot-locked-desktop.png`, `05-pilot-locked-mobile390.png`). No horizontal
  overflow at 390px; the form stacks cleanly.
- **Unlocked:** Capabilities (mode/ready/provider/uncertainty + real limits:
  5 req/h, 20/day, 8 model/req, 4 tool/req), Spending estimate (not auto-read;
  "Use Refresh spending… No monetary limit or zero cost is assumed"), Conversations
  (4 real threads listed), Conversation composer, calculator check, Task status,
  Calculation check, and an explicit "Not available in this pilot" disabled list
  (shell, fetch, governance, memory tools, bridges — eachbadged "Disabled").
  (`03-pilot-unlocked-desktop.png`.)
- **Thread select (read-only):** clicking a conversation loads its committed
  messages (4 messages incl. a prior calculator exchange render correctly);
  "Send task" stays disabled until a thread is selected **and** text is typed, then
  enables. Nothing was submitted (`06-`, `07-pilot-*.png`). Long-standing duplicate
  titles ("UI live test" ×3) are indistinguishable — titles only, no date/id (P2-3).
- **Console/network:** zero console errors, zero failed requests on pilot in either
  state. `localStorage`/`sessionStorage` empty before and after unlock (source:
  closure-only bearer, `pilot.js:804-805`; grep: no storage APIs in pilot.js).

### Mission Control (47110), locked (no token)

Sidebar (Dashboard, Threads, Agents, Tasks, Calendar | Forge, Coding, IDE | Skills,
Memories, Evidence, Lattice, Observability, Settings) + amber "token required"
runtime footer + "NO OWNER TOKEN" topbar pill on every page. Per page:

- **Dashboard:** Connection "Owner token required", Owner mode "Not connected",
  Butler "not reported", "Add owner token" button; Needs attention explains sign-in;
  Evidence card amber "Evidence unavailable: not collected" even while locked
  (`mc47110-locked-dashboard-desktop.png`).
- **IDE:** looks fully live — enabled textarea, Send enables as soon as text is typed
  (probed, not sent) — despite "NO OWNER TOKEN" (P1-1). Copy honestly says
  "model-only · no tools · no memory store".
- **Agents:** notice claims "The public roster remains visible", but pilot-configured
  `/api/agents` needs the token, so the user sees "0 of 0 / No agents match this view"
  with live filter chips (P1-6).
- **Tasks:** controls render, then the body sits on **"Loading tasks…" indefinitely**
  (P1-2) — no sign-in gate, unlike Threads.
- **Threads:** honest gate: "Sign in required … Add the bearer token in Settings".
- **Calendar:** month grid (Dec 2026) renders from the browser clock with a token
  notice, but "New event" opens a working-looking form while locked (P1-5).
- **Coding / Memories / Evidence / Skills / Observability:** explicit locked panels —
  "This module is locked; no data is shown. Owner token required … Settings" (good
  pattern, `gui/src/routes/Locked.tsx:16-36`).
- **Lattice:** grant-gated by design even unlocked — explains minting a signed
  `X-Agency-Grant` **outside** the browser, shows the exact CLI command, holds no
  keys. Honest.
- **Forge:** Dispatch correctly gated ("Dispatch: Unavailable — … not reported"),
  but the work-order form + Submit are enabled while locked (P1-5).
- **Settings:** token form (password, show/hide with aria-label), workspace,
  agent-connections, runtime and capability tables all degrade to named
  unavailable/token-required states. Copy states memory-only handling
  (`Settings.tsx:415-417`).

### Mission Control (47110), unlocked (same SPA session, via Settings ▸ Save)

- **Settings confirms** "Token set for this session", "Mode: single_owner_pilot",
  Runtime panel "butler not started · pilot started", Status `starting`,
  Version 0.3.5, Provider ready `true`, Pilot configured `true`
  (`mc47110-settings-after-save.png`).
- **Dashboard contradicts it in the same breath:** "Connection: **Runtime degraded**,
  Butler: **starting**", sidebar footer amber "Runtime starting / starting" — while
  Needs attention correctly reports "0 authoritative", real recent threads, and a
  real queued Forge job ("UX pass2 bounded job", 1d)
  (`mc47110-unlockedSPA-dashboard-desktop.png`). This is P0-1.
- **IDE:** now honest — warning "Chat is unavailable in this configuration: the
  owner-pilot runtime disables the isolated chat endpoint. Use Threads…" and the
  composer disables (`Ide.tsx:126-133,197,211`). "Last assessment" panel honestly
  defaults to "— / no", "honest status, not verification".
- **Agents:** real roster renders — "303 of 303", lifecycle Registered, activity/
  trust mostly Unknown/—. **Tasks:** real completed cards (4). **Threads:** real
  threads with dates; channels honestly labelled "Unverified: no verified channel
  owner mapping". **Memories:** store/search-index ready, honest empty states.
  **Skills:** "0 skills — registry is empty" (honest). **Coding:** "Coding is
  unavailable … not_configured" (honest). **Forge:** 1 queued job listed, dispatch
  server-claimed. **Observability:** partial — Runtime/Owner available, Evidence &
  Audit "unavailable" sections inline (honest but terse).
- **Evidence:** near-empty page whose main content is the tautology
  "Evidence unavailable: unavailable" (P1-4; `Evidence.tsx:143`).
- **Reload test:** after `reload()`, topbar returns to "NO OWNER TOKEN" and every
  page re-locks (`mc47110-after-reload-locked.png`) — memory-only by design
  (`stores/auth.ts:15-17`), but nothing tells the user the session ended (P1-3).
- **Network:** the only ≥400s all session were the pre-token
  `401 GET /api/health` and `401 GET /api/workspaces` (repeated by polling/focus
  refetch). No pageerrors anywhere on 47110 or 8300.

### Mission Control (8300, e2e fixture) — what a user sees there

Visually identical console (same bundle), but Dashboard says "Runtime degraded /
Butler: starting", sidebar "starting", and most panels demand an owner token —
yet Agents shows a 3-agent public roster (Ops/Coding/Research, trust/activity
Unknown) because this fixture is **not** pilot-configured (`/api/health` answers
unauthenticated). Settings shows Status `starting`, Version 0.3.5. The state never
changes over time (checked at +6s; the process has been "starting" since Dec 9).
IDE composer is enabled while locked, as on 47110 (P1-1 applies, though this
fixture's chat endpoint is the echo path, so a send here would behave differently —
not attempted). A user who lands on 8300 expecting the real console gets a degraded,
half-locked lookalike with no "fixture" labelling (P2-8)
(`mc8300-dashboard-desktop.png`, `mc8300-agents-desktop.png`).

### Mobile (390px)

Both UIs: zero horizontal overflow on every surface dumped (`scrollWidth == 390`),
pilot stacks perfectly, MC nav drawer opens/closes (hamburger + overlay + Escape,
`Sidebar.tsx:182-212`; `mc47110-mobile390-nav-open.png`). MC mobile blemishes:
the floating Butler pill overlaps the "VIEW THREADS" row
(`mc47110-locked-dashboard-mobile390.png`, P2-5), and the topbar token status
collapses to a bare amber dot — the text is `hidden sm:inline` and the dot is
`aria-hidden`, so the status is not perceivable on mobile at all (P2-6).

### Accessibility spot-checks (both UIs)

Good: skip links on both; `:focus-visible` 2px outlines verified live by Tab-walk in
pilot (blue) and MC (teal) with programmatic `outline=solid 2px`; **zero icon buttons
without an accessible name** in any dump (topbar menu/close, refresh, show/hide
token, IDE send, calendar prev/next, evidence refresh all carry aria-labels); every
sampled input/textarea/select has a `<label for>` or aria-label; `role=log`/live
regions on pilot messages + IDE transcript; `title`/meta viewport/description/lang
present on both (but MC `document.title` never changes per route, P2-2).
Contrast: sampled computed colours are mostly fine; two real sub-AA small-text items
(P2-4). Caveat: alpha-background samples (badges/nav tints) over-read as failures in
raw ratios and were excluded — only solid-background pairs are cited.

## Findings

Effort: XS <1h · S ≤½ day · M 1–2 days. "Rebuild" = `gui` source change requires
`npm run build` to regenerate `src/agency/prototype/static/mission-control/`;
pilot static files are served as-is (no build).

### P0 — broken now

| # | Symptom | User impact | Evidence | Smallest fix direction | Effort |
|---|---|---|---|---|---|
| P0-1 | Unlocked MC forever shows "Runtime degraded / Butler: starting" (Dashboard) and amber "starting" (sidebar) while pilot itself reports Ready/Provider-ready and Settings observe says "pilot started" | Owner cannot tell a working system from a broken one; trust in every health surface collapses | `mc47110-unlockedSPA-dashboard-desktop.png`; `Dashboard.tsx:157-159` maps any non-`ok` to "Runtime degraded"; `Sidebar.tsx:126-139`; live authed `/api/health` = `starting`. Root cause: 47110 process started Dec 9 10:18, before `cf7f9e0` (12:08) which already fixes this in current source — `src/agency/prototype/app.py:518-528` treats `pilot_started` as running. Frontend bundle served is current; **backend is stale** | (1) Restart the pilot service onto current code and re-verify `/api/health` → `ok` (ops step, no code). (2) Defence-in-depth UI: map `starting` → "Runtime starting" instead of "degraded" in `Dashboard.tsx` (and keep Settings wording consistent). Rebuild: only for (2) | S (restart+verify); XS label |

### P1 — misleading-but-working (affordances lie until you try them)

| # | Symptom | User impact | Evidence | Smallest fix direction | Effort |
|---|---|---|---|---|---|
| P1-1 | Locked IDE composer is live: textarea enabled, Send enables on typing, no unavailable notice (47110 **and** 8300). The unavailable notice + disabled state only appear **after** unlocking | Locked user composes a message, sends, then gets a failure — the one page that looks usable is the one that isn't (on pilot-configured servers `/api/chat` is disabled; `Ide.tsx:80-87` sends without the bearer) | `mc47110-locked-ide-typed-not-sent.png` (Send enabled under "NO OWNER TOKEN"); probe: `taDisabled:false`, Send `disabled:false` after typing. Source: `Ide.tsx:44-52` capabilities query is token-gated so `chatUnavailable` is false when locked; `:197,211` disable only on `chatUnavailable`/busy/empty | In `gui/src/routes/Ide.tsx`: treat `!token` (and capabilities pending in pilot mode) as unavailable — disable textarea/Send and show the existing Notice. Optionally route the POST through the bearer-attaching `api` client. Rebuild: yes | S |
| P1-2 | Locked Tasks page spins on "Loading tasks…" forever; search/filter controls are live above it | Looks hung/broken rather than locked; user can't tell whether to wait, reload, or sign in | `mc47110-locked-tasks-desktop.png`; queries are token-gated (`Tasks.tsx:164-176`) but the render branch checks `isPending` first (`Tasks.tsx:844-845`) with no `!token` gate — unlike Threads/Dashboard | Add the same sign-in panel used by Threads (`PilotGate`/Notice pattern) ahead of the loading branch in `gui/src/routes/Tasks.tsx`. Rebuild: yes | XS |
| P1-3 | Reload / refresh / bookmark deep-link silently drops the MC session: every page re-locks ("NO OWNER TOKEN"), no "session ended" explanation, intended page is not restored | Daily-driver friction: any refresh (or opening a Dashboard deep link like `/tasks?task=…` in a new tab) dumps the owner back to locked with zero context. Working-as-designed (memory-only token, `stores/auth.ts:15-17`) but unexplained — unlike the pilot UI, which explicitly says "Unlock again after a reload" (`pilot.html:30`) | Pass-2 reload probe: `hasNoToken:true` after reload (`mc47110-after-reload-locked.png`); pass-1 full-`goto` captures re-locked identically. Storage verified empty (by design) | Keep memory-only (do **not** persist the bearer). Add an explicit "session ended — token is memory-only" notice (Topbar/Settings) and preserve the intended route across unlock so deep links land correctly after re-entering the token. `gui/src/App.tsx`/`Sidebar.tsx` + `stores/auth.ts` notice field. Rebuild: yes | S |
| P1-4 | Unlocked Evidence is a dead end: page body is solely "Evidence unavailable: unavailable" (also on Dashboard card); the only recovery affordance is a small icon refresh | Owner gets a tautology instead of a reason (server outage? not configured? empty?) and no labelled retry in the shown state | `mc47110-unlockedSPA-evidence-desktop.png`; `Evidence.tsx:143` renders `view?.reason ?? 'not collected'` where reason is literally `unavailable`; the labelled Retry button exists only on the error branch (`Evidence.tsx:133-135`), refresh is icon-only (`:62-66`, aria-label present) | Surface the concrete reason (from observe overview evidence section) and a text-labelled Retry in the unavailable state, in `gui/src/routes/Evidence.tsx` (+ Dashboard card copy in `Dashboard.tsx:327-328`). Rebuild: yes | S |
| P1-5 | Locked Calendar lets you open the New-event form; locked Forge lets you fill and submit a work order — both fail only at submit time. (Forge *Dispatch* is correctly gated.) | Wasted form entry + confusing post-hoc error; contradicts the otherwise good locked-panel pattern | Locked dumps: Calendar "New event" enabled (`Calendar.tsx:461-465`, `openNew:139` has no token guard; notice only at `:436`); Forge `disabled={!effectiveTitle.trim() \|\| !effectiveGoal.trim() \|\| submit.isPending}` (`Forge.tsx:879`), `onSubmit:337-340` has no token guard — vs dispatch `disabled={!dispatchAllowed}` (`:494`) | Gate both write surfaces on `ownerToken` following the existing `LockedPanel` pattern (`gui/src/routes/Locked.tsx`): disable submit/new-event while locked with the sign-in notice inline. `Calendar.tsx`, `Forge.tsx`. Rebuild: yes | S |
| P1-6 | Locked Agents copy promises "The public roster remains visible" — on pilot-configured 47110 the roster is 401-gated, so the user sees "0 of 0 / No agents match this view" with active filter chips | Copy asserts data that isn't there; empty-result framing sends users searching/fiddling with filters instead of signing in | `mc47110-locked-agents-desktop.png` ("0 of 0"); copy at `Agents.tsx:381-382`. (On non-pilot 8300 the roster *is* visible — 3 agents — so the copy is right there, wrong on 47110) | Make the notice conditional: when the roster fetch failed/was auth-gated, show the token-required state (and disable filters) instead of the empty-filter state. `gui/src/routes/Agents.tsx`. Rebuild: yes | XS |

### P2 — polish / noise

| # | Symptom | User impact | Evidence | Smallest fix direction | Effort |
|---|---|---|---|---|---|
| P2-1 | Console error spam while locked: repeated `401 GET /api/health` (10–15s polls) and `/api/workspaces` (focus/reconnect refetch) | DevTools red wall undermines confidence; user-facing copy itself is honest ("token required") | Pass logs: only bad responses all session were these two 401 types. `queries.ts:59-66` `useWorkspaces` has **no** enabled-gate (contrast `:75,95` neighbours); `WorkspaceSelector` renders in every Topbar (`Sidebar.tsx:247`); refetchOnWindowFocus/Reconnect true | Gate `useWorkspaces` with `enabled: Boolean(token)`; accept or gate health polling when locked. `gui/src/components/Butler/queries.ts`. Rebuild: yes | XS |
| P2-2 | MC `document.title` is "Mission Control — The Agency" on all 14 routes | Tabs/history/bookmarks indistinguishable; screen-reader page identification relies only on the in-page H1 | Every dump: identical title; `App.tsx:114-132` PageShell never sets `document.title` | `useEffect` in PageShell to set `` `${title} — Mission Control` ``. `gui/src/App.tsx`. Rebuild: yes | XS |
| P2-3 | Pilot conversation list shows bare titles — three identical "UI live test" buttons, no date or id to disambiguate | User must click each duplicate to find the right conversation | `03-pilot-unlocked-desktop.png`; `pilot.js:1411-1415` sets `button.textContent = view.title` only (MC Threads shows dates) | Append updated-date (and/or short id) to the button label in `renderThreads`. `src/agency/prototype/static/pilot.js` — no build | XS |
| P2-4 | Small-text contrast just under WCAG AA: pilot `--text-faint #6e7a88` ≈4.4–4.45:1 on the dark bg (11–12px labels/metadata) at `pilot.css:18` (used e.g. `:253,343,370`); MC danger "Clear" text ≈4.13:1 on ink-3 | Labels/metadata are the first thing to become illegible in bright rooms / low-vision use | Live computed-colour samples (solid backgrounds only; alpha-tint samples excluded as unreliable) | Lighten pilot `--text-faint` one step (`pilot.css:18`, no build); lighten MC danger text or darken its button bg (`gui/src/index.css` tokens). Rebuild: MC only | XS |
| P2-5 | Floating Butler pill (fixed bottom-right) overlaps mobile content — covers the "VIEW THREADS" row at 390px; main content has no bottom clearance | Obscured links/buttons at the exact spot users tap next; worse with safe-area insets | `mc47110-locked-dashboard-mobile390.png`; `ButlerHost.tsx:195-197` `fixed … bottom: calc(16px + env(safe-area-inset-bottom))`, no compensating main padding | Add bottom padding to the MC scroll container (or offset the pill above a footer clearance). `gui/src/components/Butler/ButlerHost.tsx` / `App.tsx` PageShell. Rebuild: yes | XS |
| P2-6 | Mobile topbar token status is a bare coloured dot: text is `hidden sm:inline`, dot is `aria-hidden` | On a phone (and to mobile screen readers) auth state is literally not perceivable | `Sidebar.tsx:248-254`; 390px dumps show dot only | Add `sr-only` status text beside the dot. `gui/src/components/Sidebar.tsx`. Rebuild: yes | XS |
| P2-7 | Pilot unlocked page is seven stacked panels (Capabilities → Spending → Conversations/Conversation/Task status → Calculation check → Disabled list); primary composer sits mid-page, disabled tools appear before/after equally weighted | First-run overwhelm; the one job (pick conversation → type) is buried | `03-pilot-unlocked-desktop.png` (full-page) | Visual hierarchy pass only (e.g. collapse Spending/Calculation-check/Disabled under summaries) in `pilot.html`/`pilot.css` — no build. Defer unless owner finds it noisy | S |
| P2-8 | Port 8300 (e2e fixture) is indistinguishable from the real console: same branding, "Runtime degraded/starting" forever, half its panels token-gated, `/pilot` also served | Anyone opening the wrong port concludes the product is broken/degraded; support/debug confusion | `mc8300-dashboard-desktop.png`, `mc8300-agents-desktop.png`; `/api/health` on 8300 = `starting` unauthenticated, process up since Dec 9 | Label the fixture (banner or distinct title in the e2e app) and/or document port ownership in the runbook; do not present 8300 as a user surface. `src/agency/prototype/e2e_app.py` + docs. Rebuild: if banner added | S |

## What's genuinely good

- **Pilot end-to-end honesty.** Unlock → capabilities → thread select → message load →
  composer enablement all work live with zero console/network errors. Copy is
  exemplary: attempt counters explicitly "not token usage or a bill", completed ≠
  verified, `independently_verified=false` reasoning, disabled tools listed not hidden,
  spending never assumes zero/limit.
- **Bearer handling is exactly as promised, verified live and in source:** memory-only
  in both UIs (`pilot.js:804` closure; `stores/auth.ts:50-69` zustand, no persist),
  `localStorage`/`sessionStorage` empty on every surface after unlock, zero
  storage/cookie writes by grep across `gui/src` + `pilot.js`, password inputs with
  labelled show/hide in MC Settings.
- **Anti-fabrication is real now.** Dashboard counts are gated on source success with
  an explicit "no complete count is shown" warning; empty states say "no sample data
  is generated"; Skills shows a true "0 skills"; Lattice refuses fake ballots and
  demands an externally-signed grant; locked pages say "locked; no data is shown"
  instead of rendering fake controls (Coding/Memories/Evidence/Skills/Observability).
- **Accessibility basics are above average:** skip links, visible 2px focus rings,
  labelled icon buttons (none found nameless), labelled form controls, live regions,
  keyboard-operable mobile nav with Escape-to-close, zero 390px horizontal overflow
  anywhere tested.
- **Visual quality:** both UIs are coherent, professional dark consoles; MC's
  sidebar/topbar density and pilot's panel system read as one product family.

## Ranked fix list for the follow-up fix agent (≤8)

1. **Restart 47110 onto current code; verify `/api/health` → `ok`.** Then fix the
   "degraded" label mapping for `starting` (`Dashboard.tsx:157-159`). [P0-1] — ops + XS, gui rebuild for label.
2. **Gate locked IDE** (`Ide.tsx`): unavailable notice + disabled composer when no
   token / pilot-mode chat disabled, before capabilities resolve. [P1-1] — S, rebuild.
3. **Gate locked Tasks** (`Tasks.tsx:844`): sign-in panel instead of perpetual
   "Loading tasks…". [P1-2] — XS, rebuild.
4. **Gate locked write forms**: Calendar New-event and Forge Submit
   (`Calendar.tsx`, `Forge.tsx`) behind the existing LockedPanel/sign-in pattern. [P1-5] — S, rebuild.
5. **Session-ended UX for token reload** (memory-only preserved): visible notice +
   intended-route restore after unlock (`App.tsx`/`Sidebar.tsx`/`stores/auth.ts`). [P1-3] — S, rebuild.
6. **Evidence unavailable state**: concrete reason + labelled Retry
   (`Evidence.tsx:143`, `Dashboard.tsx:327`). [P1-4] — S, rebuild.
7. **Agents locked copy/state** (`Agents.tsx:381`): token-required state when roster
   is auth-gated, not "0 of 0" filter-empty. [P1-6] — XS, rebuild.
8. **Quick polish bundle**: workspaces query gate (`queries.ts:59`), per-route
   `document.title` (`App.tsx`), Butler-pill mobile clearance + sr-only token status
   (`ButlerHost.tsx`, `Sidebar.tsx`), pilot `--text-faint` + thread date suffixes
   (`pilot.css:18`, `pilot.js:1411`), label 8300 as fixture. [P2-1…8] — XS–S, MC items need rebuild, pilot items don't.

## Artifacts

- Screenshots (46): `reports/ui-audit/*.png` — pilot locked/unlocked/thread/composer
  (`01–07-pilot-*.png`), MC 47110 locked per route (`mc47110-locked-*-desktop.png`),
  MC 47110 unlocked via SPA (`mc47110-unlockedSPA-*-desktop.png`), Settings token
  flows (`mc47110-settings-*.png`, masked), post-reload lock
  (`mc47110-after-reload-locked.png`), MC 8300 (`mc8300-*.png`), 390px
  (`*-mobile390.png`, `mc47110-mobile390-nav-open.png`).
- Raw dumps: `reports/ui-audit/audit-raw.json`, `audit2-raw.json`, `summary.txt`,
  `summary2.txt`; drivers `audit.mjs`, `audit2.mjs`, `audit3.mjs`, `summarize.mjs`.
- Discarded on purpose: pass-1 `mc47110-unlocked-*.png` (full-reload captures that
  had silently re-locked — see P1-3) were deleted and replaced by the
  `unlockedSPA` set.
