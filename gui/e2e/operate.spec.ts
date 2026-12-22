import { AxeBuilder } from '@axe-core/playwright'
import { expect, test, type Locator, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  agentsTable: '[data-testid="agents-table"]',
  agentMessage: '[data-testid="agent-message"]',
  tasksBoard: '[data-testid="tasks-board"]',
  tasksList: '[data-testid="tasks-list"]',
  taskCard: '[data-testid="task-card"]',
  taskDetail: '[data-testid="task-detail"]',
  taskMoveTo: '[data-testid="task-move-to"]',
  calendarMonth: '[data-testid="calendar-month"]',
  calendarAgenda: '[data-testid="calendar-agenda"]',
  calendarEvent: '[data-testid="calendar-event"]',
  calendarNewEvent: '[data-testid="calendar-new-event"]',
  forgeQueue: '[data-testid="forge-queue"]',
  forgeDispatch: '[data-testid="forge-dispatch"]',
  forgeWorkOrder: '[data-testid="forge-work-order"]',
  forgeRepoMap: '[data-testid="forge-repo-map"]',
  repoMapResults: '[data-testid="repo-map-results"]',
  repoMapDetail: '[data-testid="repo-map-detail"]',
  capabilitiesTable: '[data-testid="capabilities-table"]',
  needsAttention: '[data-testid="needs-attention"]',
  launcher: '[data-testid="butler-launcher"]',
  composer: '[data-testid="butler-composer"]',
  send: '[data-testid="butler-send"]',
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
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

async function signIn(page: Page, name: string, url: RegExp): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
  await navigateViaSidebar(page, name, url)
}

async function reSignInAfterReload(page: Page, expectedUrl: URL): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // A fresh unlock returns to the remembered route by design; accept the
  // confirmation or that return (both only happen after the token is
  // accepted), then only go back if Settings is still showing.
  await expectTokenAccepted(page)
  if (page.url().includes('/settings')) await page.goBack()
  await expect
    .poll(() => page.url())
    .toMatch(new RegExp(`${expectedUrl.pathname.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}.*`))
}

/** Re-enter the in-memory bearer through a client-side Settings visit so a
 *  browser Back returns to the same document (and keeps the deep link). */
