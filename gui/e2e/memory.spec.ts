/*
  R10 - Memory as a searchable notebook.

  Every record, revision and Markdown state below is created through the real
  owner-scoped /api/pilot/memory service and read back through the console -
  no fixture is injected into the page and no response is mocked. The spec
  proves the honest states the plan asks for:

  - a proposal is labelled unaccepted and persists across reload/re-unlock;
  - an active record's ID, revision and body match the authorized response,
    and withdrawal needs a labelled confirmation;
  - a window with a next cursor pages, and is never printed as a total;
  - an empty search reads as empty, a rejected token as locked - never zero;
  - a workspace switch never shows another workspace's record and clears
    the export preview;
  - a stale expected revision is reported and the record refreshes without
    losing the edits;
  - record links resolve through the shared inspector.

  Runs on the desktop and mobile projects against the real echo-provider app.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const ADMIN_ID = 'e2e-admin'
const ADMIN_SECRET = 'e2e-admin-secret'
const WORKSPACE_A = 'e2e-workspace-a'
const WORKSPACE_B = 'e2e-workspace-b'
const BAD_TOKEN = 'e2e-wrong-owner-token'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function escaped(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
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
  await page
    .getByRole('navigation', { name: 'Primary' })
    .getByRole('link', { name, exact: true })
    .click()
  await expect(page).toHaveURL(url)
}

/** Fresh unlock after a reload: Settings may return to the remembered route. */
async function signInOwner(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function signInHuman(page: Page): Promise<void> {
  await page.getByLabel('Human ID').fill(ADMIN_ID)
  await page.getByLabel('Secret', { exact: true }).fill(ADMIN_SECRET)
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toBeVisible()
}

const csrfByPage = new WeakMap<Page, string>()

/** The CSRF token is per server process; read it once per page. */
async function csrfFor(page: Page): Promise<string> {
  const cached = csrfByPage.get(page)
  if (cached) return cached
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  csrfByPage.set(page, body.csrf_token)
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

function resultsTable(page: Page) {
  return page.getByTestId('memory-table')
}

function detailPanel(page: Page) {
  return page.getByTestId('memory-detail')
}

/** Submit the New proposal form and return the server's receipt. */
async function proposeViaUi(
  page: Page,
  title: string,
  body: string,
  refs = '',
): Promise<{ record_id: string; revision: number }> {
  const panel = page.getByTestId('memory-proposal')
  await expect(panel).toBeVisible()
  await panel.getByLabel('Title').fill(title)
  await panel.getByLabel('Body (Markdown)').fill(body)
  if (refs) await panel.getByLabel(/Source refs/).fill(refs)
  const proposed = page.waitForResponse(
    (response) =>
      response.url().includes('/api/pilot/memory/proposals') &&
      response.request().method() === 'POST',
  )
  await panel.getByRole('button', { name: 'Propose', exact: true }).click()
  const response = await proposed
  expect(response.ok(), `real proposal creation must succeed: ${response.status()}`).toBeTruthy()
  const result = (await response.json()) as { record_id: string; revision: number }
  expect(result.record_id).toBeTruthy()
  await expect(page.getByText(`Proposal saved: ${result.record_id}`)).toBeVisible()
  return result
}

function workspaceParam(workspaceId?: string | null): string {
  return workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : ''
}

async function createProposalViaApi(
  page: Page,
  title: string,
  body: string,
  workspaceId?: string | null,
): Promise<{ record_id: string; revision: number }> {
  const response = await page.request.post(
    `/api/pilot/memory/proposals${workspaceParam(workspaceId)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {
        request_id: `e2e-propose-${uniqueId()}`,
        kind: 'fact',
        title,
        body_md: body,
        source_refs: [],
        target_scope: 'private',
      },
    },
  )
  expect(response.ok(), `API proposal must succeed: ${response.status()}`).toBeTruthy()
  return (await response.json()) as { record_id: string; revision: number }
}

async function approveViaApi(
  page: Page,
  recordId: string,
  revision: number,
  workspaceId?: string | null,
): Promise<number> {
  const response = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(recordId)}/approve${workspaceParam(workspaceId)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: { request_id: `e2e-approve-${uniqueId()}`, expected_revision: revision },
    },
  )
  expect(response.ok(), `real approval must succeed: ${response.status()}`).toBeTruthy()
  const result = (await response.json()) as { revision: number; lifecycle: string }
  expect(result.lifecycle).toBe('active')
  return result.revision
}

test('a proposal is labelled unaccepted, persists across reload and matches the authorized response', async ({
  page,
}) => {
  test.setTimeout(90_000)
  // A ticket-shaped ID (letters + digits) is the only proposal searchable by
  // the exact-identifier lane: proposals are not in the lexical index.
  const probe = `BRIDGE-${Math.floor(100000 + Math.random() * 900000)}`
  const title = `Proposal ${probe}`
  const body = `Proposed knowledge for ${probe}: never shown as accepted.`

  await signInOwner(page)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  const created = await proposeViaUi(page, title, body, `task:${probe}`)

  // The saved notice is the in-page way back to an unindexed proposal.
  await page.getByRole('button', { name: 'Open record', exact: true }).click()
  await expect(page).toHaveURL(new RegExp(`record=${escaped(created.record_id)}$`))
  const detail = detailPanel(page)
  await expect(detail).toContainText(created.record_id)
  await expect(detail.getByText(/not accepted knowledge/)).toBeVisible()
  await expect(detail.getByText(`${created.revision} · current`)).toBeVisible()
  await expect(detail.getByText(body, { exact: true })).toBeVisible()
  // A proposal is decided by review, not corrected or withdrawn from here.
  await expect(detail.getByRole('button', { name: 'Correct record' })).toHaveCount(0)
  await expect(detail.getByRole('button', { name: 'Withdraw record' })).toHaveCount(0)
  await expect(detail.getByText(/decided by an authorized review/)).toBeVisible()

  // Exact-ID search still finds it through the identifier lane.
  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table).toBeVisible()
  const row = table.getByRole('row').filter({ hasText: title })
  await expect(row).toHaveCount(1)
  await expect(row.getByText('proposed', { exact: true })).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('1 record')

  // The authorized response is the source of truth for ID, revision and body.
  const authorized = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}`,
    { headers: authHeaders() },
  )
  expect(authorized.ok()).toBeTruthy()
  const record = (await authorized.json()) as {
    record_id: string
    revision: number
    title: string
    body_md: string
    lifecycle: string
  }
  expect(record.record_id).toBe(created.record_id)
  expect(record.revision).toBe(created.revision)
  expect(record.title).toBe(title)
  expect(record.body_md).toBe(body)
  expect(record.lifecycle).toBe('proposed')

  // Reload: the bearer is memory-only, so the notebook locks. The inspector
  // keeps the URL intent, and one unlock returns to the same record.
  await page.reload()
  await expect(page.getByText('Owner token required', { exact: true })).toBeVisible()
  await expect(page.getByTestId('workspace-inspector')).toBeVisible()
  await page.getByRole('button', { name: 'Unlock in Settings' }).click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(new RegExp(`record=${escaped(created.record_id)}$`))
  await expect(detailPanel(page).getByText(/not accepted knowledge/)).toBeVisible()
  await expect(detailPanel(page).getByText(`${created.revision} · current`)).toBeVisible()
})

test('an active record shows its authorized revision and Markdown state, then withdraws with labelled confirmation', async ({
  page,
}) => {
  test.setTimeout(90_000)
  const probe = `ACTIVE-${uniqueId().toUpperCase()}`
  const title = `Active record ${probe}`
  const body = `Accepted decision for ${probe}: the checkpoint is verified.`

  await signInOwner(page)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  const created = await proposeViaUi(page, title, body)
  const activeRevision = await approveViaApi(page, created.record_id, created.revision)

  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table).toBeVisible()
  const row = table.getByRole('row').filter({ hasText: title })
  await expect(row.getByText('proposed', { exact: true })).toHaveCount(0)

  await table.getByRole('button').filter({ hasText: title }).first().click()
  const detail = detailPanel(page)
  const authorized = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}`,
    { headers: authHeaders() },
  )
  expect(authorized.ok()).toBeTruthy()
  const record = (await authorized.json()) as {
    record_id: string
    revision: number
    body_md: string
    markdown_status: string
  }
  expect(record.record_id).toBe(created.record_id)
  expect(record.revision).toBe(activeRevision)
  expect(record.body_md).toBe(body)
  await expect(detail).toContainText(created.record_id)
  await expect(detail.getByText(`${record.revision} · current`)).toBeVisible()
  await expect(detail.getByText(body, { exact: true })).toBeVisible()
  await expect(detail.getByText(/Markdown (ready|pending|conflict|failed)/).first()).toBeVisible()

  // Download reauthorizes: with no published projection it must say so.
  await detail.getByRole('button', { name: /Download/ }).click()
  await expect(detail.getByText(/server has no published file/i)).toBeVisible()

  // Cancellation first, then the labelled confirmation.
  await detail.getByRole('button', { name: 'Withdraw record', exact: true }).click()
  await expect(detail.getByText(/Withdrawal cannot be undone/)).toBeVisible()
  await detail.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(detail.getByRole('button', { name: /Confirm withdrawal/ })).toHaveCount(0)

  await detail.getByRole('button', { name: 'Withdraw record', exact: true }).click()
  const withdrawn = page.waitForResponse(
    (response) =>
      response.url().includes(`/records/${encodeURIComponent(created.record_id)}/withdraw`) &&
      response.request().method() === 'POST',
  )
  await detail.getByRole('button', { name: /Confirm withdrawal/ }).click()
  const withdrawResponse = await withdrawn
  expect(
    withdrawResponse.ok(),
    `real withdrawal must succeed: ${withdrawResponse.status()}`,
  ).toBeTruthy()
  await expect(page.getByText(/Record withdrawn and removed from recall/)).toBeVisible()

  // Search, count and export agree that the record is gone.
  await searchViaUi(page, probe)
  await expect(table.getByText(title)).toHaveCount(0)
  await expect(page.getByTestId('memory-count')).toHaveText('no matches')
  await expect(page.getByText('No matching records')).toBeVisible()

  const exported = await page.request.post('/api/pilot/memory/exports', {
    headers: authHeaders(await csrfFor(page)),
    data: {},
  })
  expect(exported.ok(), `real export must succeed: ${exported.status()}`).toBeTruthy()
  const bundle = (await exported.json()) as { manifest: { items: { id: string }[] } }
  expect(bundle.manifest.items.map((item) => item.id)).not.toContain(created.record_id)

  const gone = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}`,
    { headers: authHeaders() },
  )
  expect(gone.status(), 'withdrawn record must not be readable').not.toBe(200)
})

