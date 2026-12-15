/*
  Owner-token verification: the connected badge must follow an authenticated
  read of the owner capabilities surface, never the act of pasting text into
  an input. Runs unchanged on desktop and mobile.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const BAD_TOKEN = 'not-a-valid-owner-token'

async function openSettings(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await expect(page.getByLabel('Owner pilot bearer token')).toBeVisible()
}

test('a valid token reports connected only after capabilities accepts it', async ({ page }) => {
  await openSettings(page)
  await expect(page.getByText('Token set for this session')).toHaveCount(0)

  // Hold every capabilities read so the pending state is observable even when
  // the loopback server answers in milliseconds.
  let release = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/pilot/capabilities', async (route) => {
    await gate
    await route.continue()
  })

  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  try {
    await expect(page.getByText('Verifying…')).toBeVisible()
    await expect(page.getByText('Token set for this session')).toHaveCount(0)
    await expect(page.getByText('Token rejected')).toHaveCount(0)
  } finally {
    release()
  }
  await expect(page.getByText('Token set for this session')).toBeVisible()
  await expect(page.getByText('Token rejected')).toHaveCount(0)
})

test('a bad token is rejected and never shows the connected badge', async ({ page }) => {
  await openSettings(page)
  await page.getByLabel('Owner pilot bearer token').fill(BAD_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token rejected', { exact: true })).toBeVisible()
  await expect(page.locator('#mc-owner-token')).toHaveAttribute('aria-invalid', 'true')
  await expect(page.getByText('Token set for this session')).toHaveCount(0)
})

test('Enter in the token field submits verification', async ({ page }) => {
  await openSettings(page)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByLabel('Owner pilot bearer token').press('Enter')
  await expect(page.getByText('Token set for this session')).toBeVisible()
})
