/*
  Unified agents directory (U08): search over name/domain/capability, separate
  lifecycle / runtime-freshness / eligibility filters, a bounded 25-row window
  with explicit "Load more", records opened by stable ID, and a delegation
  surface that is offered only behind its reported capability.

  Runs on a dedicated agents-desktop / agents-mobile server pair. The
  POST /api/pilot/e2e/agents/seed fixture registers 306 real identities in the
  same kernel registries the production observe endpoint reads: one identity
  with no runtime record, one stale heartbeat, one revoked identity and one
  final agent searchable from the far end of the list.

  The owner token is memory-only, so every journey unlocks from the page it is
  already on and lets the app return to that remembered route - a page.goto
  after unlocking would drop the token by design.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  table: '[data-testid="agents-table"]',
  window: '[data-testid="agents-window"]',
  loadMore: '[data-testid="agents-load-more"]',
  detail: '[data-testid="agent-detail"]',
  capabilities: '[data-testid="agent-capabilities"]',
  capabilityRow: '[data-testid="agent-capabilities-row"]',
}

interface SeedResult {
  seeded: number
  unknown: string
  stale: string
  revoked: string
  last: string
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

/** Idempotent per server process; every test may ask for the same fixture. */
async function seedAgents(page: Page): Promise<SeedResult> {
  const response = await page.request.post('/api/pilot/e2e/agents/seed', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: {},
  })
  expect(response.ok(), `agent seed: ${response.status()} ${await response.text()}`).toBeTruthy()
  return (await response.json()) as SeedResult
}

/**
 * Open `route` locked, unlock in Settings, and return to the same route. The
 * app restores the remembered route after a fresh unlock (takeMcRoute).
 */
async function unlock(page: Page, route: string): Promise<void> {
  await gotoMC(page, route)
  await page.getByRole('link', { name: 'Unlock in Settings' }).first().click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  const escaped = route.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  await expect(page).toHaveURL(new RegExp(`${escaped}$`))
}

async function openSettings(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Settings', exact: true }).first().click()
  await expect(page).toHaveURL(/\/settings$/)
}

async function search(page: Page, value: string): Promise<void> {
  await page.getByLabel('Search agents').fill(value)
}

function rows(page: Page) {
  return page.locator(`${T.table} tbody tr`)
}

/** The directory paints once the roster and observe reads settle. */
async function expectDirectory(page: Page): Promise<void> {
  await expect(page.locator(T.table)).toBeVisible({ timeout: 15_000 })
}

/** The `N loaded` figure from the labelled window counter. */
async function loadedCount(page: Page): Promise<number> {
  const text = (await page.locator(T.window).innerText()) ?? ''
  const match = text.match(/·\s*(\d+)\s*loaded/)
  expect(match, `window counter must report the loaded total: ${text}`).not.toBeNull()
  return Number(match![1])
}

test.beforeEach(async ({ page }) => {
  const seeded = await seedAgents(page)
  expect(seeded.seeded, 'the fixture seeds exactly 306 identities').toBe(306)
})

test('the directory renders a bounded window and loads more explicitly', async ({ page }) => {
  await unlock(page, '/agents')
  await expectDirectory(page)

  // 306 authorized entries are loaded, but only one 25-row page is in the DOM.
  expect(await loadedCount(page)).toBeGreaterThanOrEqual(306)
  await expect(rows(page)).toHaveCount(25)
  await expect(page.locator(T.window)).toContainText('Showing 25 of')

  await page.locator(T.loadMore).click()
  await expect(rows(page)).toHaveCount(50)
  await expect(page.locator(T.window)).toContainText('Showing 50 of')

  // A changed search starts a new window instead of keeping the old page.
  await search(page, 'E2E Directory 0001')
  await expect(rows(page)).toHaveCount(1)
})

test('search reaches the last seeded agent by name and by capability', async ({ page }) => {
  const seeded = await seedAgents(page)
  await unlock(page, '/agents')
  await expectDirectory(page)

  await search(page, 'Zeta Final Directory Agent')
  await expect(rows(page)).toHaveCount(1)
  await expect(rows(page).first()).toContainText(seeded.last)

  // The capability is not a visible column, so only a capability-aware
  // search can find this row.
  await search(page, 'e2e-unique-capability')
  await expect(rows(page)).toHaveCount(1)
  await expect(rows(page).first()).toContainText(seeded.last)

  // Name search still works for a row that has no runtime record.
  await search(page, 'E2E Directory Unknown')
  await expect(rows(page)).toHaveCount(1)
  await expect(rows(page).first()).toContainText(seeded.unknown)
})

