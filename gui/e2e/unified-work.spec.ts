/*
  U07 - Work, plans, calendar and external requests.

  Runs against the real prototype app (no mocked data). It proves the work
  surfaces keep one main landmark and one composer, that saving a plan never
  dispatches execution, that plan edits are versioned, that records open by
  stable ID, that calendar windows honour a fixed clock and time zone, that a
  partial feed is named instead of silently zeroed, that an interrupted
  submission keeps its draft and does not duplicate, that incoming machine
  requests show identity and scope and decide through the scoped endpoint,
  and that cancelling an owner task goes through the task handler. Run
  cancellation lives on the thread surface and is covered by
  collaboration.spec.ts.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const WORKSPACE = 'e2e-work-workspace'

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

async function writeHeaders(page: Page, csrf?: string): Promise<Record<string, string>> {
  return {
    ...authHeaders(),
    'X-Prototype-CSRF': csrf ?? (await csrfToken(page)),
    'Content-Type': 'application/json',
  }
}

interface PlanningRecord {
  id: string
  title: string
  status: string
  version: number
  due_date?: string | null
  priority?: string | null
  description?: string | null
}

async function seedPlanning(
  page: Page,
  data: Record<string, unknown>,
  csrf?: string,
): Promise<PlanningRecord> {
  const response = await page.request.post('/api/pilot/planning-items', {
    headers: await writeHeaders(page, csrf),
    data: { request_id: `e2e-work-plan-${uniqueId()}`, ...data },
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
    { headers: await writeHeaders(page), data: patch },
  )
  expect(response.ok(), `planning patch must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as PlanningRecord
}

interface OwnerTask {
  task_id: string
  state: string
  cancel_requested?: boolean
}

async function listTasks(page: Page): Promise<OwnerTask[]> {
  const response = await page.request.get('/api/pilot/tasks?limit=100', {
    headers: authHeaders(),
  })
  expect(response.ok(), `task list must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { tasks: OwnerTask[] }).tasks
}

async function readTask(page: Page, id: string): Promise<OwnerTask> {
  const response = await page.request.get(`/api/pilot/tasks/${encodeURIComponent(id)}`, {
    headers: authHeaders(),
  })
  expect(response.ok(), `task read must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as OwnerTask
}

interface IncomingRow {
  id: string
  state: string
  version: number
  decision: string | null
  decision_reason: string | null
  requested_by: string | null
  scope: unknown
}

async function listIncoming(page: Page): Promise<IncomingRow[]> {
  const response = await page.request.get('/api/pilot/incoming', { headers: authHeaders() })
  expect(response.ok(), `incoming list must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { items: IncomingRow[] }).items
}

interface MachineClient {
  connectionId: string
  credential: string
}

/** Provision a real external-agent connection through the owner API. */
async function provisionMachine(page: Page, name: string): Promise<MachineClient> {
  const response = await page.request.post('/api/pilot/agent-connections', {
    headers: await writeHeaders(page),
    data: {
      request_id: `e2e-work-conn-${uniqueId()}`,
      display_name: name,
      connector_type: 'codex',
      workspace_id: WORKSPACE,
      allowed_work_types: ['research'],
      allowed_resource_refs: [{ kind: 'repository', id: 'repo-e2e' }],
      request_limit: 20,
      can_cancel: false,
    },
  })
  expect(response.ok(), `connection create must be real: ${response.status()}`).toBeTruthy()
  const body = (await response.json()) as {
    connection: { id: string }
    credential: string
  }
  return { connectionId: body.connection.id, credential: body.credential }
}