async function reSignInInPlace(page: Page): Promise<void> {
  const expected = page.url()
  await openNavIfNeeded(page)
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page).toHaveURL(/\/settings/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  if (page.url().includes('/settings')) {
    await page.goBack()
  } else {
    // The unlock already returned to the remembered route; step back over
    // the Settings entry it was pushed from so callers keep their history.
    await page.goBack()
    await expect(page).toHaveURL(/\/settings/)
    await page.goBack()
  }
  await expect.poll(() => page.url()).toBe(expected)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function fetchTasks(page: Page): Promise<unknown> {
  const response = await page.request.get('/api/pilot/tasks?limit=100', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  return await response.json()
}

/** Seed one admitted owner task so Board/List compare real cards, not an empty state. */
async function seedAdmittedTask(page: Page): Promise<void> {
  const headers = { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) }
  const thread = await page.request.post('/api/pilot/threads', {
    headers,
    data: { request_id: `e2e-board-${uniqueId()}`, title: `Board parity ${uniqueId()}` },
  })
  expect(thread.ok(), `thread seed must be real: ${thread.status()}`).toBeTruthy()
  const threadId = ((await thread.json()) as { thread: { id: string } }).thread.id
  const admitted = await page.request.post('/api/e2e/admit-owner-task', {
    headers,
    data: { request_id: `e2e-board-task-${uniqueId()}`, thread_id: threadId, message: 'Board parity task' },
  })
  expect(admitted.status(), await admitted.text()).toBe(201)
}

async function skipIfServerUnavailable(page: Page, key: string, feature: string): Promise<void> {
  const response = await page.request.get('/api/pilot/capabilities', { headers: authHeaders() })
  if (!response.ok()) return
  const body = (await response.json()) as Record<string, unknown>
  const availability = {
    ...((body.subsystems ?? {}) as Record<string, unknown>),
    ...((body.capabilities ?? {}) as Record<string, unknown>),
    ...((body.availability ?? {}) as Record<string, unknown>),
  }
  const entry = availability[key] as { available?: boolean; reason?: string } | boolean | undefined
  const explicitlyFalse =
    body.enabled === false ||
    body.ready === false ||
    body[key] === false ||
    entry === false ||
    (typeof entry === 'object' && entry !== null && entry.available === false) ||
    (Array.isArray(body.disabled) && body.disabled.includes(key))
  const reason = typeof entry === 'object' && entry ? (entry.reason ?? 'no reason given') : 'explicit server flag'
  test.skip(explicitlyFalse, `${feature} is explicitly unavailable in the server capability response (${key}: ${reason})`)
}

interface RepositoryMapProbe {
  job_id: string
  attempt: number
  view: string
  status: 'unavailable' | 'building' | 'ready' | 'failed'
  reason: string | null
  results: { id: string; label: string; path: string | null; line: number | null }[]
  edges: { source: string; target: string; relation: string; confidence: string }[]
  truncated: boolean
}

/** Probe the real read endpoint; 404/405/501 means the feature is not served. */
async function probeRepositoryMap(
  page: Page,
  jobId: string,
  attempt: number,
  view: 'base' | 'candidate' = 'base',
): Promise<RepositoryMapProbe | null> {
  const url = `/api/pilot/forge/jobs/${encodeURIComponent(jobId)}/attempts/${attempt}/repository-map?view=${view}`
  const response = await page.request.get(url, { headers: authHeaders() })
  if ([404, 405, 501].includes(response.status())) return null
  expect(response.ok(), `repository-map probe must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as RepositoryMapProbe
}

async function seededMapState(
  page: Page,
  jobId: string,
  attempt: number,
): Promise<RepositoryMapProbe> {
  const state = await probeRepositoryMap(page, jobId, attempt)
  expect(state, 'the seeded repository-map read endpoint must be served').not.toBeNull()
  expect(state!.status, `map reason: ${state!.reason ?? 'none'}`).toBe('ready')
  expect(state!.results.length).toBeGreaterThan(0)
  return state!
}

interface ForgeStatusRow {
  job_id: string
  title: string
  state: string
  attempts: number
  lease_gen: number
}

interface SeededForgeMap {
  jobId: string
  attempt: number
  leaseGeneration: number
}

const SEED_TITLE_PREFIX = 'E2E repo map seed '

async function forgeStatusRows(page: Page): Promise<ForgeStatusRow[]> {
  const response = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { status: { recent: ForgeStatusRow[] } }
  return body.status.recent
}

/**
 * Real-job fixture for the graph journey: submit through the pilot API, let
 * the real dispatcher claim it, read the fence from status/dispatch, then
 * publish a valid synthetic snapshot through the E2E-only seed route. Fails
 * loudly — never skips — when any step does not work.
 */
async function ensureSeededForgeMap(page: Page): Promise<SeededForgeMap> {
  test.setTimeout(180_000)
  let job = (await forgeStatusRows(page)).find(
    (row) => row.title.startsWith(SEED_TITLE_PREFIX) && row.attempts >= 1,
  )
  if (!job) {
    const title = `${SEED_TITLE_PREFIX}${uniqueId()}`
    const csrf = await csrfToken(page)
    const headers = { ...authHeaders(), 'X-Prototype-CSRF': csrf }
    const created = await page.request.post('/api/pilot/forge/jobs', {
      headers,
      data: {
        request_id: uniqueId(),
        title,
        task: 'Inspect the bounded echo fixture.',
        acceptance: ['map'],
      },
    })
    expect([200, 201, 202]).toContain(created.status())
    await expect
      .poll(async () => (await forgeStatusRows(page)).find((row) => row.title === title)?.job_id ?? '', {
        timeout: 20_000,
      })
      .toMatch(/^[0-9a-f-]{16,}$/)
    const jobId = (await forgeStatusRows(page)).find((row) => row.title === title)!.job_id
    const awaitDispatchIdle = async () => {
      await expect.poll(async () => {
        const response = await page.request.get('/api/pilot/forge/dispatch', {
          headers: authHeaders(),
        })
        expect(response.ok()).toBeTruthy()
        return ((await response.json()) as { running: boolean }).running
      }, { timeout: 90_000 }).toBe(false)
    }
    // A claim receipt appears before the worker settles. Wait for settlement
    // before asking the gateway to claim another job.
    await awaitDispatchIdle()
    for (let round = 0; round < 4 && !job; round += 1) {
      const dispatch = await page.request.post('/api/pilot/forge/dispatch', {
        headers,
        data: {},
      })
      expect(dispatch.status(), await dispatch.text()).toBe(202)
      await awaitDispatchIdle()
      job =
        (await forgeStatusRows(page)).find(
          (row) => row.job_id === jobId && row.attempts >= 1,
        )
    }
    expect(job, `the real dispatcher must claim the seeded job ${jobId}`).toBeTruthy()
  }

  for (const view of ['base', 'candidate'] as const) {
    const response = await page.request.post('/api/e2e/seed-repository-map', {
      headers: authHeaders(),
      data: {
        job_id: job!.job_id,
        attempt: job!.attempts,
        lease_generation: job!.lease_gen,
        view,
      },
    })
    expect(response.ok(), `seed ${view}: ${response.status()} ${await response.text()}`).toBeTruthy()
  }
  await expect
    .poll(async () => {
      const response = await page.request.get(
        `/api/pilot/forge/jobs/${encodeURIComponent(job!.job_id)}/attempts/${job!.attempts}/repository-map?view=base`,
        { headers: authHeaders() },
      )
      if (!response.ok()) return `http-${response.status()}`
      return ((await response.json()) as RepositoryMapProbe).status
    }, { timeout: 20_000 })
    .toBe('ready')
  return { jobId: job!.job_id, attempt: job!.attempts, leaseGeneration: job!.lease_gen }
}

async function openForgeMap(page: Page): Promise<{
  jobId: string
  attempt: number
  panel: Locator
}> {
  await signIn(page, 'Forge', /\/forge/)
  const seeded = await ensureSeededForgeMap(page)
  await page.getByLabel('Inspect job by ID').fill(seeded.jobId)
  await page.getByRole('button', { name: 'Inspect', exact: true }).click()
  const detail = page.getByRole('region', { name: 'Selected Forge job' })
  await expect(detail).toBeVisible()
  await detail.getByRole('tab', { name: 'Repository Map' }).click()
  const panel = page.locator(T.forgeRepoMap)
  await expect(panel).toBeVisible()
  await expect
    .poll(() => Number(new URL(page.url()).searchParams.get('attempt')))
    .toBe(seeded.attempt)
  return { jobId: seeded.jobId, attempt: seeded.attempt, panel }
}

function seriousAxeViolations(violations: { impact?: string | null; id: string }[]): string[] {
  return violations
    .filter((violation) => violation.impact === 'critical' || violation.impact === 'serious')
    .map((violation) => violation.id)
}

function normalizeCards(values: string[]): string[] {
  return values.map((value) => value.replace(/\s+/g, ' ').trim()).sort()
}

test('Board and List show the same tasks and keep view, scope and filters in the URL', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await seedAdmittedTask(page)
  await signIn(page, 'Tasks', /\/tasks/)

  await expect(page.locator(T.tasksBoard)).toBeVisible()
  const boardCards = normalizeCards(await page.locator(T.tasksBoard).locator(T.taskCard).allInnerTexts())

  await page.getByRole('button', { name: 'List', exact: true }).click()
  await expect(page.locator(T.tasksList)).toBeVisible()
  expect(new URL(page.url()).searchParams.get('view')).toBe('list')
  const listCards = normalizeCards(await page.locator(T.tasksList).locator(T.taskCard).allInnerTexts())
  expect(listCards).toEqual(boardCards)

  await page.getByRole('button', { name: /planning/i }).first().click()
  expect(new URL(page.url()).searchParams.get('scope')).toBe('planning')

  const beforeFilter = page.url()
  const selects = page.locator('select')
  if (await selects.count()) {
    await selects.first().selectOption({ index: 1 })
  } else {
    await page.getByRole('button', { name: /status|filter/i }).first().click()
    await page.getByRole('option', { name: /queued|running|ready|active/i }).first().click()
  }
  expect(page.url()).not.toBe(beforeFilter)

  const expected = new URL(page.url())
  await reSignInAfterReload(page, expected)
  expect(new URL(page.url()).searchParams.toString()).toBe(expected.searchParams.toString())
})

test('a planning Move to never changes authoritative execution state', async ({ page }) => {
  const title = `E2E plan ${uniqueId()}`
  const dueDate = new Date().toISOString().slice(0, 10)
  const created = await page.request.post('/api/pilot/planning-items', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: {
      request_id: `e2e-plan-${uniqueId()}`,
      title,
      due_date: dueDate,
    },
  })
  expect(created.ok(), `planning create must be real: ${created.status()}`).toBeTruthy()

  await page.setViewportSize({ width: 1440, height: 900 })
  const executionWrites: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && /\/api\/pilot\/tasks(?:\?|$)/.test(request.url())) {
      executionWrites.push(request.postData() ?? '')
    }
  })

  await signIn(page, 'Calendar', /\/calendar/)
  await expect(page.locator(`${T.calendarMonth}, ${T.calendarAgenda}`).first()).toBeVisible()
  const dueDay = page.locator(`[data-cal-day="${dueDate}"]`)
  if (await page.locator(T.calendarMonth).count()) {
    await expect(dueDay).toBeVisible()
    await dueDay.click()
  }
  await page.locator(T.calendarEvent).filter({ hasText: title }).first().click()
  await page.getByRole('link', { name: 'Open planning item' }).click()
  await expect(page).toHaveURL(/scope=planning/)
  await page.locator(T.taskDetail).getByRole('button', { name: /close/i }).first().click()
  await expect(page.locator(T.taskDetail)).toBeHidden()
  const card = page.locator(T.taskCard).filter({ hasText: title }).first()
  await expect(card).toBeVisible()
  await expect(card).toContainText(/backlog/i)
  await card.click()
  await expect(page.locator(T.taskDetail)).toBeVisible()
  await page.locator(T.taskDetail).locator(T.taskMoveTo).selectOption('ready')

  await expect(page.locator(T.tasksBoard).getByRole('heading', { name: 'Ready', exact: true })).toBeVisible()
  await expect(page.locator(T.taskCard).filter({ hasText: title }).first()).toContainText(/ready/i)
  expect(executionWrites).toEqual([])
  expect(
    JSON.stringify(await fetchTasks(page)),
    'the planning item never appears as an execution task',
  ).not.toContain(title)
})

test('a task opens in the URL and focus returns to its card on close', async ({ page }) => {
  await signIn(page, 'Tasks', /\/tasks/)
  const card = page.locator(T.taskCard).first()
  await expect(card).toBeVisible()
  const cardTitle = (await card.locator('span').first().innerText()).trim()
  await card.click()
  await expect(page.locator(T.taskDetail)).toBeVisible()
  expect(new URL(page.url()).searchParams.has('task')).toBe(true)

  const close = page.locator(T.taskDetail).getByRole('button', { name: /close/i }).first()
  if (await close.count()) await close.click()
  else await page.keyboard.press('Escape')
  await expect(page.locator(T.taskDetail)).toBeHidden()
  await expect(page.locator(T.taskCard).filter({ hasText: cardTitle }).first()).toBeFocused()
})

test('calendar owner events support create, edit and confirmed delete', async ({ page }) => {
  await signIn(page, 'Calendar', /\/calendar/)
  const title = `E2E event ${uniqueId()}`
  const edited = `${title} edited`

  await page.locator(T.calendarNewEvent).click()
  const createDialog = page.getByRole('dialog')
  await createDialog.getByLabel(/title/i).fill(title)
  const allDay = createDialog
    .getByRole('checkbox', { name: /all.day/i })
    .or(createDialog.getByRole('switch', { name: /all.day/i }))
  if (await allDay.count()) await allDay.first().check()
  await createDialog.getByRole('button', { name: /create|save/i }).first().click()
  await expect(page.locator(T.calendarEvent).filter({ hasText: title })).toBeVisible()

  await page.locator(T.calendarEvent).filter({ hasText: title }).first().click()
  await page.getByRole('button', { name: 'Edit event' }).click()
  const editDialog = page.getByRole('dialog')
  await editDialog.getByLabel(/title/i).fill(edited)
  await editDialog.getByRole('button', { name: /save|apply/i }).first().click()
  await expect(page.locator(T.calendarEvent).filter({ hasText: edited })).toBeVisible()

  await page.locator(T.calendarEvent).filter({ hasText: edited }).first().click()
  await page.getByRole('button', { name: /delete/i }).first().click()
  const confirmDialog = page.getByRole('dialog')
  await expect(confirmDialog).toContainText(/confirm|delete/i)
  await expect(confirmDialog.getByRole('button', { name: 'Cancel', exact: true })).toBeFocused()
  const confirm = confirmDialog.getByRole('button', { name: 'Delete event', exact: true })
  await page.keyboard.press('Tab')
  await expect(confirm).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator(T.calendarEvent).filter({ hasText: edited })).toHaveCount(0)
})

test('a task deadline is linked from Calendar and keeps its date across a display-zone change', async ({ page }) => {
  const title = `E2E deadline ${uniqueId()}`
  const date = new Date().toISOString().slice(0, 10)
  const response = await page.request.post('/api/pilot/planning-items', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `e2e-deadline-${uniqueId()}`, title, due_date: date },
  })
  expect(response.ok(), `planning endpoint must be real: ${response.status()}`).toBeTruthy()
  const itemId = ((await response.json()) as { item: { id: string } }).item.id
  await signIn(page, 'Calendar', /\/calendar/)

  await expect(page.locator(`${T.calendarMonth}, ${T.calendarAgenda}`).first()).toBeVisible()
  const day = page.locator(`[data-cal-day="${date}"]`)
  if (await page.locator(T.calendarMonth).count()) {
    await expect(day).toBeVisible()
    await day.click()
  }
  const deadline = page.locator(T.calendarEvent).filter({ hasText: title })
  await expect(deadline).toBeVisible()
  await expect(deadline).toContainText(/due date/i)
  // Preserve the selected date when returning from the planning item.
  const textBefore = await deadline.innerText()
  await deadline.first().click()
  await page.getByRole('link', { name: 'Open planning item' }).click()
  await expect(page).toHaveURL(new RegExp(`scope=planning.*task=${itemId}`))
  await page.goBack()

  const zone = page.getByLabel(/time zone/i).first()
  await zone.selectOption('Asia/Dhaka')
  // innerText inserts line breaks between the title and the source badge;
  // the DOM text is one string. Compare with whitespace normalized so the
  // date-only deadline must stay identical across display-zone changes.
  const after = await page.locator(T.calendarEvent).filter({ hasText: title }).innerText()
  expect(after.replace(/\s+/g, '')).toBe(textBefore.replace(/\s+/g, ''))
})

test('generated schedule artifacts never appear as confirmed booked runs', async ({ page }) => {
  await signIn(page, 'Calendar', /\/calendar/)
  const artifacts = /cron|systemd|timer unit|schedule artifact|generated schedule/i
  const scheduled = page.locator(T.calendarEvent).filter({ hasText: /scheduled run/i })
  await expect(scheduled.filter({ hasText: artifacts })).toHaveCount(0)
  // Mobile defaults to Agenda, so the month grid legitimately does not exist;
  // waiting on its locator would consume the whole test timeout.
  const monthText = (await page.locator(T.calendarMonth).count())
    ? await page.locator(T.calendarMonth).innerText()
    : ''
  if (monthText) expect(monthText).not.toMatch(artifacts)
  if (await page.getByText(/run scheduling unavailable/i).count()) {
    await expect(scheduled).toHaveCount(0)
    await openNavIfNeeded(page)
    const schedulingStatus = page
      .getByRole('status')
      .filter({ hasText: /run scheduling unavailable/i })
    await expect(schedulingStatus.getByRole('link', { name: /settings/i })).toBeVisible()
  }
})

test('agents table reports lifecycle and activity states and only offers Message when eligible', async ({ page }) => {
  await signIn(page, 'Agents', /\/agents/)
  const [observedResponse, rosterResponse] = await Promise.all([
    page.request.get('/api/pilot/observe/agents', { headers: authHeaders() }),
    page.request.get('/api/agents', { headers: authHeaders() }),
  ])
  expect(observedResponse.ok()).toBeTruthy()
  expect(rosterResponse.ok()).toBeTruthy()
  const observed = (await observedResponse.json()) as {
    agents: {
      id: string
      name: string
      revoked: boolean
      runtime_status: string | null
      available: boolean
      can_message?: boolean
      message_unavailable_reason?: string
    }[]
  }
  const roster = ((await rosterResponse.json()) as { agents: { id: string; name: string }[] }).agents
  const byId = new Map(observed.agents.map((agent) => [agent.id, agent]))

  const table = page.locator(T.agentsTable)
  await expect(table).toBeVisible()
  await expect(table).toContainText(/lifecycle/i)
  await expect(table).toContainText(/activity/i)

  for (const agent of roster) {
    const view = byId.get(agent.id)
    const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name: agent.id, exact: true }) })
    await expect(row, `${agent.name}: lifecycle`).toContainText(
      view ? (view.revoked ? /revoked/i : /registered/i) : /unknown/i,
    )
    const activity = !view?.runtime_status
      ? /unknown/i
      : view.runtime_status === 'busy'
        ? /working/i
        : view.runtime_status === 'idle'
          ? view.available
            ? /available/i
            : /idle/i
          : new RegExp(view.runtime_status, 'i')
    await expect(row, `${agent.name}: activity`).toContainText(activity)

    const eligible = view?.can_message === true && !view.revoked
    await row.getByRole('button').click()
    const messageCount = await page.getByTestId('agent-detail').locator(T.agentMessage).count()
    if (eligible) expect(messageCount, `${agent.name}: eligible for Message`).toBeGreaterThan(0)
    else expect(messageCount, `${agent.name}: not eligible for Message`).toBe(0)
  }

  for (const agent of observed.agents.filter(
    (entry) => entry.revoked && !roster.some((candidate) => candidate.id === entry.id),
  )) {
    const row = table.getByRole('row').filter({ has: page.getByRole('cell', { name: agent.id, exact: true }) })
    await expect(row, `${agent.name}: revoked lifecycle`).toContainText(/revoked/i)
    await row.getByRole('button').click()
    await expect(page.getByTestId('agent-detail').locator(T.agentMessage), `${agent.name}: revoked Message`).toHaveCount(0)
  }
})

test('Forge fixture submits and dispatches a named job without conflating verify, approval and ship', async ({ page }) => {
  test.setTimeout(120_000)
  await skipIfServerUnavailable(page, 'forge_dispatch', 'Forge dispatch')
  await signIn(page, 'Forge', /\/forge/)
  const title = `E2E forge ${uniqueId()}`
  // R07: the work order form is opened on request, not always rendered.
  await page.getByRole('button', { name: 'New work order' }).click()
  const intake = page.getByRole('region', { name: 'New work order' })
  await intake.getByLabel('Title', { exact: true }).fill(title)
  await intake.getByLabel('Task', { exact: true }).fill('Inspect the bounded echo fixture.')
  await intake.getByLabel(/^Acceptance criteria \(one per line\)/).fill('one\ntwo')
  const submitButton = intake.getByRole('button', { name: 'Submit work order' })
  await expect(submitButton).toBeEnabled()
  const workOrder = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/forge/jobs') && response.request().method() === 'POST',
  )
  await submitButton.click()
  expect([200, 201, 202]).toContain((await workOrder).status())

  // The status projection settles after the intake write; poll for the new
  // durable record instead of assuming a single GET sees it.
  await expect
    .poll(async () => {
      const response = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
      const snapshot = (await response.json()) as {
        status: { recent: { job_id: string; title: string; state: string }[] }
      }
      return snapshot.status.recent.some((job) => job.title === title)
    }, { timeout: 15_000 })
    .toBe(true)
  const statusResponse = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
  expect(statusResponse.ok()).toBeTruthy()
  const snapshot = (await statusResponse.json()) as {
    status: { recent: { job_id: string; title: string; state: string }[] }
  }
  const submitted = snapshot.status.recent.find((job) => job.title === title)
  expect(submitted, 'the submitted job must be a real server record').toBeTruthy()

  const dispatchButton = page.locator(T.forgeDispatch)
  await expect(dispatchButton).toBeVisible()
  // The button is gated on server state; let Playwright wait for the queued
  // job to land in the status query before requiring it to be actionable.
  await expect(dispatchButton, 'a queued fixture job must be dispatchable').toBeEnabled()
  await dispatchButton.click()
  await expect(page.getByRole('dialog')).toContainText(/No ship, merge or release is performed/)
  const dispatched = page.waitForResponse(
    (response) => response.url().endsWith('/api/pilot/forge/dispatch') && response.request().method() === 'POST',
  )
  await page.getByRole('button', { name: 'Confirm dispatch' }).click()
  expect((await dispatched).status()).toBe(202)

  // Dispatch is accepted asynchronously: GET /dispatch reports `running`
  // with `last: null` until the claim settles. Wait for the real receipt.
  await expect
    .poll(async () => {
      const receipt = await page.request.get('/api/pilot/forge/dispatch', { headers: authHeaders() })
      const body = (await receipt.json()) as { last?: { job_id?: string } | null }
      return body.last?.job_id ?? ''
    }, { timeout: 60_000 })
    .toBe(submitted!.job_id)
  const claimed = submitted!.job_id
  // MC-5: the exact-attempt bundle lives at /jobs/{id}/attempts/{attempt}.
  // Poll it until the claim has recorded attempt 1 so the fresh UI load
  // below fetches a real bundle instead of a stale 404.
  interface AttemptBundle {
    job_id: string
    attempt: number
    candidate_sha: string | null
    checks: { kind: string; result: string; sha256: string | null; evidence_id: string | null }[]
    timeline: unknown[]
  }
  await expect
    .poll(
      async () => {
        const response = await page.request.get(
          `/api/pilot/forge/jobs/${encodeURIComponent(claimed)}/attempts/1`,
          { headers: authHeaders() },
        )
        return response.status()
      },
      { timeout: 20_000 },
    )
    .toBe(200)
  const bundleResponse = await page.request.get(
    `/api/pilot/forge/jobs/${encodeURIComponent(claimed)}/attempts/1`,
    { headers: authHeaders() },
  )
  const bundle = (await bundleResponse.json()) as AttemptBundle
  expect(bundle.job_id, 'attempt bundle must name the claimed job').toBe(claimed)
  expect(bundle.attempt, 'attempt bundle must be exact attempt 1').toBe(1)
  expect(bundle.checks.map((check) => check.kind), 'bundle carries candidate-bound checks').toEqual([
    'inspection',
    'tests',
    'review',
    'holdout',
  ])
  // The UI shows its dispatch receipt from the query snapshot. Recover the
  // settled server state by reload before checking that the receipt names the
  // claimed job (spec §9), rather than relying on a stale in-memory query.
  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // A fresh unlock may navigate straight back to the remembered Forge route
  // before the Settings confirmation paints; accept either settled state.
  await expect
    .poll(async () => {
      if (page.url().includes('/forge')) return true
      return (await page.getByText('Token set for this session').count()) > 0
    })
    .toBe(true)
  await navigateViaSidebar(page, 'Forge', /\/forge$/)
  await expect(page.getByRole('status').filter({ hasText: /Dispatch receipt/ })).toContainText(claimed)

  // The fixture job is claimed and DISPATCHED; a PASSED gate is a later,
  // separate stage. The requirement here is that the receipt names the claim.
  await expect
    .poll(async () => {
      const response = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
      const body = (await response.json()) as { status: { recent: { job_id: string; state: string }[] } }
      return body.status.recent.find((job) => job.job_id === submitted!.job_id)?.state
    }, { timeout: 60_000 })
    .toMatch(/^(DISPATCHED|PASSED)$/)

  await page.locator(T.forgeQueue).getByRole('button', { name: 'History' }).click()
  await page.locator(T.forgeQueue).getByRole('button', { name: title, exact: true }).click()
  const detail = page.getByRole('region', { name: 'Selected Forge job' })
  await expect(detail).toContainText(/DISPATCHED|PASSED/)
  await detail.getByRole('tab', { name: 'Gates & evidence' }).click()
  await expect(detail).toContainText(/approval and delivery remain separate records|No evidence available/)
  await detail.getByRole('tab', { name: 'Approval & delivery' }).click()
  await expect(detail).toContainText('Human review')
  await expect(detail).toContainText('Delivery')
  await expect(detail).toContainText(/A Forge gate pass is not approval|Approval unavailable/)
  await expect(detail).toContainText(/Nothing is shipped by this UI|Delivery unavailable/)
  await expect(page.getByRole('button', { name: /ship|merge|release/i })).toHaveCount(0)

  // Approval/delivery envelopes: the backend returns
  // {available, reason, record|receipt:{scope:{…},binding:{…},actor,result,…}}.
  // The UI must unwrap the record, render scope/binding object fields, and —
  // when available is false — show the server reason instead of dash rows.
  interface EnvelopeRecord {
    scope?: { kind?: string; job_id?: string; required_human_gates?: string[] } | string
    binding?: { candidate_sha?: string | null; report_id?: string | null } | string
    actor?: string | null
    result?: string | null
    destination?: string | null
    recorded_at?: string | null
  }
  interface Envelope {
    available: boolean
    reason: string | null
    record?: EnvelopeRecord | null
    receipt?: EnvelopeRecord | null
  }
  const readEnvelope = async (kind: 'approval' | 'delivery'): Promise<Envelope> => {
    const response = await page.request.get(
      `/api/pilot/forge/jobs/${encodeURIComponent(claimed)}/${kind}`,
      { headers: authHeaders() },
    )
    expect(response.ok(), `${kind} envelope must be served: ${response.status()}`).toBeTruthy()
    return (await response.json()) as Envelope
  }
  const approvalEnvelope = await readEnvelope('approval')
  const approvalPanel = page.getByTestId('forge-approval')
  if (approvalEnvelope.available === false) {
    await expect(approvalPanel, 'approval unavailable reason is prominent').toContainText(
      approvalEnvelope.reason ?? 'approval_service_absent',
    )
  }
  const approvalRecord = approvalEnvelope.record
  if (approvalRecord && (approvalRecord.result || approvalRecord.actor)) {
    if (approvalRecord.result) {
      await expect(approvalPanel, 'approval result from unwrapped record').toContainText(
        approvalRecord.result,
      )
    }
    const scopeJobId =
      typeof approvalRecord.scope === 'object' ? approvalRecord.scope?.job_id : undefined
    if (scopeJobId) {
      await expect(approvalPanel, 'approval scope object fields render').toContainText(scopeJobId)
    }
    const bindingSha =
      typeof approvalRecord.binding === 'object' ? approvalRecord.binding?.candidate_sha : undefined
    if (bindingSha) {
      await expect(approvalPanel, 'approval binding object fields render').toContainText(bindingSha)
    }
  }
  const deliveryEnvelope = await readEnvelope('delivery')
  const deliveryPanel = page.getByTestId('forge-delivery')
  if (deliveryEnvelope.available === false) {
    await expect(deliveryPanel, 'delivery unavailable reason is prominent').toContainText(
      deliveryEnvelope.reason ?? 'delivery_service_absent',
    )
  } else if (!deliveryEnvelope.receipt) {
    await expect(deliveryPanel, 'available delivery without a receipt is not dash rows').toContainText(
      'No delivery receipt reported',
    )
  } else {
    const receipt = deliveryEnvelope.receipt
    if (receipt.destination) {
      await expect(deliveryPanel, 'delivery destination from unwrapped receipt').toContainText(
        receipt.destination,
      )
    }
    const receiptScopeJobId = typeof receipt.scope === 'object' ? receipt.scope?.job_id : undefined
    if (receiptScopeJobId) {
      await expect(deliveryPanel, 'delivery scope object fields render').toContainText(
        receiptScopeJobId,
      )
    }
  }

  // MC-5: the Attempts tab renders the exact-attempt bundle row (not a
  // silent fallback to embedded job.trace), and Gates renders every
  // candidate-bound check row from that bundle.
  await detail.getByRole('tab', { name: 'Attempts' }).click()
  await expect(detail, 'exact attempt 1 row').toContainText('Attempt #1')
  await detail.getByRole('tab', { name: 'Gates & evidence' }).click()
  for (const check of bundle.checks) {
    await expect(
      detail.getByRole('cell', { name: check.kind, exact: true }),
      `check row ${check.kind}`,
    ).toBeVisible()
  }
  const boundSha = bundle.checks.find((check) => check.sha256)?.sha256
  if (boundSha) {
    await expect(detail, 'checks are bound to the candidate SHA').toContainText(boundSha)
  }

  // MC-5: evidence deep link carries both evidence and job, and the
  // Evidence page renders that record (or an honest missing state).
  const linkedCheck = bundle.checks.find((check) => check.evidence_id)
  if (linkedCheck?.evidence_id) {
    await detail
      .getByRole('link', { name: new RegExp(`^Evidence ${linkedCheck.evidence_id.slice(0, 12)}`) })
      .click()
    await expect(page).toHaveURL(
      new RegExp(`/evidence\\?evidence=${linkedCheck.evidence_id}&job=${claimed}`),
    )
    const panel = page.getByTestId('forge-evidence')
    await expect(panel, 'linked evidence panel').toBeVisible()
    await expect(panel).toContainText('Linked Forge evidence')
    await expect(panel).toContainText(linkedCheck.evidence_id.slice(0, 12))
  } else {
    await expect(detail).toContainText(/No evidence available/)
    await gotoMC(page, `/evidence?evidence=missing-evidence-1&job=${claimed}`)
    // Re-unlock via Settings; a fresh unlock navigates back to the
    // remembered evidence deep link, so accept either settled state.
    await gotoMC(page, '/settings')
    await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect
      .poll(async () => {
        if (page.url().includes('missing-evidence-1')) return true
        return (await page.getByText('Token set for this session').count()) > 0
      })
      .toBe(true)
    if (!page.url().includes('missing-evidence-1')) {
      await page.goBack()
      await expect(page).toHaveURL(/missing-evidence-1/)
    }
    const panel = page.getByTestId('forge-evidence')
    await expect(panel, 'missing evidence renders a graceful state').toContainText(
      'Forge evidence not found',
    )
  }
})

test('Lattice keeps governance authority distinct from the owner bearer', async ({ page }) => {
  await signIn(page, 'Lattice', /\/lattice/)
  await expect(page.getByText(/real ballots only|explicit human attestation/i).first()).toBeVisible()
  await expect(page.getByText(OWNER_TOKEN)).toHaveCount(0)

  // The authorized proposals read is the probe: there is no /v1/health gate,
  // so the grant form stays available even when this origin has no main API.
  // The read then reports the real state instead of hiding behind a health check.
  await expect(page.getByText('Owner read grant')).toBeVisible()
  await expect(page.getByText(/signed, task-scoped grant/i)).toBeVisible()
  const grant = page.getByLabel(/Signed X-Agency-Grant header value/i)
  await expect(grant).toBeVisible()
  await grant.fill('not-a-signed-grant-e2e')
  await page.getByRole('button', { name: 'Use grant' }).click()
  // With no upstream governance service in the e2e fixture the honest outcome
  // is a transport state; a refused grant or an upstream error is equally an
  // explicit fact. Never a fabricated vote.
  await expect(
    page.getByText(/Governance proxy unavailable|Grant refused|Governance service error/i),
  ).toBeVisible()
  await expect(page.getByRole('button', { name: /submit.*ballot/i })).toHaveCount(0)
  await expect(page.locator('#main-content')).not.toContainText(OWNER_TOKEN)
})

test('Inventories page renders each registry kind honestly from the API', async ({ page }) => {
  await signIn(page, 'Inventories', /\/inventories/)
  await expect(page.getByRole('heading', { name: 'Inventories', level: 2 })).toBeVisible()
  for (const [tab, kind] of [
    ['Blueprints', 'blueprints'],
    ['Prompts', 'prompts'],
    ['Workflows', 'workflows'],
  ] as const) {
    await page.getByRole('tab', { name: tab }).click()
    const response = await page.request.get(`/api/pilot/inventories/${kind}`, {
      headers: authHeaders(),
    })
    expect(response.ok(), `${kind} inventory must be served: ${response.status()}`).toBeTruthy()
    const body = (await response.json()) as {
      available: boolean
      reason: string | null
      message?: string | null
      rows: { id: string; version: string; state: string; provenance: string }[]
    }
    if (!body.available) {
      // Plain-English explanation with Retry; the raw reason code never renders.
      const panel = page.getByTestId(`inventory-unavailable-${kind}`)
      await expect(panel).toContainText(body.message ?? 'not available')
      await expect(panel.getByRole('button', { name: 'Retry', exact: true })).toBeVisible()
      await expect(page.getByRole('main')).not.toContainText(body.reason ?? 'not collected')
    } else if (body.rows.length > 0) {
      const row = page.getByRole('row').filter({
        has: page.getByRole('button', {
          name: `Open ${body.rows[0].id} version ${body.rows[0].version}`,
        }),
      })
      await expect(row).toContainText(body.rows[0].id)
      await expect(row).toContainText(body.rows[0].version)
    } else {
      await expect(page.getByText(new RegExp(`No ${tab.toLowerCase()} registered`))).toBeVisible()
    }
  }
})

test('Settings capability table shows honest states and never displays the bearer', async ({ page }) => {
  await signIn(page, 'Settings', /\/settings/)
  const table = page.locator(T.capabilitiesTable)
  await expect(table).toBeVisible()
  const rows = table.locator('tr, [role="row"]').filter({ hasText: /\S/ })
  expect(await rows.count()).toBeGreaterThan(0)
  for (let index = 0; index < (await rows.count()); index += 1) {
    await expect(rows.nth(index)).toContainText(
      /available|read only|requires authority|cli only|unavailable/i,
    )
  }
  const text = await table.innerText()
  expect(text).not.toContain(OWNER_TOKEN)
  expect(text).not.toMatch(/bearer\s+[a-z0-9_-]{8,}/i)
})

const VIEWPORTS = [
  { width: 1440, height: 900 },
  { width: 1024, height: 768 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
  { width: 320, height: 720 },
]

const A11Y_ROUTES = ['/', '/agents', '/tasks', '/forge', '/settings', '/threads', '/calendar']

for (const viewport of VIEWPORTS) {
  test(`axe: shell and key pages at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    test.setTimeout(120_000)
    await page.setViewportSize(viewport)
    const seeded = await page.request.post('/api/pilot/planning-items', {
      headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
      data: {
        request_id: `e2e-axe-${uniqueId()}`,
        title: `E2E axe entry ${uniqueId()}`,
        due_date: new Date().toISOString().slice(0, 10),
      },
    })
    expect(seeded.ok(), `calendar seed must be real: ${seeded.status()}`).toBeTruthy()
    await gotoMC(page, '/settings')
    await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Token set for this session')).toBeVisible()
    await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)

    for (const route of A11Y_ROUTES) {
      await gotoMC(page, route)
      if (route !== '/settings') await reSignInAfterReload(page, new URL(page.url()))
      const results = await new AxeBuilder({ page })
        .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
        .analyze()
      const serious = results.violations.filter(
        (violation) => violation.impact === 'critical' || violation.impact === 'serious',
      )
      expect(
        serious.map(
          (violation) =>
            `${route}: ${violation.id} @ ${violation.nodes.map((node) => node.target.join(' ')).join(' | ')}`,
        ),
        `${route}: axe`,
      ).toEqual([])
    }
  })
}

