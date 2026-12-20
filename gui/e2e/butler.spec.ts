import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'
import { watchConsole } from './helpers.js'
import { expectTokenAccepted } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  launcher: '[data-testid="butler-launcher"]',
  window: '[data-testid="butler-window"]',
  header: '[data-testid="butler-header"]',
  directory: '[data-testid="butler-directory"]',
  transcript: '[data-testid="butler-transcript"]',
  composer: '[data-testid="butler-composer"]',
  send: '[data-testid="butler-send"]',
  minimize: '[data-testid="butler-minimize"]',
  openFull: '[data-testid="butler-open-full"]',
  threadDirectory: '[data-testid="thread-directory"]',
  threadTranscript: '[data-testid="thread-transcript"]',
  threadComposer: '[data-testid="thread-composer"]',
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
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

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await navigateViaSidebar(page, 'Dashboard', /\/mission-control\/?$/)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  return body.csrf_token
}

async function createThreadViaApi(
  page: Page,
  title: string,
  extra: Record<string, unknown> = {},
): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-thread-${uniqueId()}`, title, ...extra },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  const body = (await response.json()) as { thread: { id: string } }
  return body.thread.id
}

async function messagesFor(page: Page, threadId: string): Promise<{ role: string; content: string; id: string }[]> {
  const response = await page.request.get(`/api/pilot/threads/${encodeURIComponent(threadId)}/messages`, {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { messages: { role: string; content: string; id: string }[] }
  return body.messages
}

async function showDirectory(page: Page): Promise<void> {
  const window = page.locator(T.window)
  if (await window.locator(T.directory).isVisible()) return
  await window.getByRole('button', { name: /^threads\b/i }).first().click()
  await expect(window.locator(T.directory)).toBeVisible()
}

async function selectThreadInButler(page: Page, title: string): Promise<void> {
  await showDirectory(page)
  await page.locator(T.window).locator(T.directory).getByText(title, { exact: true }).first().click()
  await expect(page.locator(T.window).locator(T.header)).toContainText(title)
}

test('Butler launches from Dashboard, Forge, Agents and a route error', async ({ page }) => {
  const routes = ['/', '/forge', '/agents', '/this-route-does-not-exist']
  for (const route of routes) {
    await gotoMC(page, route)
    const launcher = page.locator(T.launcher)
    await expect(launcher, `${route}: launcher`).toBeVisible()
    await launcher.click()
    const window = page.locator(T.window)
    await expect(window, `${route}: window`).toBeVisible()
    await expect(window.locator(T.header), `${route}: header`).toBeVisible()
  }
})

test('draft and selected thread survive navigation, minimize and return', async ({ page }) => {
  const title = `E2E draft ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)

  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const window = page.locator(T.window)
  const draft = `draft that must survive ${uniqueId()}`
  await window.locator(T.composer).fill(draft)
  await expect(window.locator(T.header)).toContainText(title)

  // On the mobile width the Butler window is a modal sheet over the shell:
  // the sidebar is unreachable while it is open. Minimize first (an owner
  // action the test already checks), navigate, then reopen and re-check the
  // draft and selected thread.
  await window.locator(T.minimize).click()
  await expect(window).toBeHidden()
  await navigateViaSidebar(page, 'Agents', /\/agents$/)
  await page.locator(T.launcher).click()
  await expect(window.locator(T.composer)).toHaveValue(draft)
  await expect(window.locator(T.header)).toContainText(title)

  await window.locator(T.minimize).click()
  await expect(window).toBeHidden()
  await page.locator(T.launcher).click()
  await expect(window.locator(T.composer)).toHaveValue(draft)
  await expect(window.locator(T.header)).toContainText(title)
})

