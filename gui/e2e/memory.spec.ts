import { expect, test, type Page } from '@playwright/test'
import { gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const EXACT_ID = 'BRIDGE-314'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function authHeaders(csrf?: string): Record<string, string> {
  const headers: Record<string, string> = { Authorization: `Bearer ${OWNER_TOKEN}` }
  if (csrf) headers['X-Prototype-CSRF'] = csrf
  return headers
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function navigateViaSidebar(page: Page, name: string, url: RegExp): Promise<void> {
  await openNavIfNeeded(page)
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token set for this session')).toBeVisible()
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  return body.csrf_token
}

async function searchViaUi(page: Page, query: string): Promise<void> {
  await page.getByTestId('memory-search').fill(query)
  // The category toggle group also has a "Search" button; submit the form.
  await page
    .locator('form')
    .filter({ has: page.getByTestId('memory-search') })
    .getByRole('button', { name: 'Search', exact: true })
    .click()
}

test('a real proposal can be found by exact ID, inspected, withdrawn and verified absent', async ({ page }) => {
  const title = `Decision ${EXACT_ID} ${uniqueId()}`
  const body = `Recorded decision for ${EXACT_ID}: keep the verified checkpoint and its source.`

  await signIn(page)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)

  // Create a real proposal through the console, not a fixture.
  const proposalPanel = page.getByTestId('memory-proposal')
  await expect(proposalPanel).toBeVisible()
  await proposalPanel.getByLabel('Title').fill(title)
  await proposalPanel.getByLabel('Body (Markdown)').fill(body)
  await proposalPanel.getByLabel(/Source refs/).fill(`task:${EXACT_ID}`)
  const proposed = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/memory/proposals') && response.request().method() === 'POST',
  )
  await proposalPanel.getByRole('button', { name: 'Propose', exact: true }).click()
  const proposalResponse = await proposed
  expect(proposalResponse.ok(), `real proposal creation must succeed: ${proposalResponse.status()}`).toBeTruthy()
  const proposal = (await proposalResponse.json()) as { record_id: string; revision: number }
  expect(proposal.record_id).toBeTruthy()
  expect(proposal.revision).toBe(1)
  await expect(page.getByText(`Proposal saved: ${proposal.record_id}`)).toBeVisible()

  // Publishing is a separate authorized action; the API is the real seam.
  const approved = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(proposal.record_id)}/approve`,
    {
      headers: authHeaders(await csrfToken(page)),
      data: { request_id: `e2e-approve-${uniqueId()}`, expected_revision: proposal.revision },
    },
  )
  expect(approved.ok(), `real approval must succeed: ${approved.status()}`).toBeTruthy()

  // Exact-ID lane: the record must be found by the ticket, not a vague keyword.
  await searchViaUi(page, EXACT_ID)
  const table = page.getByTestId('memory-table')
  await expect(table).toBeVisible()
  await expect(table.getByText(title, { exact: true })).toBeVisible()
  await expect(page.getByTestId('memory-count')).toContainText('1 record')

  // Open the record and read the real Markdown status from the service view.
  await table.getByRole('button').filter({ hasText: title }).first().click()
  const detail = page.getByTestId('memory-detail')
  await expect(detail).toContainText(proposal.record_id)
  await expect(detail.getByText(/Markdown (ready|pending|conflict|failed)/i).first()).toBeVisible()

  // Download reauthorizes on click: with no published projection it must say so.
  await detail.getByRole('button', { name: /Download/ }).click()
  await expect(detail.getByText(/server has no published file/i)).toBeVisible()

  // Forget is a real withdrawal with an expected revision.
  await detail.getByRole('button', { name: 'Forget', exact: true }).click()
  const withdrawn = page.waitForResponse(
    (response) =>
      response.url().includes(`/records/${encodeURIComponent(proposal.record_id)}/withdraw`) &&
      response.request().method() === 'POST',
  )
  await detail.getByRole('button', { name: 'Confirm forget', exact: true }).click()
  const withdrawResponse = await withdrawn
  expect(withdrawResponse.ok(), `real withdrawal must succeed: ${withdrawResponse.status()}`).toBeTruthy()

  // Search, count and export must all agree that the record is gone.
  await searchViaUi(page, EXACT_ID)
  await expect(table.getByText(title, { exact: true })).toHaveCount(0)
  await expect(page.getByTestId('memory-count')).toHaveText('0 records')

  const exported = await page.request.post('/api/pilot/memory/exports', {
    headers: authHeaders(await csrfToken(page)),
    data: {},
  })
  expect(exported.ok(), `real export must succeed: ${exported.status()}`).toBeTruthy()
  const bundle = (await exported.json()) as { manifest: { items: { id: string }[] } }
  expect(bundle.manifest.items.map((item) => item.id)).not.toContain(proposal.record_id)

  const gone = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(proposal.record_id)}`,
    { headers: authHeaders() },
  )
  expect(gone.status(), 'withdrawn record must not be readable').not.toBe(200)
})
