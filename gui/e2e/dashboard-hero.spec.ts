/*
  Dashboard as hero (R04).

  Two layers, same file:
  - The priority function (src/lib/dashboardHero.ts) is exercised directly
    with seeded states: every bucket in priority order, equal timestamps,
    duplicate records, missing time, 51 records in a bounded window, one
    unavailable source, no usable source and the honest empty state. No
    browser is involved, so these run unchanged on desktop and mobile.
  - The live journeys run against a dedicated server pair (playwright.config.ts
    dashboard-desktop/dashboard-mobile) because they assert the fresh empty
    state first, then seed records in declaration order. Each test unlocks in
    its own browser context: the owner bearer is memory-only by design.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'
import {
  dashboardModel,
  windowNoteText,
  type DashboardRecord,
  type DashboardSource,
  type DashboardSourceId,
  type HeroBucket,
} from '../src/lib/dashboardHero.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const BAD_TOKEN = 'not-a-valid-owner-token'

const SOURCE_LABELS: Record<DashboardSourceId, string> = {
  'owner-snapshot': 'Owner snapshot',
  'observed-tasks': 'Observed tasks',
  'forge-jobs': 'Forge jobs',
  'pilot-tasks': 'Execution tasks',
  'planning-items': 'Planning items',
  evidence: 'Evidence',
}

function source(id: DashboardSourceId, state: DashboardSource['state'], extra: Partial<DashboardSource> = {}): DashboardSource {
  return { id, label: SOURCE_LABELS[id], state, ...extra }
}

const requiredSources = (state: DashboardSource['state'] = 'available') => [
  source('owner-snapshot', state),
  source('observed-tasks', state),
  source('forge-jobs', state),
]

function record(over: Partial<DashboardRecord> & { id: string }): DashboardRecord {
  return {
    source: 'pilot-tasks',
    bucket: 'working',
    title: `Record ${over.id}`,
    at: '2026-12-20T00:00:00Z',
    href: `/tasks?task=${over.id}`,
    ...over,
  }
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/* ------------------------------------------------------------------ */
/* Priority function: seeded states, no browser                        */
/* ------------------------------------------------------------------ */

