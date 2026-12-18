/*
  U05 / R02 - one unlock and the scope boundary.

  The owner token, the governance grant and the human workspace session are
  separate authorities. This spec proves that:
  - one verified unlock returns to the requested route;
  - "Lock all" clears every authority (and the pasted grant preview), closes
    the human server session and cannot be undone by browser Back;
  - a slow owner-capabilities read released after Lock all cannot re-verify;
  - a slow human sign-in released after Lock all cannot sign in, and the
    server session it just created is closed again;
  - a slow workspace-A read released after switching to B never renders A's
    records;
  - a workspace viewer stays read-only.

  Runs on the desktop and mobile projects with the real echo-provider app.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const ADMIN_ID = 'e2e-admin'
const ADMIN_SECRET = 'e2e-admin-secret'
const VIEWER_ID = 'e2e-viewer'
const VIEWER_SECRET = 'e2e-viewer-secret'
const WORKSPACE_A = 'e2e-workspace-a'
const WORKSPACE_B = 'e2e-workspace-b'

async function openSettings(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await expect(page.getByLabel('Owner pilot bearer token')).toBeVisible()
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function navigateViaSidebar(page: Page, name: string, url: RegExp): Promise<void> {
  await openNavIfNeeded(page)
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

async function signInHuman(page: Page, humanId: string, secret: string): Promise<void> {
  await page.getByLabel('Human ID').fill(humanId)
  await page.getByLabel('Secret', { exact: true }).fill(secret)
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toBeVisible()
}

/** Poll the workspace directory through the page's cookie jar. */
async function workspaceDirectoryStatus(page: Page): Promise<number> {
  return page.evaluate(async () => (await fetch('/api/workspaces')).status)
}

/** A release-gated route: requests matching `match` wait until release(). */
async function gateRoute(
  page: Page,
  match: (url: string, method: string) => boolean,
): Promise<{ release: () => void; seen: () => number; continued: () => number }> {
  let release = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  let seen = 0
  let continued = 0
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    if (!match(request.url(), request.method())) {
      await route.continue()
      return
    }
    seen += 1
    await gate
    try {
      await route.continue()
      continued += 1
    } catch {
      // The browser aborted the fetch on scope change: the guard working.
    }
  })
  return { release, seen: () => seen, continued: () => continued }
}

test('one unlock returns to the requested route and Lock all clears every authority', async ({
  page,
}) => {
  test.setTimeout(90_000)
  await gotoMC(page, '/lattice')
  await expect(page.getByRole('link', { name: 'Unlock in Settings' })).toBeVisible()
  await page.getByRole('link', { name: 'Unlock in Settings' }).click()
  await expect(page).toHaveURL(/\/settings$/)

  // One unlock surface: the verified owner token.
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // The remembered route is restored only after capabilities accepted it.
  await expect(page).toHaveURL(/\/lattice$/)

  // The governance grant is a separate authority held in memory.
  await page.getByLabel('Signed X-Agency-Grant header value').fill('e2e-fake-grant')
  await page.getByRole('button', { name: 'Use grant' }).click()
  await expect(page.getByText('grant set for session')).toBeVisible()

  // The human workspace session is a third authority on its own cookie.
  await navigateViaSidebar(page, 'Settings', /\/settings/)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)

  await page.getByRole('button', { name: 'Lock all' }).click()

  // Every local authority is gone: token field, grant and human identity.
  await expect(page.getByLabel('Owner pilot bearer token')).toHaveValue('')
  await expect(page.getByText('No token set')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toHaveCount(0)
  await expect(page.getByText(`Signed in as ${ADMIN_ID}`)).toHaveCount(0)

  // The deliberate lock also closed the server-side human session.
  await expect.poll(() => workspaceDirectoryStatus(page)).toBe(401)

  // Browser Back replays old history entries, never old private content.
  for (let step = 0; step < 6; step += 1) {
    if (/\/lattice$/.test(page.url())) break
    await page.goBack()
    await expect(page.getByText('grant set for session')).toHaveCount(0)
    await expect(page.getByText(`Signed in as ${ADMIN_ID}`)).toHaveCount(0)
    await expect(page.getByTestId('workspace-resources-table')).toHaveCount(0)
  }
  await expect(page).toHaveURL(/\/lattice$/)
  await expect(page.getByText('no grant', { exact: true })).toBeVisible()
  await expect(page.getByText('e2e-fake-grant')).toHaveCount(0)
})

