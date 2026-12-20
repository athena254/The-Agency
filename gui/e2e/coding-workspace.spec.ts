/*
  Coding workspace (R08) - T3 Code-inspired agent workspace.

  Runs on the desktop and mobile projects against the real echo-provider app.
  Covered here: the unavailable reason-first state, the authorized session
  list, an admitted task's honest running and terminal states (the server
  settles it for real), the shared inspector for links that cannot open,
  lock/re-unlock, and the responsive Brief / Change / Receipt switcher.

  Coverage gap, recorded rather than faked: the E2E app does not configure a
  coding executor, so a coding submission cannot be accepted there. The
  accepted-submit, failed-objective, no-tests, partial-receipt and ambiguous
  retry journeys need a configured executor (and repository sessions are a
  separate dependency in the plan); their absence is an open item in gaps.md.
*/

import { AxeBuilder } from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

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

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `coding-thread-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function admitTaskViaApi(
  page: Page,
  threadId: string,
): Promise<{ taskId: string; requestId: string }> {
  const requestId = `coding-task-${uniqueId()}`
  const response = await page.request.post('/api/e2e/admit-owner-task', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: requestId, thread_id: threadId, message: `coding workspace ${uniqueId()}` },
  })
  expect(response.status(), await response.text()).toBe(201)
  const body = (await response.json()) as { task_id: string; state: string }
  expect(body.state).toBe('ADMITTED')
  return { taskId: body.task_id, requestId }
}

async function cancelTaskViaApi(
  page: Page,
  taskId: string,
  requestId: string,
): Promise<void> {
  const response = await page.request.post(
    `/api/pilot/tasks/${encodeURIComponent(taskId)}/cancel`,
    {
      headers: {
        ...authHeaders(),
        'X-Prototype-CSRF': await csrfToken(page),
        'Content-Type': 'application/json',
      },
      data: { request_id: `coding-cancel-${requestId}` },
    },
  )
  expect([200, 202]).toContain(response.status())
}

/**
 * Open a Coding URL signed out, unlock once, and land back on the same URL.
 * The shared inspector offers the unlock for a record link; the page gate
 * offers Settings when there is no record link.
 */
async function unlockCoding(page: Page, path: string, expectedUrl: RegExp): Promise<void> {
  await gotoMC(page, path)
  const inspector = page.getByTestId('workspace-inspector')
  const inspectorUnlock = inspector.getByRole('button', { name: 'Unlock in Settings' })
  if (await inspectorUnlock.isVisible().catch(() => false)) {
    await inspectorUnlock.click()
  } else {
    // A non-unlock explanation (for example a wrong-surface link) overlays
    // the page on phones and the right edge on desktop: dismiss it first.
    if (await inspector.isVisible().catch(() => false)) await page.keyboard.press('Escape')
    await page
      .locator('#main-content')
      .getByRole('link', { name: 'Settings', exact: true })
      .click()
  }
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(expectedUrl)
}

async function openSettingsFromSidebar(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page).toHaveURL(/\/settings$/)
}

test('coding is unavailable: the reason leads, no submit exists, configuration is behind a disclosure', async ({
  page,
}) => {
  await unlockCoding(page, '/coding', /\/coding$/)

  await expect(page.getByRole('heading', { level: 2, name: 'Coding is unavailable' })).toBeVisible()
  await expect(page.getByText(/Reason reported by the server:/)).toContainText('not_configured')
  const main = page.locator('#main-content')
  const next = main.locator('section[aria-labelledby="coding-unavailable-next"]')
  await expect(next.getByRole('link', { name: 'Open Threads' })).toBeVisible()
  await expect(next.getByRole('link', { name: 'Review Settings' })).toBeVisible()

  // Unsupported controls stay absent - no disabled theatre.
  await expect(page.getByRole('button', { name: 'Submit coding task' })).toHaveCount(0)
  await expect(page.getByLabel('Request', { exact: true })).toHaveCount(0)

  // The configuration snippet is not shown until the disclosure is opened.
  const snippet = page.getByText('fixture-repository')
  await expect(snippet).toBeHidden()
  await page.getByText('Configuration details').click()
  await expect(snippet).toBeVisible()
  await expect(page.getByRole('button', { name: 'Copy config snippet' })).toBeVisible()

  // One main landmark, and the workspace still names its sessions source.
  await expect(page.getByRole('main')).toHaveCount(1)
  await expect(page.getByRole('region', { name: 'Sessions' })).toBeVisible()

  const axes = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze()
  const serious = axes.violations.filter(
    (violation) => violation.impact === 'critical' || violation.impact === 'serious',
  )
  expect(
    serious.map((violation) => `${violation.id} @ ${violation.nodes.map((node) => node.target.join(' ')).join(' | ')}`),
    'Coding unavailable: axe',
  ).toEqual([])
})

test('the session list is the authorized thread picker and scopes the workspace', async ({
  page,
}) => {
  const titleA = `Coding session A ${uniqueId()}`
  const titleB = `Coding session B ${uniqueId()}`
  await createThreadViaApi(page, titleA)
  await createThreadViaApi(page, titleB)
  await unlockCoding(page, '/coding', /\/coding$/)

  const sessions = page.getByRole('region', { name: 'Sessions' })
  await expect(sessions.getByText(titleA)).toBeVisible()
  await expect(sessions.getByText(titleB)).toBeVisible()
  // A loaded window is never presented as a total.
  await expect(sessions.getByText(/loaded at/)).toBeVisible()
  await expect(sessions.getByRole('button', { name: 'Refresh coding sessions' })).toBeEnabled()

  const filter = sessions.getByLabel('Filter sessions')
  await filter.fill(titleA)
  await expect(sessions.getByTestId('coding-session')).toHaveCount(1)
  await sessions.getByTestId('coding-session').click()
  await expect(page.getByTestId('coding-workspace-title')).toContainText(titleA)

  // Below 768 px the list yields to the workspace; Back restores it with the
  // filter and the selection intact (the list was hidden, never unmounted).
  const back = page.getByRole('button', { name: 'Back', exact: true })
  if (await back.isVisible()) {
    await expect(sessions).toBeHidden()
    await back.click()
    await expect(sessions).toBeVisible()
    await expect(filter).toHaveValue(titleA)
  }
  await expect(sessions.getByTestId('coding-session')).toHaveAttribute('aria-current', 'true')
})

test('an admitted task reports accepted, then only the terminal state the server settles', async ({
  page,
}) => {
  const threadId = await createThreadViaApi(page, `Coding task thread ${uniqueId()}`)
  const task = await admitTaskViaApi(page, threadId)
  await unlockCoding(
    page,
    `/coding?task=${task.taskId}`,
    new RegExp(`/coding\\?task=${task.taskId}$`),
  )

  // The persistent title keeps the abbreviated ID and the full value for AT.
  const title = page.getByTestId('coding-workspace-title')
  await expect(title).toContainText(`Task ${task.taskId.slice(0, 10)}`)
  await expect(
    page.getByRole('heading', { name: new RegExp(`full task ID: ${task.taskId}`) }),
  ).toBeVisible()
  await expect(page.getByText('ADMITTED', { exact: true })).toBeVisible()
  await expect(page.getByText('Accepted', { exact: true })).toBeVisible()

  // No fake progress: no progressbar and no percentage anywhere in the task.
  await expect(page.getByRole('progressbar')).toHaveCount(0)
  await expect(page.getByTestId('coding-workspace-title')).not.toContainText('%')

  await cancelTaskViaApi(page, task.taskId, task.requestId)
  await expect(page.getByText('CANCELLED', { exact: true })).toBeVisible({ timeout: 15_000 })
  await expect(page.getByText('Cancelled', { exact: true }).first()).toBeVisible()

  // The receipt pane is honest about what it does not have.
  const receiptToggle = page
    .getByRole('group', { name: 'Coding detail' })
    .getByRole('button', { name: 'Receipt', exact: true })
  if (await receiptToggle.isVisible().catch(() => false)) await receiptToggle.click()
  await expect(page.getByText(/No coding receipt exists for this task/)).toBeVisible()
  await expect(page.getByText('Objective', { exact: true })).toHaveCount(0)
})

test('a link that cannot open is explained by the shared inspector and never truncated', async ({
  page,
}) => {
  const longId = 'x'.repeat(201)
  await gotoMC(page, `/coding?task=${longId}`)
  const inspector = page.getByTestId('workspace-inspector')
  await expect(inspector).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'does not name a valid record',
  )

  // Escape dismisses the explanation; the URL intent stays for Back/Forward.
  await page.keyboard.press('Escape')
  await expect(inspector).toHaveCount(0)
  await expect(page).toHaveURL(new RegExp(`/coding\\?task=${longId}$`))

  // A parameter owned by another surface is named there, never remapped.
  await gotoMC(page, '/coding?thread=legacy-thread-0001')
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'thread links open on Threads, not Coding',
  )
})

test('a locked task link names the missing authority and requests no private task', async ({
  page,
}) => {
  const requested: string[] = []
  page.on('request', (request) => requested.push(request.url()))
  await gotoMC(page, '/coding?task=legacy-task-0001')

  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')
  await expect(page.getByTestId('coding-workspace-title')).toHaveCount(0)
  expect(
    requested.filter((url) => url.includes('/api/pilot/tasks/')),
    'no private task may be requested while locked',
  ).toEqual([])
})

test('locking drops the private task view and re-unlocking restores it', async ({ page }) => {
  test.setTimeout(90_000)
  const threadId = await createThreadViaApi(page, `Coding reauth ${uniqueId()}`)
  const task = await admitTaskViaApi(page, threadId)
  const taskUrl = new RegExp(`/coding\\?task=${task.taskId}$`)
  await unlockCoding(page, `/coding?task=${task.taskId}`, taskUrl)
  await expect(page.getByTestId('coding-workspace-title')).toContainText(
    `Task ${task.taskId.slice(0, 10)}`,
  )

  await openSettingsFromSidebar(page)
  await page.getByRole('button', { name: 'Clear', exact: true }).click()
  await expect(page.getByText('No token set')).toBeVisible()

  await page.goBack()
  await expect(page).toHaveURL(taskUrl)
  await expect(page.getByTestId('coding-workspace-title')).toHaveCount(0)
  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')

  // The inspector's unlock returns to the same task URL; the record re-reads
  // under the fresh session instead of reusing the old one.
  await page
    .getByTestId('workspace-inspector')
    .getByRole('button', { name: 'Unlock in Settings' })
    .click()
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(taskUrl)
  await expect(page.getByTestId('coding-workspace-title')).toContainText(
    `Task ${task.taskId.slice(0, 10)}`,
  )

  // The bearer never reaches a URL or the rendered DOM.
  expect(page.url()).not.toContain(OWNER_TOKEN)
  expect(await page.locator('body').innerText()).not.toContain(OWNER_TOKEN)
})

test('Brief / Change / Receipt switch below 1200 px and all show above it', async ({ page }) => {
  const threadId = await createThreadViaApi(page, `Coding panes ${uniqueId()}`)
  const task = await admitTaskViaApi(page, threadId)
  await unlockCoding(
    page,
    `/coding?task=${task.taskId}`,
    new RegExp(`/coding\\?task=${task.taskId}$`),
  )

  const brief = page.locator('section[aria-label="Task brief"]')
  const change = page.locator('section[aria-label="Change details"]')
  const receipt = page.locator('section[aria-label="Receipt details"]')
  const title = page.getByTestId('coding-workspace-title')
  const switcher = page.getByRole('group', { name: 'Coding detail' })
  const width = page.viewportSize()?.width ?? 0

  if (width < 1200) {
    await expect(switcher).toBeVisible()
    await expect(brief).toBeVisible()
    await expect(change).toBeHidden()
    await expect(receipt).toBeHidden()

    await switcher.getByRole('button', { name: 'Receipt', exact: true }).click()
    await expect(receipt).toBeVisible()
    await expect(brief).toBeHidden()
    await expect(title).toBeVisible()

    await switcher.getByRole('button', { name: 'Change', exact: true }).click()
    await expect(change).toBeVisible()
    await expect(receipt).toBeHidden()
    await expect(title).toBeVisible()

    await expect(change.getByTestId('coding-diff')).toContainText('No diff text is supplied')
    await expect(change.getByTestId('coding-changed-files')).toContainText(
      'No changed-file list is supplied',
    )
  } else {
    await expect(switcher).toBeHidden()
    await expect(brief).toBeVisible()
    await expect(change).toBeVisible()
    await expect(receipt).toBeVisible()
  }
})