test.describe('dashboard hero priority', () => {
  const buckets: HeroBucket[] = ['uncertain', 'review', 'blocked', 'working', 'conversation']
  const actions: Record<HeroBucket, string> = {
    uncertain: 'Check outcome',
    review: 'Review candidate',
    blocked: 'Inspect failure',
    working: 'Follow work',
    conversation: 'Continue conversation',
  }

  test('locked outranks every record state and offers the verified unlock flow', () => {
    const model = dashboardModel({
      locked: true,
      sources: requiredSources(),
      records: [record({ id: 'urgent', bucket: 'uncertain' })],
    })
    expect(model.hero.state).toBe('locked')
    expect(model.hero.record).toBeNull()
    expect(model.hero.action).toEqual({ label: 'Unlock in Settings', to: '/settings' })
  })

  test('each bucket wins over every lower one, in the documented order', () => {
    for (let index = 0; index < buckets.length - 1; index += 1) {
      const high = buckets[index]
      const low = buckets[index + 1]
      // The lower record sorts first by ID on purpose: priority is the bucket.
      const model = dashboardModel({
        locked: false,
        sources: requiredSources(),
        records: [
          record({ id: 'a-lower', bucket: low }),
          record({ id: 'z-higher', bucket: high }),
        ],
      })
      expect(model.hero.state, `${high} outranks ${low}`).toBe(high)
      expect(model.hero.record?.id).toBe('z-higher')
    }
  })

  test('each state names its one primary action and the exact record destination', () => {
    for (const bucket of buckets) {
      const model = dashboardModel({
        locked: false,
        sources: requiredSources(),
        records: [record({ id: 'record-1', bucket })],
      })
      expect(model.hero.state).toBe(bucket)
      expect(model.hero.action).toEqual({ label: actions[bucket], to: '/tasks?task=record-1' })
    }
  })

  test('equal timestamps tie-break on the stable ID, not the input order', () => {
    const model = dashboardModel({
      locked: false,
      sources: requiredSources(),
      records: [
        record({ id: 'b-record', bucket: 'uncertain', at: '2026-12-20T10:00:00Z' }),
        record({ id: 'a-record', bucket: 'uncertain', at: '2026-12-20T10:00:00Z' }),
      ],
    })
    expect(model.hero.record?.id).toBe('a-record')
  })

  test('the latest valid timestamp wins inside a bucket', () => {
    const model = dashboardModel({
      locked: false,
      sources: requiredSources(),
      records: [
        record({ id: 'older', bucket: 'blocked', at: '2026-12-19T10:00:00Z' }),
        record({ id: 'newer', bucket: 'blocked', at: '2026-12-20T10:00:00Z' }),
      ],
    })
    expect(model.hero.record?.id).toBe('newer')
  })

  test('missing or invalid time sorts after a real timestamp, never as now', () => {
    for (const at of [null, 'not-a-date']) {
      const model = dashboardModel({
        locked: false,
        sources: requiredSources(),
        records: [
          record({ id: 'a-no-time', bucket: 'uncertain', at }),
          record({ id: 'z-dated', bucket: 'uncertain', at: '2026-12-20T10:00:00Z' }),
        ],
      })
      expect(model.hero.record?.id, `at=${String(at)}`).toBe('z-dated')
    }
  })

  test('duplicates merge only on identical source and ID', () => {
    const model = dashboardModel({
      locked: false,
      sources: requiredSources(),
      records: [
        record({ id: 'same', source: 'pilot-tasks', bucket: 'working' }),
        record({ id: 'same', source: 'pilot-tasks', bucket: 'working' }),
        record({ id: 'same', source: 'observed-tasks', bucket: 'working' }),
      ],
    })
    expect(model.hero.record).not.toBeNull()
    expect(model.continueWorking.map((row) => row.source).sort()).toEqual([
      'observed-tasks',
      'pilot-tasks',
    ])
  })

  test('51 records stay a bounded window: one hero, three rows, no global total', () => {
    const records = Array.from({ length: 51 }, (_, index) =>
      record({
        id: `task-${String(index).padStart(2, '0')}`,
        at: `2026-12-20T00:${String(index % 60).padStart(2, '0')}:00Z`,
      }),
    )
    const model = dashboardModel({
      locked: false,
      sources: requiredSources(),
      records,
      windows: [{ label: 'Execution tasks', loaded: 50 }],
    })
    expect(model.hero.record).not.toBeNull()
    expect(model.continueWorking).toHaveLength(3)
    expect(model.windowNotes).toEqual(['Execution tasks: loaded 50; the server may hold more.'])
    expect(model.windowNotes.join(' ')).not.toContain('51')
    expect(windowNoteText({ label: 'Forge jobs', loaded: 5, total: 12 })).toBe(
      'Forge jobs: showing 5 of 12.',
    )
  })

  test('one unavailable source is named beside the hero and never counted as zero', () => {
    const withoutRecords = dashboardModel({
      locked: false,
      sources: [
        source('owner-snapshot', 'available'),
        source('observed-tasks', 'available'),
        source('forge-jobs', 'unavailable', { reason: '503 — The service is unavailable.' }),
      ],
      records: [],
    })
    expect(withoutRecords.hero.state).toBe('partial')
    expect(withoutRecords.hero.action).toEqual({ label: 'Retry', retry: true })
    expect(withoutRecords.hero.detail).toContain('Forge jobs')
    expect(withoutRecords.hero.title).not.toContain('What should the Agency work on?')

    const withRecord = dashboardModel({
      locked: false,
      sources: [
        source('owner-snapshot', 'available'),
        source('observed-tasks', 'available'),
        source('forge-jobs', 'unavailable', { reason: '503' }),
      ],
      records: [record({ id: 'kept', bucket: 'working' })],
    })
    expect(withRecord.hero.state).toBe('working')
    expect(withRecord.sourceFailures.map((entry) => entry.id)).toEqual(['forge-jobs'])
  })

  test('no usable source offers Retry with the source details', () => {
    const model = dashboardModel({
      locked: false,
      sources: [
        source('owner-snapshot', 'unavailable', { reason: '401' }),
        source('observed-tasks', 'unavailable', { reason: '401' }),
        source('forge-jobs', 'unavailable', { reason: '503' }),
      ],
      records: [],
    })
    expect(model.hero.state).toBe('unavailable')
    expect(model.hero.title).toBe("Couldn't load your workspace")
    expect(model.hero.detail).toContain('Owner snapshot: 401')
    expect(model.hero.detail).toContain('Forge jobs: 503')
    expect(model.hero.action).toEqual({ label: 'Retry', retry: true })
  })

  test('a pending source shows loading, never an empty claim', () => {
    const model = dashboardModel({
      locked: false,
      sources: [source('owner-snapshot', 'available'), source('forge-jobs', 'loading')],
      records: [],
    })
    expect(model.hero.state).toBe('loading')
    expect(model.hero.action).toBeNull()
  })

  test('all required sources loaded and empty offers one way to start', () => {
    const model = dashboardModel({ locked: false, sources: requiredSources(), records: [] })
    expect(model.hero.state).toBe('empty')
    expect(model.hero.action).toEqual({ label: 'Start a conversation', to: '/threads' })

    const noChat = dashboardModel({
      locked: false,
      sources: requiredSources(),
      records: [],
      chat: { available: false, reason: 'Direct chat is not reported.' },
    })
    expect(noChat.hero.action).toEqual({ label: 'Open Threads', to: '/threads' })
    expect(noChat.hero.detail).toContain('Direct chat is not reported.')
  })
})