test('a real echo-provider task yields one receipt and one canonical message after reload', async ({ page }) => {
  const title = `E2E send ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)

  const bodyText = `owner task ${uniqueId()}`
  let requestId = ''
  await page.locator(T.window).locator(T.composer).fill(bodyText)
  const receipt = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  await page.locator(T.window).locator(T.send).click()
  const admitted = await receipt
  expect([200, 202]).toContain(admitted.status())
  const receiptBody = (await admitted.json()) as { request_id: string; task_id: string }
  requestId = receiptBody.request_id
  expect(requestId).toBeTruthy()

  // The echo fixture can settle before the pending badge is observed. Accept
  // either the visible acknowledgement or the canonical user message in the
  // transcript — never an invented success state.
  await expect
    .poll(async () => {
      const window = page.locator(T.window)
      const acknowledgement = window.getByText(/queued|admitted|running|completed|sending|uncertain|failed/i)
      return (
        (await acknowledgement.count()) > 0 ||
        (await window.locator(T.transcript).getByText(bodyText, { exact: true }).count()) > 0
      )
    }, { timeout: 15_000 })
    .toBe(true)

  await expect
    .poll(async () => {
      const messages = await messagesFor(page, threadId)
      return messages.filter((message) => message.role === 'user' && message.content === bodyText).length
    }, { timeout: 30_000 })
    .toBe(1)

  const tasksResponse = await page.request.get('/api/pilot/tasks?limit=100', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  expect(tasksResponse.ok()).toBeTruthy()
  const tasks = ((await tasksResponse.json()) as { tasks: { request_id: string }[] }).tasks
  expect(tasks.filter((task) => task.request_id === requestId)).toHaveLength(1)

  await page.reload()
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await navigateViaSidebar(page, 'Threads', /\/threads/)

  await page.locator(T.threadDirectory).getByText(title, { exact: true }).first().click()
  await expect(page.locator(T.threadTranscript).getByText(bodyText, { exact: true }).first()).toBeVisible()
  const reloaded = await messagesFor(page, threadId)
  expect(reloaded.filter((message) => message.role === 'user' && message.content === bodyText)).toHaveLength(1)
})

test('disconnected pilot surface reports the outage without claiming success', async ({ page }) => {
  await signIn(page)
  await page.route(/\/api\/pilot\/(threads|tasks|capabilities)/, (route) => route.abort('failed'))
  await page.locator(T.launcher).click()
  await expect(
    page.locator(T.window).getByText(/unavailable|offline|disconnected|could not|connection|retry|failed/i).first(),
  ).toBeVisible()
  await expect(page.locator(T.window).getByText(/message sent|task queued|completed/i)).toHaveCount(0)
})

test('a 401 from the pilot surface opens the sign-in gate', async ({ page }) => {
  const title = `E2E private ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await page.route('**/api/pilot/**', (route) =>
    route.fulfill({
      status: 401,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'unauthorized' }),
    }),
  )
  await page.locator(T.launcher).click()
  await expect(page.getByText(/sign in/i).first()).toBeVisible()
  await expect(page.locator(T.window).getByText(title)).toHaveCount(0)
})

test('retry after an ambiguous response reuses the exact request ID and body', async ({ page }) => {
  const title = `E2E retry ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)

  const bodyText = `ambiguous send ${uniqueId()}`
  await page.locator(T.window).locator(T.composer).fill(bodyText)
  let firstBody: string | null = null
  await page.route('**/api/pilot/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    if (firstBody === null) {
      firstBody = route.request().postData()
      return route.abort('failed')
    }
    return route.continue()
  })

  await page.locator(T.window).locator(T.send).click()
  await expect.poll(() => firstBody).not.toBeNull()
  await expect(
    page.locator(T.window).getByText(/checking submission|unknown|uncertain|retry|could not/i).first(),
  ).toBeVisible()

  const second = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  // Scope to the composer: the thread title itself may contain "retry", and
  // the ⋯ thread-actions trigger is named after the thread.
  const retry = page
    .getByTestId('butler-composer-panel')
    .getByRole('button', { name: /retry|check submission|check status/i })
    .first()
  if (await retry.count()) await retry.click()
  else await page.locator(T.window).locator(T.send).click()
  const accepted = await second
  expect([200, 202]).toContain(accepted.status())
  const secondBody = accepted.request().postData()
  expect(secondBody).toBe(firstBody)
  const requestId = ((await accepted.json()) as { request_id: string }).request_id
  const tasksResponse = await page.request.get('/api/pilot/tasks?limit=100', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  const tasks = ((await tasksResponse.json()) as { tasks: { request_id: string }[] }).tasks
  expect(tasks.filter((task) => task.request_id === requestId)).toHaveLength(1)
})

test('desktop Escape only minimizes from inside Butler and returns focus to the launcher', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const title = `E2E escape ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const window = page.locator(T.window)
  await expect(window).toBeVisible()
  expect(await window.getAttribute('aria-modal')).not.toBe('true')

  await window.locator(T.composer).focus()
  await page.keyboard.press('Escape')
  await expect(window).toBeHidden()
  await expect(page.locator(T.launcher)).toBeFocused()

  await page.locator(T.launcher).click()
  await expect(window).toBeVisible()
  const behind = page.getByRole('link', { name: 'Agents', exact: true }).first()
  await behind.focus()
  await expect(behind).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(window).toBeVisible()
})

