import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  threadDirectory: '[data-testid="thread-directory"]',
  threadTranscript: '[data-testid="thread-transcript"]',
  threadComposer: '[data-testid="thread-composer"]',
}

interface RosterAgent {
  id: string
  name: string
  domain: string
  revoked: boolean
  runtime_status: string | null
}

interface RunEvent {
  id: string
  sequence: number
  kind: string
  agent_id?: string
  target_agent_id?: string
  message_id?: string
  task_id?: string
  evidence_id?: string
  safe_summary?: string
}

interface RunSummary {
  id: string
  request_id: string
  state: string
  stop_requested: boolean
  participant_agent_ids: string[]
  completed_turns: number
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

async function createThreadViaApi(
  page: Page,
  title: string,
  extra: Record<string, unknown> = {},
): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `e2e-thread-${uniqueId()}`, title, ...extra },
  })
  expect(response.ok(), `group thread creation must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)
}

// The pilot factory now advertises `collaboration_runs` both at the top level
// and as a subsystem alias, so these tests run against the live run API; this
// guard only skips an explicit server opt-out.
async function skipIfRunsUnavailable(page: Page): Promise<void> {
  const response = await page.request.get('/api/pilot/capabilities', { headers: authHeaders() })
  if (!response.ok()) return
  const body = (await response.json()) as Record<string, unknown>
  const availability = {
    ...((body.subsystems ?? {}) as Record<string, { available?: boolean } | undefined>),
    ...((body.capabilities ?? {}) as Record<string, { available?: boolean } | undefined>),
    ...((body.availability ?? {}) as Record<string, { available?: boolean } | undefined>),
  }
  const entry = availability.collaboration_runs
  test.skip(
    body.enabled === false ||
      body.ready === false ||
      body.collaboration_runs === false ||
      entry?.available === false,
    'collaboration_runs is explicitly unavailable in the server capability response',
  )
}

async function fetchRoster(page: Page): Promise<RosterAgent[]> {
  const response = await page.request.get('/api/pilot/observe/agents', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as {
    available: boolean
    agents: RosterAgent[]
  }
  expect(body.available, 'agent roster must come from the server').toBe(true)
  return body.agents.filter(
    (agent) => !agent.revoked && !['offline', 'error', 'draining'].includes(agent.runtime_status ?? ''),
  )
}

async function pickParticipants(page: Page): Promise<RosterAgent[]> {
  const agents = await fetchRoster(page)
  const research = agents.find((agent) => /research/i.test(agent.name)) ?? agents[0]
  const coding =
    agents.find((agent) => /coding/i.test(agent.name) && agent.id !== research?.id) ??
    agents.find((agent) => agent.id !== research?.id)
  expect(research, 'server must report at least one eligible agent').toBeTruthy()
  expect(coding, 'server must report two eligible agents for a group run').toBeTruthy()
  return [research!, coding!]
}

async function listRuns(page: Page, threadId: string): Promise<RunSummary[]> {
  const response = await page.request.get(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs`,
    { headers: authHeaders() },
  )
  expect(response.ok(), `run list must be real: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { runs: RunSummary[] }).runs
}

async function readRun(page: Page, threadId: string, runId: string): Promise<{ run: RunSummary; events: RunEvent[] }> {
  const response = await page.request.get(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs/${encodeURIComponent(runId)}`,
    { headers: authHeaders() },
  )
  expect(response.ok(), `run detail must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as { run: RunSummary; events: RunEvent[] }
}

async function openThread(page: Page, title: string): Promise<void> {
  await page.locator(T.threadDirectory).getByText(title, { exact: true }).first().click()
  await expect(page).toHaveURL(/thread=/)
  await expect(page.locator(T.threadTranscript)).toBeVisible()
}

async function startRun(
  page: Page,
  goal: string,
  participants: RosterAgent[],
): Promise<{ requestId: string; runId: string }> {
  let requestId = ''
  page.on('request', (request) => {
    if (request.method() === 'POST' && /\/runs(?:\?|$)/.test(request.url())) {
      try {
        const body = JSON.parse(request.postData() ?? '') as { request_id?: string; goal?: string }
        if (body.goal === goal) requestId = body.request_id ?? ''
      } catch {
        requestId = ''
      }
    }
  })
  const created = page.waitForResponse(
    (response) => /\/runs(?:\?|$)/.test(response.url()) && response.request().method() === 'POST',
  )
  await page.getByRole('button', { name: /start collaboration/i }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel(/goal/i).fill(goal)
  for (const agent of participants) {
    const checkbox = dialog.getByRole('checkbox', { name: new RegExp(agent.name, 'i') })
    if (await checkbox.count()) await checkbox.first().check()
  }
  await dialog.getByRole('button', { name: /start run|confirm|launch/i }).first().click()
  const response = await created
  expect([200, 202]).toContain(response.status())
  const runId = ((await response.json()) as { id?: string }).id ?? ''
  expect(runId, 'run creation must return a durable server ID').not.toBe('')
  await expect.poll(() => requestId).not.toBe('')
  return { requestId, runId }
}

async function waitForTerminal(page: Page, threadId: string, runId: string): Promise<string> {
  await expect
    .poll(
      async () => {
        const runs = await listRuns(page, threadId)
        return runs.find((entry) => entry.id === runId)?.state ?? 'missing'
      },
      { timeout: 60_000 },
    )
    .toMatch(/completed|failed|blocked|cancelled|uncertain/)
  const runs = await listRuns(page, threadId)
  return runs.find((entry) => entry.id === runId)!.state
}

// The prototype server is shared by every test in this project. Reset the
// owner quota ledger between tests so one test cannot inherit an exhausted
// budget from another; assertions still exercise the real pilot endpoints.
test.beforeEach(async ({ page }) => {
  const response = await page.request.post('/api/pilot/e2e/reset', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
    },
  })
  expect(response.ok(), `pilot reset: ${response.status()} ${await response.text()}`).toBeTruthy()
})

test('Research and Coding turns are named, ordered and linked in the run record', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const [research, coding] = await pickParticipants(page)
  const title = `E2E collaboration ${uniqueId()}`
  const goal = `Compare two local caching options and outline the implementation ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [research.id, coding.id],
  })
  await signIn(page)
  await openThread(page, title)

  const { runId } = await startRun(page, goal, [research, coding])
  const terminal = await waitForTerminal(page, threadId, runId)
  expect(terminal).toBeTruthy()

  const detail = await readRun(page, threadId, runId)
  const sequences = detail.events.map((event) => event.sequence)
  expect(sequences).toEqual([...sequences].sort((a, b) => a - b))
  expect(new Set(sequences).size).toBe(sequences.length)

  // The offline echo provider (src/agency/prototype/e2e_app.py:49-52) answers
  // {"final": ...}; it never submits the {"propose_handoff": ...} payload that
  // collaboration.py:1240-1257 requires. This run therefore has no handoff to
  // assert — claiming one from turn_dispatched would be an unrelated event.
  // Real handoff events and their target shape are covered by the backend API
  // tests with a deterministic worker double. Here assert the server-backed
  // event contract the echo fixture actually produces: named initial turns.
  const kinds = detail.events.map((event) => event.kind)
  expect(kinds).toContain('run_created')
  expect(kinds).toContain('run_completed')
  const dispatched = detail.events.filter((event) => event.kind === 'turn_dispatched')
  expect(dispatched.map((event) => event.target_agent_id).sort()).toEqual(
    [research.id, coding.id].sort(),
  )
  for (const event of dispatched) {
    expect(event.agent_id, 'the server records the actual executing agent').toBe(
      event.target_agent_id,
    )
    expect(event.safe_summary, 'echo dispatches initial turns, never handoffs').toBe('initial')
  }
  expect(
    detail.events.filter(
      (event) => event.kind === 'handoff_accepted' || event.kind === 'handoff_refused',
    ),
    'the echo fixture cannot propose a handoff',
  ).toEqual([])
  expect(detail.events.some((event) => event.message_id)).toBe(true)

  // Turn messages are written by the backend while the UI stays open. Reload
  // to read the durable transcript instead of asserting on a stale query.
  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await openThread(page, title)

  const transcript = page.locator(T.threadTranscript)
  await expect(transcript).toContainText(research.name)
  await expect(transcript).toContainText(coding.name)

  const messages = await page.request.get(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/messages`,
    { headers: authHeaders() },
  )
  expect(messages.ok()).toBeTruthy()
  const messageIds = new Set(
    ((await messages.json()) as { messages: { id: string }[] }).messages.map((message) => message.id),
  )
  for (const event of detail.events.filter((event) => event.message_id)) {
    expect(messageIds.has(event.message_id!), `message link ${event.message_id}`).toBe(true)
  }
})

test('attempted and repeated handoffs are refused with a persisted reason', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const [research, coding] = await pickParticipants(page)
  const title = `E2E handoff refusal ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [research.id, coding.id],
  })
  await signIn(page)
  await openThread(page, title)

  await page.getByRole('button', { name: /start collaboration/i }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel(/goal/i).fill('Repeat the same handoff pair repeatedly')
  const duplicates = dialog.getByRole('checkbox', { name: new RegExp(research.name, 'i') })
  if (await duplicates.count()) {
    await duplicates.first().check()
    await expect(dialog.getByText(/already|duplicate|once|not eligible/i).first()).toBeVisible()
  }

  const response = await page.request.post(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs`,
    {
      headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
      data: {
        request_id: `e2e-repeat-${uniqueId()}`,
        goal: 'Repeat the same directed handoff',
        initial_agent_ids: [research.id, coding.id, coding.id],
      },
    },
  )
  if (response.status() >= 400) {
    expect(JSON.stringify(await response.json())).toMatch(/duplicate|invalid|refus|eligible|limit/i)
    return
  }
  expect([200, 202]).toContain(response.status())
  const accepted = (await response.json()) as { id: string }
  const detail = await readRun(page, threadId, accepted.id)
  const refusals = detail.events.filter((event) => /refus|denied|invalid/i.test(event.kind))
  expect(refusals.length).toBeGreaterThan(0)
  expect(refusals.some((event) => (event.safe_summary ?? '').length > 0)).toBe(true)
})

test('Stop run acknowledges the request and no later turns are published', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const [research, coding] = await pickParticipants(page)
  const title = `E2E stop ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [research.id, coding.id],
  })
  await signIn(page)
  await openThread(page, title)

  const goal = `Long bounded run ${uniqueId()}`
  const { runId } = await startRun(page, goal, [research, coding])
  await page.getByRole('button', { name: /stop run/i }).first().click()
  await expect(page.getByText(/stop requested/i).first()).toBeVisible()

  await waitForTerminal(page, threadId, runId)
  const first = await readRun(page, threadId, runId)
  await page.waitForTimeout(2500)
  const second = await readRun(page, threadId, runId)
  expect(second.events.map((event) => event.id)).toEqual(first.events.map((event) => event.id))
  expect(second.run.stop_requested || second.run.state === 'cancelled').toBe(true)
})

