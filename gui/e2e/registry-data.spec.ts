/*
  R12 - Inventory as a registry explorer (registry-data.spec.ts).

  The three registry endpoints are answered per test so each kind can carry a
  different record set (including the same ID with different versions across
  kinds) and an unavailable source can sit beside a working one. Everything
  else - session, owner unlock, capabilities, navigation - is the real e2e app.

  The fixture payloads deliberately carry prompt/workflow body fields the
  server never returns: the console must render only the metadata it knows,
  request only metadata GETs and offer no export.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const PROMPT_BODY = 'PROMPT-BODY-MUST-NOT-LEAK'
const WORKFLOW_BODY = 'WORKFLOW-BODY-MUST-NOT-LEAK'

type Row = { id: string; version: string; state: string; provenance: string }

const ROWS: Record<'blueprints' | 'prompts' | 'workflows', Row[]> = {
  blueprints: [
    { id: 'shared-entry', version: '1.0.0', state: 'active', provenance: 'agent_factory' },
    { id: 'blueprint-only', version: '1.2.0', state: 'draft', provenance: 'agent_factory' },
  ],
  prompts: [
    { id: 'shared-entry', version: '2.0.0', state: 'published', provenance: 'prompt_registry' },
  ],
  workflows: [
    { id: 'shared-entry', version: '3.0.0', state: 'registered', provenance: 'workflow_registry' },
    { id: 'workflow-only', version: '9.9.9', state: 'registered', provenance: 'workflow_registry' },
  ],
}

const PROVENANCE: Record<string, string> = {
  blueprints: 'agent_factory',
  prompts: 'prompt_registry',
  workflows: 'workflow_registry',
}

type Kind = keyof typeof ROWS

interface Plan {
  rows?: Row[]
  /** First request answers "unavailable", later requests answer with rows. */
  unavailableFirst?: boolean
  delayMs?: number
}

function registryView(kind: Kind, rows: Row[]): Record<string, unknown> {
  return {
    available: true,
    reason: `owner_${kind}_read_only`,
    message: `${kind} are readable (read-only).`,
    fix: null,
    version: '1',
    state: 'read_only',
    provenance: PROVENANCE[kind],
    rows,
    // Never returned by the real server; proves the client ignores unknown
    // fields instead of rendering them.
    body: kind === 'prompts' ? PROMPT_BODY : undefined,
    definition: kind === 'workflows' ? WORKFLOW_BODY : undefined,
  }
}

function unavailableView(kind: Kind): Record<string, unknown> {
  return {
    available: false,
    reason: `${kind}_registry_unavailable`,
    message: `${kind[0].toUpperCase()}${kind.slice(1)} are not available to read right now.`,
    fix: 'Start the pilot with its registries wired in, then refresh this page.',
    version: '1',
    state: 'unavailable',
    provenance: 'none',
    rows: [],
  }
}

async function installInventoryRoutes(page: Page, plan: Partial<Record<Kind, Plan>>): Promise<void> {
  for (const kind of Object.keys(ROWS) as Kind[]) {
    const entry = plan[kind] ?? {}
    let calls = 0
    await page.route(`**/api/pilot/inventories/${kind}`, async (route) => {
      calls += 1
      if (entry.delayMs) await new Promise((resolve) => setTimeout(resolve, entry.delayMs))
      const body =
        entry.unavailableFirst && calls === 1
          ? unavailableView(kind)
          : registryView(kind, entry.rows ?? ROWS[kind])
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(body),
      })
    })
  }
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function openInventories(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Inventories', exact: true }).click()
  await expect(page).toHaveURL(/\/inventories$/)
  await expect(page.getByRole('heading', { name: 'Inventories', level: 2 })).toBeVisible()
}

function tab(page: Page, name: string) {
  return page.getByRole('tab', { name: new RegExp(`^${name}`) })
}

test('similar IDs stay distinct across the three registry kinds', async ({ page }) => {
  await installInventoryRoutes(page, {})
  await signIn(page)
  await openInventories(page)

  // Counts are per loaded source and never merged into one number.
  await expect(page.getByTestId('inventory-count-blueprints')).toHaveText('2')
  await expect(page.getByTestId('inventory-count-prompts')).toHaveText('1')
  await expect(page.getByTestId('inventory-count-workflows')).toHaveText('2')

  // Blueprints is the default tab: its own records (and only its versions).
  await expect(page.getByRole('button', { name: 'Open shared-entry version 1.0.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open blueprint-only version 1.2.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 2.0.0' })).toHaveCount(0)

  await tab(page, 'Prompts').click()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 2.0.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 1.0.0' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Open blueprint-only version 1.2.0' })).toHaveCount(0)
  // The inspector repeats the selected response, not another kind's record.
  await page.getByRole('button', { name: 'Open shared-entry version 2.0.0' }).click()
  const inspector = page.getByTestId('inventory-inspector')
  await expect(inspector).toContainText('Prompts')
  await expect(inspector).toContainText('2.0.0')
  await expect(inspector).not.toContainText('1.0.0')
  await inspector.getByRole('button', { name: 'Close details' }).click()

  await tab(page, 'Workflows').click()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open workflow-only version 9.9.9' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 2.0.0' })).toHaveCount(0)
})