test('keyboard-only navigation keeps focus visible and Escape restores the trigger', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await gotoMC(page)
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()

  const trigger = page.getByRole('button', { name: 'Open navigation' })
  if (await trigger.isVisible()) {
    await trigger.focus()
    await page.keyboard.press('Enter')
    const close = page.getByRole('button', { name: /close navigation/i }).first()
    if (await close.count()) {
      await close.focus()
      await page.keyboard.press('Escape')
      await expect(trigger).toBeFocused()
    }
  }

  await page.locator(T.launcher).focus()
  const box = await page.locator(T.launcher).boundingBox()
  expect(box).not.toBeNull()
  expect(box!.width).toBeGreaterThanOrEqual(44)
  expect(box!.height).toBeGreaterThanOrEqual(44)
})

test('reduced motion removes Butler animation and 200% zoom keeps the shell usable', async ({ page }) => {
  // Open a real conversation first: the composer only renders for a selected
  // thread, and this journey checks its animation and zoom behaviour.
  const title = `E2E motion ${uniqueId()}`
  const created = await page.request.post('/api/pilot/threads', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `e2e-motion-${uniqueId()}`, title },
  })
  expect(created.ok()).toBeTruthy()
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // Select the thread in the non-modal desktop window; at compact widths the
  // sheet's overlay sits above its own controls (tracked as a product defect).
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, 'Dashboard', /\/mission-control\/?$/)
  await page.locator(T.launcher).click()
  const window = page.locator('[data-testid="butler-window"]')
  await window.locator('[data-testid="butler-directory"]').getByText(title, { exact: true }).first().click()
  await expect(window.locator('[data-testid="butler-header"]')).toContainText(title)
  const durations = await window.evaluate((element) => {
    const view = (
      element as unknown as {
        ownerDocument?: {
          defaultView?: {
            getComputedStyle: (node: unknown) => { animationDuration: string; transitionDuration: string }
          }
        }
      }
    ).ownerDocument?.defaultView
    return view
      ? (() => {
          const style = view.getComputedStyle(element)
          return [style.animationDuration, style.transitionDuration]
        })()
      : undefined
  })
  expect(durations, 'computed animation styles must be readable').toBeDefined()
  // The reduced-motion stylesheet uses 0.01ms rather than 0s so that
  // animation/transition end events still fire; both mean "no visible motion".
  const seconds = (value: string) => {
    const text = value.trim()
    if (!text) return 0
    const amount = Number.parseFloat(text)
    if (!Number.isFinite(amount)) return Number.NaN
    return amount * (text.endsWith('ms') ? 0.001 : 1)
  }
  for (const duration of durations!) {
    expect(seconds(duration), `${duration} must be effectively zero`).toBeLessThanOrEqual(0.01)
  }

  await page.setViewportSize({ width: 720, height: 450 })
  const overflow = await page.evaluate(() => {
    const scope = globalThis as unknown as {
      document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
    }
    return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
  })
  expect(overflow).toBeLessThanOrEqual(2)
  await expect(page.locator(T.launcher)).toBeVisible()
  await expect(page.locator(T.composer)).toBeVisible()

  // R17: 1920x1080 at 200% zoom is 960x540 CSS px - inside the 768-1199
  // compact rail range. The rail must be usable and the shell must not
  // overflow at that zoom level.
  await page.setViewportSize({ width: 960, height: 540 })
  const rail = page.locator('nav[aria-label="Primary"]').first()
  await expect(rail).toBeVisible()
  await expect(rail.getByRole('link', { name: 'Settings', exact: true })).toBeVisible()
  const zoomedOverflow = await page.evaluate(() => {
    const scope = globalThis as unknown as {
      document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
    }
    return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
  })
  expect(zoomedOverflow, 'no horizontal overflow at 200% zoom in the compact range').toBeLessThanOrEqual(2)
})

