/*
  Supporting screens (R15): Agents, Calendar, Observability and Settings.

  Two layers, same file:
  - The directory paging/count model (src/lib/agentDirectory.ts) is exercised
    directly. Paging is presentation over a complete loaded set (no agent
    source exposes server paging), counts are loaded-window statements, and a
    loading or failed source is never turned into a zero.
  - Live journeys on the default desktop/mobile server pair: honest directory
    counts and a 44 px row target, Calendar's planned-vs-confirmed labels with
    no empty claim before a read succeeds, Observability's component summary
    (failed components before the logs, health separate from availability,
    last success) and Settings' grouped sections.

  States the echo fixture cannot produce are named in the test comments
  instead of being faked; the model layer covers the rest.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'
import {
  clampPage,
  directoryCountLine,
  directoryPage,
  pageCount,
} from '../src/lib/agentDirectory.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/** Today as `YYYY-MM-DD` in the browser's zone (the calendar's default zone). */
function localToday(): string {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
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

async function enterOwnerToken(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

async function signIn(page: Page, name: string, url: RegExp): Promise<void> {
  await enterOwnerToken(page)
  await navigateViaSidebar(page, name, url)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

/* ------------------------------------------------------------------ */
/* Directory model                                                     */
/* ------------------------------------------------------------------ */

test('directory paging slices the loaded set and clamps out-of-range pages', () => {
  const rows = Array.from({ length: 30 }, (_, index) => `agent-${index + 1}`)
  const first = directoryPage(rows, 1)
  expect(first.page).toBe(1)
  expect(first.pageCount).toBe(2)
  expect(first.rows).toHaveLength(25)
  expect([first.start, first.end, first.total]).toEqual([1, 25, 30])

  const second = directoryPage(rows, 2)
  expect(second.rows).toEqual(rows.slice(25))
  expect([second.start, second.end]).toEqual([26, 30])
  expect(second.rows[0]).toBe('agent-26')

  // Out-of-range intent clamps instead of slicing a different record set.
  expect(directoryPage(rows, 9).page).toBe(2)
  expect(directoryPage(rows, 0).page).toBe(1)
  expect(directoryPage(rows, Number.NaN).page).toBe(1)

  const empty = directoryPage([], 4)
  expect([empty.page, empty.pageCount, empty.start, empty.end]).toEqual([1, 1, 0, 0])
})

test('directory counts never turn a loading or failed source into zero', () => {
  expect(pageCount(0)).toBe(1)
  expect(pageCount(25)).toBe(1)
  expect(pageCount(26)).toBe(2)
  expect(clampPage(3, 0)).toBe(1)

  expect(directoryCountLine('loading', 0, 0)).toBe('Loading directory…')
  expect(directoryCountLine('unavailable', 0, 0)).toBe('Directory unavailable')
  expect(directoryCountLine('loaded', 3, 3)).toBe('3 of 3 loaded')
  expect(directoryCountLine('loaded', 0, 4)).toBe('0 of 4 loaded')
  expect(directoryCountLine('loaded', 2, 5, true)).toContain('some sources unavailable')
})

/* ------------------------------------------------------------------ */
/* Agents                                                              */
/* ------------------------------------------------------------------ */

test('agents directory pages the loaded set and keeps its row target readable', async ({ page }) => {
  await signIn(page, 'Agents', /\/agents/)

  const count = page.getByTestId('agents-count')
  // The durable manifest can hold hundreds of agents, so a cold first read
  // may take a moment; the count says it is loading, never a zero.
  await expect(count).toContainText(/of \d+ loaded/, { timeout: 30_000 })
  await expect(count).not.toHaveText(/^0 of 0 loaded/)
  const loaded = Number((await count.innerText()).match(/of (\d+) loaded/)?.[1])
  expect(loaded).toBeGreaterThan(0)

  const table = page.locator('[data-testid="agents-table"]')
  const rowTarget = table.locator('tbody tr').first().getByRole('button').first()
  const box = await rowTarget.boundingBox()
  expect(box, 'agent row target').not.toBeNull()
  expect(box!.height).toBeGreaterThanOrEqual(44)

  // When the loaded set spans pages, the controls move between real slices
  // and the count keeps describing the whole loaded set.
  const next = page.getByRole('button', { name: 'Next', exact: true })
  if (await next.count()) {
    expect(loaded).toBeGreaterThan(25)
    const firstRowId = table.locator('tbody tr').first().locator('td').last()
    const idBefore = (await firstRowId.innerText()).trim()
    await expect(page.getByText(/Page 1 of \d+/)).toBeVisible()
    await next.click()
    await expect(page.getByText(/Page 2 of \d+/)).toBeVisible()
    await expect.poll(async () => (await firstRowId.innerText()).trim()).not.toBe(idBefore)
    await page.getByRole('button', { name: 'Previous', exact: true }).click()
    await expect(page.getByText(/Page 1 of \d+/)).toBeVisible()
  }

  // Search filters the loaded set and returns to its first page.
  await page.getByLabel('Search agents').fill('zzz-no-such-agent')
  await expect(page.getByText('No agents match this view')).toBeVisible()
  await expect(count).toContainText('0 of')
  await page.getByLabel('Search agents').fill('')
  await expect(table.locator('tbody tr').first()).toBeVisible()
  if (await next.count()) await expect(page.getByText(/Page 1 of \d+/)).toBeVisible()
})

/* ------------------------------------------------------------------ */
/* Calendar                                                            */
/* ------------------------------------------------------------------ */

test('calendar makes no empty claim before its read succeeds', async ({ page }) => {
  await enterOwnerToken(page)
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/pilot/calendar*', async (route) => {
    await gate
    await route.continue()
  })
  try {
    await navigateViaSidebar(page, 'Calendar', /\/calendar/)
    // While the one calendar read is held, neither layout may claim an empty
    // day or window.
    await expect(page.getByText(/No entries in this window|No entries for this date/)).toHaveCount(0)
    await expect(
      page
        .locator('[aria-label="Loading calendar"], [role="status"]:has-text("Loading calendar")')
        .first(),
    ).toBeVisible()
  } finally {
    release()
  }
  await expect(
    page.locator('[data-testid="calendar-month"], [data-testid="calendar-agenda"]').first(),
  ).toBeVisible()
})

test('calendar is locked without claiming an empty window', async ({ page }) => {
  await gotoMC(page, '/calendar')
  await expect(page.getByText(/No entries in this window|No entries for this date/)).toHaveCount(0)
  await expect(
    page
      .getByRole('status')
      .filter({ hasText: /Add an owner token in Settings to read owner-scoped calendar records/ }),
  ).toBeVisible()
})

test('calendar separates planned events and due dates from confirmed runs', async ({ page }) => {
  await signIn(page, 'Calendar', /\/calendar/)
  const date = localToday()
  const title = `E2E planned ${uniqueId()}`
  const dueTitle = `E2E deadline ${uniqueId()}`
  const headers = {
    ...authHeaders(),
    'X-Prototype-CSRF': await csrfToken(page),
    'Content-Type': 'application/json',
  }
  const endDate = new Date(`${date}T00:00:00Z`)
  endDate.setUTCDate(endDate.getUTCDate() + 1)
  const created = await page.request.post('/api/pilot/calendar/events', {
    headers,
    data: {
      request_id: `e2e-cal-${uniqueId()}`,
      title,
      all_day: true,
      date,
      end_date: endDate.toISOString().slice(0, 10),
    },
  })
  expect(created.ok(), `calendar event seed must be real: ${created.status()}`).toBeTruthy()
  const due = await page.request.post('/api/pilot/planning-items', {
    headers,
    data: { request_id: `e2e-due-${uniqueId()}`, title: dueTitle, due_date: date },
  })
  expect(due.ok(), `planning seed must be real: ${due.status()}`).toBeTruthy()
  await page.getByRole('button', { name: 'Refresh calendar' }).click()

  const planned = page.locator('[data-testid="calendar-event"]').filter({ hasText: title })
  await expect(planned.first()).toContainText('Planned event')
  await planned.first().click()
  await expect(page.getByText('Planned event (not a booking)')).toBeVisible()

  const deadline = page.locator('[data-testid="calendar-event"]').filter({ hasText: dueTitle })
  await expect(deadline.first()).toContainText('Due date')
  await deadline.first().click()
  await expect(page.getByText('Task deadline (not a booking)')).toBeVisible()

  // A confirmed scheduled occurrence is only present when the fixture
  // configures the scheduler; when it is, it must read as confirmed.
  const confirmed = page.locator('[data-testid="calendar-event"]').filter({ hasText: /Scheduled run/ })
  if (await confirmed.count()) {
    await expect(confirmed.first()).toContainText('confirmed')
  }
})

test('calendar event form keeps date and time zone with every entry', async ({ page }) => {
  await signIn(page, 'Calendar', /\/calendar/)
  await page.getByTestId('calendar-new-event').click()
  const form = page.locator('#calendar-event-form')
  await expect(form.locator('#event-start-date')).toBeVisible()
  await expect(form.locator('#event-end-date')).toBeVisible()
  // All-day entries are dates (no zone); a timed entry needs a wall time and
  // the IANA zone it is interpreted in.
  await form.getByRole('checkbox', { name: /all.day/i }).uncheck()
  await expect(form.locator('#event-start-time')).toBeVisible()
  await expect(form.locator('#event-end-time')).toBeVisible()
  await expect(form.locator('#event-zone')).toBeVisible()
  await form.getByRole('button', { name: 'Cancel', exact: true }).click()
})

/* ------------------------------------------------------------------ */
/* Observability                                                       */
/* ------------------------------------------------------------------ */

test('observability summarizes components before the logs and separates health from availability', async ({ page }) => {
  await signIn(page, 'Observability', /\/observability/)
  const summary = page.getByTestId('observe-summary')
  await expect(summary).toBeVisible()
  await expect(summary).toContainText('Runtime health')
  await expect(summary).toContainText(/\d+ of \d+ reported components readable/)
  await expect(summary).not.toContainText('0 of 0 reported components')
  const snapshot = summary.getByText('Last successful read').locator('..')
  await expect(snapshot).not.toContainText('None')

  // Every summary anchor resolves to one rendered section.
  const anchors = summary.locator('a[href^="#observe-"]')
  for (let index = 0; index < (await anchors.count()); index += 1) {
    const href = await anchors.nth(index).getAttribute('href')
    await expect(page.locator(href!)).toHaveCount(1)
  }

  // The summary is before the audit log, not after it.
  const summaryBox = await summary.boundingBox()
  const auditBox = await page.locator('#observe-audit').boundingBox()
  expect(summaryBox).not.toBeNull()
  expect(auditBox).not.toBeNull()
  expect(summaryBox!.y).toBeLessThan(auditBox!.y)
})

test('observability lists a failed component in the summary with a resolving anchor', async ({ page }) => {
  await signIn(page, 'Observability', /\/observability/)
  await page.route('**/api/pilot/observe/skills', (route) => route.abort())
  await page.getByRole('button', { name: 'Refresh observability data' }).click()

  const summary = page.getByTestId('observe-summary')
  await expect(summary).toContainText('failed to read', { timeout: 20_000 })
  const skillsLink = summary.getByRole('link', { name: 'Skills', exact: true })
  await expect(skillsLink).toBeVisible()
  await expect(page.locator('#observe-skills')).toHaveCount(1)
  await expect(page.locator('#observe-skills')).toContainText('error')
})

/* ------------------------------------------------------------------ */
/* Settings                                                            */
/* ------------------------------------------------------------------ */

test('settings groups its sections and every group link resolves', async ({ page }) => {
  await gotoMC(page, '/settings')
  const nav = page.getByRole('navigation', { name: 'Settings sections' })
  await expect(nav).toBeVisible()
  const links = nav.getByRole('link')
  await expect(links).toHaveText(['Connection', 'Workspace', 'Integrations', 'Advanced diagnostics'])
  const ids = ['settings-group-connection', 'settings-group-workspace', 'settings-group-integrations', 'settings-group-diagnostics']
  for (let index = 0; index < ids.length; index += 1) {
    await expect(links.nth(index)).toHaveAttribute('href', `#${ids[index]}`)
    await expect(page.locator(`#${ids[index]}`)).toHaveCount(1)
  }
  // Grouping keeps the read-only diagnostics last: the capability table sits
  // under Advanced diagnostics, after the connection sections.
  const diagnostics = await page.locator('#settings-group-diagnostics').boundingBox()
  const capabilities = await page
    .locator('[data-testid="capabilities-table"]')
    .boundingBox()
  expect(diagnostics).not.toBeNull()
  expect(capabilities).not.toBeNull()
  expect(capabilities!.y).toBeGreaterThan(diagnostics!.y)
})