test('unknown, stale and revoked identities stay distinct', async ({ page }) => {
  const seeded = await seedAgents(page)
  await unlock(page, '/agents')
  await expectDirectory(page)

  await search(page, seeded.unknown)
  await expect(rows(page)).toHaveCount(1)
  const unknown = rows(page).first()
  await expect(unknown).toContainText('Unknown')
  await expect(unknown).not.toContainText('stale snapshot')

  await search(page, seeded.stale)
  await expect(rows(page)).toHaveCount(1)
  const stale = rows(page).first()
  await expect(stale).toContainText('Registered')
  await expect(stale).toContainText('stale snapshot')

  await search(page, seeded.revoked)
  await expect(rows(page)).toHaveCount(1)
  const revoked = rows(page).first()
  await expect(revoked).toContainText('Revoked')

  // A revoked identity opens read-only: no delegation action is offered.
  await revoked.getByRole('button').first().click()
  await expect(page.locator(T.detail)).toBeVisible()
  await expect(page.locator(T.detail)).toContainText('This identity is revoked.')
  await expect(page.locator(T.detail).locator('[data-testid="agent-message"]')).toHaveCount(0)
})

test('filters separate lifecycle, runtime freshness and eligibility', async ({ page }) => {
  const seeded = await seedAgents(page)
  await unlock(page, '/agents')
  await expectDirectory(page)

  await page.getByLabel('Lifecycle filter').selectOption('Revoked')
  await expect(rows(page).first()).toContainText('Revoked')
  const revokedRows = await rows(page).count()
  expect(revokedRows).toBeGreaterThan(0)
  for (let index = 0; index < revokedRows; index += 1) {
    await expect(rows(page).nth(index)).toContainText('Revoked')
  }

  await page.getByLabel('Lifecycle filter').selectOption('All')
  await page.getByLabel('Runtime freshness filter').selectOption('Stale')
  await expect(rows(page).first()).toContainText('stale snapshot')
  await expect(page.locator(T.table)).toContainText(seeded.stale)
  const staleRows = await rows(page).count()
  expect(staleRows).toBeGreaterThan(0)

  await page.getByLabel('Runtime freshness filter').selectOption('All')
  // The fixture reports no message eligibility, so "Can message" is honestly
  // empty rather than silently showing everyone.
  await page.getByLabel('Message eligibility filter').selectOption('Can message')
  await expect(page.getByText('No agents match this view')).toBeVisible()

  await page.getByLabel('Message eligibility filter').selectOption('Not reported')
  const reportedRows = await rows(page).count()
  expect(reportedRows).toBeGreaterThan(0)
  for (let index = 0; index < reportedRows; index += 1) {
    await expect(rows(page).nth(index).locator('td').nth(3)).toHaveText('Not reported')
  }
})

test('a record opens by stable ID, Escape returns focus and a reload reopens it', async ({ page }) => {
  const seeded = await seedAgents(page)
  await unlock(page, '/agents')
  await search(page, 'Zeta Final Directory Agent')

  const rowButton = page.locator(`#agent-row-${seeded.last} button`).first()
  await rowButton.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(new RegExp(`/agents\\?[^#]*agent=${seeded.last}`))
  await expect(page.locator(T.detail)).toBeVisible({ timeout: 15_000 })
  await expect(page.locator(T.detail)).toContainText(seeded.last)
  await expect(page.locator(T.detail)).toContainText('Purpose (role)')

  await page.keyboard.press('Escape')
  await expect(page.locator(T.detail)).toHaveCount(0)
  await expect(rowButton).toBeFocused()
  expect(new URL(page.url()).searchParams.get('agent')).toBeNull()

  // Reload drops the memory-only token; unlocking returns to the same URL and
  // the record opens by its stable ID - never by list position.
  await gotoMC(page, `/agents?agent=${seeded.last}`)
  await page.getByRole('link', { name: 'Unlock in Settings' }).first().click()
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(new RegExp(`/agents\\?agent=${seeded.last}$`))
  await expect(page.locator(T.detail)).toBeVisible({ timeout: 15_000 })
  await expect(page.locator(T.detail)).toContainText(seeded.last)
})

