/*
  U06 · Pilot parity in one composer and one receipt.

  Two layers, same file:
  - The client grammar (src/lib/calculator.ts) and the receipt rules
    (src/lib/taskReceipt.ts) are exercised directly: the same bounds the server
    enforces, no evaluation, honest queued/running/uncertain/terminal phases and
    an exact verification identity guard. No browser is involved.
  - Live journeys run against a dedicated server pair
    (playwright.config.ts pilot-desktop/pilot-mobile) because they submit real
    owner tasks and calculations and share that pair's five-request owner
    quota. Each test unlocks in its own browser context: the owner bearer is
    memory-only by design.

  Honest limits: the echo provider answers a calculation with prose, so the
  live checker verdict is always "Unable to verify" (a useful negative
  control). A task that is still running is not reachable in the echo
  fixture - the cancellation journey synthesizes the RUNNING view from the
  real task while the cancel itself is a real server write.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'
import { validateCalculatorExpression } from '../src/lib/calculator.js'
import {
  receiptState,
  responseBindingMatches,
  verificationMatchesTask,
  type TaskLike,
  type VerificationLike,
} from '../src/lib/taskReceipt.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  directory: '[data-testid="thread-directory"]',
  conversation: '[data-testid="thread-conversation"]',
  transcript: '[data-testid="thread-transcript"]',
  composer: '[data-testid="thread-composer"]',
  expression: '[data-testid="thread-composer-expression"]',
  send: '[data-testid="butler-send"]',
  receipt: '[data-testid="task-receipt"]',
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function taskView(overrides: Partial<TaskLike> = {}): TaskLike {
  return {
    request_id: 'req-1',
    task_id: 'task-1',
    thread_id: 'thread-1',
    state: 'ADMITTED',
    cancel_requested: false,
    uncertain: false,
    ...overrides,
  }
}

function verificationView(overrides: Partial<VerificationLike> = {}): VerificationLike {
  return {
    task_id: 'task-1',
    request_id: 'req-1',
    thread_id: 'thread-1',
    execution_state: 'COMPLETED',
    receipt: null,
    reason: 'not_requested',
    ...overrides,
  }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

function ownerHeaders(csrf: string): Record<string, string> {
  return {
    Authorization: `Bearer ${OWNER_TOKEN}`,
    'X-Prototype-CSRF': csrf,
    'Content-Type': 'application/json',
  }
}

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: ownerHeaders(await csrfToken(page)),
    data: { request_id: `e2e-pilot-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openThreads(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)
}

/** Select one thread on either layout (the phone shows one pane at a time). */
async function openThread(page: Page, title: string): Promise<void> {
  const back = page.getByRole('button', { name: 'Back to threads' }).first()
  if (await back.isVisible()) await back.click()
  const directory = page.locator(T.directory)
  await expect(directory).toBeVisible()
  await directory.getByPlaceholder('Search threads').fill(title)
  await directory.getByText(title, { exact: true }).first().click()
  await expect(page).toHaveURL(/thread=/)
  await expect(page.locator(T.conversation)).toBeVisible()
}

