/*
  Unified navigation (U04): one registry drives the router and the sidebar.

  The app exposes the registry as a hidden list (data-testid
  "surface-registry"), so these tests can compare the three places a
  destination can live - registry, sidebar and router - without importing
  browser code into the Node-typed e2e project.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC, MC } from './helpers.js'

interface SurfaceTarget {
  path: string
  label: string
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

test('old deep link /tasks?task=… renders the Tasks page without a redirect loop', async ({
  page,
}) => {
  await gotoMC(page, '/tasks?task=legacy-task-0001')
  await expect(page.getByRole('heading', { level: 1, name: 'Tasks' })).toBeVisible()
  await expect(page).toHaveURL(/\/tasks\?task=legacy-task-0001$/)
  await expect(page.getByRole('link', { name: 'Back to Dashboard' })).toHaveCount(0)
  // Still the Tasks route after the page settles: no bounce or loop.
  await expect(page.locator('#main-content')).toBeVisible()
  await expect(page.getByRole('heading', { level: 1, name: 'Tasks' })).toBeVisible()
})