test('locking all authority withdraws the capability read', async ({ page }) => {
  const seeded = await seedAgents(page)
  await unlock(page, `/agents?agent=${seeded.last}`)
  await expect(page.locator(T.detail)).toBeVisible({ timeout: 15_000 })

  await page.getByRole('tab', { name: 'Capabilities' }).click()
  await expect(page.locator(T.capabilities)).toBeVisible()

  await openSettings(page)
  await page.getByRole('button', { name: 'Lock all' }).click()

  // The same stable-ID link is now inert: it names the missing authority and
  // none of the cached capability projection is reused for the record.
  await gotoMC(page, `/agents?agent=${seeded.last}`)
  await expect(page.getByText('Owner token required')).toBeVisible()
  await expect(page.locator(T.detail)).toHaveCount(0)
  await expect(page.locator(T.capabilities)).toHaveCount(0)
  await expect(page.locator(T.capabilityRow)).toHaveCount(0)
})

test('group collaboration is offered only behind its reported capability', async ({ page }) => {
  test.setTimeout(120_000)

  const agents = await page.request.get('/api/pilot/observe/agents', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  expect(agents.ok()).toBeTruthy()
  const roster = (
    (await agents.json()) as { agents: { id: string; name: string; revoked: boolean }[] }
  ).agents.filter((agent) => !agent.revoked)
  expect(roster.length, 'two eligible participants are needed').toBeGreaterThanOrEqual(2)
  // Prefer the base fixture identities: the server refuses a run for an agent
  // whose runtime record is not eligible (403), which is its own honest state.
  const research = roster.find((agent) => /^research$/i.test(agent.name)) ?? roster[0]
  const coding =
    roster.find((agent) => /^coding$/i.test(agent.name) && agent.id !== research.id) ??
    roster.find((agent) => agent.id !== research.id)!
  const participants = [research, coding]

  const created = await page.request.post('/api/pilot/threads', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: {
      request_id: `e2e-agents-group-${uniqueId()}`,
      title: `E2E agents group ${uniqueId()}`,
      kind: 'group',
      participant_agent_ids: participants.map((agent) => agent.id),
    },
  })
  expect(created.ok(), `group thread creation: ${created.status()}`).toBeTruthy()
  const threadId = ((await created.json()) as { thread: { id: string } }).thread.id

  await unlock(page, `/threads?thread=${threadId}`)
  await expect(page.getByTestId('thread-transcript')).toBeVisible()

  const capabilities = await page.request.get('/api/pilot/capabilities', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  expect(capabilities.ok()).toBeTruthy()
  const body = (await capabilities.json()) as Record<string, unknown>
  const availability = {
    ...((body.subsystems ?? {}) as Record<string, { available?: boolean } | undefined>),
    ...((body.capabilities ?? {}) as Record<string, { available?: boolean } | undefined>),
    ...((body.availability ?? {}) as Record<string, { available?: boolean } | undefined>),
  }
  const runsAvailable =
    body.enabled !== false &&
    body.ready !== false &&
    body.collaboration_runs !== false &&
    availability.collaboration_runs?.available !== false

  if (!runsAvailable) {
    // A missing or false flag is an explained read-only state, never a button.
    await expect(page.getByTestId('collaboration-unavailable')).toBeVisible()
    await expect(page.getByRole('button', { name: /start collaboration/i })).toHaveCount(0)
    return
  }

  await page.getByRole('button', { name: /start collaboration/i }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  // The thread's participants are preserved as the requested specialists.
  for (const agent of participants) {
    await expect(dialog.getByRole('checkbox', { name: new RegExp(agent.name, 'i') })).toBeChecked()
  }
  const confirm = dialog.getByRole('button', { name: /confirm and start run/i })
  await expect(confirm).toBeDisabled()
  await dialog.getByLabel(/goal/i).fill(`E2E agents collaboration ${uniqueId()}`)
  const admitted = page.waitForResponse(
    (response) => /\/runs(?:\?|$)/.test(response.url()) && response.request().method() === 'POST',
  )
  await confirm.click()
  const response = await admitted
  expect([200, 202]).toContain(response.status())
  const runId = ((await response.json()) as { id?: string }).id ?? ''
  expect(runId, 'the server must return a durable run ID').not.toBe('')
  // The result line reports the server record, not an inferred success.
  await expect(page.getByRole('status').filter({ hasText: runId }).first()).toBeVisible()
})
