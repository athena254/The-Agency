/*
  U10 - library and knowledge controls.

  One Library scope across Memories, Inventories and Skills, proven against
  the real owner-scoped services (no response mocks, no injected fixtures):

  - a private record of one principal is hidden from another principal's
    search, export preview and direct record link, while a workspace-shared
    record opens read-only for a viewer;
  - paging is a loaded window: next_cursor is the only "more" signal, the
    count never claims a total, and a cursor is bound to its principal and
    workspace instead of paging another scope;
  - a stale revision is refused without overwriting and a withdrawal leaves
    nothing in search, export or readback;
  - an import must be previewed: a conflicting bundle cannot be applied, and
    a clean bundle is applied only from the exact previewed payload;
  - the metadata registries stay read-only and never render a count for an
    unavailable source.

  Runs on the desktop and mobile projects against the real echo-provider app.
*/

import { createHash } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const ADMIN_ID = 'e2e-admin'
const ADMIN_SECRET = 'e2e-admin-secret'
const VIEWER_ID = 'e2e-viewer'
const VIEWER_SECRET = 'e2e-viewer-secret'
const WORKSPACE_A = 'e2e-workspace-a'
const WORKSPACE_B = 'e2e-workspace-b'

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

function workspaceParam(workspaceId?: string | null): string {
  return workspaceId ? `?workspace_id=${encodeURIComponent(workspaceId)}` : ''
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function navigateViaSidebar(page: Page, name: string, url: RegExp): Promise<void> {
  await openNavIfNeeded(page)
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name, exact: true }).click()
  await expect(page).toHaveURL(url)
}

async function signInOwner(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function signInHuman(page: Page, humanId: string, secret: string): Promise<void> {
  await page.getByLabel('Human ID', { exact: true }).fill(humanId)
  await page.getByLabel('Secret', { exact: true }).fill(secret)
  await page.getByRole('button', { name: 'Sign in to workspaces' }).click()
  await expect(page.getByRole('button', { name: 'Sign out of workspaces' })).toBeVisible()
}

/** Replace the active human workspace session with another human account. */
async function switchHuman(page: Page, humanId: string, secret: string): Promise<void> {
  // Client-side navigation: a full load would drop the memory-only owner
  // bearer and lock every library surface.
  await navigateViaSidebar(page, 'Settings', /\/settings$/)
  const signOut = page.getByRole('button', { name: 'Sign out of workspaces' })
  const signIn = page.getByRole('button', { name: 'Sign in to workspaces' })
  // The workspace-session read decides which control renders; wait for
  // either one instead of sampling visibility once under load.
  await expect(signOut.or(signIn).first()).toBeVisible()
  if (await signOut.isVisible()) {
    await signOut.click()
    await expect(signIn).toBeVisible()
  }
  await signInHuman(page, humanId, secret)
}

const csrfByPage = new WeakMap<Page, string>()

async function csrfFor(page: Page): Promise<string> {
  const cached = csrfByPage.get(page)
  if (cached) return cached
  const response = await page.request.get('/api/session')
  expect(response.ok(), 'the CSRF session read must succeed').toBeTruthy()
  const body = (await response.json()) as { csrf_token: string }
  csrfByPage.set(page, body.csrf_token)
  return body.csrf_token
}

interface ActiveRecord {
  record_id: string
  revision: number
  title: string
  body: string
}

/** Create and approve one record through the real service, in one scope. */
async function createActiveRecord(
  page: Page,
  input: {
    title: string
    body: string
    targetScope?: 'private' | 'workspace'
    workspaceId?: string | null
  },
): Promise<ActiveRecord> {
  const csrf = await csrfFor(page)
  const proposed = await page.request.post(
    `/api/pilot/memory/proposals${workspaceParam(input.workspaceId)}`,
    {
      headers: authHeaders(csrf),
      data: {
        request_id: `e2e-propose-${uniqueId()}`,
        kind: 'fact',
        title: input.title,
        body_md: input.body,
        source_refs: [],
        target_scope: input.targetScope ?? 'private',
      },
    },
  )
  expect(proposed.ok(), `proposal must succeed: ${proposed.status()}`).toBeTruthy()
  const created = (await proposed.json()) as { record_id: string; revision: number }
  const approved = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(created.record_id)}/approve${workspaceParam(input.workspaceId)}`,
    {
      headers: authHeaders(csrf),
      data: { request_id: `e2e-approve-${uniqueId()}`, expected_revision: created.revision },
    },
  )
  expect(approved.ok(), `approval must succeed: ${approved.status()}`).toBeTruthy()
  const result = (await approved.json()) as { revision: number }
  return {
    record_id: created.record_id,
    revision: result.revision,
    title: input.title,
    body: input.body,
  }
}

interface WireSearch {
  items: { record_id: string; revision: number; title: string }[]
  next_cursor: string | null
  retrieval_status: string
}

async function searchApi(
  page: Page,
  query: string,
  options: { limit?: number; cursor?: string | null; workspaceId?: string | null } = {},
): Promise<WireSearch> {
  const response = await page.request.post(
    `/api/pilot/memory/search${workspaceParam(options.workspaceId)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {
        query,
        limit: options.limit ?? 20,
        ...(options.cursor ? { cursor: options.cursor } : {}),
      },
    },
  )
  expect(response.ok(), `search must succeed: ${response.status()}`).toBeTruthy()
  return (await response.json()) as WireSearch
}