/** Submit one real machine request; returns its durable receipt ID. */
async function submitMachineRequest(
  page: Page,
  credential: string,
  data: Record<string, unknown> = {},
): Promise<string> {
  const response = await page.request.post(
    `/api/agent-intake/v1/workspaces/${WORKSPACE}/requests`,
    {
      headers: { Authorization: `Bearer ${credential}`, 'Content-Type': 'application/json' },
      data: {
        request_id: `e2e-work-req-${uniqueId()}`,
        title: 'Prepare findings',
        goal: 'Summarize local caching options',
        work_type: 'research',
        ...data,
      },
    },
  )
  expect(response.status(), await response.text()).toBe(202)
  return ((await response.json()) as { receipt: { id: string } }).receipt.id
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openSurface(page: Page, label: string): Promise<void> {
  await openNavIfNeeded(page)
  await page.getByRole('link', { name: label, exact: true }).click()
}

async function openTasks(page: Page, scope: 'execution' | 'planning' | 'incoming'): Promise<void> {
  await signIn(page)
  await openSurface(page, 'Tasks')
  if (scope === 'planning') {
    await page.getByRole('button', { name: 'Planning', exact: true }).click()
    await expect(page).toHaveURL(/scope=planning/)
  }
  if (scope === 'incoming') await page.getByTestId('incoming-tab').click()
}

function storageText(page: Page): Promise<string> {
  return page.evaluate(() =>
    JSON.stringify({
      local: Object.fromEntries(Object.entries(localStorage)),
      session: Object.fromEntries(Object.entries(sessionStorage)),
    }),
  )
}

test('work surfaces keep one main landmark, one composer and a fitting page', async ({
  page,
}) => {
  for (const route of ['/', '/tasks', '/calendar']) {
    await gotoMC(page, route)
    // Exactly one main landmark: the route content, never a nested copy.
    await expect(page.locator('main, [role="main"]')).toHaveCount(1)
    const main = page.getByRole('main')
    await expect(main).toBeVisible()
    expect(
      await main.evaluate((element) => element.scrollWidth - element.clientWidth),
      `${route} must not scroll horizontally`,
    ).toBeLessThanOrEqual(1)

    // The Butler entry is the single composer surface; opening it must not
    // mount a second one, and it lives outside the main landmark.
    const launcher = page.getByTestId('butler-launcher')
    if (await launcher.isVisible()) {
      await launcher.click()
      const composers = page.locator('[data-testid$="-composer"]')
      // At most one composer, and never one nested inside the main landmark.
      expect(await composers.count()).toBeLessThanOrEqual(1)
      await expect(main.locator('[data-testid$="-composer"]')).toHaveCount(0)
      await page.keyboard.press('Escape')
      await expect(composers).toHaveCount(0)
    }
  }
})

test('saving a plan creates zero execution tasks and the loaded window stays labelled', async ({
  page,
}) => {
  const title = `E2E plan ${uniqueId()}`
  const before = new Set((await listTasks(page)).map((task) => task.task_id))
  const dispatchWrites: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'GET') return
    const path = new URL(request.url()).pathname
    if (/\/api\/pilot\/tasks|\/api\/pilot\/calculator-tasks|\/api\/(pilot\/)?forge/.test(path)) {
      dispatchWrites.push(`${request.method()} ${path}`)
    }
  })

  await openTasks(page, 'execution')
  await expect(page.getByTestId('tasks-window-note')).toContainText(/Execution window: \d+ loaded/)

  await page.getByRole('button', { name: 'New task' }).click()
  await page.getByRole('button', { name: 'Plan work' }).click()
  await page.getByLabel('Title', { exact: true }).fill(title)
  await page.getByRole('button', { name: 'Save plan', exact: true }).click()
  await expect(page.getByText('Planning item saved. It was not dispatched.')).toBeVisible()

  await page.getByRole('button', { name: 'Planning', exact: true }).click()
  const card = page.locator('[data-testid="task-card"]').filter({ hasText: title }).first()
  await expect(card).toBeVisible()
  await card.click()
  const planId = new URL(page.url()).searchParams.get('task')
  expect(planId).toBeTruthy()
  const record = await readPlanning(page, planId ?? '')
  expect(record.title).toBe(title)
  expect(record.status).toBe('backlog')
  expect(dispatchWrites, 'saving a plan must never dispatch execution or Forge work').toEqual([])
  const after = new Set((await listTasks(page)).map((task) => task.task_id))
  expect([...after].sort()).toEqual([...before].sort())

  // A loaded page is a window, not the backlog total.
  await expect(page.getByTestId('tasks-window-note')).toContainText(/Planning window: \d+ loaded/)
  await expect(page.getByTestId('tasks-count')).toContainText(/Showing \d+ of \d+ loaded\./)
})

