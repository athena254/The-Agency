/*
  Shell journeys: console hygiene, navigation, 404, and the honesty contract
  on the dashboard (no fabricated activity, real status shapes only).
*/

import { expect, test } from '@playwright/test'
import { expectTokenAccepted, gotoMC, watchConsole } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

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

  // The hero is the page's one decision. Locked it gates, never invents:
  // no private groups render before an owner token exists.
  const hero = page.getByTestId('dashboard-hero')
  await expect(hero).toHaveAttribute('data-hero-state', 'locked')
  await expect(hero.getByRole('link', { name: 'Unlock in Settings' })).toBeVisible()
  await expect(page.getByTestId('continue-working')).toHaveCount(0)
  await expect(page.getByTestId('what-changed')).toHaveCount(0)

  // Unlock through the in-app Settings route (the bearer is memory-only, so
  // no full reload) and read the real state.
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  if (page.url().includes('/settings')) {
    if (await openNav.isVisible()) await openNav.click()
    await page.getByRole('link', { name: 'Dashboard', exact: true }).click()
  }
  await expect(hero).not.toHaveAttribute('data-hero-state', 'locked')
  await expect(page.getByTestId('dashboard-freshness')).toContainText('Fetched')

  // Evidence honesty: a finding has no exact selection yet, so nothing may
  // link to a made-up evidence ID; the inventory link is the only offer.
  await expect(page.locator('main a[href*="evidence="]')).toHaveCount(0)
  const browse = page.getByRole('link', { name: 'Browse evidence' })
  for (let index = 0; index < (await browse.count()); index += 1) {
    await expect(browse.nth(index)).toHaveAttribute('href', /\/evidence$/)
  }

  // Sidebar runtime footer reports real shapes (starting / unreachable /
  // healthy), never the old hardcoded version string.
  await expect(page.locator('aside').first()).toContainText('Local prototype')
  console.assertClean()
})

test('every surface keeps exactly one main landmark and one navigation registry', async ({
  page,
}) => {
  await gotoMC(page)
  const paths = await page
    .locator('[data-testid="surface-registry"] [data-surface-path]')
    .evaluateAll((entries) => entries.map((entry) => entry.getAttribute('data-surface-path') ?? '/'))

  for (const path of paths) {
    await gotoMC(page, path)
    await expect(page.getByRole('main'), `${path}: one main landmark`).toHaveCount(1)
    await expect(
      page.locator('nav[aria-label="Primary"]'),
      `${path}: one primary navigation`,
    ).toHaveCount(1)
    await expect(page.getByTestId('surface-registry'), `${path}: one registry`).toHaveCount(1)
    expect(
      await page
        .locator('[data-testid="butler-composer"]:visible, [data-testid="thread-composer"]:visible')
        .count(),
      `${path}: at most one visible composer`,
    ).toBeLessThanOrEqual(1)
  }
})

test('a route change moves focus to main and names the page in the title', async ({ page }) => {
  await gotoMC(page)
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Agents', exact: true }).first().click()
  await expect(page).toHaveURL(/\/agents$/)
  await expect(page.locator('#main-content')).toBeFocused()
  await expect(page).toHaveTitle(/Agents/)
})

test('200% zoom keeps the shell usable and the drawer returns focus', async ({ page }) => {
  // 200% browser zoom at 1440x900 is emulated with half the viewport.
  await page.setViewportSize({ width: 720, height: 450 })
  await gotoMC(page)
  expect(
    await page.evaluate(() => {
      const scope = globalThis as unknown as {
        document: { documentElement: { scrollWidth: number }; defaultView: { innerWidth: number } }
      }
      return scope.document.documentElement.scrollWidth - scope.document.defaultView.innerWidth
    }),
    'no horizontal overflow at 200% zoom',
  ).toBeLessThanOrEqual(2)
  await expect(page.getByRole('main')).toHaveCount(1)

  const trigger = page.getByRole('button', { name: 'Open navigation' })
  await trigger.click()
  const drawer = page.getByRole('dialog', { name: 'Navigation' })
  await expect(drawer).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(drawer).toHaveCount(0)
  await expect(trigger).toBeFocused()
})
