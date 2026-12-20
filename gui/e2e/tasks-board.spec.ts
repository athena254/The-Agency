/*
  R06 - Tasks as a Jira-inspired board.

  Runs against the real prototype app on a dedicated tasks-desktop /
  tasks-mobile server pair (playwright.config.ts) because the window journey
  seeds 100+ real planning records. Execution, planning and incoming are
  distinct data scopes; planning is the only movable source, and every move
  is a versioned PATCH that can never dispatch execution or Forge work.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

interface PlanningRecord {
  id: string
  title: string
  status: string
  version: number
  priority?: string | null
  planned_agent_id?: string | null
  due_date?: string | null
  related_resource?: { kind: string; id: string } | null
}

const T = {
  board: '[data-testid="tasks-board"]',
  list: '[data-testid="tasks-list"]',
  card: '[data-testid="task-card"]',
  detail: '[data-testid="task-detail"]',
  moveTo: '[data-testid="task-move-to"]',
  moveMobile: '[data-testid="task-move-mobile"]',
  group: '[data-testid="task-group"]',
  groupCount: '[data-testid="task-group-count"]',
  drawer: '[data-testid="task-filter-drawer"]',
  chip: '[data-testid="filter-chip"]',
  windowNote: '[data-testid="tasks-window-note"]',
  count: '[data-testid="tasks-count"]',
  conflict: '[data-testid="move-conflict"]',
}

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

async function seedPlanning(
  page: Page,
  data: Record<string, unknown>,
  csrf?: string,
): Promise<PlanningRecord> {
  const response = await page.request.post('/api/pilot/planning-items', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': csrf ?? (await csrfToken(page)),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-board-${uniqueId()}`, ...data },
  })
  expect(response.ok(), `planning create must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { item: PlanningRecord }).item
}

async function readPlanning(page: Page, id: string): Promise<PlanningRecord> {
  const response = await page.request.get(`/api/pilot/planning-items/${encodeURIComponent(id)}`, {
    headers: authHeaders(),
  })
  expect(response.ok(), `planning read must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as PlanningRecord
}

async function patchPlanning(
  page: Page,
  id: string,
  patch: Record<string, unknown>,
): Promise<PlanningRecord> {
  const response = await page.request.patch(
    `/api/pilot/planning-items/${encodeURIComponent(id)}`,
    {
      headers: {
        ...authHeaders(),
        'X-Prototype-CSRF': await csrfToken(page),
        'Content-Type': 'application/json',
      },
      data: patch,
    },
  )
  expect(response.ok(), `planning patch must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as PlanningRecord
}

/** Every owner planning record across pages, exactly as the server serves them. */
async function listPlanning(page: Page): Promise<PlanningRecord[]> {
  const items: PlanningRecord[] = []
  let cursor: string | null = null
  for (let guard = 0; guard < 20; guard += 1) {
    const query = `limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`
    const response = await page.request.get(`/api/pilot/planning-items?${query}`, {
      headers: authHeaders(),
    })
    expect(response.ok(), `planning list must be real: ${response.status()}`).toBeTruthy()
    const body = (await response.json()) as {
      items: PlanningRecord[]
      next_cursor: string | null
    }
    items.push(...body.items)
    cursor = body.next_cursor
    if (!cursor) break
  }
  return items
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

async function openTasks(
  page: Page,
  scope: 'execution' | 'planning' | 'incoming' = 'execution',
): Promise<void> {
  await signIn(page)
  await openNavIfNeeded(page)
  await page.getByRole('link', { name: 'Tasks', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks/)
  if (scope === 'planning') {
    await page.getByRole('button', { name: 'Planning', exact: true }).click()
    await expect(page).toHaveURL(/scope=planning/)
  }
  if (scope === 'incoming') await page.getByTestId('incoming-tab').click()
}

function cardFor(page: Page, id: string) {
  return page.locator(`${T.card}[data-task-id="${id}"]`)
}

/** Seed one admitted owner task (no execution) for the execution scope. */
async function seedAdmittedTask(page: Page): Promise<void> {
  const headers = { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) }
  const thread = await page.request.post('/api/pilot/threads', {
    headers,
    data: { request_id: `e2e-tasks-thread-${uniqueId()}`, title: `Tasks board ${uniqueId()}` },
  })
  expect(thread.ok(), `thread seed must be real: ${thread.status()}`).toBeTruthy()
  const threadId = ((await thread.json()) as { thread: { id: string } }).thread.id
  const admitted = await page.request.post('/api/e2e/admit-owner-task', {
    headers,
    data: {
      request_id: `e2e-tasks-task-${uniqueId()}`,
      thread_id: threadId,
      message: 'Tasks board execution card',
    },
  })
  expect(admitted.status(), await admitted.text()).toBe(201)
}

test('planning moves target the stable ID, survive reload and never dispatch execution', async ({
  page,
}) => {
  test.setTimeout(90_000)
  const base = `E2E similar ${uniqueId()}`
  const first = await seedPlanning(page, { title: `${base} alpha` })
  const due = '2026-12-31'
  const second = await seedPlanning(page, {
    title: `${base} beta`,
    due_date: due,
    priority: 'high',
    planned_agent_id: 'coding',
    related_resource: { kind: 'planning_item', id: first.id },
  })
  const dispatchWrites: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'GET') return
    const path = new URL(request.url()).pathname
    if (/\/api\/pilot\/tasks|\/api\/(pilot\/)?forge/.test(path)) {
      dispatchWrites.push(`${request.method()} ${path}`)
    }
  })

  await openTasks(page, 'planning')
  const secondCard = cardFor(page, second.id)
  await expect(secondCard).toBeVisible()
  const timeZone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone)
  await expect(secondCard).toContainText(`Due ${due}`)
  await expect(secondCard).toContainText(timeZone)
  await expect(secondCard).toContainText('Priority high')
  await expect(secondCard).toContainText('Planned: coding')
  await expect(secondCard).toContainText('Source: planning_item')

  await secondCard.click()
  const detail = page.locator(T.detail)
  await expect(detail.getByRole('heading', { level: 2 })).toContainText(second.title)
  await expect(detail).toContainText(`planning_item · ${first.id}`)
  await page.locator(T.moveTo).selectOption('ready')

  await expect.poll(async () => (await readPlanning(page, second.id)).status).toBe('ready')
  expect(
    (await readPlanning(page, first.id)).status,
    'the similarly titled sibling must not move',
  ).toBe('backlog')
  expect(dispatchWrites, 'a planning move must never dispatch execution or Forge work').toEqual([])

  // Reload proof: the bearer is memory-only, so unlock again and let the
  // remembered /tasks?scope=planning&task=… entry reopen the exact record.
  const expected = new URL(page.url())
  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  if (page.url().includes('/settings')) await page.goBack()
  await expect.poll(() => page.url()).toContain(`${expected.pathname}${expected.search}`)
  await expect(page.locator(T.detail)).toContainText(second.title)
  await expect(page.locator(T.detail)).toContainText('ready')
})