test.describe('pure rules', () => {
  test('the client grammar mirrors the server bounds and never evaluates', () => {
    for (const ok of [
      '0',
      '2+3*4',
      '(2 + 3) * 4',
      '-5',
      '+5',
      '1\t+\t2',
      '((((((((((((1))))))))))))',
    ]) {
      expect(validateCalculatorExpression(ok), ok).toEqual({ ok: true })
    }
    for (const bad of [
      '',
      '4/2',
      '2.5',
      'alert(1)',
      '01',
      '1 2',
      '1 +',
      'x',
      '1\n+2',
      '9'.repeat(17),
      '1000000000000000+1',
      `${'1+'.repeat(32)}1`,
      `${'('.repeat(13)}1${')'.repeat(13)}`,
    ]) {
      expect(validateCalculatorExpression(bad).ok, bad).toBe(false)
    }
    // The bounds are named, not silently generic.
    expect(validateCalculatorExpression('4/2')).toMatchObject({ problem: 'grammar' })
    expect(validateCalculatorExpression(`${'1+'.repeat(32)}1`)).toMatchObject({ problem: 'tokens' })
    expect(validateCalculatorExpression(`${'('.repeat(13)}1${')'.repeat(13)}`)).toMatchObject({
      problem: 'depth',
    })
    expect(validateCalculatorExpression('1000000000000000+1')).toMatchObject({
      problem: 'magnitude',
    })
  })

  test('the receipt phase is honest about queued, running, uncertain and terminal', () => {
    expect(receiptState(null).phase).toBe('unknown')
    expect(receiptState(taskView({ state: 'ADMITTED' }))).toMatchObject({
      phase: 'queued',
      label: 'Queued',
      settled: false,
    })
    expect(receiptState(taskView({ state: 'RUNNING' }))).toMatchObject({
      phase: 'running',
      settled: false,
    })
    // Uncertainty wins over a nominal terminal state.
    expect(receiptState(taskView({ state: 'UNCERTAIN' })).phase).toBe('uncertain')
    const contradictory = receiptState(taskView({ state: 'COMPLETED', uncertain: true }))
    expect(contradictory.phase).toBe('uncertain')
    expect(contradictory.detail).toContain('reconcile')
    // A requested cancellation never renames the server state.
    const cancelling = receiptState(taskView({ state: 'RUNNING', cancel_requested: true }))
    expect(cancelling).toMatchObject({ label: 'Running', cancelRequested: true })
    expect(receiptState(taskView({ state: 'COMPLETED' }))).toMatchObject({
      phase: 'completed',
      settled: true,
    })
    for (const state of ['FAILED', 'DENIED', 'CANCELLED']) {
      expect(receiptState(taskView({ state })).settled, state).toBe(true)
    }
  })

  test('a stored check is shown only for the exact task, request, thread and state', () => {
    const task = taskView({ state: 'COMPLETED' })
    const exact = verificationView({ execution_state: 'COMPLETED' })
    expect(verificationMatchesTask(exact, task)).toBe(true)
    for (const stale of [
      verificationView({ task_id: 'task-2', execution_state: 'COMPLETED' }),
      verificationView({ request_id: 'req-2', execution_state: 'COMPLETED' }),
      verificationView({ thread_id: 'thread-2', execution_state: 'COMPLETED' }),
      verificationView({ execution_state: 'RUNNING' }),
      null,
    ]) {
      expect(verificationMatchesTask(stale, task), JSON.stringify(stale)).toBe(false)
    }
    expect(verificationMatchesTask(exact, null)).toBe(false)
  })

  test('the response binding needs both digests and an exact match', () => {
    const digest = 'a'.repeat(64)
    expect(responseBindingMatches(digest, digest)).toBe(true)
    expect(responseBindingMatches(digest, 'b'.repeat(64))).toBe(false)
    expect(responseBindingMatches(digest, null)).toBe(false)
    expect(responseBindingMatches(null, digest)).toBe(false)
  })
})