test('a plan edit is versioned and a stale editor never overwrites the server', async ({
  page,
}) => {
  const item = await seedPlanning(page, { title: `E2E edit ${uniqueId()}`, priority: 'low' })
  await openTasks(page, 'planning')
  await page.locator(`[data-testid="task-card"][data-task-id="${item.id}"]`).click()
  await page.getByTestId('plan-edit-open').click()
  await page.locator('#plan-edit-title').fill(`${item.title} mine`)
  await page.locator('#plan-edit-due').fill('2026-12-24')
  await page.locator('#plan-edit-priority').selectOption('high')

  // A second editor advances the server version first.
  const server = await patchPlanning(page, item.id, {
    title: `${item.title} theirs`,
    version: item.version,
  })
  expect(server.version).toBe(item.version + 1)

  await page.getByTestId('plan-edit-save').click()
  const conflict = page.getByTestId('plan-edit').getByRole('status')
  await expect(conflict).toContainText(`version ${server.version}`)
  await expect(conflict).toContainText('not applied')
  expect((await readPlanning(page, item.id)).title).toBe(`${item.title} theirs`)

  await page.getByTestId('plan-edit-reapply').click()
  await expect
    .poll(async () => (await readPlanning(page, item.id)).title)
    .toBe(`${item.title} mine`)
  const applied = await readPlanning(page, item.id)
  expect(applied.due_date).toBe('2026-12-24')
  expect(applied.priority).toBe('high')
  expect(applied.version).toBe(server.version + 1)
})

test('a stable ID opens its exact record and an unknown ID selects nothing', async ({ page }) => {
  const suffix = uniqueId()
  const wanted = await seedPlanning(page, { title: `E2E link wanted ${suffix}` })
  await seedPlanning(page, { title: `E2E link other ${suffix}` })

  // A cold deep link is remembered while locked and restored on unlock.
  const unknown = `not-a-record-${suffix}`
  await gotoMC(page, `/tasks?scope=planning&task=${unknown}`)
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect.poll(() => page.url()).toContain(`task=${unknown}`)
  await expect(page.getByText(/is not in the loaded window/)).toBeVisible()
  await expect(page.getByText(/Nothing was selected/)).toBeVisible()
  await expect(page.locator('[data-testid="task-detail"]')).toHaveCount(0)
  await page.getByRole('button', { name: 'Clear selection' }).click()

  // Opening the real record is by its stable ID, never by title position.
  await openSurface(page, 'Tasks')
  await page.getByRole('button', { name: 'Planning', exact: true }).click()
  await page.locator(`[data-testid="task-card"][data-task-id="${wanted.id}"]`).click()
  await expect(page).toHaveURL(new RegExp(`task=${wanted.id}`))
  const detail = page.locator('[data-testid="task-detail"]')
  await expect(detail.getByRole('heading', { level: 2 })).toContainText(wanted.title)
  await expect(detail).not.toContainText(`E2E link other ${suffix}`)
})

