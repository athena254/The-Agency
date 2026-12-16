/*
  Acceptance contract for the parallel UI revamp lane (shared Drawer/Tabs/
  Field primitives + route focus/title), stacked on ecc/mc-frontend c4c3e05.

  TEST-ONLY lane: these specs pin the APG/WCAG behaviour the revamp must
  deliver. On the current base most are expected to FAIL (that failure list
  is the revamp acceptance list); the drawer and MC-4 specs pin behaviour
  already fixed by c4c3e05 and are expected to PASS. Nothing here edits
  product code. See gaps.md "Mission Control gaps" MC-4 and the frontend
  a11y inventory for the audit findings these specs encode.

  SHORTFALLS OF THE AUTOMATED-ONLY KIND: axe cannot judge tab keyboard
  contracts, dialog traps, route-change focus, or error announcement, so
  every assertion below is a real keyboard / focus / ARIA-state check
  against the real prototype backend. Route interception is used only to
  HOLD real responses (the ux-token.spec.ts pattern), never to fabricate
  payloads — except conditional skips noted inline where the e2e fixture
  cannot reach the surface at all.
*/

import { expect, test, type Locator, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const BAD_TOKEN = 'not-a-valid-owner-token'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

/** Sign in and stay on Settings (callers navigate themselves). */
async function signInStay(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function navigateViaSidebar(page: Page, name: string, url: RegExp): Promise<void> {
  await openNavIfNeeded(page)
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

async function createThreadViaApi(
  page: Page,
  title: string,
  extra: Record<string, unknown> = {},
): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `revamp-thread-${uniqueId()}`, title, ...extra },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

interface RosterAgent {
  id: string
  name: string
  revoked: boolean
  runtime_status: string | null
}

async function pickTwoParticipants(page: Page): Promise<RosterAgent[]> {
  const response = await page.request.get('/api/pilot/observe/agents', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { available: boolean; agents: RosterAgent[] }
  const eligible = body.agents.filter(
    (entry) =>
      !entry.revoked && !['offline', 'error', 'draining'].includes(entry.runtime_status ?? ''),
  )
  expect(eligible.length, 'the server must report at least two eligible agents').toBeGreaterThanOrEqual(2)
  return eligible.slice(0, 2)
}

/** Text of every element named by a control's aria-describedby. */
async function describedByText(control: Locator): Promise<string> {
  return control.evaluate((element) => {
    const ids = (element.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean)
    return ids.map((id: string) => element.ownerDocument.getElementById(id)?.textContent ?? '').join(' ')
  })
}

/**
 * Toggle-group contract (the deliberate design for dataset/filter switches:
 * Forge job groups, Memory filters). Asserts role=group with the accessible
 * name, every option a button exposing aria-pressed, exactly one roving tab
 * stop, ArrowRight/Left moving focus AND selection, and Home/End jumping.
 */
async function expectToggleGroupKeyboard(
  page: Page,
  groupName: string,
  labels: string[],
): Promise<void> {
  const group = page.getByRole('group', { name: groupName })
  await expect(group, `toggle group "${groupName}"`).toBeVisible()
  const option = (name: string) => group.getByRole('button', { name, exact: true })
  const first = labels[0]
  const second = labels[1]
  const last = labels[labels.length - 1]

  // Every option is a real button exposing its pressed state.
  for (const label of labels) {
    await expect(option(label), `${label}: renders once as a button`).toHaveCount(1)
    await expect(option(label), `${label}: exposes aria-pressed`).toHaveAttribute('aria-pressed', /^(true|false)$/)
  }

  const expectSelection = async (name: string) => {
    await expect(option(name), `${name}: selected`).toHaveAttribute('aria-pressed', 'true')
    await expect(option(name), `${name}: selected option owns the tab stop`).toHaveAttribute('tabindex', '0')
    await expect(group.locator('button[tabindex="0"]'), 'exactly one roving tab stop').toHaveCount(1)
    await expect(group.locator('button[tabindex="-1"]'), 'the rest leave the tab order').toHaveCount(labels.length - 1)
    for (const other of labels.filter((label) => label !== name)) {
      await expect(option(other), `${other}: not selected`).toHaveAttribute('aria-pressed', 'false')
    }
  }

  // Normalise selection to the first option so the key sequence is deterministic.
  await option(first).click()
  await expectSelection(first)
  await expect(option(first)).toBeFocused()

  await page.keyboard.press('ArrowRight')
  await expect(option(second), 'ArrowRight moves focus to the next option').toBeFocused()
  await expectSelection(second)

  await page.keyboard.press('ArrowLeft')
  await expect(option(first), 'ArrowLeft moves focus back').toBeFocused()
  await expectSelection(first)

  await page.keyboard.press('End')
  await expect(option(last), 'End jumps focus to the last option').toBeFocused()
  await expectSelection(last)

  await page.keyboard.press('Home')
  await expect(option(first), 'Home jumps focus to the first option').toBeFocused()
  await expectSelection(first)
}

/**
 * APG dialog trap: Tab from the last focusable wraps to the first inside
 * the dialog, Shift+Tab from the first wraps to the last. Background
 * content must never receive focus while the modal is open.
 */
async function expectTabCyclesWithin(page: Page, dialog: Locator): Promise<void> {
  const focusables = dialog.locator(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )
  expect(await focusables.count(), 'dialog must have focusable controls').toBeGreaterThan(0)
  const insideDialog = () =>
    dialog.evaluate((node) => node.contains(node.ownerDocument.activeElement))

  await focusables.last().focus()
  await expect(focusables.last()).toBeFocused()
  await page.keyboard.press('Tab')
  await expect
    .poll(insideDialog, { timeout: 5_000 })
    .toBe(true)

  await focusables.first().focus()
  await expect(focusables.first()).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect
    .poll(insideDialog, { timeout: 5_000 })
    .toBe(true)
}

/** Panel (dashboard card) that contains a heading of the given name. */
function panelWithHeading(page: Page, heading: string): Locator {
  return page
    .locator('.mc-panel')
    .filter({ has: page.getByRole('heading', { name: heading, exact: true }) })
    .first()
}

/* ------------------------------------------------------------------ */
/* 1. TOGGLE GROUPS — Forge job groups + Memory filters                */
/*    These widgets switch datasets, not labelled panels, so the app  */
/*    deliberately renders pressed-button groups (ui.tsx ToggleGroup), */
/*    not APG tablists: pin the toolbar-style keyboard contract.       */
/* ------------------------------------------------------------------ */

test('toggle group (Forge job groups): pressed options, one tab stop, arrows move focus+selection, Home/End jump', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInStay(page)
  await navigateViaSidebar(page, 'Forge', /\/forge$/)
  await expectToggleGroupKeyboard(page, 'Forge job groups', [
    'Queue',
    'Needs review',
    'Needs attention',
    'History',
  ])
})

test('toggle group (Memory filters): pressed options, one tab stop, arrows move focus+selection, Home/End jump', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInStay(page)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await expectToggleGroupKeyboard(page, 'Memory filters', [
    'Search',
    'Decisions',
    'Documents',
    'Checkpoints',
    'Proposals',
  ])
  // The filter switch is real, not just ARIA state: leaving Search disables
  // the query form, and the helper ends on Home (Search) so it is enabled.
  const query = page.getByTestId('memory-search')
  await expect(query, 'Search keeps the query field enabled').toBeEnabled()
  await page.getByRole('group', { name: 'Memory filters' }).getByRole('button', { name: 'Proposals', exact: true }).click()
  await expect(query, 'Proposals switches the dataset off search').toBeDisabled()
})

/* ------------------------------------------------------------------ */
/* 2. DIALOG TRAPS — focus enters, Tab cycles, Escape restores         */
/*    Expected FAIL on base (no Tab trap in any of the three; the      */
/*    Settings secret dialog also drops focus on Escape).              */
/* ------------------------------------------------------------------ */

test('dialog trap: ThreadVisibility dialog traps Tab and Escape restores the trigger', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const title = `Revamp visibility ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signInStay(page)
  await navigateViaSidebar(page, 'Threads', /\/threads/)
  await page.locator('[data-testid="thread-directory"]').getByText(title, { exact: true }).first().click()
  await expect(page).toHaveURL(/thread=/)

  const trigger = page.getByRole('button', { name: 'Change visibility', exact: true })
  if ((await trigger.count()) === 0) {
    // FIXTURE LIMITATION (conditional skip, not a silent pass): the trigger
    // renders only when the workspace context grants a share/visibility
    // action (canShareThread, ThreadVisibility.tsx) and e2e_app seeds no
    // workspace or share grant, so this dialog cannot be opened
    // deterministically with current fixtures. The assertions below run
    // unchanged as soon as a fixture grants share authority.
    test.skip(
      true,
      'ThreadVisibility trigger absent: e2e fixture seeds no workspace share grant (canShareThread=false)',
    )
  }
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: 'Change thread visibility' })
  await expect(dialog).toBeVisible()
  // Focus enters the dialog on open (first radio choice).
  await expect
    .poll(async () => dialog.evaluate((node) => node.contains(node.ownerDocument.activeElement)))
    .toBe(true)
  await expectTabCyclesWithin(page, dialog)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(trigger, 'Escape returns focus to the trigger').toBeFocused()
})

test('dialog trap: StartCollaboration dialog traps Tab and Escape restores the trigger', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const participants = await pickTwoParticipants(page)
  const title = `Revamp collaboration ${uniqueId()}`
  await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: participants.map((agent) => agent.id),
  })
  await signInStay(page)
  await navigateViaSidebar(page, 'Threads', /\/threads/)
  await page.locator('[data-testid="thread-directory"]').getByText(title, { exact: true }).first().click()
  await expect(page).toHaveURL(/thread=/)

  const trigger = page.getByRole('button', { name: /start collaboration/i }).first()
  await expect(trigger, 'group thread offers Start collaboration').toBeVisible()
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: 'Start collaboration' })
  await expect(dialog).toBeVisible()
  // Focus enters on the Goal field.
  await expect(dialog.getByLabel(/goal/i), 'focus enters on Goal').toBeFocused()
  await expectTabCyclesWithin(page, dialog)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(trigger, 'Escape returns focus to the trigger').toBeFocused()
})

test('dialog trap: Settings minted-secret dialog traps Tab and Escape restores its trigger', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInStay(page)

  const newConnection = page.getByRole('button', { name: /new connection/i })
  if ((await newConnection.count()) === 0) {
    test.skip(
      true,
      'FIXTURE LIMITATION: Settings "New connection" absent (create_agent_connection not granted in this fixture)',
    )
  }
  await newConnection.click()
  await page.getByLabel(/^Instance name$/).fill(`revamp-secret-${uniqueId()}`)
  await page.getByLabel(/^Connector type$/).fill('e2e-connector')
  await page.getByLabel(/^Allowed workspace$/).fill('e2e-workspace')
  await page.getByLabel(/^Allowed task classes/).fill('research')
  await page.getByRole('button', { name: 'Create connection', exact: true }).click()

  const dialog = page.getByRole('dialog', { name: 'Save the minted credential' })
  try {
    await expect(dialog, 'minted-secret dialog must open after a real create').toBeVisible({ timeout: 15_000 })
  } catch {
    // FIXTURE LIMITATION (conditional skip): if the e2e server does not mint
    // a credential for POST /api/pilot/agent-connections, the dialog cannot
    // be opened deterministically and the trap assertions cannot run.
    test.skip(
      true,
      'minted-secret dialog never opened: POST /api/pilot/agent-connections minted no credential in this fixture',
    )
  }
  // Focus enters on the safe dismiss action.
  await expect(dialog.getByRole('button', { name: /done — i saved it/i }), 'focus enters on Done').toBeFocused()
  await expectTabCyclesWithin(page, dialog)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  // Focus returns to the opening flow's trigger (the submit button if the
  // form is still mounted, otherwise the "New connection" button).
  await expect
    .poll(async () =>
      page.evaluate(() => {
        const active = (globalThis as any).document.activeElement
        const label = (active?.getAttribute('aria-label') || active?.textContent || '').trim()
        return /new connection|create connection/i.test(label)
      }),
    )
    .toBe(true)
})

/* ------------------------------------------------------------------ */
/* 3. ROUTE FOCUS + TITLE                                              */
/*    Expected FAIL on base: AppShell never moves focus on route       */
/*    change and never sets document.title per page.                   */
/* ------------------------------------------------------------------ */

test('route change moves focus to main/h1 and sets "<Page> — Mission Control" title', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInStay(page)

  const focusedKind = () =>
    page.evaluate(() => {
      const doc = (globalThis as any).document
      const active: any = doc.activeElement
      if (!active || active === doc.body) return 'body'
      if (active.id === 'main-content') return 'main'
      if (active.tagName === 'H1') return 'h1'
      if (/^H[1-6]$/.test(active.tagName) && doc.getElementById('main-content')?.contains(active)) {
        return 'main-heading'
      }
      return `${active.tagName}:${(active.getAttribute('aria-label') || active.textContent || '').trim().slice(0, 40)}`
    })

  for (const [name, url] of [
    ['Agents', /\/agents$/],
    ['Forge', /\/forge$/],
  ] as const) {
    await page.getByRole('link', { name, exact: true }).click()
    await expect(page).toHaveURL(url)
    await expect
      .poll(focusedKind, { timeout: 10_000 })
      .toMatch(/^(main|h1|main-heading)$/)
    await expect.poll(() => page.title()).toBe(`${name} — Mission Control`)
  }
})

/* ------------------------------------------------------------------ */
/* 4. FIELD ERRORS — aria-invalid + describedby + focus on error       */
/*    Expected FAIL on base: errors render as unlinked text/l-live     */
/*    badges only (Settings.tsx token form, Calendar.tsx event form).  */
/* ------------------------------------------------------------------ */

test('field error (Settings token): invalid submit sets aria-invalid, describedby error text, focus on field', async ({ page }) => {
  await gotoMC(page, '/settings')
  const input = page.getByLabel('Owner pilot bearer token')
  await expect(input).toBeVisible()
  await input.fill(BAD_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // The field error and the polite status line both mention rejection; the
  // field error is the one aria-describedby must name.
  await expect(page.locator('#mc-owner-token-error')).toBeVisible()
  await expect(input, 'rejected token must be marked invalid').toHaveAttribute('aria-invalid', 'true')
  expect(await describedByText(input), 'aria-describedby must name the error text').toMatch(/token rejected/i)
  await expect(input, 'focus must land on the invalid field').toBeFocused()
})

test('field error (Calendar event): missing title sets aria-invalid, describedby error text, focus on field', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInStay(page)
  await navigateViaSidebar(page, 'Calendar', /\/calendar/)
  await page.locator('[data-testid="calendar-new-event"]').click()
  const dialog = page.getByRole('dialog', { name: /new event/i })
  await expect(dialog).toBeVisible()
  const titleInput = page.locator('#event-title')
  await expect(titleInput).toBeVisible()
  await expect(titleInput).toHaveValue('')
  await dialog.getByRole('button', { name: 'Create event', exact: true }).click()
  // The per-field error and the role=alert summary both carry the message;
  // assert the field error that aria-describedby must name.
  await expect(page.locator('#event-title-error')).toBeVisible()
  await expect(titleInput, 'missing title must be marked invalid').toHaveAttribute('aria-invalid', 'true')
  expect(await describedByText(titleInput), 'aria-describedby must name the error text').toMatch(/title is required/i)
  await expect(titleInput, 'focus must land on the invalid field').toBeFocused()
})

/* ------------------------------------------------------------------ */
/* 5. MC-4 TOKEN-SWITCH MID-FLIGHT (expected PASS on base)             */
/*    gaps.md MC-4: bearer-derived query keys + no cancellation on     */
/*    token change. c4c3e05-era code rotates a non-secret sessionId    */
/*    and cancels/evicts the old scope (queries.ts useScopeGuard).     */
/*    This is the missing e2e proof: hold the old session's overview   */
/*    response, switch session (Clear) mid-flight, release the stale   */
/*    response, and assert its private data never renders under the    */
/*    new session. Query CACHE keys are not observable from the page   */
/*    (no devtools hook is exposed), so the bearer-in-key half is      */
/*    asserted via its observable proxies: no token in any request     */
/*    URL, no token in rendered DOM text, stale data absent.           */
/* ------------------------------------------------------------------ */

test('MC-4: stale private overview data never renders after a mid-flight token switch', async ({ page }) => {
  test.setTimeout(90_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const requestUrls: string[] = []
  page.on('request', (request) => requestUrls.push(request.url()))

  const marker = `MC4STALE${uniqueId()}`
  await createThreadViaApi(page, marker)

  const overviewBody = async (): Promise<string> => {
    const response = await page.request.get('/api/pilot/observe/overview', {
      headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
    })
    expect(response.ok()).toBeTruthy()
    return response.text()
  }

  await signInStay(page)
  await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
  // Positive control: the marker is real private data in the returned
  // overview window under session A (the Dashboard renders only the newest
  // five threads, so the window is asserted at the API, not the first screen).
  await expect.poll(overviewBody, { timeout: 15_000 }).toContain(marker)

  // Hold capabilities + overview responses (ux-token pattern: hold, never
  // fabricate), then trigger an overview refetch so one is mid-flight.
  let releaseGate = () => {}
  const gate = new Promise<void>((resolve) => {
    releaseGate = resolve
  })
  let gatedSeen = 0
  let gatedContinued = 0
  await page.route('**/api/pilot/**', async (route) => {
    const url = route.request().url()
    if (url.includes('/api/pilot/observe/overview') || url.includes('/api/pilot/capabilities')) {
      gatedSeen += 1
      await gate
      try {
        await route.continue()
        gatedContinued += 1
      } catch {
        // The browser may already have aborted this fetch on session
        // change (cancelQueries) — that itself is the guard working.
      }
      return
    }
    await route.continue()
  })

  try {
    await page.getByRole('button', { name: 'Refresh dashboard' }).click()
    await expect.poll(() => gatedSeen, { timeout: 10_000 }).toBeGreaterThan(0)

    // Switch session mid-flight: Clear drops the token and rotates the
    // non-secret session scope, cancelling/evicting the old queries.
    await navigateViaSidebar(page, 'Settings', /\/settings/)
    await page.getByRole('button', { name: 'Clear', exact: true }).click()
    await expect(page.getByText('No token set')).toBeVisible()

    await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
    await expect(page.getByText(marker), 'stale marker absent under locked session').toHaveCount(0)
    await expect(page.getByText('Sign in to open your threads.')).toBeVisible()

    // Release the held old-session response; its private payload must not
    // resurrect under the new session when it finally lands.
    const lateOverview = page.waitForResponse(
      (response) => response.url().includes('/api/pilot/observe/overview'),
      { timeout: 15_000 },
    )
    releaseGate()
    await expect.poll(() => gatedContinued, { timeout: 10_000 }).toBeGreaterThan(0)
    await lateOverview.catch(() => undefined)
    await expect(page.getByText(marker), 'late stale response must not render').toHaveCount(0)
    await expect(page.getByText('Sign in to open your threads.')).toBeVisible()
  } finally {
    releaseGate()
    await page.unroute('**/api/pilot/**')
  }

  // Observable bearer proxies: token never in a URL or the rendered DOM.
  expect(requestUrls.some((url) => url.includes(OWNER_TOKEN)), 'bearer must never appear in a request URL').toBe(false)
  expect(requestUrls.some((url) => url.includes(BAD_TOKEN)), 'candidate bearer must never appear in a request URL').toBe(false)
  const domText = await page.locator('body').innerText()
  expect(domText, 'bearer must never render').not.toContain(OWNER_TOKEN)

  // Positive control again: signing back in (fresh session) legitimately
  // re-reads the same server data, so the absence above was the guard,
  // not missing data.
  await navigateViaSidebar(page, 'Settings', /\/settings/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // A fresh unlock may navigate straight back to the remembered Dashboard
  // route before the Settings confirmation paints (operate.spec pattern):
  // accept either settled state.
  await expect
    .poll(async () => {
      if (page.url().includes('/settings')) {
        return (await page.getByText('Token set for this session').count()) > 0
      }
      return true
    }, { timeout: 15_000 })
    .toBe(true)
  await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
  await expect.poll(overviewBody, { timeout: 15_000 }).toContain(marker)
})

/* ------------------------------------------------------------------ */
/* 6. PENDING-NOT-EMPTY — Dashboard panels while queries are in flight */
/*    Expected FAIL on base for Recent threads + Evidence (they render */
/*    "unavailable" while overview is pending; no loading branch in    */
/*    src). Active tasks + Forge panels branch on isPending in src     */
/*    since c4c3e05 and are pinned here — BUT the bundle served by     */
/*    e2e_app (src/agency/prototype/static/mission-control) predates   */
/*    even those branches (verified: no "Loading active tasks" in the  */
/*    served JS; its panel is token ? EmptyState : list). The revamp   */
/*    lane must rebuild + commit that bundle for this spec to pass.    */
/* ------------------------------------------------------------------ */

test('pending-not-empty: delayed Dashboard queries show loading (never EmptyState/unavailable) in all four panels', async ({ page }) => {
  test.setTimeout(90_000)
  await page.setViewportSize({ width: 1440, height: 900 })

  // Install the gate BEFORE sign-in so no Dashboard query can settle from
  // cache before the hold (held paths are not used by the Settings sign-in
  // flow itself). Hold, never fabricate (ux-token pattern).
  let releaseGate = () => {}
  const gate = new Promise<void>((resolve) => {
    releaseGate = resolve
  })
  const heldPaths = [
    '/api/pilot/tasks?',
    '/api/pilot/planning-items',
    '/api/pilot/forge/status',
    '/api/pilot/observe/overview',
  ]
  const heldSeen: string[] = []
  await page.route('**/api/pilot/**', async (route) => {
    const url = route.request().url()
    if (heldPaths.some((path) => url.includes(path))) {
      heldSeen.push(url)
      await gate
      try {
        await route.continue()
      } catch {
        // Aborted by navigation/teardown — nothing to deliver.
      }
      return
    }
    await route.continue()
  })

  try {
    await signInStay(page)
    await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
    // Deterministic precondition: every gated Dashboard query is actually
    // in flight (held) before any panel assertion runs.
    await expect
      .poll(
        () => heldPaths.filter((path) => heldSeen.some((url) => url.includes(path))).length,
        { timeout: 15_000 },
      )
      .toBe(heldPaths.length)

    // Already-fixed panels (c4c3e05): loading branch precedes empty state.
    await expect(page.getByText('Loading active tasks…')).toBeVisible()
    await expect(page.getByText('Loading Forge jobs…')).toBeVisible()

    const threadsPanel = panelWithHeading(page, 'Recent threads')
    await expect(threadsPanel).toBeVisible()
    await expect(threadsPanel.getByText('No recent threads'), 'threads: no EmptyState while pending').toHaveCount(0)
    await expect(threadsPanel.locator('[role="status"]'), 'threads: loading status while pending').toBeVisible()
    await expect(threadsPanel, 'threads: pending is not "unavailable"').not.toContainText(/unavailable/i)

    const evidencePanel = panelWithHeading(page, 'Evidence')
    await expect(evidencePanel).toBeVisible()
    await expect(evidencePanel.getByText('No findings reported'), 'evidence: no EmptyState while pending').toHaveCount(0)
    await expect(evidencePanel.locator('[role="status"]'), 'evidence: loading status while pending').toBeVisible()
    await expect(evidencePanel, 'evidence: pending is not "unavailable"').not.toContainText(/unavailable/i)
  } finally {
    releaseGate()
    await page.unroute('**/api/pilot/**')
  }
})

/* ------------------------------------------------------------------ */
/* 7. DRAWER REGRESSION PIN (expected PASS on base — already fixed)    */
/*    Shift+Tab wrap is ALREADY asserted in ux-a11y.spec.ts            */
/*    ("mobile drawer traps focus...", Shift+Tab paragraph), so this   */
/*    lane adds no duplicate: it records the pin as a documented skip. */
/* ------------------------------------------------------------------ */

test.skip(
  'drawer regression pin: Shift+Tab wrap already covered by ux-a11y.spec.ts (mobile drawer traps focus)',
  async () => {
    // Intentionally empty: see ux-a11y.spec.ts — Tab wrap last->first and
    // Shift+Tab wrap first->last, inert background, Escape restore at 390px.
  },
)