test('a slow owner-capabilities read cannot re-verify a token after Lock all', async ({ page }) => {
  test.setTimeout(60_000)
  await openSettings(page)
  const gated = await gateRoute(page, (url) => url.includes('/api/pilot/capabilities'))
  try {
    await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await expect(page.getByText('Verifying…')).toBeVisible()

    // Lock while the verification read is still in flight.
    await page.getByRole('button', { name: 'Lock all' }).click()
    await expect(page.getByText('No token set')).toBeVisible()
  } finally {
    gated.release()
  }
  await expect.poll(gated.continued, { timeout: 10_000 }).toBeGreaterThan(0)

  // The late success is discarded: no verified badge, no token, no field text.
  await expect(page.getByText('Token set for this session')).toHaveCount(0)
  await expect(page.getByText('No token set')).toBeVisible()
  await expect(page.getByLabel('Owner pilot bearer token')).toHaveValue('')
  await expect(page.getByText('Verifying…')).toHaveCount(0)
})

test('a slow human sign-in cannot sign in after Lock all, and its server session is closed', async ({
  page,
}) => {
  test.setTimeout(60_000)
  await openSettings(page)
  const gated = await gateRoute(
    page,
    (url, method) => url.endsWith('/api/workspaces/session') && method === 'POST',
  )
  try {
    await page.getByLabel('Human ID').fill(ADMIN_ID)
    await page.getByLabel('Secret', { exact: true }).fill(ADMIN_SECRET)
    await page.getByRole('button', { name: 'Sign in to workspaces' }).click()

    // Lock while the sign-in mutation is still in flight.
    await page.getByRole('button', { name: 'Lock all' }).click()
  } finally {
    gated.release()
  }
  await expect.poll(gated.continued, { timeout: 10_000 }).toBeGreaterThan(0)

  // The late sign-in is ignored and the cookie it created is closed again.
  await expect(page.getByText(`Signed in as ${ADMIN_ID}`)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toHaveCount(0)
  await expect(page.getByLabel('Human ID')).toBeVisible()
  await expect.poll(() => workspaceDirectoryStatus(page), { timeout: 10_000 }).toBe(401)
})

test('a slow read from workspace A never appears after switching to B', async ({ page }) => {
  test.setTimeout(90_000)
  await openSettings(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await expect(page.getByTestId('workspace-selector')).toBeVisible()
  await expect(page.locator('section[aria-label="Workspace membership and role"]')).toContainText(
    WORKSPACE_A,
  )
  await expect(page.getByTestId('workspace-resources-table')).toContainText('E2E seeded task')

  const gated = await gateRoute(page, (url, method) => method === 'GET' && /\/resources$/.test(url))
  try {
    // Leave Settings past the global 5 s staleTime, then remount it so a
    // fresh workspace-A resources read is in flight.
    await navigateViaSidebar(page, 'Threads', /\/threads/)
    await page.waitForTimeout(5_500)
    await navigateViaSidebar(page, 'Settings', /\/settings/)
    await expect.poll(gated.seen, { timeout: 10_000 }).toBeGreaterThan(0)

    // Switch to B while A's read is held.
    await page.getByTestId('workspace-selector').selectOption(WORKSPACE_B)
    await expect(page.locator('section[aria-label="Workspace membership and role"]')).toContainText(
      WORKSPACE_B,
    )
    gated.release()

    // B's (empty) resources are the only ones that may render.
    await expect(
      page.getByText('No resources are visible to this session in this workspace.'),
    ).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('E2E seeded task')).toHaveCount(0)
    await expect(page.getByTestId('workspace-resources-table')).toHaveCount(0)
  } finally {
    gated.release()
    await page.unroute('**/api/**')
  }
})

test('a workspace viewer is read-only', async ({ page }) => {
  test.setTimeout(60_000)
  await openSettings(page)
  await signInHuman(page, VIEWER_ID, VIEWER_SECRET)
  await expect(page.getByText(/Viewer role/)).toBeVisible()
  await expect(page.getByTestId('add-member-form')).toHaveCount(0)
  await expect(page.getByText('Adding or removing members requires the members.manage action.')).toBeVisible()
})
