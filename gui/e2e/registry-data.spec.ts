/*
  Registry data (R11: Skills catalogue; R12 extends this file for Inventories).

  Two layers, same file:
  - The pure catalogue rules (src/lib/skillCatalogue.ts) run without a browser:
    one row per version, case-insensitive name/ID search, status filtering, a
    vanished status, and the filtered-vs-loaded count.
  - The live journeys run against the dedicated registry-desktop /
    registry-mobile server pair (playwright.config.ts). They assert the fresh
    empty registry first, then seed real skill versions through the test-only
    e2e endpoint, inspect them through the shared inspector, and prove the
    refresh path is a read. Unavailable states are the real page branches fed
    by an aborted or explicitly unavailable response.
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
import {
  ALL_SKILL_STATUSES,
  filterSkills,
  matchesSkillTerm,
  skillCountLabel,
  skillKey,
  skillStatuses,
} from '../src/lib/skillCatalogue.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

/* ------------------------------------------------------------------ */
/* Catalogue rules: seeded states, no browser                          */
/* ------------------------------------------------------------------ */

interface SkillRow {
  skill_id: string
  version: string
  name: string
  status: string
  description: string
  permissions: string[]
  provenance: string
  event_count: number | null
}

function skill(over: Partial<SkillRow> & { skill_id: string; version: string }): SkillRow {
  return {
    name: `Skill ${over.skill_id}`,
    description: '',
    status: 'DRAFT',
    permissions: [],
    provenance: 'test manifest',
    event_count: null,
    ...over,
  }
}

test.describe('skill catalogue rules', () => {
  const rows = [
    skill({ skill_id: 'b-skill', version: '1.0.0', name: 'Beta review', status: 'PUBLISHED' }),
    skill({ skill_id: 'a-skill', version: '2.0.0', name: 'Alpha check', status: 'DRAFT' }),
    skill({ skill_id: 'a-skill', version: '1.0.0', name: 'Alpha check', status: 'DRAFT' }),
  ]

  test('a row is one version, not one skill ID', () => {
    expect(rows.map(skillKey)).toEqual(['b-skill@1.0.0', 'a-skill@2.0.0', 'a-skill@1.0.0'])
    expect(new Set(rows.map(skillKey)).size).toBe(rows.length)
  })

  test('search matches name or ID, case-insensitively, ignoring surrounding space', () => {
    expect(
      filterSkills(rows, { term: ' alpha ', status: ALL_SKILL_STATUSES }).skills.map(skillKey),
    ).toEqual(['a-skill@2.0.0', 'a-skill@1.0.0'])
    expect(
      filterSkills(rows, { term: 'B-SKILL', status: ALL_SKILL_STATUSES }).skills.map(skillKey),
    ).toEqual(['b-skill@1.0.0'])
    expect(matchesSkillTerm(rows[0], '')).toBe(true)
  })

  test('status combines with search, and a vanished status falls back to all', () => {
    expect(filterSkills(rows, { term: '', status: 'PUBLISHED' }).skills.map(skillKey)).toEqual([
      'b-skill@1.0.0',
    ])
    expect(filterSkills(rows, { term: 'alpha', status: 'PUBLISHED' }).skills).toEqual([])

    const gone = filterSkills(rows, { term: '', status: 'RETIRED' })
    expect(gone.status).toBe(ALL_SKILL_STATUSES)
    expect(gone.skills).toHaveLength(rows.length)
    expect(skillStatuses(rows)).toEqual(['DRAFT', 'PUBLISHED'])
  })

  test('the count compares filtered rows to the loaded window, never a total', () => {
    expect(skillCountLabel(0, 0)).toBe('0 skills')
    expect(skillCountLabel(1, 1)).toBe('1 skill')
    expect(skillCountLabel(1, 3)).toBe('1 of 3 skills')
  })
})

/* ------------------------------------------------------------------ */
/* Live journeys (isolated server pair)                                */
/* ------------------------------------------------------------------ */

interface SeededSkill {
  skill_id: string
  version: string
  name: string
  description: string
  status: string
  permissions: string[]
}

interface SeedResponse {
  skills: SeededSkill[]
}

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token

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