test.describe('calendar across a fixed clock and time zone', () => {
  test.use({ timezoneId: 'UTC' })

  test('planned deadlines stay distinct from events and the month boundary is exact', async ({
    page,
  }) => {
    await page.clock.setFixedTime(new Date('2026-12-31T10:00:00Z'))
    const suffix = uniqueId()
    const december = await seedPlanning(page, {
      title: `E2E due december ${suffix}`,
      due_date: '2026-12-31',
    })
    const january = await seedPlanning(page, {
      title: `E2E due january ${suffix}`,
      due_date: '2027-01-01',
    })
    const eventTitle = `E2E event boundary ${suffix}`

    await signIn(page)
    await openSurface(page, 'Calendar')
    // One list for both layouts: the agenda names every entry in the window.
    const agenda = page.getByRole('button', { name: 'Agenda', exact: true })
    if ((await agenda.getAttribute('aria-pressed')) !== 'true') await agenda.click()
    await expect(page.getByText(/Showing 2026-12-01 → 2026-12-31 · UTC/)).toBeVisible()
    await expect(page.getByText('December 2026', { exact: true }).first()).toBeVisible()

    const decemberRow = page.locator('[data-testid="calendar-event"]').filter({ hasText: december.title })
    await expect(decemberRow).toBeVisible()
    await expect(decemberRow).toContainText('Due date')
    // `end` is the last included day: January 1 belongs to January only.
    await expect(
      page.locator('[data-testid="calendar-event"]').filter({ hasText: january.title }),
    ).toHaveCount(0)

    // A real planned event on the same boundary day keeps its own badge.
    await page.getByTestId('calendar-new-event').click()
    await page.getByLabel('Title', { exact: true }).fill(eventTitle)
    await page.getByRole('button', { name: 'Create event' }).click()
    const eventRow = page.locator('[data-testid="calendar-event"]').filter({ hasText: eventTitle })
    await expect(eventRow).toBeVisible()
    await expect(eventRow).toContainText('Planned event')
    await expect(decemberRow).toContainText('Due date')

    // The next month owns January 1 and nothing from December.
    await page.getByRole('button', { name: 'Next month' }).click()
    await expect(page.getByText(/Showing 2027-01-01 → 2027-01-31 · UTC/)).toBeVisible()
    await expect(
      page.locator('[data-testid="calendar-event"]').filter({ hasText: january.title }),
    ).toBeVisible()
    await expect(
      page.locator('[data-testid="calendar-event"]').filter({ hasText: december.title }),
    ).toHaveCount(0)
    await expect(
      page.locator('[data-testid="calendar-event"]').filter({ hasText: eventTitle }),
    ).toHaveCount(0)

    // Returning to December restores the date from the URL, not memory.
    await page.getByRole('button', { name: 'Previous month' }).click()
    await expect(page.getByText(/Showing 2026-12-01 → 2026-12-31 · UTC/)).toBeVisible()
    await expect(decemberRow).toBeVisible()

    // Confirmed occurrences only: an unavailable source is named, and no
    // generated cron/systemd artifact is ever rendered as a booked run.
    const artifacts = /cron|systemd|timer unit|generated schedule/i
    await expect(page.getByText(artifacts)).toHaveCount(0)
    if (await page.getByText(/run scheduling unavailable/i).count()) {
      await expect(
        page.locator('[data-testid="calendar-event"]').filter({ hasText: 'Scheduled run' }),
      ).toHaveCount(0)
    }
  })
})