test('touch targets are at least 44px and status is carried by text, not colour alone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await signIn(page, 'Agents', /\/agents/)
  const targets = [T.launcher]
  for (const selector of targets) {
    const box = await page.locator(selector).boundingBox()
    expect(box, `${selector}: touch target`).not.toBeNull()
    expect(box!.width).toBeGreaterThanOrEqual(44)
    expect(box!.height).toBeGreaterThanOrEqual(44)
  }
  const table = page.locator(T.agentsTable)
  await expect(table).toBeVisible()
  const badges = table.locator('[class*="badge"], [class*="chip"], [role="status"]')
  const count = Math.min(await badges.count(), 5)
  for (let index = 0; index < count; index += 1) {
    const text = (await badges.nth(index).innerText()).trim()
    expect(text.length).toBeGreaterThan(0)
  }
})

/* ------------------------------------------------------------------ */
/* Repository Map (Phase 5 §5.2, list/detail slice)                    */
/* ------------------------------------------------------------------ */

test('Repository Map shows an honest graph state and keeps job, attempt and view in the URL', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await probeRepositoryMap(page, jobId, attempt)
  test.skip(state === null, 'the Forge repository-map read endpoint is not served by this server')

  const params = () => new URL(page.url()).searchParams
  expect(params().get('job')).toBe(jobId)
  expect(params().get('attempt')).toBe(String(attempt))
  expect(params().get('view')).toBe('base')

  if (state!.status === 'ready') {
    await expect(panel).toContainText('Ready')
    await expect(panel.locator(T.repoMapResults)).toBeVisible()
  } else {
    await expect(panel).toContainText(/Unavailable|Building|Failed/)
    const expectedReason = state!.reason ?? 'No repository graph is published'
    await expect(panel).toContainText(expectedReason.slice(0, 40))
  }

  await panel.getByRole('button', { name: 'Candidate' }).click()
  await expect.poll(() => params().get('view')).toBe('candidate')
  await expect(panel.getByRole('button', { name: 'Candidate' })).toHaveAttribute('aria-pressed', 'true')
  await panel.getByRole('button', { name: 'Base' }).click()
  await expect.poll(() => params().get('view')).toBe('base')

  const results = await new AxeBuilder({ page })
    .include(T.forgeRepoMap)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze()
  expect(seriousAxeViolations(results.violations), 'repository map: axe').toEqual([])
})

