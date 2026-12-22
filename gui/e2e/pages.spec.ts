/*
  Page-level honesty: unlocked read-only surfaces vs. deliberately locked
  platform surfaces, and the agents directory.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

async function gotoForgeWithOwnerToken(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  // A fresh unlock may return to the remembered route instead of painting
  // the confirmation; both outcomes prove the token was accepted.
  await expectTokenAccepted(page)
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Forge' }).click()
  await expect(page).toHaveURL(/\/forge$/)
}

test('read-only registry surfaces declare their gates', async ({ page }) => {
  await gotoMC(page, '/skills')
  await expect(page.locator('#main-content').getByRole('heading', { name: 'Skills' })).toBeVisible()
  await expect(page.getByText(/Read-only registry view/)).toBeVisible()

  await gotoMC(page, '/evidence')
  await expect(page.getByText(/Risk scoring is the legacy heuristic engine/)).toBeVisible()

  await gotoMC(page, '/memories')
  await expect(page.locator('#main-content').getByRole('heading', { name: 'Memory' })).toBeVisible()
  await expect(page.getByText('Owner token required', { exact: true })).toBeVisible()
})

test('Lattice shows real ballot governance; Forge is an owner workspace', async ({ page }) => {
  await gotoMC(page, '/lattice')
  // Slice D replaced the locked panel with grant-gated ballot governance; the
  // honesty contract is now "real ballots only, never signs, no key material".
  await expect(
    page.getByText('Governance: open proposals, affected parties, evidence, and real human ballots.'),
  ).toBeVisible()
  await expect(page.getByText('Real ballots only.')).toBeVisible()
  await expect(page.getByText(/explicit human attestation \(decision D-06\)/)).toBeVisible()

  await gotoForgeWithOwnerToken(page)
  await expect(
    page.locator('#main-content').getByRole('heading', { name: 'Forge', exact: true }),
  ).toBeVisible()
  await expect(
    page.getByText('Forge turns scoped work orders into tested code candidates for review.'),
  ).toBeVisible()
  await expect(page.getByRole('list', { name: 'Forge factory stations' })).toContainText(/Review/)
  await expect(page.getByRole('button', { name: 'New work order' })).toBeVisible()

  const jobs = page.getByRole('region', { name: 'Forge jobs', exact: true })
  await expect(jobs).toBeVisible()
  await expect(jobs.getByRole('group', { name: 'Forge job groups' })).toContainText(/Queue/)
  const jobsTable = jobs.getByRole('region', { name: 'Forge jobs table' })
  if (await jobsTable.count()) await expect(jobsTable).toBeVisible()

  const dispatchButton = page.getByRole('button', { name: 'Dispatch next' })
  await expect(dispatchButton).toBeVisible()
  if (await dispatchButton.isDisabled()) {
    await expect(
      page.getByText(/Dispatch: .+unavailable|no eligible queued jobs|already running/i).first(),
    ).toBeVisible()
  }
  if (await page.getByText('Dispatch receipt').count()) {
    await expect(page.getByText('Dispatch receipt').first()).toContainText(/Claimed job:/)
  }

  const intake = page.getByRole('region', { name: 'New work order' })
  // R07: the work order form opens on request only.
  await page.getByRole('button', { name: 'New work order' }).click()
  await expect(intake).toBeVisible()
  await expect(intake.getByText(/Code scope is either derived by the server or authorized/)).toBeVisible()
  await expect(intake.getByText(/this intake cannot supply\s+arbitrary repository or command text/)).toBeVisible()
  await expect(intake.getByLabel('Request ID')).toHaveValue(/^[0-9a-f-]{36}$/)
  const submitButton = intake.getByRole('button', { name: 'Submit work order' })
  await expect(submitButton).toBeDisabled()
  await intake.getByLabel('Title', { exact: true }).fill('E2E bounded job')
  await intake.getByLabel('Task', { exact: true }).fill('Inspect the bounded fixture.')
  await expect(submitButton).toBeEnabled()
  await intake.getByLabel(/^Acceptance criteria \(one per line\)/).fill('one\ntwo')
  await expect(page.getByText('Native coding actions wait for P2/P3')).toHaveCount(0)
  await expect(page.getByRole('button', { name: /ship|merge|release|cancel/i })).toHaveCount(0)
})

test('agents directory renders the roster table', async ({ page }) => {
  await gotoMC(page, '/agents')
  await expect(page.getByRole('heading', { name: 'Registered agents' })).toBeVisible()
  await expect(page.getByText(/owner-scoped|Loading agents|No agents registered/).first()).toBeVisible()
})

test('settings shows the runtime section with real health rows', async ({ page }) => {
  await gotoMC(page, '/settings')
  // The runtime rows are owner-gated; unlock first so they report real
  // server state instead of the "token required" lock marker.
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  const runtime = page
    .getByRole('region', { name: 'Usage', exact: true })
    .locator('section')
    .filter({ has: page.getByRole('heading', { name: 'Runtime', exact: true }) })
  await expect(runtime).toBeVisible()
  await expect(runtime.locator('dt')).toContainText([
    'Status',
    'Version',
    'Provider ready',
    'Pilot configured',
  ])
  // Every value is either a real server report or an explicit unavailable
  // marker — never an invented version or a displayed secret.
  await expect
    .poll(async () => (await runtime.locator('dd').allInnerTexts())[0])
    .not.toBe('token required')
  const values = await runtime.locator('dd').allInnerTexts()
  expect(values).toHaveLength(4)
  expect(values[0]).toMatch(/^(starting|ok|degraded|unavailable|—)$/)
  expect(values[1]).toMatch(/^(not reported|[0-9]+\.[0-9]+\.[0-9]+.*)$/)
  expect(values[2]).toMatch(/^(true|false|—)$/)
  expect(values[3]).toMatch(/^(true|false|—)$/)
  await expect(page.getByLabel('Owner pilot bearer token')).toBeVisible()
})
