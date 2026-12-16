import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

/*
  U01 continuity: one ordinary Butler (Pilot) message must stay the same
  durable thread and task when the Mission Control surfaces read it back.
  No routing changes are exercised here - this is the baseline.
*/

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

const T = {
  launcher: '[data-testid="butler-launcher"]',
  window: '[data-testid="butler-window"]',
  header: '[data-testid="butler-header"]',
  directory: '[data-testid="butler-directory"]',
  composer: '[data-testid="butler-composer"]',
  send: '[data-testid="butler-send"]',
  minimize: '[data-testid="butler-minimize"]',
  threadDirectory: '[data-testid="thread-directory"]',
  threadTranscript: '[data-testid="thread-transcript"]',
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

async function unlock(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  return body.csrf_token
}

async function createThreadViaApi(page: Page, title: string): Promise<void> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-unified-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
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

test('a Butler message stays one durable thread and task across Pilot and Mission Control', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const title = `E2E unified ${uniqueId()}`
  await createThreadViaApi(page, title)
  await unlock(page)

  // Send one ordinary message through the Butler (Pilot) surface.
  await page.locator(T.launcher).click()
  const window = page.locator(T.window)
  await expect(window).toBeVisible()
  await selectThreadInButler(page, title)

  const bodyText = `unified continuity ${uniqueId()}`
  await window.locator(T.composer).fill(bodyText)
  const receipt = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/tasks') && response.request().method() === 'POST',
  )
  await window.locator(T.send).click()
  const admitted = await receipt
  expect([200, 202]).toContain(admitted.status())
  const { task_id: taskId } = (await admitted.json()) as { task_id: string }
  expect(taskId).toBeTruthy()

  // The same durable thread and message are readable from the Threads surface.
  await window.locator(T.minimize).click()
  await expect(window).toBeHidden()
  await navigateViaSidebar(page, 'Threads', /\/threads/)
  await page.locator(T.threadDirectory).getByText(title, { exact: true }).first().click()
  await expect(
    page.locator(T.threadTranscript).getByText(bodyText, { exact: true }).first(),
  ).toBeVisible({ timeout: 60_000 })

  // The same durable task is readable from the Tasks surface; search matches ID.
  await navigateViaSidebar(page, 'Tasks', /\/tasks/)
  await page.getByPlaceholder('Search title, excerpt or ID').fill(taskId)
  const card = page.getByTestId('task-card')
  await expect(card).toHaveCount(1)
  await card.click()
  await expect(page.getByTestId('task-detail')).toContainText(taskId)
})