test('Repository Map search filters results and detail labels inferred edges and source references', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await probeRepositoryMap(page, jobId, attempt)
  test.skip(
    !state || state.status !== 'ready' || state.results.length === 0,
    'no ready repository map or result is recorded for this job',
  )

  const first = state!.results[0]
  const before = await panel.locator('button[data-result-id]').count()
  const search = panel.getByLabel('Search symbols or files')
  await search.fill(first.label.slice(0, 10))
  await expect.poll(async () => panel.locator('button[data-result-id]').count()).toBeLessThanOrEqual(before)
  await expect(panel.locator(T.repoMapResults)).toContainText(first.label.slice(0, 10))

  const result = panel.locator(`button[data-result-id="${first.id}"]`)
  await expect(result).toBeVisible()
  await result.click()
  expect(new URL(page.url()).searchParams.get('node')).toBe(first.id)
  const detail = panel.locator(T.repoMapDetail)
  await expect(detail.getByTestId('repo-map-detail-title')).toHaveText(first.label)
  if (first.path) await expect(detail).toContainText(first.path)

  const sourceLink = detail.getByRole('link', { name: 'Open source record' })
  if (await sourceLink.count()) {
    const href = await sourceLink.getAttribute('href')
    expect(href, 'source link must stay on a safe in-app record path').toMatch(/^\/(?:evidence\?evidence=|api\/pilot\/forge\/)/)
  } else {
    await expect(detail).toContainText('Source reference')
  }

  await search.fill('')
  await expect.poll(async () => panel.locator('button[data-result-id]').count()).toBe(before)
  const inferred = state!.edges.find((edge) => edge.confidence === 'inferred')
  test.skip(!inferred, 'the recorded fixture has no inferred edge to label')
  const endpoint = [inferred!.source, inferred!.target].find((id) =>
    state!.results.some((item) => item.id === id),
  )
  test.skip(!endpoint, 'inferred edge endpoints are not in the recorded results')
  await panel.locator(`button[data-result-id="${endpoint}"]`).click()
  await expect(detail).toContainText('Inferred')
})

