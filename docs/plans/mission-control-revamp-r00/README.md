# R00 baseline record · Mission Control revamp

**Task** R00 "Establish a reliable baseline" from
[the Flash UI plan](../2026-12-16-mission-control-revamp.md).
**Revision** local `main` at `16fb805` plus the uncommitted working tree; the
served static bundle was not rebuilt (the original baseline is kept).
**Environment** Windows, PowerShell 5.1, Python 3.12.15 (`.venv`), Node 26.13.0,
ports 18951–18958 free, `PLAYWRIGHT_BROWSERS_PATH` pinned and `LOCALAPPDATA`
redirected to a temp dir. `PYTHON_DOTENV_DISABLED=1`.

## Artifacts

- `gui/e2e/control-contracts.md` — living control table (seeded in R00).
- `gui/e2e/fixtures.md` — disposable fixture catalogue and known fixture gaps.
- `artifacts/` — copied Playwright `error-context.md` files (page snapshots)
  from the runs below. Temp run dirs: `%TEMP%\tmps5fr2hbh`,
  `%TEMP%\tmpicsm76ta`, `%TEMP%\tmp87onf055`, `%TEMP%\tmpkf0ryj94`,
  `%TEMP%\tmpk1tib0z1`, `%TEMP%\tmpejd75hmc` (ephemeral; traces live there
  until the temp cleanup).

## Commands

Each isolation run used a fresh data dir and ports:

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:AGENCY_PYTHON = (Resolve-Path ..\.venv\Scripts\python.exe).Path
$run = & $env:AGENCY_PYTHON -c 'import tempfile; print(tempfile.mkdtemp())'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:LOCALAPPDATA 'ms-playwright'
$env:LOCALAPPDATA = $run
$env:AGENCY_E2E_PORT = '18951'
$env:AGENCY_E2E_MOBILE_PORT = '18952'
node node_modules/@playwright/test/cli.js test <spec> [--grep <case>] [--project <name>] --workers=1 --reporter=list --output="$run/artifacts"
```

Suite-order run (five affected spec files, two workers):

```powershell
node node_modules/@playwright/test/cli.js test e2e/operate.spec.ts e2e/pages.spec.ts e2e/revamp-a11y.spec.ts e2e/shell.spec.ts e2e/unified-core.spec.ts --workers=2 --reporter=list --output="$run/artifacts"
```

## Results

| # | Run | Result |
|---|---|---|
| 1 | `shell.spec.ts` dashboard journey, mobile, isolated | **FAIL** 30.2 s timeout at `shell.spec.ts:56` clicking link "Settings" |
| 2 | `pages.spec.ts` Lattice/Forge journey, mobile, isolated | PASS 2.6 s |
| 3 | `unified-core.spec.ts` continuity, both projects, isolated | PASS 2 (5.4 s / 5.5 s) |
| 4 | `revamp-a11y.spec.ts` MC-4 token switch, both projects, isolated | PASS 2 (4.3 s / 3.6 s) |
| 5 | `operate.spec.ts` axe loop (4 viewports × 2 projects), isolated | PASS 8 (3.4 min) |
| 6 | Minimal repro: deadline journey + axe 1440 desktop | **FAIL 2** (see below) |
| 7 | Suite order, 5 spec files, 2 workers | **89 passed, 9 failed, 4 skipped** (6.9 min) |

Run 7 failures:

- `operate.spec.ts:349` planning Move to — desktop and mobile
- `operate.spec.ts:439` task deadline — desktop
- `operate.spec.ts:902` axe 1440×900 and 1024×768 — desktop and mobile (`/calendar: label-content-name-mismatch`)
- `pages.spec.ts:37` Forge region ambiguity — mobile
- `shell.spec.ts:38` dashboard Settings link timeout — mobile

Run 7 skips (4): ThreadVisibility dialog trap (desktop and mobile; no share
grant fixture) and the documented duplicate drawer pin (desktop and mobile).

## Causes from evidence

1. **Calendar axe (4 failures, reproduced).** The day button at
   `gui/src/routes/Calendar.tsx:670` has `aria-label="16, December 2026, 1 entries"`
   while its visible content includes the entry title. WCAG 2.5.3
   (label in name) fails → `label-content-name-mismatch`. Data-dependent: with
   an empty calendar the loop passes. Deterministic repro is run 6 (seed one
   dated item, then axe).
2. **Calendar event locators (`operate.spec.ts:349`, `:439`).** The month cell
   renders the title as plain text without `data-testid="calendar-event"`; that
   test ID exists on event list rows only, and the agenda is date-selected.
   When the seeded due date is not "today" (UTC vs display zone), the locator
   times out. Test-side ordering/date assumption; snapshot shows the event on
   day 16 while the agenda for 2026-12-17 is empty.
3. **Forge region ambiguity (`pages.spec.ts:37`, mobile).** With a populated
   queue the page exposes region "Forge jobs" (section) and region "Forge jobs
   table" (scroll container). `getByRole('region', { name: 'Forge jobs' })`
   matches both by substring → strict-mode violation. Passes alone on the empty
   fixture. Test-side locator; use the exact outer name and assert the nested
   table separately.
4. **Dashboard Settings link (`shell.spec.ts:38`, mobile).** At 390 px the
   navigation is a closed drawer: the snapshot contains only the "Open
   navigation" button, no Settings link. The phone layout is one pane at a time
   by design, so the journey must open the drawer first (as `operate.spec.ts`
   already does). No cross-account disclosure.
5. **MC-4 and continuity (4 audit failures, not reproduced).** Both passed in
   isolation and in suite order this run. They remain open per the audit until
   independently explained; the audit saw them only under full-suite load
   (owner quota / race sensitive).

## Unresolved evidence

- The audit's full-suite count (178/10/4) was not re-run end to end; this run
  covered only the five affected spec files.
- Traces were retained in the temp run dirs listed above but not archived.
- Owner-token expiry and owner sign-out are untested (fixture bearer never
  expires).
- The Calendar axe check does not seed entries itself; it only fails because an
  earlier test leaves a dated item behind.

**Next task** R01 · Repair broken journeys before restyling.
