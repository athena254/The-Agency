/*
  Lattice governance honesty.

  The /v1 governance surface is probed through the authorized proposals
  operation itself, never through a separate health endpoint, and each
  outcome is rendered as the distinct fact it is: an empty listing is not an
  outage, and a refused grant is not a transport failure.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC, watchConsole } from './helpers.js'

const PROPOSALS = '**/v1/governance/proposals'

async function setGrant(page: Page, grant: string): Promise<void> {
  await page.getByLabel('Signed X-Agency-Grant header value').fill(grant)
  await page.getByRole('button', { name: 'Use grant' }).click()
}

test('empty proposals render as a grant state, not an outage, though /v1/health does not exist', async ({
  page,
}) => {
  // Only the authorized operation is stubbed. The prototype app has no
  // GET /v1/health (it 404s), so a page that depends on it would show the
  // old "unreachable" panel and log the 404 to the console.
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ proposals: [] }),
    }),
  )
  const console = watchConsole(page)

  await gotoMC(page, '/lattice')
  await expect(page.getByText('Owner read grant')).toBeVisible()
  await expect(page.getByText(/Main API not reachable/)).toHaveCount(0)

  await setGrant(page, 'e2e-grant')
  await expect(page.getByText('No open proposals.')).toBeVisible()
  await expect(page.getByText(/Governance proxy unavailable/)).toHaveCount(0)
  console.assertClean()
})

test('a refused grant renders as denied, not as an outage', async ({ page }) => {
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'grant signature invalid' }),
    }),
  )

  await gotoMC(page, '/lattice')
  await setGrant(page, 'bad-grant')

  await expect(page.getByText('Grant refused (HTTP 403)')).toBeVisible()
  await expect(page.getByText('grant signature invalid')).toBeVisible()
  await expect(page.getByText(/Governance proxy unavailable/)).toHaveCount(0)
  await expect(page.getByText(/Main API not reachable/)).toHaveCount(0)
})