test('Repository Map deep link survives refresh and back, and switching scope drops a stale node', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { attempt, panel } = await openForgeMap(page)
  const attemptSelect = page.getByLabel('Attempt', { exact: true })
  const options = await attemptSelect.locator('option').count()

  const state = await probeRepositoryMap(page, new URL(page.url()).searchParams.get('job')!, attempt)
  if (state?.status === 'ready' && state.results.length) {
    await panel.locator('button[data-result-id]').first().click()
    expect(new URL(page.url()).searchParams.get('node')).toBeTruthy()
  }

  // A full reload keeps the deep link. The bearer is in-memory only, so it is
  // re-supplied in place before checking that the panel itself restores.
  const hadNode = new URL(page.url()).searchParams.has('node')
  const expected = new URL(page.url())
  await page.reload()
  expect(new URL(page.url()).searchParams.toString()).toBe(expected.searchParams.toString())
  await reSignInInPlace(page)
  await expect(panel).toBeVisible()
  expect(new URL(page.url()).searchParams.toString()).toBe(expected.searchParams.toString())
  if (hadNode) {
    await expect(panel.getByTestId('repo-map-detail-title')).not.toHaveText('Select a symbol or file')
  }

  // Back returns to the same job and view without the selected node.
  await page.goBack()
  await expect.poll(() => new URL(page.url()).searchParams.has('node')).toBe(false)
  await expect(panel).toBeVisible()
  await expect(panel.getByTestId('repo-map-detail-title')).toHaveText('Select a symbol or file')

  const selectResult = async () => {
    const results = panel.locator('button[data-result-id]')
    if (await results.count()) await results.first().click()
  }
  await selectResult()
  if (options > 1) {
    const next = Number(await attemptSelect.inputValue()) === 1 ? 2 : 1
    await attemptSelect.selectOption(String(next))
    expect(new URL(page.url()).searchParams.get('attempt')).toBe(String(next))
    expect(new URL(page.url()).searchParams.has('node')).toBe(false)
  }
  await selectResult()
  await panel.getByRole('button', { name: 'Candidate' }).click()
  expect(new URL(page.url()).searchParams.has('node')).toBe(false)
})