/* ------------------------------------------------------------------ */
/* Live journeys (isolated server pair)                                */
/* ------------------------------------------------------------------ */

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `dashboard-thread-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function createPlanningItem(
  page: Page,
  title: string,
  patch: { status?: string; planned_agent_id?: string } = {},
): Promise<string> {
  const headers = {
    ...authHeaders(),
    'X-Prototype-CSRF': await csrfToken(page),
    'Content-Type': 'application/json',
  }
  const created = await page.request.post('/api/pilot/planning-items', {
    headers,
    data: { request_id: `dashboard-plan-${uniqueId()}`, title },
  })
  expect(created.ok(), `real planning creation: ${created.status()}`).toBeTruthy()
  const item = ((await created.json()) as { item: { id: string; version: number } }).item
  if (Object.keys(patch).length > 0) {
    const updated = await page.request.patch(`/api/pilot/planning-items/${item.id}`, {
      headers,
      data: { ...patch, version: item.version },
    })
    expect(updated.ok(), `real planning update: ${updated.status()}`).toBeTruthy()
  }
  return item.id
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function openRoute(page: Page, name: string, url: RegExp): Promise<void> {
  if (url.test(page.url())) return
  await openNavIfNeeded(page)
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

/** Unlock from the locked hero and return to the remembered Dashboard. */
async function unlockFromDashboard(page: Page): Promise<void> {
  await gotoMC(page)
  await page
    .getByTestId('dashboard-hero')
    .getByRole('link', { name: 'Unlock in Settings' })
    .click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(/\/mission-control\/?$/)
}

let conversationTitle = ''

test('a locked dashboard leads with one unlock action and no private groups', async ({ page }) => {
  await gotoMC(page)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'locked')
  await expect(hero.getByRole('heading', { level: 2, name: 'Unlock your workspace' })).toBeVisible()
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Unlock in Settings')
  await expect(primary).toHaveAttribute('href', /\/settings$/)

  await expect(page.getByTestId('continue-working')).toHaveCount(0)
  await expect(page.getByTestId('what-changed')).toHaveCount(0)
  await expect(page.getByRole('main')).toHaveCount(1)
  await expect(
    page.locator('[data-testid="butler-composer"]:visible, [data-testid="thread-composer"]:visible'),
  ).toHaveCount(0)
})

test('an unlocked, empty workspace offers one way to start and shows freshness', async ({ page }) => {
  await unlockFromDashboard(page)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'empty', { timeout: 15_000 })
  await expect(
    hero.getByRole('heading', { level: 2, name: 'What should the Agency work on?' }),
  ).toBeVisible()
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Start a conversation')
  await expect(primary).toHaveAttribute('href', /\/threads$/)

  // Freshness is the server snapshot age and the client fetch time, labelled.
  const freshness = page.getByTestId('dashboard-freshness')
  await expect(freshness).toContainText(/Snapshot .*ago/)
  await expect(freshness).toContainText(/Fetched .*ago/)
  await expect(page.getByRole('button', { name: 'Refresh dashboard' })).toBeVisible()
})

test('one unavailable source is named beside the hero, then Retry re-reads it', async ({ page }) => {
  await gotoMC(page)
  await page.route('**/api/pilot/forge/status', (route) => route.abort('failed'))
  await unlockFromDashboard(page)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'partial', { timeout: 20_000 })
  await expect(hero).toContainText('Forge jobs')
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Retry')
  // Never the empty claim while a source is missing.
  await expect(hero).not.toContainText('What should the Agency work on?')

  await page.unroute('**/api/pilot/forge/status')
  await primary.click()
  await expect(hero).toHaveAttribute('data-hero-state', 'empty', { timeout: 20_000 })
})

test('an expired token is reported, dropped, and never becomes private data', async ({ page }) => {
  await unlockFromDashboard(page)
  await expect(page.getByTestId('dashboard-hero')).toHaveAttribute('data-hero-state', 'empty', {
    timeout: 15_000,
  })
  await page.route('**/api/pilot/**', (route) =>
    route.fulfill({
      status: 401,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'expired' }),
    }),
  )
  await page.getByRole('button', { name: 'Refresh dashboard' }).click()
  // A 401 is a dead credential: the shared pilot error handling drops it and
  // the page returns to the honest lock instead of retrying it or painting
  // cached private content as if it were live.
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'locked', { timeout: 20_000 })
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Unlock in Settings')
  await expect(page.getByTestId('continue-working')).toHaveCount(0)
  await expect(page.getByTestId('what-changed')).toHaveCount(0)

  // Recovery in the same session: re-unlock and the dashboard reads again.
  await page.unroute('**/api/pilot/**')
  await openRoute(page, 'Settings', /\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await openRoute(page, 'Dashboard', /\/mission-control\/?$/)
  await expect(page.getByTestId('dashboard-hero')).toHaveAttribute('data-hero-state', 'empty', {
    timeout: 15_000,
  })
})

test('a recent conversation continues to its exact thread and Back restores the hero', async ({
  page,
}) => {
  conversationTitle = `E2E hero thread ${uniqueId()}`
  const threadId = await createThreadViaApi(page, conversationTitle)
  await unlockFromDashboard(page)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'conversation', { timeout: 15_000 })
  await expect(hero).toHaveAttribute('data-record-id', threadId)
  await expect(hero.getByRole('heading', { level: 2, name: conversationTitle })).toBeVisible()
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Continue conversation')
  await expect(primary).toHaveAttribute('href', new RegExp(`/threads\\?thread=${threadId}$`))

  await primary.click()
  await expect(page).toHaveURL(new RegExp(`/threads\\?thread=${threadId}$`))
  await page.goBack()
  await expect(page).toHaveURL(/\/mission-control\/?$/)
  await expect(page.getByTestId('dashboard-hero')).toHaveAttribute(
    'data-hero-state',
    'conversation',
  )
  await expect(page.getByTestId('dashboard-hero')).toContainText(conversationTitle)
})

test('work in progress follows the exact planning record', async ({ page }) => {
  const title = `E2E hero plan ${uniqueId()}`
  const itemId = await createPlanningItem(page, title, {
    status: 'in_progress',
    planned_agent_id: 'research',
  })
  await unlockFromDashboard(page)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'working', { timeout: 15_000 })
  await expect(hero).toHaveAttribute('data-record-id', itemId)
  await expect(hero.getByRole('heading', { level: 2, name: title })).toBeVisible()
  await expect(hero).toContainText('planned research')
  const primary = hero.locator('.mc-btn-primary')
  await expect(primary).toHaveCount(1)
  await expect(primary).toHaveText('Follow work')
  await expect(primary).toHaveAttribute(
    'href',
    new RegExp(`/tasks\\?scope=planning&task=${itemId}$`),
  )

  await primary.click()
  await expect(page).toHaveURL(new RegExp(`/tasks\\?scope=planning&task=${itemId}$`))
  await expect(page.getByTestId('task-detail')).toContainText(title, { timeout: 15_000 })
})

test('a full planning window is labelled, never rendered as a total', async ({ page }) => {
  for (let index = 0; index < 51; index += 1) {
    await createPlanningItem(page, `E2E window item ${index} ${uniqueId()}`)
  }
  await unlockFromDashboard(page)
  const notes = page.getByTestId('dashboard-window-notes')
  await expect(notes).toContainText('Planning items: loaded 50; the server may hold more.', {
    timeout: 15_000,
  })
  await expect(notes).not.toContainText('51')
  await expect(page.getByText(/51 planning/i)).toHaveCount(0)
})

test('Lock all returns to the locked hero without private content', async ({ page }) => {
  await unlockFromDashboard(page)
  await openRoute(page, 'Settings', /\/settings$/)
  await page.getByRole('button', { name: 'Lock all' }).click()
  await expect(page.getByText('No token set')).toBeVisible()
  await openRoute(page, 'Dashboard', /\/mission-control\/?$/)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'locked')
  await expect(page.getByTestId('continue-working')).toHaveCount(0)
  await expect(page.getByTestId('what-changed')).toHaveCount(0)
  if (conversationTitle) await expect(page.getByText(conversationTitle)).toHaveCount(0)
})

test('a rejected token stays a rejection and never becomes a private dashboard', async ({
  page,
}) => {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(BAD_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token rejected', { exact: true })).toBeVisible()
  await openRoute(page, 'Dashboard', /\/mission-control\/?$/)
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'locked')
  await expect(page.getByTestId('continue-working')).toHaveCount(0)
})