/** Register the real skill versions once per server; later calls are no-ops. */
async function seedSkills(page: Page): Promise<SeededSkill[]> {
  const response = await page.request.post('/api/pilot/e2e/skills/seed', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) },
  })
  expect(response.ok(), `seed: ${response.status()} ${await response.text()}`).toBeTruthy()
  return ((await response.json()) as SeedResponse).skills
}

async function openSkills(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Skills', exact: true }).click()
  await expect(page).toHaveURL(/\/skills$/)
}

async function openSeeded(page: Page): Promise<SeededSkill[]> {
  await signIn(page)
  const seeded = await seedSkills(page)
  await openSkills(page)
  await expect(page.getByTestId('skill-row')).toHaveCount(seeded.length, { timeout: 15_000 })
  return seeded
}

function rowButton(page: Page, entry: SeededSkill) {
  return page.getByRole('button', {
    name: `Inspect ${entry.name}, ${entry.skill_id}@${entry.version}`,
  })
}

test('a fresh registry is honestly empty, then real seeded versions load', async ({ page }) => {
  await signIn(page)
  await openSkills(page)
  // Fresh isolated server: nothing registered yet, and zero is a real answer.
  await expect(page.getByText('No skills registered')).toBeVisible()
  await expect(page.getByTestId('skills-count')).toHaveText('0 skills')
  await expect(page.getByTestId('skills-table')).toHaveCount(0)

  const seeded = await seedSkills(page)
  const refreshed = page.waitForResponse(
    (response) =>
      response.url().includes('/api/pilot/observe/skills') &&
      response.request().method() === 'GET',
  )
  await page.getByRole('button', { name: 'Refresh skills' }).click()
  expect((await refreshed).ok()).toBeTruthy()

  await expect(page.getByTestId('skill-row')).toHaveCount(seeded.length)
  await expect(page.getByTestId('skills-count')).toHaveText(`${seeded.length} skills`)
  await expect(page.getByTestId('skills-source')).toContainText('/api/pilot/observe/skills')
  await expect(page.getByTestId('skills-source')).toContainText('Loaded')
})

test('search and lifecycle filters narrow the loaded set and clearing restores it', async ({
  page,
}) => {
  const seeded = await openSeeded(page)
  const total = seeded.length
  const long = seeded.find((entry) => entry.skill_id === 'e2e-long-name')!

  await page.getByTestId('skills-search').fill(long.name.slice(0, 20))
  await expect(page.getByTestId('skill-row')).toHaveCount(1)
  await expect(page.getByTestId('skills-count')).toHaveText(`1 of ${total} skills`)

  await page.getByTestId('skills-search').fill('')
  await expect(page.getByTestId('skill-row')).toHaveCount(total)

  await page.getByTestId('skill-status-PUBLISHED').click()
  await expect(page.getByTestId('skill-row')).toHaveCount(1)
  await expect(page.getByTestId('skills-count')).toHaveText(`1 of ${total} skills`)
  await expect(page.getByTestId('skills-table')).toContainText('Two versions one')

  await page.getByTestId('skill-status-DRAFT').click()
  await expect(page.getByTestId('skill-row')).toHaveCount(1)
  await expect(page.getByTestId('skills-table')).toContainText(long.skill_id)

  await page.getByTestId('skill-status-all').click()
  await expect(page.getByTestId('skill-row')).toHaveCount(total)

  await page.getByTestId('skills-search').fill('no such skill anywhere')
  await expect(page.getByText('No skills match')).toBeVisible()
  await page.getByRole('button', { name: 'Clear filters' }).click()
  await expect(page.getByTestId('skill-row')).toHaveCount(total)
})