async function searchViaUi(page: Page, query: string): Promise<void> {
  await page.getByTestId('memory-search').fill(query)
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

/**
 * Open a record link client-side, as an in-app link would: a full page load
 * would drop the memory-only owner bearer before the record read ran.
 */
async function openRecordLink(page: Page, recordId: string): Promise<void> {
  await page.evaluate((id) => {
    const view = globalThis as unknown as {
      location: { href: string }
      history: { pushState: (state: unknown, title: string, url: string) => void }
      dispatchEvent: (event: unknown) => boolean
      PopStateEvent: new (type: string) => unknown
    }
    const url = new URL(view.location.href)
    url.searchParams.set('record', id)
    view.history.pushState({}, '', url.toString())
    view.dispatchEvent(new view.PopStateEvent('popstate'))
  }, recordId)
  await expect(page).toHaveURL(new RegExp(`record=${escaped(encodeURIComponent(recordId))}`))
}

async function backInApp(page: Page, openedId: string): Promise<void> {
  await page.evaluate(() => {
    ;(globalThis as unknown as { history: { back: () => void } }).history.back()
  })
  await expect(page).not.toHaveURL(new RegExp(`record=${escaped(encodeURIComponent(openedId))}`))
}

test('one library scope: private stays hidden, shared opens read-only, and a cursor never pages another scope', async ({
  page,
}) => {
  // One long journey: sign-in, four records, cursor checks, two workspace
  // switches and a principal switch, on contended CI hardware.
  test.setTimeout(300_000)
  const stamp = uniqueId().replace(/-/g, '').toUpperCase()
  const privateProbe = `PRIV${stamp}`
  const sharedProbe = `SHARED${stamp}`
  const cursorProbe = `CURSOR${stamp}`

  await signInOwner(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  const selector = page.getByTestId('workspace-selector')
  await expect(selector).toBeVisible()
  await selector.selectOption(WORKSPACE_A)

  const privateRecord = await createActiveRecord(page, {
    title: `Private ${privateProbe}`,
    body: `Private body ${privateProbe}.`,
    targetScope: 'private',
    workspaceId: WORKSPACE_A,
  })
  const sharedRecord = await createActiveRecord(page, {
    title: `Shared ${sharedProbe}`,
    body: `Shared body ${sharedProbe}.`,
    targetScope: 'workspace',
    workspaceId: WORKSPACE_A,
  })
  for (const label of ['one', 'two']) {
    await createActiveRecord(page, {
      title: `Cursor ${label} ${cursorProbe}`,
      body: `Cursor body ${label} ${cursorProbe}.`,
      targetScope: 'workspace',
      workspaceId: WORKSPACE_A,
    })
  }

  // Paging honesty at the wire: next_cursor is the only "more" signal, it
  // ends, and it is bound to the principal and workspace that received it.
  const firstPage = await searchApi(page, cursorProbe, { limit: 1, workspaceId: WORKSPACE_A })
  expect(firstPage.items).toHaveLength(1)
  expect(firstPage.next_cursor).toBeTruthy()
  const secondPage = await searchApi(page, cursorProbe, {
    limit: 1,
    cursor: firstPage.next_cursor,
    workspaceId: WORKSPACE_A,
  })
  expect(secondPage.items).toHaveLength(1)
  expect(secondPage.next_cursor).toBeNull()
  expect(secondPage.items[0].record_id).not.toBe(firstPage.items[0].record_id)
  const replayed = await page.request.post(
    `/api/pilot/memory/search${workspaceParam(WORKSPACE_B)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: { query: cursorProbe, limit: 1, cursor: firstPage.next_cursor },
    },
  )
  // The cursor is opaque and scope-bound: another workspace sees it as an
  // invalid request (422), never as a page of A's records.
  expect(replayed.status(), 'a cursor from A must not page B').toBe(422)
  const replayBody = JSON.stringify(await replayed.json())
  expect(replayBody).not.toContain(firstPage.items[0].record_id)
  expect(replayBody).not.toContain(secondPage.items[0].record_id)

  // The admin reads both records in A; the window is never printed as a total.
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, sharedProbe)
  await expect(resultsTable(page).getByText(sharedRecord.title)).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('1 record')
  const paging = page.getByTestId('memory-paging')
  await expect(paging).toContainText('No next page was reported.')
  await expect(paging.getByRole('button', { name: 'Load more records' })).toHaveCount(0)

  // In B the same record is not part of the scope at all.
  await selector.selectOption(WORKSPACE_B)
  await searchViaUi(page, sharedProbe)
  await expect(page.getByText('No matching records')).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('no matches')
  await expect(page.getByText(sharedRecord.title)).toHaveCount(0)

  // A viewer is a different principal: private stays hidden, shared is
  // readable but offers no write action.
  await switchHuman(page, VIEWER_ID, VIEWER_SECRET)
  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, privateProbe)
  await expect(page.getByText('No matching records')).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('no matches')
  await expect(page.getByText(privateRecord.title)).toHaveCount(0)

  await searchViaUi(page, sharedProbe)
  const table = resultsTable(page)
  await expect(table.getByText(sharedRecord.title)).toBeVisible()
  await table.getByRole('button').filter({ hasText: sharedRecord.title }).first().click()
  const detail = detailPanel(page)
  await expect(detail).toContainText(sharedRecord.record_id)
  await expect(detail.getByText(sharedRecord.body, { exact: true })).toBeVisible()
  await expect(detail.getByText('read, cite, export', { exact: true })).toBeVisible()
  await expect(detail.getByRole('button', { name: 'Correct record' })).toHaveCount(0)
  await expect(detail.getByRole('button', { name: 'Withdraw record' })).toHaveCount(0)

  // A direct link to another principal's private record is denied without
  // disclosing the record: no title, body or ID in the inspector.
  await openRecordLink(page, privateRecord.record_id)
  await expect(detail.getByText('Record unavailable')).toBeVisible()
  await expect(page.getByText(privateRecord.title)).toHaveCount(0)
  await expect(page.getByText(privateRecord.body)).toHaveCount(0)
  await expect(detail).not.toContainText(privateRecord.record_id)
  await backInApp(page, privateRecord.record_id)
  // Back restores the previously opened shared record, never the private one.
  await expect(detail).toContainText(sharedRecord.record_id)

  // The export preview is a manifest of exactly what this scope may read.
  const exportPanel = page.getByTestId('memory-export')
  await exportPanel.getByRole('button', { name: 'Preview export' }).click()
  await expect(exportPanel).toContainText(sharedRecord.record_id)
  await expect(exportPanel).not.toContainText(privateRecord.record_id)
  await expect(exportPanel).toContainText(/manifest only/)

  // The wire agrees with the screen.
  const denied = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(privateRecord.record_id)}${workspaceParam(WORKSPACE_A)}`,
    { headers: authHeaders() },
  )
  expect(denied.status(), 'another principal must not read the private record').toBe(404)
  const allowed = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(sharedRecord.record_id)}${workspaceParam(WORKSPACE_A)}`,
    { headers: authHeaders() },
  )
  expect(allowed.ok(), 'the shared record stays readable').toBeTruthy()
})

test('a stale revision is refused without overwriting, and a withdrawal leaves nothing behind', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const probe = `STALE${uniqueId().replace(/-/g, '').toUpperCase()}`
  const title = `Stale record ${probe}`
  const body = `Stale body ${probe}.`

  await signInOwner(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  await page.getByTestId('workspace-selector').selectOption(WORKSPACE_A)
  const record = await createActiveRecord(page, {
    title,
    body,
    targetScope: 'workspace',
    workspaceId: WORKSPACE_A,
  })

  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  await searchViaUi(page, probe)
  const table = resultsTable(page)
  await expect(table.getByText(title)).toBeVisible()
  await table.getByRole('button').filter({ hasText: title }).first().click()
  const detail = detailPanel(page)
  await expect(detail.getByText(`${record.revision} · current`)).toBeVisible()

  // Another authorized editor advances the record behind this page's back.
  const revised = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(record.record_id)}/revise${workspaceParam(WORKSPACE_A)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {
        request_id: `e2e-revise-${uniqueId()}`,
        expected_revision: record.revision,
        title: `${title} (server edit)`,
        body_md: `${body} Server-side revision.`,
      },
    },
  )
  expect(revised.ok(), `background revision must succeed: ${revised.status()}`).toBeTruthy()

  await detail.getByRole('button', { name: 'Correct record' }).click()
  await detail.getByLabel('Corrected title').fill(`${title} edited in page`)
  const attempted = page.waitForResponse(
    (response) =>
      response.url().includes(`/records/${encodeURIComponent(record.record_id)}/revise`) &&
      response.request().method() === 'POST',
  )
  await detail.getByRole('button', { name: 'Save correction' }).click()
  expect((await attempted).status(), 'a stale revision must be refused').toBe(409)
  await expect(page.getByText(/Memory change failed/)).toBeVisible()
  // The detail refreshes to the server revision; the edits stay in the form.
  await expect(detail.getByText(`${record.revision + 1} · current`)).toBeVisible({ timeout: 15_000 })
  await expect(detail.getByLabel('Corrected title')).toHaveValue(`${title} edited in page`)

  // Cancellation first, then the labelled confirmation.
  await detail.getByRole('button', { name: 'Cancel', exact: true }).click()
  await detail.getByRole('button', { name: 'Withdraw record', exact: true }).click()
  await expect(detail.getByText(/Withdrawal cannot be undone/)).toBeVisible()
  await detail.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(detail.getByRole('button', { name: /Confirm withdrawal/ })).toHaveCount(0)

  await detail.getByRole('button', { name: 'Withdraw record', exact: true }).click()
  const withdrawn = page.waitForResponse(
    (response) =>
      response.url().includes(`/records/${encodeURIComponent(record.record_id)}/withdraw`) &&
      response.request().method() === 'POST',
  )
  await detail.getByRole('button', { name: /Confirm withdrawal/ }).click()
  expect((await withdrawn).ok(), 'the real withdrawal must succeed').toBeTruthy()
  await expect(page.getByText(/Record withdrawn and removed from recall/)).toBeVisible()

  // Search, export and readback agree that the record is gone.
  await searchViaUi(page, probe)
  await expect(page.getByText('No matching records')).toBeVisible()
  await expect(page.getByTestId('memory-count')).toHaveText('no matches')
  const exported = await page.request.post(
    `/api/pilot/memory/exports${workspaceParam(WORKSPACE_A)}`,
    { headers: authHeaders(await csrfFor(page)), data: {} },
  )
  expect(exported.ok()).toBeTruthy()
  const bundle = (await exported.json()) as { manifest: { items: { id: string }[] } }
  expect(bundle.manifest.items.map((item) => item.id)).not.toContain(record.record_id)
  const gone = await page.request.get(
    `/api/pilot/memory/records/${encodeURIComponent(record.record_id)}${workspaceParam(WORKSPACE_A)}`,
    { headers: authHeaders() },
  )
  expect(gone.status(), 'a withdrawn record must not be readable').not.toBe(200)
})

test('an import is reviewed first: a conflicting bundle cannot be applied, a clean one is', async ({
  page,
}) => {
  test.setTimeout(120_000)
  const stamp = uniqueId().replace(/-/g, '').toUpperCase()
  const probe = `IMPORT${stamp}`

  await signInOwner(page)
  await signInHuman(page, ADMIN_ID, ADMIN_SECRET)
  const selector = page.getByTestId('workspace-selector')
  await expect(selector).toBeVisible()
  await selector.selectOption(WORKSPACE_A)
  const source = await createActiveRecord(page, {
    title: `Import source ${probe}`,
    body: `Import source body ${probe}.`,
    targetScope: 'workspace',
    workspaceId: WORKSPACE_A,
  })

  // A real export bundle, then the record advances so the bundle's revision
  // is stale by the time it is previewed. The exports endpoint reads no
  // request body (the guard parses one only for writes), so one record is
  // selected from the real manifest exactly as a person would copy one entry.
  const exported = await page.request.post(
    `/api/pilot/memory/exports${workspaceParam(WORKSPACE_A)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {},
    },
  )
  expect(exported.ok()).toBeTruthy()
  const fullBundle = (await exported.json()) as {
    manifest: { items: { id: string; path: string }[]; [key: string]: unknown }
    files: Record<string, string>
  }
  const sourceItem = fullBundle.manifest.items.find((item) => item.id === source.record_id)
  if (!sourceItem) throw new Error('the source record must be in the real export')
  const staleBundle = {
    manifest: { ...fullBundle.manifest, count: 1, items: [sourceItem] },
    files: { [sourceItem.path]: fullBundle.files[sourceItem.path] },
  }
  const advanced = await page.request.post(
    `/api/pilot/memory/records/${encodeURIComponent(source.record_id)}/revise${workspaceParam(WORKSPACE_A)}`,
    {
      headers: authHeaders(await csrfFor(page)),
      data: {
        request_id: `e2e-revise-${uniqueId()}`,
        expected_revision: source.revision,
        title: `${source.title} advanced`,
        body_md: `${source.body} Advanced after export.`,
      },
    },
  )
  expect(advanced.ok()).toBeTruthy()

  await navigateViaSidebar(page, 'Memories', /\/memories$/)
  const panelA = page.getByTestId('memory-import')
  await panelA.getByTestId('memory-import-text').fill(JSON.stringify(staleBundle, null, 2))
  await panelA.getByRole('button', { name: 'Preview import' }).click()
  const previewA = panelA.getByTestId('memory-import-preview')
  await expect(previewA).toBeVisible()
  await expect(panelA.getByTestId('memory-import-target')).toHaveText(WORKSPACE_A)
  const conflictA = panelA.getByTestId('memory-import-conflicts')
  await expect(conflictA).toContainText(source.record_id)
  await expect(conflictA).toContainText('a newer revision already exists here')
  await expect(panelA.getByText(/nothing can be applied until a new preview is clean/)).toBeVisible()
  await expect(panelA.getByRole('button', { name: 'Apply import' })).toBeDisabled()

  // The same bundle in B conflicts on the workspace, and the pasted text and
  // preview do not survive the scope switch.
  await selector.selectOption(WORKSPACE_B)
  const panelB = page.getByTestId('memory-import')
  await expect(panelB.getByTestId('memory-import-text')).toHaveValue('')
  await expect(panelB.getByTestId('memory-import-preview')).toHaveCount(0)
  await panelB.getByTestId('memory-import-text').fill(JSON.stringify(staleBundle))
  await panelB.getByRole('button', { name: 'Preview import' }).click()
  await expect(panelB.getByTestId('memory-import-conflicts')).toContainText(
    'the bundle belongs to another workspace',
  )
  await expect(panelB.getByRole('button', { name: 'Apply import' })).toBeDisabled()

  // A clean bundle for a brand-new record is applied from its preview only.
  await selector.selectOption(WORKSPACE_A)
  const importedId = `mem_e2e_${stamp.toLowerCase()}`
  const importedTitle = `Imported ${probe}`
  const importedBody = `Imported body ${probe}.`
  const importedPath = `workspaces/${WORKSPACE_A}/records/${importedId}.md`
  const markdown = [
    '---',
    'schema: agency-memory/v1',
    `id: ${importedId}`,
    `workspace_id: ${WORKSPACE_A}`,
    'revision: 1',
    'kind: fact',
    'visibility: private',
    `title: '${importedTitle}'`,
    "updated_at: '2026-01-01T00:00:00+00:00'",
    '---',
    '',
    `# ${importedTitle}`,
    '',
    importedBody,
    '',
  ].join('\n')
  const digest = createHash('sha256').update(markdown, 'utf8').digest('hex')
  const cleanBundle = {
    manifest: {
      schema: 'agency-memory-bundle/v1',
      workspace_id: WORKSPACE_A,
      exported_at: '2026-01-01T00:00:00Z',
      count: 1,
      items: [
        {
          id: importedId,
          kind: 'fact',
          revision: 1,
          visibility: 'private',
          origin: 'markdown',
          title: importedTitle,
          digest,
          path: importedPath,
          source_refs: [],
        },
      ],
    },
    files: { [importedPath]: markdown },
  }

  const panelC = page.getByTestId('memory-import')
  await panelC.getByTestId('memory-import-text').fill(JSON.stringify(cleanBundle))
  await panelC.getByRole('button', { name: 'Preview import' }).click()
  await expect(panelC.getByTestId('memory-import-conflicts')).toHaveCount(0)
  await expect(
    panelC.getByText('No conflicts reported by the server. Review the items, then Apply.'),
  ).toBeVisible()
  const apply = panelC.getByRole('button', { name: 'Apply import' })
  await expect(apply).toBeEnabled()
  const applied = page.waitForResponse(
    (response) =>
      response.url().includes('/api/pilot/memory/imports/apply') &&
      response.request().method() === 'POST',
  )
  await apply.click()
  expect((await applied).ok(), 'the reviewed import must apply').toBeTruthy()
  await expect(panelC.getByText(/Imported 1 record/)).toBeVisible()

  // The imported record is real: it is found and opened like any other.
  await searchViaUi(page, probe)
  await expect(resultsTable(page).getByText(importedTitle)).toBeVisible()
})

