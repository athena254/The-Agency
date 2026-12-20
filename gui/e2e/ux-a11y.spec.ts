/*
  UX/a11y regression journeys added by the Mission Control repair plan.

  Every assertion here exercises the real prototype backend and the committed
  static bundle; no response is fabricated. Each new behaviour is introduced
  with a failing assertion first, then made green in the same worktree.
*/

import { AxeBuilder } from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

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

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `ux-thread-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

async function createTaskViaApi(
  page: Page,
  threadId: string,
): Promise<{ taskId: string; requestId: string }> {
  const requestId = `ux-task-${uniqueId()}`
  const response = await page.request.post('/api/e2e/admit-owner-task', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: requestId, thread_id: threadId, message: `ux a11y message ${uniqueId()}` },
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
): Promise<{ state: string; cancel_requested: boolean }> {
  const response = await page.request.post(`/api/pilot/tasks/${encodeURIComponent(taskId)}/cancel`, {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `ux-cancel-${requestId}` },
  })
  expect([200, 202]).toContain(response.status())
  return ((await response.json()) as { task: { state: string; cancel_requested: boolean } }).task
}

async function createForgeJobViaApi(page: Page, title: string): Promise<void> {
  const response = await page.request.post('/api/pilot/forge/jobs', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page), 'Content-Type': 'application/json' },
    data: { request_id: `ux-job-${uniqueId()}`, title, task: 'Bounded echo fixture', acceptance: ['ux'] },
  })
  expect([200, 201, 202]).toContain(response.status())
}

test('destructive confirm focuses Cancel and restores the trigger on Escape', async ({ page }) => {
  await signIn(page, 'Forge', /\/forge/)
  await createForgeJobViaApi(page, `UX confirm ${uniqueId()}`)
  await page.getByRole('button', { name: 'Refresh Forge status' }).click()

  const trigger = page.getByRole('button', { name: 'Dispatch next' })
  await expect(trigger).toBeEnabled()
  await trigger.click()
  const dialog = page.getByRole('dialog', { name: 'Dispatch the next eligible job?' })
  await expect(dialog).toBeVisible()

  // The safe action, not the destructive one, must hold initial focus.
  await expect(dialog.getByRole('button', { name: 'Cancel', exact: true })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(trigger).toBeFocused()
})

test('a terminal cancelled task does not claim Stop requested', async ({ page }) => {
  const threadId = await createThreadViaApi(page, `UX terminal ${uniqueId()}`)
  const task = await createTaskViaApi(page, threadId)
  const settled = await cancelTaskViaApi(page, task.taskId, task.requestId)
  expect(settled, 'the real backend must settle this task as terminal').toMatchObject({
    state: 'CANCELLED',
    cancel_requested: true,
  })

  await signIn(page, 'Tasks', /\/tasks/)
  await page.getByRole('textbox', { name: 'Search tasks' }).fill(task.taskId)
  const card = page.locator('[data-testid="task-card"]').first()
  await expect(card).toBeVisible()
  await card.click()
  const detail = page.locator('[data-testid="task-detail"]')
  await expect(detail).toBeVisible()
  await expect(detail.getByText('CANCELLED').first()).toBeVisible()

  // Scope to the settled task itself: the board always renders a "Stop
  // requested" column heading, which is not a per-task claim.
  await expect(card.getByText('Stop requested', { exact: true })).toHaveCount(0)
  await expect(detail.getByText('Stop requested', { exact: true })).toHaveCount(0)

  // Shared drawer discipline (useModalDialog via the workspace Inspector):
  // focus lands on the drawer heading on open, Escape closes it, and focus
  // returns to the card.
  await expect(detail.locator('h2')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(detail).toBeHidden()
  await expect(card).toBeFocused()
})

// MC-P1a: the mobile navigation drawer is a modal dialog. This must run at a
// mobile viewport — the trigger is lg:hidden, so a desktop-width spec skips
// the drawer branch entirely (the gap in operate.spec.ts).
test('mobile drawer traps focus, inerts background, and Escape returns focus to the trigger', async ({ page }) => {
  test.setTimeout(60_000)
  await page.setViewportSize({ width: 390, height: 844 })
  await gotoMC(page)

  const trigger = page.getByRole('button', { name: 'Open navigation' })
  await expect(trigger, 'drawer trigger is visible at 390px').toBeVisible()
  await trigger.focus()
  await page.keyboard.press('Enter')

  const drawer = page.getByRole('dialog', { name: 'Navigation' })
  await expect(drawer, 'drawer opens as a modal dialog').toBeVisible()
  await expect(drawer).toHaveAttribute('aria-modal', 'true')

  // Initial focus lands inside the drawer.
  await expect
    .poll(async () => drawer.evaluate((node) => node.contains(node.ownerDocument.activeElement)))
    .toBe(true)

  // Background content is inert while the drawer is open.
  await expect
    .poll(async () =>
      page.locator('#main-content').evaluate((node) => node.closest('[inert]') !== null),
    )
    .toBe(true)

  // Tab wraps from the last focusable element back to the first (close).
  await drawer.locator('a[href]').last().focus()
  await page.keyboard.press('Tab')
  await expect(drawer.getByRole('button', { name: 'Close navigation' })).toBeFocused()

  // Shift+Tab wraps from the first focusable element to the last.
  await page.keyboard.press('Shift+Tab')
  await expect(drawer.locator('a[href]').last()).toBeFocused()

  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze()
  const serious = results.violations.filter(
    (violation) => violation.impact === 'critical' || violation.impact === 'serious',
  )
  expect(serious.map((violation) => violation.id), 'open drawer: axe').toEqual([])

  // Escape closes and returns focus to the trigger.
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(trigger).toBeFocused()
  await expect
    .poll(async () =>
      page.locator('#main-content').evaluate((node) => node.closest('[inert]') !== null),
    )
    .toBe(false)

  // Reopen and close via a navigation link click.
  await trigger.click()
  await expect(drawer).toBeVisible()
  await drawer.getByRole('link', { name: 'Threads', exact: true }).click()
  await expect(page).toHaveURL(/\/threads/)
  await expect(drawer, 'nav click closes the drawer').toBeHidden()
})