test('one composer: message and calculation share one input and one receipt', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const title = `E2E pilot parity ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)
  await openThread(page, title)

  // Exactly one visible composer input on this thread.
  await expect(page.locator(`${T.composer}:visible`)).toHaveCount(1)
  await expect(page.locator('[data-testid="butler-composer"]:visible')).toHaveCount(0)
  const messageInput = page.locator(T.composer)
  await messageInput.fill('unicode draft · 情绪 🚀')
  await page.getByTestId('composer-mode-calculation').click()
  await expect(messageInput).toHaveCount(0)
  const expressionInput = page.locator(T.expression)
  await expect(expressionInput).toBeVisible()
  await page.getByTestId('composer-mode-message').click()
  await expect(messageInput).toHaveValue('unicode draft · 情绪 🚀')

  const calculationPosts: { request_id: string; thread_id: string; expression: string }[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/pilot/calculator-tasks')) {
      calculationPosts.push(request.postDataJSON())
    }
  })

  // Invalid arithmetic is refused before any request is made.
  await page.getByTestId('composer-mode-calculation').click()
  await expressionInput.fill('4/2')
  await page.locator(T.send).click()
  await expect(page.getByTestId('calculation-error')).toContainText('No division')
  expect(calculationPosts).toHaveLength(0)

  // A valid expression is admitted exactly once even with two synchronous
  // Enter events: the send lock is taken before the first await.
  await expressionInput.fill('(2 + 3) * 4')
  await expressionInput.evaluate((element) => {
    const fire = () =>
      element.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
      )
    fire()
    fire()
  })
  await expect.poll(() => calculationPosts.length).toBe(1)
  const sent = calculationPosts[0]
  expect(sent.expression).toBe('(2 + 3) * 4')

  const receipt = page.locator(T.receipt)
  await expect(receipt).toBeVisible()
  await expect(receipt.getByTestId('receipt-request')).toContainText(sent.request_id)
  await expect(receipt.getByTestId('receipt-thread')).toContainText(title)
  await expect(receipt.getByTestId('receipt-recipient')).toContainText('Butler')
  await expect(receipt.getByTestId('receipt-task')).not.toBeEmpty()

  // Usage is on demand, never an always-open bill.
  const usage = receipt.getByTestId('receipt-usage')
  await expect(usage.getByText('Model attempts')).toHaveCount(0)
  await usage.locator('summary').click()
  await expect(usage.getByText('Model attempts:')).toBeVisible()
  await expect(usage).toContainText('not token usage or a bill')

  // The independent check names its parts separately and binds to the bytes.
  const check = receipt.getByTestId('receipt-check')
  await expect(check.getByText('Unable to verify')).toBeVisible({ timeout: 30_000 })
  await expect(receipt.getByTestId('check-execution')).toHaveText('COMPLETED')
  await expect(receipt.getByTestId('check-expected')).toHaveText('20')
  await expect(receipt.getByTestId('check-observed')).toHaveText('No integer answer')
  await expect(receipt.getByTestId('check-method')).toHaveText('bounded_integer_arithmetic/v1')
  await expect(receipt.getByTestId('check-binding')).toContainText(
    /Exact saved response bytes match output SHA-256 [0-9a-f]{64}/,
  )
  await expect(receipt.getByTestId('receipt-state-detail')).toContainText(
    'not an independently verified answer',
  )

  // The same calculation is one typed card in the transcript, not the prompt.
  const transcript = page.locator(T.transcript)
  const card = transcript.getByTestId('calculation-card')
  await expect(card).toBeVisible({ timeout: 30_000 })
  await expect(card).toContainText('(2 + 3) * 4')
  await expect(card).toContainText('Could not verify')

  // An ordinary follow-up switches the one receipt to the new turn.
  const turnPosts: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/pilot/tasks')) {
      turnPosts.push(request.postData() ?? '')
    }
  })
  await page.getByTestId('composer-mode-message').click()
  const before = await receipt.getByTestId('receipt-task').textContent()
  await messageInput.fill(`E2E parity unicode 情绪 🚀 ${uniqueId()}`)
  await messageInput.evaluate((element) => {
    const fire = () =>
      element.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
      )
    fire()
    fire()
  })
  await expect.poll(() => turnPosts.length).toBe(1)
  await expect.poll(() => receipt.getByTestId('receipt-task').textContent()).not.toBe(before)
  await expect(check.getByText('Not requested')).toBeVisible({ timeout: 30_000 })
})

test('a dropped admission response keeps one intent and one durable task', async ({ page }) => {
  test.setTimeout(120_000)
  const title = `E2E pilot dropped ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)
  await openThread(page, title)

  // Synthesized RUNNING view (the echo turn finishes in milliseconds) while
  // every write and the cancellation stay real.
  let releaseRunning = false
  await page.route(/\/api\/pilot\/tasks\/[^/?]+$/, async (route) => {
    if (route.request().method() !== 'GET' || releaseRunning) return route.continue()
    const response = await route.fetch()
    const body = (await response.json()) as TaskLike
    if (body.thread_id !== threadId) return route.fulfill({ response, json: body })
    return route.fulfill({
      response,
      json: { ...body, state: 'RUNNING', cancel_requested: false },
    })
  })

  const posted: { request_id: string; thread_id: string; message: string }[] = []
  let dropped = false
  await page.route('**/api/pilot/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    posted.push(route.request().postDataJSON())
    if (dropped) return route.continue()
    dropped = true
    // The server admits the task, but the page never sees the answer.
    await route.fetch()
    await route.abort('failed')
  })

  const messageInput = page.locator(T.composer)
  await messageInput.fill(`dropped response ${uniqueId()}`)
  await page.locator(T.send).click()

  await expect(page.getByText('Checking submission')).toBeVisible()
  const retry = page.getByRole('button', { name: 'Retry exactly' })
  await expect(retry).toBeVisible()
  const retryResponse = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  await retry.click()
  const replayed = (await (await retryResponse).json()) as TaskLike & { replayed?: boolean }
  await expect.poll(() => posted.length).toBe(2)
  expect(posted[1].request_id).toBe(posted[0].request_id)
  expect(posted[1].message).toBe(posted[0].message)
  // The retry is a replay of the same intent, not a second durable task.
  expect(replayed.replayed).toBe(true)
  const listed = await page.request.get('/api/pilot/tasks?limit=100', {
    headers: ownerHeaders(await csrfToken(page)),
  })
  const tasks = ((await listed.json()) as { tasks: TaskLike[] }).tasks
  expect(tasks.filter((task) => task.request_id === posted[0].request_id)).toHaveLength(1)

  // Cancellation is requested explicitly and only the server confirms state.
  const receipt = page.locator(T.receipt)
  await expect(receipt.getByTestId('receipt-cancel')).toBeVisible({ timeout: 30_000 })
  await receipt.getByTestId('receipt-cancel').click()
  await expect(receipt.getByTestId('receipt-cancel-note')).toContainText(
    /Server-confirmed task state: \w+/,
    { timeout: 30_000 },
  )
  releaseRunning = true
  await receipt.getByRole('button', { name: 'Refresh status' }).click()
  await expect(receipt.getByText('Completed', { exact: true })).toBeVisible({ timeout: 30_000 })
})