test('metadata registries stay read-only and never show a count for an unavailable source', async ({
  page,
}) => {
  test.setTimeout(60_000)
  await signInOwner(page)

  await navigateViaSidebar(page, 'Inventories', /\/inventories$/)
  await expect(page.getByText(/Read-only registry view/)).toBeVisible()
  const blueprints = page.getByTestId('inventory-unavailable-blueprints')
  await expect(blueprints).toBeVisible()
  await expect(blueprints).toContainText(/not available|unavailable/i)
  await expect(page.getByTestId('inventory-count-blueprints')).toHaveCount(0)
  await expect(page.getByTestId('inventory-summary')).toHaveText('')
  await expect(page.getByRole('button', { name: /run|execute/i })).toHaveCount(0)
  await page.getByRole('tab', { name: 'Prompts' }).click()
  await expect(page.getByTestId('inventory-unavailable-prompts')).toBeVisible()
  await expect(page.getByTestId('inventory-count-prompts')).toHaveCount(0)

  await navigateViaSidebar(page, 'Skills', /\/skills$/)
  await expect(page.getByText('Metadata only').first()).toBeVisible()
  await expect(page.getByText(/Read-only registry view/)).toBeVisible()
  await expect(page.getByRole('button', { name: /run|execute/i })).toHaveCount(0)
  // An empty registry proves nothing about execution and says so.
  const rows = page.getByTestId('skill-row')
  if ((await rows.count()) === 0) {
    await expect(page.getByText(/No skills registered|Skill registry unavailable/)).toBeVisible()
  }
  // No raw exception text is ever rendered.
  await expect(page.getByText(/Traceback|File "[^"]+\.py", line/)).toHaveCount(0)
})