test('a second editor wins the version race without being overwritten', async ({ page }) => {
  const item = await seedPlanning(page, { title: `E2E conflict ${uniqueId()}` })
  await openTasks(page, 'planning')
  await cardFor(page, item.id).click()
  await expect(page.locator(T.detail)).toBeVisible()

  const server = await patchPlanning(page, item.id, { status: 'ready', version: item.version })
  expect(server.status).toBe('ready')
  expect(server.version).toBe(item.version + 1)

  // The view still holds the version it observed; its move must be rejected.
  await page.locator(T.moveTo).selectOption('done')
  const conflict = page.locator(T.conflict)
  await expect(conflict).toBeVisible()
  await expect(conflict).toContainText('ready')
  await expect(conflict).toContainText('not applied')
  await expect(conflict.getByRole('button', { name: /apply my move/i })).toBeVisible()

  const after = await readPlanning(page, item.id)
  expect(after.status, 'the UI must not overwrite the second editor').toBe('ready')
  expect(after.version).toBe(server.version)
  await expect(page.locator(T.moveTo)).toHaveValue('ready')

  await conflict.getByRole('button', { name: /discard/i }).click()
  await expect(conflict).toHaveCount(0)
})

test('search by ID, zero results, clear filters and Back keep the filter state', async ({
  page,
}) => {
  const wanted = await seedPlanning(page, {
    title: `E2E search ${uniqueId()}`,
    planned_agent_id: 'coding',
  })
  await patchPlanning(page, wanted.id, { status: 'ready', version: wanted.version })
  const other = await seedPlanning(page, {
    title: `E2E search ${uniqueId()}`,
    planned_agent_id: 'research',
  })

  await openTasks(page, 'planning')
  const search = page.getByRole('textbox', { name: 'Search tasks' })
  await search.fill(wanted.id)
  await expect(cardFor(page, wanted.id)).toBeVisible()
  await expect(cardFor(page, other.id)).toHaveCount(0)
  await expect(page.locator(T.count)).toContainText('Showing 1 of')

  await search.fill(`no-such-${uniqueId()}`)
  await expect(page.getByText('No tasks match the current search and filters')).toBeVisible()
  await page.getByRole('button', { name: 'Clear filters' }).click()
  await expect(search).toHaveValue('')
  await expect(cardFor(page, wanted.id)).toBeVisible()
  await expect(cardFor(page, other.id)).toBeVisible()

  // Status stays a first-class selector; agent lives in the drawer.
  await page.locator('#task-status').selectOption('ready')
  await expect(page.locator(T.chip).filter({ hasText: 'Status: Ready' })).toBeVisible()
  await expect(cardFor(page, other.id)).toHaveCount(0)

  await page.getByRole('button', { name: /filters/i }).click()
  await expect(page.locator(T.drawer)).toBeVisible()
  await page.locator('#task-agent').selectOption('coding')
  await expect(page.locator(T.chip).filter({ hasText: 'Agent: coding' })).toBeVisible()
  await expect(cardFor(page, wanted.id)).toBeVisible()

  // Closing the inspector keeps every filter.
  await cardFor(page, wanted.id).click()
  await expect(page.locator(T.detail)).toBeVisible()
  await page.locator(T.detail).getByRole('button', { name: 'Close details' }).click()
  await expect(page.locator(T.detail)).toHaveCount(0)
  expect(new URL(page.url()).searchParams.get('status')).toBe('ready')
  expect(new URL(page.url()).searchParams.get('assignee')).toBe('coding')
  await expect(page.locator(T.chip)).toHaveCount(2)

  // Back from an opened record returns to the filtered board, not an unfiltered one.
  await cardFor(page, wanted.id).click()
  await expect(page.locator(T.detail)).toBeVisible()
  await page.goBack()
  await expect(page.locator(T.detail)).toHaveCount(0)
  expect(new URL(page.url()).searchParams.get('status')).toBe('ready')
  expect(new URL(page.url()).searchParams.get('assignee')).toBe('coding')
})