test('paging loads the next page and never presents the window as a total', async ({ page }) => {
  test.setTimeout(120_000)
  const probe = `PAGEPROBE${uniqueId().replace(/-/g, '').toUpperCase()}`
  await signInOwner(page)
  // Only active records are in the lexical index, so each seed is proposed
  // and then approved through the real service before it can be paged.
  for (let index = 0; index < 51; index += 1) {
    const seeded = await createProposalViaApi(
      page,
      `Paged record ${index} ${probe}`,
      `Paged body ${index} for ${probe}.`,
    )
    await approveViaApi(page, seeded.record_id, seeded.revision)
  }

  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table).toBeVisible()
  await expect(table.locator('tbody tr')).toHaveCount(50)
  await expect(page.getByTestId('memory-count')).toHaveText('50+ records')
  const paging = page.getByTestId('memory-paging')
  await expect(paging).toContainText('More records exist in this scope.')

  await paging.getByRole('button', { name: 'Load more records' }).click()
  await expect(table.locator('tbody tr')).toHaveCount(51)
  await expect(page.getByTestId('memory-count')).toHaveText('51 records')
  await expect(paging).toContainText('No next page was reported.')
  await expect(paging.getByRole('button', { name: 'Load more records' })).toHaveCount(0)
})

test('an empty search reads as an empty result, never as an unavailable source', async ({
  page,
}) => {
  // One long token no indexed token can be a prefix of: FTS matches every
  // query token as a prefix, so a short token could legitimately match.
  const absent = `NOMATCH${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`.toUpperCase()
  await signInOwner(page)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, absent)

  // The shared CI server is contended; the search read may take longer
  // than the default expect window.
  await expect(page.getByText('No matching records')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByTestId('memory-count')).toHaveText('no matches', { timeout: 20_000 })
  await expect(page.getByText(/Memory search unavailable|Memory search denied/)).toHaveCount(0)
  // The store answered: an empty result is not a missing service.
  await expect(page.getByText(/Store:/)).toBeVisible()
})

