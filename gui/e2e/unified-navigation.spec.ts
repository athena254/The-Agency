/*
  Unified navigation (U04/R03): one registry drives the router and the
  sidebar, and a record selection in the URL either opens the exact
  authorized record or explains why it cannot open.

  The app exposes the registry as a hidden list (data-testid
  "surface-registry"), so these tests can compare the three places a
  destination can live - registry, sidebar and router - without importing
  browser code into the Node-typed e2e project.

  Runs on the desktop and mobile projects against the real echo-provider app.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC, MC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

interface SurfaceTarget {
  path: string
  label: string
}

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

async function registryTargets(page: Page): Promise<SurfaceTarget[]> {
  return page
    .locator('[data-testid="surface-registry"] [data-surface-path]')
    .evaluateAll((entries) =>
      entries.map((entry) => ({
        path: entry.getAttribute('data-surface-path') ?? '',
        label: entry.getAttribute('data-surface-label') ?? '',
      })),
    )
}

/** Trailing slashes are equivalent in the browser URL, so compare without them. */
function normalizePath(path: string): string {
  return path.length > 1 ? path.replace(/\/+$/, '') : path
}

/** Registry path -> URL pathname under the /mission-control basename. */
function appPath(path: string): string {
  return normalizePath(`${MC}${path === '/' ? '' : path}`)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  return body.csrf_token
}