test('switching tabs mid-request keeps the selected response, never the late one', async ({ page }) => {
  await installInventoryRoutes(page, { prompts: { delayMs: 2500 } })
  await signIn(page)
  await openInventories(page)

  const promptsAnswered = page.waitForResponse((response) =>
    response.url().includes('/api/pilot/inventories/prompts'),
  )
  await tab(page, 'Prompts').click()
  await expect(page.getByText('Loading prompts…')).toBeVisible()

  // Leave before Prompts answers: Workflows must render its own response.
  await tab(page, 'Workflows').click()
  await expect(page.getByRole('button', { name: 'Open workflow-only version 9.9.9' })).toBeVisible()

  // The late Prompts answer may not replace the selected Workflows table.
  await promptsAnswered
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 2.0.0' })).toHaveCount(0)

  // Returning to Prompts shows exactly that response.
  await tab(page, 'Prompts').click()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 2.0.0' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toHaveCount(0)
})

test('unavailable Blueprints sits beside working Workflows with plain copy and Retry', async ({ page }) => {
  await installInventoryRoutes(page, { blueprints: { unavailableFirst: true } })
  await signIn(page)
  await openInventories(page)

  const unavailable = page.getByTestId('inventory-unavailable-blueprints')
  await expect(unavailable).toBeVisible()
  await expect(unavailable).toContainText('Blueprints are not available to read right now.')
  await expect(unavailable).toContainText('Start the pilot with its registries wired in')
  await expect(unavailable.getByRole('button', { name: 'Retry', exact: true })).toBeVisible()
  // Raw service code hidden; an unavailable source has no count (never 0).
  await expect(page.getByRole('main')).not.toContainText('blueprints_registry_unavailable')
  await expect(page.getByTestId('inventory-count-blueprints')).toHaveCount(0)

  // Workflows is a separate source and stays readable while Blueprints fails.
  await expect(page.getByTestId('inventory-count-workflows')).toHaveText('2')
  await tab(page, 'Workflows').click()
  await expect(page.getByRole('button', { name: 'Open workflow-only version 9.9.9' })).toBeVisible()

  // Retry is a real refresh of that one source; the second answer is usable.
  await tab(page, 'Blueprints').click()
  await unavailable.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 1.0.0' })).toBeVisible()
  await expect(page.getByTestId('inventory-count-blueprints')).toHaveText('2')
})

test('closing the inspector returns to the same kind and search', async ({ page }) => {
  await installInventoryRoutes(page, {})
  await signIn(page)
  await openInventories(page)

  await tab(page, 'Workflows').click()
  await page.getByTestId('inventory-search').fill('workflow-only')
  const rowButton = page.getByRole('button', { name: 'Open workflow-only version 9.9.9' })
  await expect(rowButton).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toHaveCount(0)

  await rowButton.click()
  const inspector = page.getByTestId('inventory-inspector')
  await expect(inspector).toBeVisible()
  await inspector.getByRole('button', { name: 'Close details' }).click()
  await expect(inspector).toHaveCount(0)

  await expect(tab(page, 'Workflows')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('inventory-search')).toHaveValue('workflow-only')
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toHaveCount(0)

  // A search with no match is an honest empty state with a way back.
  await page.getByTestId('inventory-search').fill('no-such-entry')
  await expect(page.getByText('No workflows match this search')).toBeVisible()
  await page.getByRole('button', { name: 'Clear search', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Open shared-entry version 3.0.0' })).toBeVisible()
})

test('no prompt or workflow body is fetched, shown or exported', async ({ page }) => {
  const requests: { url: string; method: string; body: string | null }[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/pilot/inventories')) {
      requests.push({ url: request.url(), method: request.method(), body: request.postData() })
    }
  })
  const downloads: string[] = []
  page.on('download', (download) => downloads.push(download.suggestedFilename()))

  await installInventoryRoutes(page, {})
  await signIn(page)
  await openInventories(page)

  for (const [name, marker] of [
    ['Prompts', PROMPT_BODY],
    ['Workflows', WORKFLOW_BODY],
  ] as const) {
    await tab(page, name).click()
    await page.getByRole('button', { name: /^Open shared-entry/ }).first().click()
    const inspector = page.getByTestId('inventory-inspector')
    await expect(inspector).toBeVisible()
    await inspector.locator('summary').click()
    await expect(inspector).toContainText('Execution')
    await expect(page.getByRole('main')).not.toContainText(marker)
    await inspector.getByRole('button', { name: 'Close details' }).click()
    await expect(inspector).toHaveCount(0)
  }

  // Only metadata GETs left the page: no body/definition read, no export.
  expect(requests.length).toBeGreaterThan(0)
  for (const request of requests) {
    expect(request.method, `read ${request.url} must be a GET`).toBe('GET')
    expect(request.body, `GET ${request.url} carries no request body`).toBeNull()
    expect(request.url).not.toMatch(/body|definition|export|download/i)
  }
  expect(downloads).toEqual([])
})