test('the detail drawer matches ID and version and never invents a Run action', async ({
  page,
}) => {
  const seeded = await openSeeded(page)
  const published = seeded.find((entry) => entry.status === 'PUBLISHED')!
  const trigger = rowButton(page, published)
  await trigger.click()

  const drawer = page.getByTestId('skill-detail')
  await expect(drawer).toBeVisible()
  await expect(page.getByTestId('skill-id')).toHaveText(published.skill_id)
  await expect(page.getByTestId('skill-version')).toHaveText(published.version)
  await expect(page.getByTestId('skill-lifecycle')).toHaveText('PUBLISHED')
  await expect(drawer).toContainText('e2e seed manifest')
  // Published is a lifecycle state, never execution permission.
  await expect(drawer).toContainText('Published · not runnable here')
  await expect(drawer).toContainText('Not offered here')
  await expect(drawer.getByRole('button', { name: /run|execute|invoke/i })).toHaveCount(0)
  await expect(drawer.getByRole('link', { name: /run|execute|invoke/i })).toHaveCount(0)

  await drawer.getByRole('button', { name: 'Close details' }).click()
  await expect(drawer).toHaveCount(0)
  await expect(trigger).toBeFocused()

  // Two versions of one ID stay distinct records.
  const second = seeded.find(
    (entry) => entry.skill_id === 'e2e-two-versions' && entry.version === '2.0.0',
  )!
  await rowButton(page, second).click()
  await expect(page.getByTestId('skill-version')).toHaveText('2.0.0')
  await expect(page.getByTestId('skill-lifecycle')).toHaveText('APPROVED')
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('skill-detail')).toHaveCount(0)

  // A long name and long description render in full, not behind a hover.
  const long = seeded.find((entry) => entry.skill_id === 'e2e-long-name')!
  await rowButton(page, long).click()
  const description = page.getByTestId('skill-description')
  await expect(description).toHaveText(long.description)
  await expect(description).not.toHaveAttribute('title')
  await expect(description).not.toHaveClass(/truncate/)
  await expect(drawer).toContainText('filesystem.read, network.egress')
  await expect(drawer).toContainText(long.name)
})

test('an unavailable source is named and Retry re-reads it', async ({ page }) => {
  await signIn(page)

  // Transport failure: the page reports the error with a Retry.
  await page.route('**/api/pilot/observe/skills', (route) => route.abort('failed'))
  await openSkills(page)
  await expect(page.getByText('Skill registry unavailable').first()).toBeVisible({
    timeout: 20_000,
  })
  await expect(page.getByRole('button', { name: 'Retry' }).first()).toBeVisible()

  // A successful response with no registry data is a different honest state.
  await page.unroute('**/api/pilot/observe/skills')
  await page.route('**/api/pilot/observe/skills', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        available: false,
        reason: 'not_configured',
        skills: [],
        total: 0,
        truncated: false,
        mode: 'read_only',
        peer_authority: 'unavailable',
        write_controls: false,
        notice: '',
      }),
    }),
  )
  await page.getByRole('button', { name: 'Retry' }).first().click()
  await expect(page.getByTestId('skills-unavailable')).toContainText('not_configured')

  // Retry against the real registry recovers the seeded list.
  await page.unroute('**/api/pilot/observe/skills')
  const seeded = await seedSkills(page)
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByTestId('skill-row')).toHaveCount(seeded.length, { timeout: 15_000 })
})

test('refresh re-reads the registry and makes no write', async ({ page }) => {
  const seeded = await openSeeded(page)
  const before = await (
    await page.request.get('/api/pilot/observe/skills', { headers: authHeaders() })
  ).json()

  const writes: string[] = []
  const reads: string[] = []
  page.on('request', (request) => {
    if (!request.url().includes('/api/pilot/')) return
    const path = new URL(request.url()).pathname
    if (request.method() === 'GET') reads.push(path)
    else writes.push(`${request.method()} ${path}`)
  })

  const refreshed = page.waitForResponse(
    (response) =>
      response.url().includes('/api/pilot/observe/skills') &&
      response.request().method() === 'GET',
  )
  await page.getByRole('button', { name: 'Refresh skills' }).click()
  expect((await refreshed).ok()).toBeTruthy()

  expect(writes, 'refresh must not write').toEqual([])
  expect(reads.some((path) => path.startsWith('/api/pilot/observe/skills'))).toBe(true)
  await expect(page.getByTestId('skill-row')).toHaveCount(seeded.length)

  const after = await (
    await page.request.get('/api/pilot/observe/skills', { headers: authHeaders() })
  ).json()
  expect(after).toEqual(before)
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