test('a rejected token locks the notebook instead of showing zero records', async ({ page }) => {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(BAD_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Token rejected', { exact: true })).toBeVisible()

  // A locked nav link's accessible name carries its lock text, so go direct.
  await gotoMC(page, '/memories')
  await expect(page.getByText('Owner token required', { exact: true })).toBeVisible()
  // No count at all is honest; "0 records" would claim an empty store.
  await expect(page.getByTestId('memory-count')).toHaveCount(0)
  await expect(page.getByText('no matches')).toHaveCount(0)
})

test('a workspace switch never shows another workspace record and clears the export preview', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const probe = `WS-${uniqueId().toUpperCase()}`
  const title = `Workspace record ${probe}`
  const body = `Scoped body ${probe}: only workspace A may read this.`

  await signInOwner(page)
  await signInHuman(page)
  const selector = page.getByTestId('workspace-selector')
  await expect(selector).toBeVisible()
  await selector.selectOption(WORKSPACE_A)

  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  const created = await proposeViaUi(page, title, body)
  await approveViaApi(page, created.record_id, created.revision, WORKSPACE_A)
  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table).toBeVisible()
  await table.getByRole('button').filter({ hasText: title }).first().click()
  await expect(page).toHaveURL(new RegExp(`record=${escaped(created.record_id)}$`))

  // Export preview is scoped to A and names the record.
  const exportPanel = page.getByTestId('memory-export')
  await exportPanel.getByRole('button', { name: 'Preview export' }).click()
  await expect(exportPanel).toContainText(created.record_id)

  // Switching workspace from the header is a new private scope: the prior
  // selection and preview are dropped before the new scope paints.
  await selector.selectOption(WORKSPACE_B)
  await expect(page).not.toHaveURL(/record=/)
  await expect(detailPanel(page).getByText('No record selected')).toBeVisible()
  await expect(exportPanel).not.toContainText(created.record_id)
  await expect(page.getByText(title)).toHaveCount(0)

  await searchViaUi(page, probe)
  await expect(page.getByText('No matching records')).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('no matches')

  // A preview in B never includes A's record.
  await exportPanel.getByRole('button', { name: 'Preview export' }).click()
  await expect(exportPanel).toContainText(/No records are authorized for export/)
  await expect(exportPanel).not.toContainText(created.record_id)

  // The record really belongs to A: the same ID is not readable from B.
  const foreign = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}?workspace_id=${WORKSPACE_B}`,
    { headers: authHeaders() },
  )
  expect(foreign.status(), 'another workspace must not read the record').toBe(404)

  // Back in A the record is visible again.
  await selector.selectOption(WORKSPACE_A)
  await searchViaUi(page, probe)
  await expect(resultsTable(page).getByText(title, { exact: true })).toBeVisible()
})

test('a stale expected revision is reported and the record refreshes without losing edits', async ({
  page,
}) => {
  test.setTimeout(90_000)
  const probe = `STALE-${uniqueId().toUpperCase()}`
  const title = `Stale record ${probe}`
  const body = `Stale body ${probe}.`
  await signInOwner(page)
  const created = await createProposalViaApi(page, title, body)
  const activeRevision = await approveViaApi(page, created.record_id, created.revision)

  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table).toBeVisible()
  await table.getByRole('button').filter({ hasText: title }).first().click()
  const detail = detailPanel(page)
  await expect(detail.getByText(`${activeRevision} · current`)).toBeVisible()

  // Another authorized editor advances the record behind this page's back.
  const revised = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}/revise`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {
        request_id: `e2e-revise-${uniqueId()}`,
        expected_revision: activeRevision,
        title: `${title} (server edit)`,
        body_md: `${body} Server-side revision.`,
      },
    },
  )
  expect(revised.ok(), `background revision must succeed: ${revised.status()}`).toBeTruthy()

  // The page still holds the old revision; saving must conflict, not overwrite.
  await detail.getByRole('button', { name: 'Correct record' }).click()
  await detail.getByLabel('Corrected title').fill(`${title} edited in page`)
  const attempted = page.waitForResponse(
    (response) =>
      response.url().includes(`/records/${encodeURIComponent(created.record_id)}/revise`) &&
      response.request().method() === 'POST',
  )
  await detail.getByRole('button', { name: 'Save correction' }).click()
  const conflict = await attempted
  expect(conflict.status(), 'a stale revision must be refused').toBe(409)
  const payload = JSON.parse(conflict.request().postData() ?? '{}') as {
    expected_revision?: number
  }
  expect(payload.expected_revision).toBe(activeRevision)

  await expect(page.getByText(/Memory change failed/)).toBeVisible()
  await expect(page.getByText(/409|revision_conflict/).first()).toBeVisible()
  // The detail refreshed to the server's revision and the edits are kept.
  await expect(detail.getByText(`${activeRevision + 1} · current`)).toBeVisible({
    timeout: 15_000,
  })
  await expect(detail.getByLabel('Corrected title')).toHaveValue(`${title} edited in page`)
})