test('reload during a run recovers the same server-backed run by ID', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const [research, coding] = await pickParticipants(page)
  const title = `E2E reload run ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [research.id, coding.id],
  })
  await signIn(page)
  await openThread(page, title)

  const goal = `Run that must survive a reload ${uniqueId()}`
  const { runId } = await startRun(page, goal, [research, coding])

  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await openThread(page, title)

  await expect(page.getByText(runId, { exact: false }).first()).toBeVisible()
  const runs = await listRuns(page, threadId)
  expect(runs.filter((run) => run.id === runId)).toHaveLength(1)
  const serverRun = runs.find((run) => run.id === runId)!
  await expect(page.locator(T.threadTranscript)).toContainText(
    new RegExp(serverRun.state.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'),
  )
})

test('participant turns never include a private thread marker from outside the run', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const [research, coding] = await pickParticipants(page)
  const secret = `PRIVATE-MARKER-${uniqueId()}`
  await createThreadViaApi(page, `Private thread ${secret}`)
  const title = `E2E scope ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [research.id, coding.id],
  })
  await signIn(page)
  await openThread(page, title)

  const goal = `Shared context only ${uniqueId()}`
  const { runId } = await startRun(page, goal, [research, coding])
  await waitForTerminal(page, threadId, runId)
  const detail = await readRun(page, threadId, runId)
  expect(JSON.stringify(detail)).not.toContain(secret)
})