/** One real planning record, created through the same API the board writes. */
async function createPlanningItem(
  page: Page,
  title: string,
  extra: Record<string, unknown> = {},
): Promise<string> {
  const response = await page.request.post('/api/pilot/planning-items', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-nav-${uniqueId()}`, title, ...extra },
  })
  expect(response.ok(), `planning item creation: ${response.status()}`).toBeTruthy()
  const body = (await response.json()) as { item: { id: string } }
  return body.item.id
}

/** Unlock from the current page and return to the remembered route. */
async function unlockFrom(page: Page, expectedUrl: RegExp): Promise<void> {
  // On a narrow viewport the selection inspector covers the page; it offers
  // the same unlock action it names, so prefer it when it is showing.
  const inspectorUnlock = page
    .getByTestId('workspace-inspector')
    .getByRole('button', { name: 'Unlock in Settings' })
  if (await inspectorUnlock.isVisible()) await inspectorUnlock.click()
  else await page.getByRole('link', { name: 'Unlock in Settings' }).click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(expectedUrl)
}

test('every registry path resolves to its page and the sidebar lists the same set', async ({
  page,
}) => {
  await gotoMC(page)
  const targets = await registryTargets(page)
  expect(targets.length).toBeGreaterThan(0)

  // Sidebar parity: the rendered navigation is exactly the registry's set.
  const navPaths = await page
    .locator('nav[aria-label="Primary"] a[href]')
    .evaluateAll((links) => links.map((link) => link.getAttribute('href') ?? ''))
  expect([...new Set(navPaths.map(normalizePath))].sort()).toEqual(
    [...new Set(targets.map((target) => appPath(target.path)))].sort(),
  )

  // Router parity: every registry path renders its own page, never the 404
  // fallback, and is not redirected somewhere else.
  for (const target of targets) {
    await gotoMC(page, target.path)
    await expect(page.getByRole('heading', { level: 1, name: target.label })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Back to Dashboard' })).toHaveCount(0)
    expect(normalizePath(new URL(page.url()).pathname)).toBe(appPath(target.path))
  }
})

/*
  Old query strings stay valid addresses: each keeps its exact URL and renders
  its own page (signed out, the page shows its gate - never the 404 fallback).
*/
const LEGACY_LINKS: { path: string; label: string }[] = [
  { path: '/tasks?scope=planning&task=legacy-task-0001', label: 'Tasks' },
  { path: '/tasks?scope=incoming&request=legacy-request-0001', label: 'Tasks' },
  { path: '/threads?thread=legacy-thread-0001', label: 'Threads' },
  { path: '/forge?job=legacy-job-0001&attempt=2&tab=attempts', label: 'Forge' },
  { path: '/evidence?evidence=legacy-evidence-0001&job=legacy-job-0001', label: 'Evidence' },
  { path: '/agents?agent=legacy-agent-0001&tab=overview', label: 'Agents' },
  { path: '/calendar?view=agenda&date=2026-12-16', label: 'Calendar' },
]

test('old deep links keep their URL and render their own page', async ({ page }) => {
  for (const link of LEGACY_LINKS) {
    await gotoMC(page, link.path)
    await expect(page.getByRole('heading', { level: 1, name: link.label })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Back to Dashboard' })).toHaveCount(0)
    // No bounce: the record parameter is still there after the page settles.
    const expected = new URLSearchParams(link.path.split('?')[1])
    const actual = new URL(page.url()).searchParams
    for (const [key, value] of expected) expect(actual.get(key), `${link.path}: ${key}`).toBe(value)
    await expect(page.locator('#main-content')).toBeVisible()
  }
})

test('a valid task deep link opens that exact record after one unlock', async ({ page }) => {
  test.setTimeout(90_000)
  const title = `E2E nav plan ${uniqueId()}`
  const id = await createPlanningItem(page, title)
  await gotoMC(page, `/tasks?scope=planning&task=${id}`)
  await unlockFrom(page, new RegExp(`/tasks\\?scope=planning&task=${id}$`))

  const detail = page.getByTestId('task-detail')
  await expect(detail).toBeVisible({ timeout: 15_000 })
  await expect(detail).toContainText(title)
  await expect(detail).toContainText(id)
})

test('an unknown task link explains itself instead of silently selecting another task', async ({
  page,
}) => {
  test.setTimeout(90_000)
  await gotoMC(page, '/tasks?task=missing-task-0001')
  await unlockFrom(page, /\/tasks\?task=missing-task-0001$/)

  await expect(page.getByText(/is not in the loaded window/)).toBeVisible({ timeout: 15_000 })
  await expect(page.getByTestId('task-detail')).toHaveCount(0)
  // Clearing the broken selection drops only the record parameter.
  await page.getByRole('button', { name: 'Clear selection' }).click()
  await expect(page).toHaveURL(/\/tasks$/)
})

test('an unlisted thread link is opened by ID with an explicit explanation', async ({ page }) => {
  test.setTimeout(90_000)
  await gotoMC(page, '/threads?thread=missing-thread-0001')
  await unlockFrom(page, /\/threads\?thread=missing-thread-0001$/)

  await expect(
    page.getByText(/is not in your loaded directory\. It is opened by ID/),
  ).toBeVisible({ timeout: 15_000 })
  await expect(page.getByRole('heading', { level: 1, name: 'Threads' })).toBeVisible()
})

test('a record parameter on the wrong surface is explained, never mapped', async ({ page }) => {
  await gotoMC(page, '/threads?task=legacy-task-0001')
  const inspector = page.getByTestId('workspace-inspector')
  await expect(inspector).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'task links open on Tasks, not Threads',
  )
  await expect(page.getByTestId('task-detail')).toHaveCount(0)

  // Escape dismisses the explanation; the URL intent stays for Back/Forward.
  await page.keyboard.press('Escape')
  await expect(inspector).toHaveCount(0)
  await expect(page).toHaveURL(/\/threads\?task=legacy-task-0001$/)
})

test('an invalid record ID is explained and never truncated into another record', async ({
  page,
}) => {
  const longId = 'x'.repeat(201)
  await gotoMC(page, `/tasks?task=${longId}`)
  await expect(page.getByTestId('workspace-inspector')).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'does not name a valid record',
  )
  await expect(page.getByTestId('task-detail')).toHaveCount(0)
})

test('a locked record link names the missing authority instead of showing data', async ({
  page,
}) => {
  await gotoMC(page, '/tasks?task=legacy-task-0001')
  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')
  await expect(page.getByTestId('task-detail')).toHaveCount(0)
})

test('Back, Forward and refresh keep the route and its record selection', async ({ page }) => {
  test.setTimeout(90_000)
  const title = `E2E nav history ${uniqueId()}`
  // A due date gives the open record an in-app link to leave through, so the
  // record link stays one history entry (the detail drawer covers the mobile
  // viewport and the topbar is unreachable behind it).
  const id = await createPlanningItem(page, title, { due_date: '2026-12-16' })
  await gotoMC(page, `/tasks?scope=planning&task=${id}`)
  await unlockFrom(page, new RegExp(`/tasks\\?scope=planning&task=${id}$`))
  const detail = page.getByTestId('task-detail')
  await expect(detail).toContainText(title, { timeout: 15_000 })

  await detail.getByRole('link', { name: 'Calendar' }).click()
  await expect(page).toHaveURL(/\/calendar\?view=agenda&date=2026-12-16/)

  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`/tasks\\?scope=planning&task=${id}$`))
  await expect(page.getByTestId('task-detail')).toContainText(title)

  await page.goForward()
  await expect(page).toHaveURL(/\/calendar/)
  await page.goBack()

  // Refresh keeps the URL but drops the memory-only bearer: the same link
  // stays put and returns to its unlock explanation, not to another record.
  await page.reload()
  await expect(page).toHaveURL(new RegExp(`/tasks\\?scope=planning&task=${id}$`))
  await expect(page.getByRole('link', { name: 'Unlock in Settings' })).toBeVisible()
  await expect(page.getByTestId('task-detail')).toHaveCount(0)
  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')
})

test('the workspace shell is a reversible layout over the same registry', async ({ page }) => {
  await gotoMC(page, '/?shell=1')
  await expect(page.getByTestId('workspace-shell')).toBeVisible()
  await expect(page.getByRole('main')).toHaveCount(1)
  await expect(page.locator('nav[aria-label="Primary"]')).toHaveCount(1)
  await expect(page.getByTestId('surface-registry')).toHaveCount(1)
  expect(
    await page.locator('[data-testid="butler-composer"]:visible, [data-testid="thread-composer"]:visible').count(),
  ).toBeLessThanOrEqual(1)

  // The same bundle renders the old layout when the switch is off.
  await gotoMC(page, '/?shell=0')
  await expect(page.getByTestId('workspace-shell')).toHaveCount(0)
  await expect(page.getByRole('main')).toHaveCount(1)
  await expect(page.locator('nav[aria-label="Primary"]')).toHaveCount(1)
})

test('the docked shell inspector holds the selection explanation at 1200 px and above', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await gotoMC(page, '/tasks?task=legacy-task-0001&shell=1')
  const inspector = page.getByTestId('workspace-shell').getByTestId('workspace-inspector')
  await expect(inspector).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')
  // Docked, not an overlay: it sits inside the shell's flex row.
  expect(
    await inspector.evaluate((node) => node.ownerDocument.defaultView?.getComputedStyle(node).position),
  ).toBe('relative')
})
