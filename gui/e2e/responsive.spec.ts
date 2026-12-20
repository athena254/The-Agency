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

/*
  R17/U13 shell matrix: below 768 px navigation is the drawer; 768-1199 px is
  the compact icon rail; from 1200 px the full labelled rail returns. The main
  pane must never scroll horizontally at any of these widths.
*/
const SHELL_WIDTHS = [320, 390, 767, 768, 1024, 1199, 1200, 1366, 1920]

test('the shell switches from the drawer to a compact rail at 768 and the full rail at 1200', async ({
  page,
}) => {
  await gotoMC(page)
  for (const width of SHELL_WIDTHS) {
    await page.setViewportSize({ width, height: 900 })
    const rail = page.locator('aside').first()
    const trigger = page.getByRole('button', { name: 'Open navigation' })

    if (width < 768) {
      await expect(trigger, `${width}: drawer trigger`).toBeVisible()
      await expect(rail, `${width}: the static rail is collapsed`).toBeHidden()
    } else {
      await expect(trigger, `${width}: the rail replaces the trigger`).toBeHidden()
      await expect(rail, `${width}: the static rail is present`).toBeVisible()
      const box = await rail.boundingBox()
      expect(box, `${width}: rail box`).not.toBeNull()
      if (width < 1200) {
        expect(box!.width, `${width}: compact rail width`).toBeGreaterThanOrEqual(56)
        expect(box!.width, `${width}: compact rail width`).toBeLessThanOrEqual(72)
      } else {
        expect(box!.width, `${width}: full rail width`).toBeGreaterThanOrEqual(216)
      }
      // An icon-only rail must still expose every destination by name.
      // Locked destinations append their gate to the name, so match the prefix.
      await expect(rail.getByRole('link', { name: /^Observability/ })).toBeVisible()
      const settingsLink = rail.getByRole('link', { name: 'Settings', exact: true })
      await expect(settingsLink).toBeVisible()
      // The text label is visually hidden in the compact rail (sr-only keeps
      // it as the accessible name) and visibly restored from 1200 px.
      const label = settingsLink.locator('span.flex-1').first()
      const labelBox = await label.boundingBox()
      expect(labelBox, `${width}: label box`).not.toBeNull()
      if (width < 1200) {
        expect(labelBox!.width, `${width}: label is visually hidden`).toBeLessThanOrEqual(2)
      } else {
        expect(labelBox!.width, `${width}: label is visible`).toBeGreaterThan(10)
      }
    }
    expect(await mainOverflow(page), `${width}: main pane horizontal overflow`).toBeLessThanOrEqual(1)
  }
})

test('200% zoom keeps the compact rail usable at 960 px and the drawer at 384 px', async ({
  page,
}) => {
  // Browser zoom is emulated by halving the CSS viewport (the documented
  // approach in shell.spec.ts): 1920 px at 200% is 960 px (compact rail) and
  // 768 px at 200% is 384 px (drawer).
  await page.setViewportSize({ width: 960, height: 540 })
  await gotoMC(page)
  await expect(page.locator('aside').first()).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open navigation' })).toBeHidden()
  await page
    .locator('aside')
    .first()
    .getByRole('link', { name: 'Calendar', exact: true })
    .click()
  await expect(page).toHaveURL(/\/calendar/)
  expect(await mainOverflow(page), '200% zoom at 1920: main pane').toBeLessThanOrEqual(1)

  await page.setViewportSize({ width: 384, height: 512 })
  const trigger = page.getByRole('button', { name: 'Open navigation' })
  await expect(trigger).toBeVisible()
  await trigger.click()
  const drawer = page.getByRole('dialog', { name: 'Navigation' })
  await expect(drawer).toBeVisible()
  await drawer.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page).toHaveURL(/\/settings/)
  expect(await mainOverflow(page), '200% zoom at 768: main pane').toBeLessThanOrEqual(1)
})