test('the mobile sheet fills the viewport and keeps the composer above a virtual keyboard', async ({ page }) => {
  // Select the thread at desktop width first: this journey checks the sheet's
  // geometry and composer placement, not the directory hit target.
  const title = `E2E sheet ${uniqueId()}`
  await createThreadViaApi(page, title)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  await page.setViewportSize({ width: 390, height: 844 })
  const window = page.locator(T.window)
  const box = await window.boundingBox()
  expect(box).not.toBeNull()
  expect(Math.abs(box!.width - 390)).toBeLessThan(12)
  expect(Math.abs(box!.height - 844)).toBeLessThan(12)
  await expect(window.locator(T.header)).toBeVisible()
  await expect(window.locator(T.composer)).toBeVisible()

  await window.locator(T.composer).focus()
  await page.setViewportSize({ width: 390, height: 600 })
  const composer = window.locator(T.composer)
  const composerBox = await composer.boundingBox()
  expect(composerBox).not.toBeNull()
  expect(composerBox!.y + composerBox!.height).toBeLessThanOrEqual(600)
  await expect(window.locator(T.send)).toBeVisible()
  const overflow = await page.evaluate('document.documentElement.scrollWidth - window.innerWidth')
  expect(overflow).toBeLessThanOrEqual(2)
})

test('opening a thread full page never creates a second composer', async ({ page }) => {
  const title = `E2E full page ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  await page.locator(T.window).locator(T.openFull).click()
  await expect(page).toHaveURL(/\/threads\?thread=/)
  await expect(page.locator(T.window)).toBeHidden()
  await expect(page.locator(T.threadComposer)).toBeVisible()
  await expect(page.locator(`${T.composer}:visible, ${T.threadComposer}:visible`)).toHaveCount(1)

  await page.locator(T.launcher).click()
  await expect(page.locator(T.threadComposer)).toBeFocused()
  await expect(page.locator(`${T.composer}:visible, ${T.threadComposer}:visible`)).toHaveCount(1)
})

test('new conversation opens as one modal dialog, focuses its heading, and Escape returns focus', async ({
  page,
}) => {
  await signIn(page)
  await navigateViaSidebar(page, 'Threads', /\/threads/)

  // Exactly one directory instance owns the trigger on the Threads page.
  const newButton = page.getByTestId('thread-new')
  await expect(newButton).toBeVisible()
  await expect(page.getByTestId('thread-directory')).toHaveCount(1)

  // Filters are an infrequent control behind a disclosure; Visibility is a
  // labelled native select inside it.
  const filters = page.getByTestId('thread-directory').getByTestId('thread-filters')
  const visibility = filters.getByTestId('thread-visibility').getByLabel('Visibility')
  await expect(visibility).toBeHidden()
  await filters.locator('summary').click()
  await expect(visibility).toBeVisible()
  await visibility.selectOption('Mine')
  await expect(visibility).toHaveValue('Mine')
  await visibility.selectOption('All accessible')

  await newButton.click()
  const dialog = page.getByRole('dialog', { name: 'New conversation' })
  await expect(dialog).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(1)
  await expect(dialog.getByRole('heading', { name: 'New conversation' })).toBeFocused()

  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(newButton).toBeFocused()
})

test('a 409 conflict preserves the draft and Retry resubmits the same text', async ({ page }) => {
  const title = `E2E conflict ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)
  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)

  const bodyText = `conflict send ${uniqueId()}`
  await page.locator(T.window).locator(T.composer).fill(bodyText)
  let attempts = 0
  let firstBody: string | null = null
  await page.route('**/api/pilot/tasks', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    attempts += 1
    if (attempts === 1) {
      firstBody = route.request().postData()
      return route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ error: 'conflict' }),
      })
    }
    return route.continue()
  })

  await page.locator(T.window).locator(T.send).click()
  await expect(
    page.locator(T.window).getByText('Another message was still being processed. Try again in a moment.'),
  ).toBeVisible()
  // The draft survives the conflict; only a successful send clears it.
  await expect(page.locator(T.window).locator(T.composer)).toHaveValue(bodyText)

  const second = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  await page.locator(T.window).getByRole('button', { name: 'Retry', exact: true }).click()
  const accepted = await second
  expect([200, 202]).toContain(accepted.status())
  expect(accepted.request().postData()).toBe(firstBody)
})