interface JourneyFixture {
  coding: string
  frontend: string
  subagent: string
}

interface JourneyEvidence {
  butler_task_id: string
  parent_task_id: string
  frontend_task_id: string
  subagent_task_id: string
  assignment_digest: string
  manifest_digest: string
  executor_id: string
  operation_calls: number
  available_pins: string[]
  unavailable_reason: string
  expires_at: string
}

async function postJourney<T>(page: Page, action: string, data: Record<string, unknown>): Promise<T> {
  const response = await page.request.post(`/api/pilot/e2e/capability-journey/${action}`, {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data,
  })
  expect(response.ok(), `${action}: ${response.status()} ${await response.text()}`).toBeTruthy()
  return (await response.json()) as T
}

function rowValue(
  body: { sections: Record<string, { rows: { label: string; value: string; unavailable_reason?: string }[] }> },
  section: string,
  label: string,
): { value: string; unavailable_reason?: string } {
  const row = body.sections[section]?.rows.find((item) => item.label === label)
  expect(row, `${section}/${label} must be projected`).toBeTruthy()
  return row!
}

test('Butler → Coding → Frontend → Subagent keeps governed evidence across reload and expiry', async ({ page }) => {
  await skipIfRunsUnavailable(page)
  const marker = uniqueId()
  const fixture = await postJourney<JourneyFixture>(page, 'start', { marker })
  const coding = { id: fixture.coding, name: 'Domain Fixture' }
  const frontend = { id: fixture.frontend, name: 'Specialist Fixture' }
  const goal = `E2E_CAPABILITY_JOURNEY review accessibility ${marker}`
  const title = `E2E capability journey ${marker}`
  const threadId = await createThreadViaApi(page, title, {
    kind: 'group',
    participant_agent_ids: [coding.id, frontend.id],
  })
  await signIn(page)
  await openThread(page, title)

  const { runId } = await startRun(page, goal, [coding, frontend])
  await waitForTerminal(page, threadId, runId)
  const run = await readRun(page, threadId, runId)
  expect(run.events.some((event) => event.kind === 'handoff_accepted' && event.target_agent_id === frontend.id)).toBe(true)
  const turnIds = run.events.filter((event) => event.kind === 'turn_completed').map((event) => event.agent_id)
  expect(turnIds).toEqual([coding.id, frontend.id])
  const butlerTaskId = run.events.find((event) => event.kind === 'turn_completed' && event.agent_id === coding.id)?.task_id
  expect(butlerTaskId).toBeTruthy()

  // The controlled fixture continues the same owner request into the typed
  // hierarchy, executes one harmless pin and persists the Task 3 assignment.
  const evidence = await postJourney<JourneyEvidence>(page, 'evidence', { butler_task_id: butlerTaskId })
  expect(evidence.executor_id).toBe(frontend.id)
  expect(evidence.operation_calls).toBe(1)
  expect(evidence.available_pins).toContain('e2e-count@1.0.0')
  expect(evidence.unavailable_reason).toBe('skill_retired')
  expect(evidence.assignment_digest).toMatch(/^sha256:[0-9a-f]{64}$/)
  expect(evidence.manifest_digest).toMatch(/^sha256:[0-9a-f]{64}$/)

  const projection = await page.request.get(
    `/api/pilot/agents/${encodeURIComponent(frontend.id)}/capabilities`,
    { headers: authHeaders() },
  )
  expect(projection.ok()).toBeTruthy()
  const projected = (await projection.json()) as Parameters<typeof rowValue>[0]
  expect(rowValue(projected, 'skills', 'Blueprint').value).toContain(`${frontend.id}@1.0.0`)
  expect(rowValue(projected, 'skills', 'Manifest').value).toContain('gov-profile@1.0.0')
  expect(rowValue(projected, 'skills', 'Manifest digest').value).toBe(evidence.manifest_digest)
  expect(rowValue(projected, 'skills', 'Effective skills').value).toBe('e2e-count@1.0.0')
  expect(rowValue(projected, 'skills', 'Skill: e2e-count@1.0.0').value).toContain('approved manifest')
  const optional = rowValue(projected, 'skills', 'Skill: e2e-optional@2.0.0')
  expect(optional.value).not.toBe('Unknown')
  expect(optional.unavailable_reason).toBe('skill_retired')
  expect(rowValue(projected, 'subagents', 'Actual executor').value).toBe(frontend.id)
  expect(rowValue(projected, 'subagents', 'Parent task').value).toBe(evidence.parent_task_id)
  expect(rowValue(projected, 'subagents', 'Parent identity').value).toBe(coding.id)

  // Reload: durable task evidence and identities, not browser memory.
  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Agents', exact: true }).click()
  await expect(page).toHaveURL(/\/agents$/)
  await page.locator(`#agent-row-${frontend.id} button`).first().click()
  await page.getByRole('tab', { name: 'Capabilities' }).click()
  await expect(page.getByRole('region', { name: `Capabilities for ${frontend.id}` })).toBeVisible()
  const pickSection = async (key: 'skills' | 'subagents', label: string) => {
    const picker = page.locator('#agent-capability-section-picker')
    const button = page.getByRole('button', { name: label, exact: true })
    // Both breakpoints render the picker; desktop hides it with CSS. Wait for
    // whichever section control the projection has finished rendering.
    await expect(picker.or(button).first()).toBeVisible({ timeout: 10_000 })
    if (await picker.count()) await picker.selectOption(key, { force: true })
    else await button.click()
  }
  await pickSection('skills', 'Skills')
  await expect(page.getByRole('row').filter({ hasText: 'Skill: e2e-count@1.0.0' })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: 'skill_retired' })).toBeVisible()
  await pickSection('subagents', 'Subagents')
  await expect(page.locator('[data-testid="agent-capabilities-row"]').filter({ hasText: 'Actual executor' })).toBeVisible()
  await expect(page.locator('[data-testid="agent-capabilities-row"]').filter({ hasText: frontend.id })).toBeVisible()
  const roster = await fetchRoster(page)
  expect(roster.map((agent) => agent.id)).toEqual(expect.arrayContaining([coding.id, frontend.id, fixture.subagent]))

  // After the finite lease the Subagent receives no further work.
  const expiry = await postJourney<{ refused: boolean; error: string; tasks_before: number; tasks_after: number }>(page, 'expire', {
    subagent_task_id: evidence.subagent_task_id,
  })
  expect(expiry.refused).toBe(true)
  expect(expiry.error).toMatch(/lease expired/i)
  expect(expiry.tasks_after).toBe(expiry.tasks_before)
  const after = await postJourney<{ operation_calls: number }>(page, 'evidence', { butler_task_id: butlerTaskId })
  expect(after.operation_calls).toBe(1)
})
