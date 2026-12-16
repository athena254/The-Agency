/*
  Responsive journeys: at phone widths the main pane must never scroll
  horizontally, and the smallest chrome (auth status, owner-token form) must
  stay readable and usable instead of collapsing to an ambiguous dot.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC, watchConsole } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

/** Horizontal overflow of the scrollable main pane at the current viewport. */
async function mainOverflow(page: Page): Promise<number> {
  return await page.getByRole('main').evaluate((node) => {
    const element = node as unknown as { scrollWidth: number; clientWidth: number }
    return element.scrollWidth - element.clientWidth
  })
}

/** Client-side navigation via the drawer keeps the in-memory owner token. */
async function navigate(page: Page, name: string, url: RegExp): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

test('main pane has no horizontal overflow at 390px on observability, forge and settings', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const consoleGuard = watchConsole(page)

  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()

  for (const [name, url] of [
    ['Observability', /\/observability/],
    ['Forge', /\/forge/],
    ['Settings', /\/settings/],
  ] as const) {
    await navigate(page, name, url)
    // Settle the route's data before measuring: overflow defects live in the
    // loaded layout, not the loading skeleton.
    if (name === 'Observability') {
      await expect(page.getByText('GET /api/pilot/observe/overview').first()).toBeVisible()
    } else if (name === 'Forge') {
      await expect(page.getByTestId('forge-queue')).not.toContainText('Loading Forge jobs…')
    } else {
      await expect(page.locator('#owner-token-form')).toBeVisible()
    }
    expect(await mainOverflow(page), `${name} overflows horizontally at 390px`).toBeLessThanOrEqual(1)
  }

  consoleGuard.assertClean()
})

test('mobile topbar keeps a short auth status label next to the dot', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await gotoMC(page)

  const short = page.getByTitle('No owner token')
  await expect(short, 'short auth label is visible at 390px').toBeVisible()
  await expect(short).toHaveText('no token')

  // The full label still takes over on wider viewports.
  await page.setViewportSize({ width: 1024, height: 800 })
  await expect(page.getByText('No owner token', { exact: true })).toBeVisible()
})

test('owner-token form wraps instead of overflowing at 320px', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 })
  await gotoMC(page, '/settings')

  const form = page.locator('#owner-token-form')
  await expect(form).toBeVisible()
  await expect(page.getByLabel('Owner pilot bearer token')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeVisible()

  const overflow = await form.evaluate((node) => {
    const element = node as unknown as { scrollWidth: number; clientWidth: number }
    return element.scrollWidth - element.clientWidth
  })
  expect(overflow, 'owner-token form overflows horizontally at 320px').toBeLessThanOrEqual(1)
})