test('DENIED turns render plain-English notices, never the raw error code', async ({ page }) => {
  const title = `E2E denied ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)

  const taskView = (taskId: string, response: string | null, errorCode: string) => ({
    request_id: `req-${taskId}`,
    task_id: taskId,
    thread_id: threadId,
    state: 'DENIED',
    replayed: false,
    cancel_requested: false,
    response,
    assessment: null,
    error_code: errorCode,
    uncertain: false,
    usage: { model_attempts: 0, tool_attempts: 0 },
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-15T00:00:00Z',
  })
  const tasksById: Record<string, ReturnType<typeof taskView>> = {
    // No backend plain-English response: the humanized quota fallback shows.
    'denied-task-quota': taskView('denied-task-quota', '', 'quota'),
    // Backend plain-English response present: it wins over the generic fallback.
    'denied-task-custom': taskView(
      'denied-task-custom',
      'The provider is unavailable right now.',
      'provider_error',
    ),
  }
  await page.route('**/api/pilot/threads/*/messages*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        next_cursor: null,
        messages: [
          {
            id: 'denied-owner-1',
            thread_id: threadId,
            role: 'user',
            content: 'a question that was denied',
            author_kind: 'owner',
            created_at: '2026-12-15T00:00:00Z',
          },
          {
            id: 'denied-assistant-quota',
            thread_id: threadId,
            role: 'assistant',
            content: '',
            author_kind: 'butler',
            task_id: 'denied-task-quota',
            created_at: '2026-12-15T00:00:01Z',
          },
          {
            id: 'denied-assistant-custom',
            thread_id: threadId,
            role: 'assistant',
            content: '',
            author_kind: 'butler',
            task_id: 'denied-task-custom',
            created_at: '2026-12-15T00:00:02Z',
          },
        ],
      }),
    })
  })
  await page.route('**/api/pilot/tasks/*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const taskId = decodeURIComponent(route.request().url().split('/tasks/').at(-1) ?? '')
    const view = tasksById[taskId]
    if (!view) return route.continue()
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(view) })
  })

  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const window = page.locator(T.window)
  const notices = window.locator('[data-testid="turn-failure-notice"]')
  await expect(notices).toHaveCount(2)
  await expect(
    window.getByText(
      "The model provider's quota is exhausted — wait for it to reset or switch provider, then send again.",
    ),
  ).toBeVisible()
  await expect(window.getByText('The provider is unavailable right now.')).toBeVisible()
  // Raw codes are title/aria material only, never primary visible text.
  await expect(window.getByText('quota', { exact: true })).toHaveCount(0)
  await expect(window.getByText('provider_error', { exact: true })).toHaveCount(0)
})

test('a calculator receipt renders as a typed card, never the stored prompt', async ({ page }) => {
  const consoleErrors = watchConsole(page)
  const title = `E2E calc ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)

  const prompt =
    '[agency:calculator.v1]\nexpression=2+3\nReturn only the base-10 integer result, without prose or markup.'
  const stalePrompt =
    '[agency:calculator.v1]\nexpression=9+9\nReturn only the base-10 integer result, without prose or markup.'
  const receipt = {
    schema_version: 'calculator.v1',
    method: 'bounded_integer_arithmetic/v1',
    task_id: 'calc-task-1',
    request_id: 'calc-request-1',
    thread_id: threadId,
    expression: '2+3',
    criteria_sha256: 'a'.repeat(64),
    output_sha256: 'b'.repeat(64),
    status: 'passed',
    reason: 'matches',
    expected: '5',
    observed: '5',
  }
  await page.route('**/api/pilot/threads/*/messages*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        next_cursor: null,
        messages: [
          {
            id: 'calc-owner-1',
            thread_id: threadId,
            role: 'user',
            content: prompt,
            author_kind: 'owner',
            task_id: 'calc-task-1',
            created_at: '2026-12-15T00:00:00Z',
          },
          {
            id: 'calc-owner-stale',
            thread_id: threadId,
            role: 'user',
            content: stalePrompt,
            author_kind: 'owner',
            task_id: 'stale-task-2',
            created_at: '2026-12-15T00:00:01Z',
          },
        ],
      }),
    })
  })
  await page.route('**/api/pilot/tasks/**', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const url = route.request().url()
    if (!url.endsWith('/verification')) return route.continue()
    const taskId = decodeURIComponent(url.split('/tasks/')[1]?.replace(/\/verification$/, '') ?? '')
    const body =
      taskId === 'calc-task-1'
        ? {
            task_id: taskId,
            request_id: 'calc-request-1',
            thread_id: threadId,
            execution_state: 'completed',
            receipt,
            reason: 'available',
          }
        : {
            task_id: taskId,
            request_id: 'stale-request-2',
            thread_id: threadId,
            execution_state: 'completed',
            // A late receipt bound to another task must never fill this card.
            receipt,
            reason: 'available',
          }
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(body) })
  })

  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const transcript = page.locator(T.window).locator(T.transcript)
  const card = transcript.getByTestId('calculation-card')
  await expect(card).toHaveCount(1)
  await expect(card).toContainText('2+3')
  await expect(card).toContainText('Passed')
  await expect(card).toContainText('Expected')
  // The internal prompt is debugging material behind a closed disclosure.
  await expect(card.locator('details pre')).toBeHidden()
  // The same-looking marker with only a stale receipt stays a plain message.
  await expect(transcript.locator('p').filter({ hasText: 'expression=9+9' })).toBeVisible()
  await expect(transcript.locator('p').filter({ hasText: 'expression=2+3' })).toHaveCount(0)
  consoleErrors.assertClean()
})