test('record links resolve through the shared inspector', async ({ page }) => {
  test.setTimeout(90_000)
  // Locked and malformed links explain themselves without fetching a record.
  await gotoMC(page, '/memories?record=mem_abc')
  await expect(page.getByTestId('workspace-inspector')).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText('needs owner token')
  // Locked: the gate stands in for the page, and no record request is made.
  await expect(page.getByText('Owner token required', { exact: true })).toBeVisible()

  await gotoMC(page, `/memories?record=${'x'.repeat(201)}`)
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'does not name a valid record',
  )

  await gotoMC(page, '/memories?task=BRIDGE-314')
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'task links open on Tasks, not Memories',
  )

  // A valid link with a token opens the exact record; Back restores it.
  // Drop the remembered route so the unlock stays on Settings (the e2e
  // tsconfig has no DOM lib, hence the narrow cast).
  await page.evaluate(() => {
    ;(globalThis as unknown as { sessionStorage: { clear: () => void } }).sessionStorage.clear()
  })
  await signInOwner(page)
  const created = await createProposalViaApi(page, `Linked record ${uniqueId()}`, 'Linked body.')
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await expect(page.getByTestId('memory-search')).toBeVisible()
  await page.goto(`/mission-control/memories?record=${encodeURIComponent(created.record_id)}`)

  // A full navigation drops the memory-only bearer, so unlock first.
  await expect(page.getByTestId('workspace-inspector')).toBeVisible()
  await page.getByRole('button', { name: 'Unlock in Settings' }).click()
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(new RegExp(`record=${escaped(created.record_id)}$`))
  await expect(detailPanel(page)).toContainText(created.record_id)
  await expect(page.getByTestId('workspace-inspector')).toHaveCount(0)

  // Closing drops only the record parameter; Back restores the exact record.
  await detailPanel(page).getByRole('button', { name: 'Close record details' }).click()
  await expect(page).not.toHaveURL(/record=/)
  await expect(detailPanel(page).getByText('No record selected')).toBeVisible()
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`record=${escaped(created.record_id)}$`))
  await expect(detailPanel(page)).toContainText(created.record_id)
})