test('an interrupted event submission keeps the draft and creates exactly one event', async ({
  page,
}) => {
  const title = `E2E interrupted ${uniqueId()}`
  await signIn(page)
  await openSurface(page, 'Calendar')
  await page.getByTestId('calendar-new-event').click()
  await page.getByLabel('Title', { exact: true }).fill(title)

  let aborted = false
  const abortOnce = async (route: import('@playwright/test').Route) => {
    if (!aborted && route.request().method() === 'POST') {
      aborted = true
      await route.abort('failed')
      return
    }
    await route.continue()
  }
  await page.route('**/api/pilot/calendar/events', abortOnce)
  await page.getByRole('button', { name: 'Create event' }).click()
  await expect(page.getByRole('alert').filter({ hasText: /./ }).first()).toBeVisible()
  // The draft survives the failure; nothing is created.
  await expect(page.getByLabel('Title', { exact: true })).toHaveValue(title)
  await expect(
    page.locator('[data-testid="calendar-event"]').filter({ hasText: title }),
  ).toHaveCount(0)

  await page.unroute('**/api/pilot/calendar/events', abortOnce)
  await page.getByRole('button', { name: 'Create event' }).click()
  await expect(page.locator('[data-testid="calendar-event"]').filter({ hasText: title })).toBeVisible()
  // Same request ID on retry: exactly one durable event despite two clicks.
  // The server window is capped, so read a bounded range around today.
  const today = new Date()
  const from = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - 20))
  const to = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() + 20))
  const day = (value: Date) => value.toISOString().slice(0, 10)
  const calendar = await page.request.get(
    `/api/pilot/calendar?start=${day(from)}&end=${day(to)}&time_zone=UTC`,
    { headers: authHeaders() },
  )
  expect(calendar.ok(), `calendar read must be real: ${calendar.status()}`).toBeTruthy()
  const entries = ((await calendar.json()) as { entries: { title: string }[] }).entries
  expect(entries.filter((entry) => entry.title === title)).toHaveLength(1)
})