test('Repository Map reports an unauthorized read without showing graph data', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await probeRepositoryMap(page, jobId, attempt)
  test.skip(state === null, 'the Forge repository-map read endpoint is not served by this server')

  // Inject only the 403 status for this one read: no graph data is fabricated,
  // all other endpoints stay on the real prototype server.
  await page.route('**/repository-map*', (route) =>
    route.fulfill({ status: 403, contentType: 'application/json', body: '{"detail":"forbidden"}' }),
  )
  await panel.getByRole('button', { name: 'Candidate' }).click()
  await expect(panel.getByRole('alert')).toContainText(/403|Not authorized/i)
  expect(await panel.locator('button[data-result-id]').count()).toBe(0)
  await page.unroute('**/repository-map*')
})

for (const viewport of [{ width: 1440, height: 900 }, { width: 320, height: 720 }]) {
  test(`Repository Map keyboard access and ${viewport.width}px reflow`, async ({ page }) => {
    await page.setViewportSize(viewport)
    const { jobId, attempt, panel } = await openForgeMap(page)
    const state = await probeRepositoryMap(page, jobId, attempt)

    const candidate = panel.getByRole('button', { name: 'Candidate' })
    await candidate.focus()
    await expect(candidate).toBeFocused()
    await page.keyboard.press('Enter')
    await expect.poll(() => new URL(page.url()).searchParams.get('view')).toBe('candidate')

    if (state?.status === 'ready' && state.results.length) {
      const result = panel.locator('button[data-result-id]').first()
      await expect.poll(async () => result.count()).toBeGreaterThan(0)
      await expect(async () => {
        await result.focus()
        await expect(result).toBeFocused()
      }).toPass()
      await page.keyboard.press('Enter')
      await expect.poll(() => new URL(page.url()).searchParams.has('node')).toBe(true)
      await expect(panel.getByTestId('repo-map-detail-title')).toBeFocused()
      if (viewport.width <= 480) {
        await expect(panel.locator(T.repoMapResults)).toBeHidden()
        const back = panel.getByRole('button', { name: 'Back to results' })
        await expect(back).toBeVisible()
        await back.focus()
        await page.keyboard.press('Enter')
        await expect.poll(() => new URL(page.url()).searchParams.has('node')).toBe(false)
        await expect(panel.locator(T.repoMapResults)).toBeVisible()
        await expect(result).toBeFocused()
      }
    }

    const search = panel.getByLabel('Search symbols or files')
    await search.focus()
    await page.keyboard.type('a')
    await expect(search).toHaveValue('a')
    await search.fill('')

    const overflow = await page.evaluate(() => {
      const scope = globalThis as unknown as {
        document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
      }
      return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
    })
    expect(overflow, `${viewport.width}px must not overflow horizontally`).toBeLessThanOrEqual(2)
    const axe = await new AxeBuilder({ page })
      .include(T.forgeRepoMap)
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
      .analyze()
    expect(seriousAxeViolations(axe.violations), `${viewport.width}px: repository map axe`).toEqual([])
  })
}

/* Repository Map — interactive neighborhood graph (List stays the default). */

const GRAPH = '[data-testid="forgeRepoMapGraph"]'

function graphNodeButton(graph: Locator, label: string): Locator {
  // Graph nodes expose an aria-label beginning with their (possibly
  // truncated) label, followed by kind and degree counts.
  const prefix = label.trim().slice(0, 18).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return graph.getByRole('button', { name: new RegExp(`^${prefix}`) }).first()
}