test('a stored check that arrives after switching conversations is never shown', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const titleA = `E2E pilot late A ${uniqueId()}`
  const titleB = `E2E pilot late B ${uniqueId()}`
  await createThreadViaApi(page, titleA)
  await createThreadViaApi(page, titleB)
  await signIn(page)
  await openThreads(page)
  await openThread(page, titleA)

  // Hold the stored-check read until after the owner switched conversations.
  let releaseCheck: () => void = () => undefined
  const held = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  let checkRequested = false
  await page.route('**/api/pilot/tasks/*/verification', async (route) => {
    checkRequested = true
    await held
    return route.continue()
  })

  await page.getByTestId('composer-mode-calculation').click()
  await page.locator(T.expression).fill('6 * 7')
  await page.locator(T.send).click()
  const receipt = page.locator(T.receipt)
  await expect(receipt).toBeVisible()
  await expect(receipt.getByText('Completed', { exact: true })).toBeVisible({ timeout: 30_000 })
  await expect.poll(() => checkRequested).toBe(true)

  await openThread(page, titleB)
  releaseCheck()

  // Nothing from the previous task's check is painted under the new thread.
  await expect(page.locator(T.receipt)).toHaveCount(0)
  await expect(page.getByText('42', { exact: true })).toHaveCount(0)
  await expect(page.getByText('Unable to verify')).toHaveCount(0)

  // A draft in B survives a round trip to A, and the late check never appears.
  const messageInput = page.locator(T.composer)
  await messageInput.fill('draft kept in B')
  await openThread(page, titleA)
  await openThread(page, titleB)
  await expect(messageInput).toHaveValue('draft kept in B')
  await expect(page.locator(T.receipt)).toHaveCount(0)
})

test('a quota denial keeps the draft and offers no automatic retry', async ({ page }) => {
  const title = `E2E pilot quota ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await openThreads(page)
  await openThread(page, title)

  let attempts = 0
  await page.route('**/api/pilot/calculator-tasks', async (route) => {
    attempts += 1
    return route.fulfill({
      status: 429,
      json: {
        error: 'Owner quota exceeded.',
        code: 'quota',
        request_id: null,
        task_id: null,
        uncertain: false,
        retryable: false,
      },
    })
  })
  await page.getByTestId('composer-mode-calculation').click()
  const expressionInput = page.locator(T.expression)
  await expressionInput.fill('1 + 1')
  await page.locator(T.send).click()

  await expect(page.getByText('The server throttled this request. Wait and retry.')).toBeVisible()
  await expect(expressionInput).toHaveValue('1 + 1')
  await expect(page.getByRole('button', { name: 'Retry exactly' })).toBeVisible()
  await expect(page.locator(T.receipt)).toHaveCount(0)
  // Nothing retried on its own.
  await page.waitForTimeout(2_000)
  expect(attempts).toBe(1)
})