test('a partial feed is named and the rest of the work area stays usable', async ({ page }) => {
  await signIn(page)

  // Register before Tasks mounts: the incoming feed is queried as soon as the
  // page opens, so a route added after navigation could miss the first read.
  const abortIncoming = async (route: import('@playwright/test').Route) => {
    if (route.request().method() === 'GET') {
      await route.abort('failed')
      return
    }
    await route.continue()
  }
  await page.route('**/api/pilot/incoming*', abortIncoming)
  await openSurface(page, 'Tasks')
  await page.getByTestId('incoming-tab').click()
  const alert = page.getByRole('alert').filter({ hasText: 'Incoming requests unavailable' })
  await expect(alert).toBeVisible()
  await expect(alert.getByRole('button', { name: 'Retry' })).toBeVisible()
  // Unavailable is not an empty backlog and no decision is offered on it.
  await expect(page.getByRole('button', { name: 'Accept' })).toHaveCount(0)

  // The other work sources and the shell remain usable while one feed fails.
  await page.getByRole('button', { name: 'Execution', exact: true }).click()
  await expect(page.getByRole('main')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Planning', exact: true })).toBeEnabled()

  await page.unroute('**/api/pilot/incoming*', abortIncoming)
  await page.getByTestId('incoming-tab').click()
  await alert.getByRole('button', { name: 'Retry' }).click()
  await expect(alert).toHaveCount(0)
})

test('incoming machine requests show identity and scope and decide through the scoped endpoint', async ({
  page,
}) => {
  const client = await provisionMachine(page, 'E2E Codex')
  const receiptId = await submitMachineRequest(page, client.credential, {
    title: 'Scoped research',
    goal: 'Check the cache evidence',
    resource_refs: [{ kind: 'repository', id: 'repo-e2e' }],
  })

  await openTasks(page, 'incoming')
  await page.getByRole('button', { name: `Review incoming request ${receiptId}` }).click()
  const detail = page.locator('[data-testid="incoming-detail"]')
  await expect(detail).toBeVisible()
  await expect(detail).toContainText('E2E Codex')
  await expect(detail).toContainText('Check the cache evidence')
  await expect(detail).toContainText('repository repo-e2e')
  await expect(detail).not.toContainText('[object Object]')
  await expect(detail).toContainText(client.connectionId)

  // The machine credential is never exposed to the owner UI or its storage.
  expect(await page.content()).not.toContain(client.credential)
  expect(await storageText(page)).not.toContain(client.credential)

  await detail.getByRole('button', { name: 'Accept', exact: true }).click()
  await detail.getByRole('button', { name: 'Confirm accept' }).click()
  await expect(page.getByText(/accept recorded/)).toBeVisible()
  await expect
    .poll(async () => (await listIncoming(page)).find((row) => row.id === receiptId)?.decision)
    .toBe('accept')
})

test('a stale decision is rejected, reread and never sent twice', async ({ page }) => {
  const client = await provisionMachine(page, 'E2E Codex stale')
  const receiptId = await submitMachineRequest(page, client.credential)

  await openTasks(page, 'incoming')
  await page.getByRole('button', { name: `Review incoming request ${receiptId}` }).click()
  const detail = page.locator('[data-testid="incoming-detail"]')
  await expect(detail).toBeVisible()

  // The owner decides through the API first; the open UI still holds version 1.
  const decided = await page.request.post(`/api/pilot/incoming/${receiptId}/decision`, {
    headers: await writeHeaders(page),
    data: { version: 1, decision: 'decline', reason: 'owner API decision' },
  })
  expect(decided.ok(), await decided.text()).toBeTruthy()

  await detail.getByRole('button', { name: 'Decline', exact: true }).click()
  await detail.locator('#incoming-reason').fill('UI decision that must lose')
  await detail.getByRole('button', { name: 'Confirm decline' }).click()

  const stale = page.getByRole('status').filter({ hasText: 'this request changed on the server' })
  await expect(stale).toBeVisible()
  await expect(stale).toContainText('no decision was sent twice')
  await expect(stale.getByRole('button', { name: 'Reapply decision' })).toHaveCount(0)

  const row = (await listIncoming(page)).find((item) => item.id === receiptId)
  expect(row?.decision).toBe('decline')
  expect(row?.decision_reason).toBe('owner API decision')
})

test('task cancellation goes through the owner task handler and stays distinct from stopped', async ({
  page,
}) => {
  const headers = await writeHeaders(page)
  const thread = await page.request.post('/api/pilot/threads', {
    headers,
    data: { request_id: `e2e-work-thread-${uniqueId()}`, title: `Cancel journey ${uniqueId()}` },
  })
  expect(thread.ok(), `thread seed must be real: ${thread.status()}`).toBeTruthy()
  const threadId = ((await thread.json()) as { thread: { id: string } }).thread.id
  const admitted = await page.request.post('/api/e2e/admit-owner-task', {
    headers,
    data: {
      request_id: `e2e-work-task-${uniqueId()}`,
      thread_id: threadId,
      message: 'Cancel this admitted task',
    },
  })
  expect(admitted.status(), await admitted.text()).toBe(201)
  const taskId = ((await admitted.json()) as { task_id: string }).task_id

  await openTasks(page, 'execution')
  await page.locator(`[data-testid="task-card"][data-task-id="${taskId}"]`).click()
  const detail = page.locator('[data-testid="task-detail"]')
  await expect(detail).toBeVisible()
  await detail.getByRole('button', { name: 'Cancel task' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Request cancellation' }).click()
  await expect(page.getByText(/Cancellation requested/)).toBeVisible()

  // The request is recorded first; the server may settle it to CANCELLED
  // immediately afterwards, so accept either honest state and assert the
  // matching group instead of assuming the pre-dispatch window.
  await expect
    .poll(async () => {
      const task = await readTask(page, taskId)
      return task.cancel_requested === true || task.state === 'CANCELLED'
    })
    .toBe(true)
  const task = await readTask(page, taskId)
  expect(['ADMITTED', 'RUNNING', 'CANCELLED']).toContain(task.state)
  // Stop requested is not Stopped: a live request and a settled cancellation
  // are different groups.
  const group = task.state === 'CANCELLED' ? 'stopped' : 'stop'
  await expect(
    page.locator(
      `[data-testid="task-group"][data-group-key="${group}"] [data-testid="task-card"][data-task-id="${taskId}"]`,
    ),
  ).toBeVisible()
  await expect(
    page.getByRole('heading', { name: 'Stop requested', exact: true }),
  ).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Stopped', exact: true })).toBeVisible()
})