function graphTransform(graph: Locator): Promise<string> {
  return graph.evaluate((root) =>
    Array.from(root.querySelectorAll('[transform], [style*="transform"]'))
      .map((node) => {
        const styled = node as {
          getAttribute(name: string): string | null
          style?: { transform?: string }
        }
        return styled.getAttribute('transform') ?? styled.style?.transform ?? ''
      })
      .join('|'),
  )
}

function neighborhoodRequest(page: Page, expectedNode?: string): Promise<unknown> {
  return page.waitForRequest((request) => {
    const url = new URL(request.url())
    if (!url.pathname.includes('/repository-map')) return false
    if (url.searchParams.get('depth') !== '2') return false
    const selected = url.searchParams.get('node')
    return Boolean(selected) && (!expectedNode || selected === expectedNode)
  })
}

test('Repository Map switches between List and Graph without clearing filters or the deep link', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)

  const graph = panel.locator(GRAPH)
  const listButton = panel.getByRole('button', { name: 'List', exact: true })
  const graphButton = panel.getByRole('button', { name: 'Graph', exact: true })
  await expect(listButton).toHaveAttribute('aria-pressed', 'true')
  await expect(graph).toHaveCount(0)
  await expect(panel.locator(T.repoMapResults)).toBeVisible()

  const term = state!.results[0].label.slice(0, 6)
  const search = panel.getByLabel('Search symbols or files')
  await search.fill(term)
  await graphButton.click()
  await expect(graphButton).toHaveAttribute('aria-pressed', 'true')
  await expect(graph).toBeVisible()
  await expect(panel.locator(T.repoMapResults)).toHaveCount(0)
  const params = () => new URL(page.url()).searchParams
  expect(params().get('job')).toBe(jobId)
  expect(params().get('attempt')).toBe(String(attempt))
  await expect(search).toHaveValue(term)

  await listButton.click()
  await expect(graph).toHaveCount(0)
  await expect(panel.locator(T.repoMapResults)).toBeVisible()
  await expect(search).toHaveValue(term)
})

test('Repository Map clicking a graph node changes the deep link and expands the neighborhood', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  await expect(graph).toBeVisible()
  const node = graphNodeButton(graph, state!.results[0].label)
  await expect.poll(async () => node.count()).toBeGreaterThan(0)

  const neighborhood = neighborhoodRequest(page)
  await node.click()
  await neighborhood
  const selected = new URL(page.url()).searchParams.get('node')
  expect(state!.results.some((result) => result.id === selected)).toBeTruthy()
  await expect(graph).toBeVisible()
  await expect(panel.getByTestId('repo-map-detail-title')).not.toHaveText('Select a symbol or file')
})

test('Repository Map keyboard Enter on a graph node selects the same neighborhood', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  await expect(graph).toBeVisible()
  const node = graphNodeButton(graph, state!.results[0].label)
  await expect.poll(async () => node.count()).toBeGreaterThan(0)
  await node.focus()
  await expect(node).toBeFocused()

  const neighborhood = neighborhoodRequest(page, state!.results[0].id)
  await page.keyboard.press('Enter')
  await neighborhood
  expect(new URL(page.url()).searchParams.get('node')).toBe(state!.results[0].id)
  await expect(panel.getByTestId('repo-map-detail-title')).toHaveText(state!.results[0].label)
})

test('Repository Map graph labels an inferred edge from the recorded neighborhood', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)
  const inferred = state.edges.find((edge) => edge.confidence === 'inferred')
  expect(inferred, 'the seeded graph must include an INFERRED edge').toBeTruthy()
  const endpoint = [inferred!.source, inferred!.target]
    .map((id) => state.results.find((result) => result.id === id))
    .find((result): result is NonNullable<typeof result> => Boolean(result))
  expect(endpoint, 'inferred edge endpoints must be in the recorded results').toBeTruthy()

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  const node = graphNodeButton(graph, endpoint!.label)
  await expect.poll(async () => node.count()).toBeGreaterThan(0)
  await node.click()
  await expect(graph).toContainText(endpoint!.label.slice(0, 8))
  await expect(graph).toContainText(/Inferred/i)
})

test('Repository Map graph pan and zoom controls are keyboard reachable and change the transform', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  await seededMapState(page, jobId, attempt)

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  await expect(graph).toBeVisible()
  const controls = graph.getByRole('button', { name: /zoom|pan|reset|fit|cent(er|re)/i })
  await expect.poll(async () => controls.count()).toBeGreaterThan(0)
  const before = await graphTransform(graph)
  expect(before.length, 'the graph must expose a transform').toBeGreaterThan(0)

  const control = controls.first()
  await control.focus()
  await expect(control).toBeFocused()
  await page.keyboard.press('Enter')
  await expect.poll(() => graphTransform(graph)).not.toBe(before)
})

test('Repository Map graph fits 320px and passes WCAG 2.1/2.2 axe tags', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  await expect(graph).toBeVisible()
  const node = graphNodeButton(graph, state!.results[0].label)
  await expect.poll(async () => node.count()).toBeGreaterThan(0)
  await node.click()
  const detail = panel.getByTestId('repo-map-detail')
  await expect(detail).toBeVisible()
  await expect(graph).toBeVisible()
  const graphBox = await graph.boundingBox()
  const detailBox = await detail.boundingBox()
  expect(graphBox, 'graph box').not.toBeNull()
  expect(detailBox, 'detail box').not.toBeNull()
  expect(graphBox!.y, 'graph must be shown before detail at 320px').toBeLessThan(detailBox!.y)
  await expect(panel.getByRole('button', { name: 'Back to results' })).toBeVisible()

  const overflow = await page.evaluate(() => {
    const scope = globalThis as unknown as {
      document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
    }
    return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
  })
  expect(overflow, '320px graph must not overflow horizontally').toBeLessThanOrEqual(2)

  const axe = await new AxeBuilder({ page })
    .include(GRAPH)
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze()
  expect(seriousAxeViolations(axe.violations), 'graph: axe').toEqual([])
})

test('Repository Map graph drops a stale node on attempt change and survives refresh', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { jobId, attempt, panel } = await openForgeMap(page)
  const state = await seededMapState(page, jobId, attempt)

  await panel.getByRole('button', { name: 'Graph', exact: true }).click()
  const graph = panel.locator(GRAPH)
  const node = graphNodeButton(graph, state!.results[0].label)
  await expect.poll(async () => node.count()).toBeGreaterThan(0)
  await node.click()
  await expect.poll(() => new URL(page.url()).searchParams.has('node')).toBe(true)

  const expected = new URL(page.url())
  await page.reload()
  expect(new URL(page.url()).searchParams.toString()).toBe(expected.searchParams.toString())
  await reSignInInPlace(page)
  await expect(panel).toBeVisible()
  await expect(panel.getByTestId('repo-map-detail-title')).not.toHaveText('Select a symbol or file')

  // A stale graph node must never survive a different attempt's snapshot.
  const attemptSelect = page.getByLabel('Attempt', { exact: true })
  const options = await attemptSelect.locator('option').count()
  if (options > 1) {
    const next = Number(await attemptSelect.inputValue()) === 1 ? 2 : 1
    await attemptSelect.selectOption(String(next))
    expect(new URL(page.url()).searchParams.get('attempt')).toBe(String(next))
    expect(new URL(page.url()).searchParams.has('node')).toBe(false)
    await expect(panel.getByTestId('repo-map-detail-title')).toHaveText('Select a symbol or file')
  }

  await page.goBack()
  await expect.poll(() => new URL(page.url()).searchParams.has('node')).toBe(false)
})