test('owner bubbles are attributed to their author, never to a handler', async ({ page }) => {
  const consoleErrors = watchConsole(page)
  const title = `E2E attribution ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)

  await page.route('**/api/pilot/threads/*/messages*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        next_cursor: null,
        messages: [
          {
            id: 'attr-owner-1',
            thread_id: threadId,
            role: 'user',
            content: 'who handled this?',
            author_kind: 'owner',
            task_id: 'attr-task-1',
            created_at: '2026-12-15T00:00:00Z',
          },
          {
            id: 'attr-assistant-1',
            thread_id: threadId,
            role: 'assistant',
            content: 'the butler answered',
            author_kind: 'butler',
            task_id: 'attr-task-1',
            executor_kind: 'butler',
            created_at: '2026-12-15T00:00:00Z',
          },
        ],
      }),
    })
  })
  await page.route('**/api/pilot/tasks/*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const url = route.request().url()
    if (url.endsWith('/verification')) {
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          task_id: 'attr-task-1',
          request_id: 'attr-request-1',
          thread_id: threadId,
          execution_state: 'completed',
          receipt: null,
          reason: 'not_requested',
        }),
      })
    }
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        request_id: 'attr-request-1',
        task_id: 'attr-task-1',
        thread_id: threadId,
        state: 'COMPLETED',
        replayed: false,
        cancel_requested: false,
        response: 'the butler answered',
        assessment: null,
        error_code: null,
        uncertain: false,
        usage: { model_attempts: 1, tool_attempts: 0 },
        created_at: '2026-12-15T00:00:00Z',
        updated_at: '2026-12-15T00:00:00Z',
      }),
    })
  })

  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const transcript = page.locator(T.window).locator(T.transcript)
  const ownerBubble = transcript.getByRole('article', { name: 'Message from Owner' })
  await expect(ownerBubble).toBeVisible()
  await expect(ownerBubble.getByText(/^Handled by:/)).toHaveCount(0)

  const agentBubble = transcript.getByRole('article').filter({ hasText: 'the butler answered' })
  await expect(agentBubble.getByText(/^Handled by:/)).toHaveCount(1)
  consoleErrors.assertClean()
})

test('a long thread opens on its newest window and prepends older messages above it', async ({
  page,
}) => {
  const title = `E2E paging ${uniqueId()}`
  const threadId = await createThreadViaApi(page, title)
  await signIn(page)

  const row = (id: string) => ({
    id,
    thread_id: threadId,
    role: 'user',
    content: `message ${id}`,
    author_kind: 'owner',
    created_at: '2026-12-15T00:00:00Z',
  })
  const requested: (string | null)[] = []
  await page.route('**/api/pilot/threads/*/messages*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const cursor = new URL(route.request().url()).searchParams.get('older_cursor')
    requested.push(cursor)
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify(
        cursor
          ? { messages: [row('old-1'), row('old-2')], older_cursor: null }
          : { messages: [row('new-3'), row('new-4')], older_cursor: 'older-page' },
      ),
    })
  })

  await page.locator(T.launcher).click()
  await selectThreadInButler(page, title)
  const transcript = page.locator(T.window).locator(T.transcript)
  // The first request is the plain tail window: no cursor, newest messages.
  await expect(transcript.getByText('message new-4', { exact: true })).toBeVisible()
  await expect(transcript.getByText('message old-1', { exact: true })).toHaveCount(0)
  expect(requested[0]).toBeNull()

  const loadOlder = transcript.getByRole('button', { name: 'Load older messages' })
  await expect(loadOlder).toBeVisible()
  // The control sits above the list, not below it.
  const buttonBox = await loadOlder.boundingBox()
  const firstRowBox = await transcript.locator('ol li').first().boundingBox()
  expect(buttonBox!.y).toBeLessThan(firstRowBox!.y)

  await loadOlder.click()
  await expect(transcript.getByText('message old-1', { exact: true })).toBeVisible()
  // Older rows prepend; the newest window stays and appears exactly once.
  await expect(transcript.getByText('message new-4', { exact: true })).toHaveCount(1)
  await expect(loadOlder).toHaveCount(0)
})
