/*
  Shell journeys: console hygiene, navigation, 404, and the honesty contract
  on the dashboard (no fabricated activity, real status shapes only).
*/

import { expect, test } from '@playwright/test'
import { gotoMC, watchConsole } from './helpers.js'

test('console stays clean apart from intentional workspace sign-in probes', async ({ page }) => {
  const console = watchConsole(page)

  await gotoMC(page)
  // Walk a representative subset of routes.
  for (const path of ['/observability', '/ide', '/agents', '/skills', '/settings']) {
    await gotoMC(page, path)
  }

  console.assertClean()
})

test('skip link is the first tab stop', async ({ page }) => {
  await gotoMC(page)
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()
})

test('unknown routes render the real 404 page', async ({ page }) => {
  await gotoMC(page, '/definitely-not-a-page')
  await expect(page.getByText('404')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Back to Dashboard' })).toBeVisible()
  await page.getByRole('link', { name: 'Back to Dashboard' }).click()
  await expect(page).toHaveURL(/mission-control$/)
  await expect(page.getByRole('heading', { name: 'Dashboard' })).toBeVisible()
})

test('dashboard shows honest live data, never fabricated activity', async ({ page }) => {
  const console = watchConsole(page)
  await gotoMC(page)
  await expect(page.getByRole('region', { name: 'Runtime status' })).toBeVisible()

  // The fabricated placeholders that were removed must stay gone.
  await expect(page.getByText('Inception mercury-3')).toHaveCount(0)
  await expect(page.getByText('static placeholder')).toHaveCount(0)

  // The redesigned dashboard keeps the audit/evidence surface honest: the
  // Evidence panel exists with a real empty, unavailable, or loaded state and
  // links to the full evidence inventory.
  const evidence = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Evidence', exact: true }) })
  await expect(evidence).toBeVisible()
  await expect(evidence).toContainText(/no findings reported|evidence unavailable|Finding/i)
  await expect(evidence.getByRole('link', { name: 'view evidence' })).toBeVisible()

  // Sidebar runtime footer reports real shapes (starting / unreachable /
  // healthy), never the old hardcoded version string.
  await expect(page.locator('aside').first()).toContainText('Local prototype')
  console.assertClean()
})