test('the last scope and Board/List choice come back after leaving Tasks', async ({ page }) => {
  await openTasks(page)
  await page.getByRole('button', { name: 'Planning', exact: true }).click()
  await page.getByRole('button', { name: 'List', exact: true }).click()
  await expect(page).toHaveURL(/scope=planning/)
  await expect(page.getByRole('button', { name: 'List', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )

  await openNavIfNeeded(page)
  await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
  await expect(page).toHaveURL(/\/mission-control\/?$/)
  await openNavIfNeeded(page)
  await page.getByRole('link', { name: 'Tasks', exact: true }).click()

  await expect(page.getByRole('button', { name: 'Planning', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await expect(page.getByRole('button', { name: 'List', exact: true })).toHaveAttribute(
    'aria-pressed',
    'true',
  )
  await expect(page.locator(T.list)).toBeVisible()
})

test('only planning cards drag, and drag uses the same versioned move', async ({
  page,
}, testInfo) => {
  test.skip(testInfo.project.name.includes('mobile'), 'drag is a desktop shortcut; phones use Move')
  const item = await seedPlanning(page, { title: `E2E drag ${uniqueId()}` })
  await openTasks(page, 'planning')
  const card = cardFor(page, item.id)
  await expect(card).toHaveAttribute('draggable', 'true')

  const patchBodies: { status?: string; version?: number }[] = []
  page.on('request', (request) => {
    if (
      request.method() === 'PATCH' &&
      request.url().includes(`/api/pilot/planning-items/${item.id}`)
    ) {
      patchBodies.push(request.postDataJSON() as { status?: string; version?: number })
    }
  })

  const dataTransfer = await page.evaluateHandle('new DataTransfer()')
  await card.dispatchEvent('dragstart', { dataTransfer })
  const target = page.locator(`${T.group}[data-group-key="done"]`)
  await target.dispatchEvent('dragover', { dataTransfer })
  await target.dispatchEvent('drop', { dataTransfer })

  await expect.poll(async () => (await readPlanning(page, item.id)).status).toBe('done')
  expect(patchBodies, 'one versioned PATCH, the same mutation Move to uses').toHaveLength(1)
  expect(patchBodies[0]).toMatchObject({ status: 'done', version: item.version })
})

test('phones use the list, a status selector, counts and an explicit Move action', async ({
  page,
}, testInfo) => {
  test.skip(!testInfo.project.name.includes('mobile'), 'phone layout only')
  const item = await seedPlanning(page, { title: `E2E phone ${uniqueId()}` })
  await openTasks(page, 'planning')

  await expect(page.locator(T.list)).toBeVisible()
  await expect(page.locator('#task-status')).toBeVisible()
  const backlog = page.locator(`${T.group}[data-group-key="backlog"]`)
  await expect(backlog.locator(T.groupCount)).toHaveText(/[1-9]/)
  await expect(cardFor(page, item.id)).toHaveAttribute('draggable', 'false')

  const move = page.locator(`${T.moveMobile}[data-task-id="${item.id}"]`)
  await expect(move).toBeVisible()
  await move.selectOption('in_progress')
  await expect.poll(async () => (await readPlanning(page, item.id)).status).toBe('in_progress')
  await expect(
    page.locator(`${T.group}[data-group-key="in_progress"] ${T.card}[data-task-id="${item.id}"]`),
  ).toBeVisible()
})

test('execution cards are never draggable and Stop requested stays distinct from Stopped', async ({
  page,
}) => {
  await seedAdmittedTask(page)
  await openTasks(page)
  const card = page.locator(T.card).first()
  await expect(card).toBeVisible()
  await expect(card).toHaveAttribute('draggable', 'false')
  await expect(page.getByRole('heading', { name: 'Stop requested', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Stopped', exact: true })).toBeVisible()
  await expect(page.locator(T.moveMobile)).toHaveCount(0)
})

test('Incoming keeps its own scope and an honest empty state', async ({ page }) => {
  await openTasks(page, 'incoming')
  await expect(page).toHaveURL(/scope=incoming/)
  await expect(page.getByText('No incoming requests')).toBeVisible()
  await expect(page.locator('[data-testid="incoming-table"]')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Accept' })).toHaveCount(0)
})

test('window counts stay honest and a bounded planning page is labelled', async ({ page }) => {
  test.setTimeout(240_000)
  const prefix = `E2E window ${uniqueId()}`
  const csrf = await csrfToken(page)
  for (let index = 0; index < 101; index += 10) {
    const batch = Array.from({ length: Math.min(10, 101 - index) }, (_, offset) =>
      seedPlanning(page, { title: `${prefix} ${String(index + offset).padStart(3, '0')}` }, csrf),
    )
    await Promise.all(batch)
  }

  await openTasks(page, 'planning')
  await page.getByRole('textbox', { name: 'Search tasks' }).fill(prefix)
  await expect(page.locator(T.windowNote)).toContainText('more exist on the server')
  const backlog = page.locator(`${T.group}[data-group-key="backlog"]`)
  await expect(backlog.locator(T.groupCount)).toHaveText('100')
  await expect(page.locator(T.card)).toHaveCount(100)

  const apiMatches = (await listPlanning(page)).filter((item) => item.title.startsWith(prefix))
  expect(apiMatches, 'all 101 seeded records exist on the server').toHaveLength(101)

  await page.getByRole('button', { name: 'Load more planning items' }).click()
  await expect(backlog.locator(T.groupCount)).toHaveText(String(apiMatches.length))
  await expect(page.locator(T.windowNote)).not.toContainText('more exist on the server')
  await expect(page.locator(T.count)).toContainText(`Showing ${apiMatches.length} of`)
})
