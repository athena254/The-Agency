/*
  U11 - Decisions, evidence and diagnostics.

  One journey per proof fact, each against the real app with only the
  authorized operations held or replaced (the evidence-links pattern):

  - no grant: Lattice is read-only, requests nothing, offers no ballot;
  - expired grant: a 503 grant refusal with its reason, never an outage;
  - evidence unavailable inside HTTP 200: the source's own unavailable state,
    never an empty success; Retry re-reads the real source;
  - empty results: stated as empty, and the findings search filters only the
    loaded window (a no-match is not "no findings recorded");
  - partial outage: diagnostics lead with exceptions, a service is fetched
    only when opened, and retrying one source leaves the others untouched;
  - a Butler draft survives moving between the decision, evidence and
    diagnostics panels.

  Runs on the desktop and mobile projects.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const PROPOSALS = '**/v1/governance/proposals'
const EVIDENCE = '**/api/pilot/observe/evidence*'
const AUDIT = '**/api/pilot/observe/audit*'
const GRANT = 'e2e-grant'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

async function openNavIfNeeded(page: Page): Promise<void> {
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
}

async function navigateViaSidebar(page: Page, name: string, url: RegExp): Promise<void> {
  await openNavIfNeeded(page)
  // Scoped to the primary navigation: pages also link to each other in content.
  await page
    .getByRole('navigation', { name: 'Primary' })
    .getByRole('link', { name, exact: true })
    .click()
  await expect(page).toHaveURL(url)
}

async function signIn(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function createThreadViaApi(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/threads', {
    headers: {
      Authorization: `Bearer ${OWNER_TOKEN}`,
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: { request_id: `e2e-u11-thread-${uniqueId()}`, title },
  })
  expect(response.ok(), `real thread creation must succeed: ${response.status()}`).toBeTruthy()
  return ((await response.json()) as { thread: { id: string } }).thread.id
}

/* ------------------------------------------------------------------ */
/* Findings fixtures (held responses, never invented in the app)      */
/* ------------------------------------------------------------------ */

function finding(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'finding-alpha',
    target: 'alpha target',
    evidence: 'Observed alpha evidence.',
    methodology: 'agent_execution',
    confidence: 0.5,
    affected_component: 'alpha-component',
    reproduction_status: null,
    severity: 'high',
    remediation: null,
    verification_status: 'unverified',
    timestamp: '2026-12-20T10:00:00+00:00',
    provenance_agent: 'agent-alpha',
    provenance_source: 'agency',
    evidence_count: 2,
    strongest_level: 'LEVEL_2_BEHAVIORAL',
    risk_category: 'HIGH',
    risk_impact: 0.6,
    risk_likelihood: 0.5,
    risk_confidence: 0.4,
    risk_exposure: 0.42,
    risk_blast_radius: 0.3,
    risk_exploitability: 0.2,
    risk_detectability: 0.1,
    risk_reversibility: 0.5,
    risk_affected_assets: ['asset-alpha'],
    ...overrides,
  }
}

function riskView(
  findings: Record<string, unknown>[],
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  const count = (key: string, fallback: string): Record<string, number> =>
    findings.reduce<Record<string, number>>((counts, row) => {
      const value = String(row[key] ?? fallback)
      counts[value] = (counts[value] ?? 0) + 1
      return counts
    }, {})
  return {
    mode: 'read_only',
    peer_authority: 'unavailable',
    write_controls: false,
    notice: 'Read-only local observability.',
    findings,
    total: findings.length,
    limit: 100,
    by_verification_status: count('verification_status', 'unverified'),
    by_severity: count('severity', 'ungraded'),
    by_risk_category: count('risk_category', 'UNKNOWN'),
    by_strongest_level: count('strongest_level', 'LEVEL_0_HYPOTHESIS'),
    assessed: findings.length,
    unassessed: 0,
    max_score: findings.length ? 0.6 : null,
    dimensions: [],
    method: 'legacy_risk_engine/v1',
    heuristic_only: true,
    available: true,
    reason: null,
    ...overrides,
  }
}

async function holdEvidence(page: Page, payload: Record<string, unknown>): Promise<void> {
  await page.route(EVIDENCE, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) }),
  )
}

/* ------------------------------------------------------------------ */
/* Decisions: absent and expired authority                             */
/* ------------------------------------------------------------------ */

test('without a grant the decision list requests nothing and stays read-only', async ({ page }) => {
  const reads: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/v1/governance/')) reads.push(request.url())
  })

  await signIn(page)
  await navigateViaSidebar(page, 'Lattice', /\/lattice$/)

  await expect(page.getByText('Owner read grant')).toBeVisible()
  await expect(page.getByText('No grant in this session')).toBeVisible()
  // Read-only until the authorized surface exists: no ballot control anywhere.
  await expect(page.getByRole('button', { name: 'Submit ballot for verification' })).toHaveCount(0)
  expect(reads, 'no governance read without a grant').toEqual([])

  // An unrelated panel stays usable beside the decision list.
  await navigateViaSidebar(page, 'Evidence', /\/evidence$/)
  await expect(
    page.getByRole('main').getByRole('heading', { name: 'Evidence', exact: true }),
  ).toBeVisible()
})

test('an expired grant reads as a refusal with its reason, never as an outage', async ({ page }) => {
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'Grant rejected: expired' }),
    }),
  )

  await signIn(page)
  await navigateViaSidebar(page, 'Lattice', /\/lattice$/)
  await page.getByLabel('Signed X-Agency-Grant header value').fill(GRANT)
  await page.getByRole('button', { name: 'Use grant' }).click()

  await expect(page.getByText('Grant refused (HTTP 503)')).toBeVisible()
  await expect(page.getByText('Grant rejected: expired')).toBeVisible()
  await expect(page.getByText('Governance proxy unavailable')).toHaveCount(0)
  await expect(page.getByText('Governance authority unavailable')).toHaveCount(0)
  // The grant surface itself stays usable after the refusal.
  await expect(page.getByRole('button', { name: 'Clear', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Refresh proposals' })).toBeEnabled()
})

/* ------------------------------------------------------------------ */
/* Evidence: unavailable vs empty vs no match                          */
/* ------------------------------------------------------------------ */

test('unavailable evidence inside HTTP 200 is never an empty success, and Retry re-reads the source', async ({
  page,
}) => {
  await signIn(page)
  await holdEvidence(page, { ...riskView([]), available: false, reason: 'unavailable' })
  await navigateViaSidebar(page, 'Evidence', /\/evidence$/)

  const findings = page.getByTestId('evidence-findings')
  await expect(findings.getByText('Evidence source unavailable')).toBeVisible()
  await expect(findings.getByText('No findings recorded')).toHaveCount(0)

  // The source recovers: Retry reads it again and the unavailable claim clears.
  await page.unroute(EVIDENCE)
  await holdEvidence(page, riskView([finding({ id: 'finding-recovered', target: 'recovered target' })]))
  await findings.getByRole('button', { name: 'Retry' }).click()
  await expect(findings.getByTestId('evidence-findings-list').locator('li')).toHaveCount(1)
  await expect(findings.getByText('Evidence source unavailable')).toHaveCount(0)
})

test('empty results stay empty, and the findings search filters only the loaded window', async ({
  page,
}) => {
  await signIn(page)
  const newest = finding({
    id: 'finding-newest',
    target: 'newest target',
    timestamp: '2026-12-20T12:00:00+00:00',
    verification_status: 'verified',
    severity: 'critical',
    risk_category: 'CRITICAL',
  })
  const oldest = finding({
    id: 'finding-oldest',
    target: 'oldest target',
    timestamp: '2026-12-20T08:00:00+00:00',
  })
  const middle = finding({
    id: 'finding-middle',
    target: 'middle target',
    timestamp: '2026-12-20T10:00:00+00:00',
  })
  await holdEvidence(page, riskView([newest, oldest, middle]))
  await navigateViaSidebar(page, 'Evidence', /\/evidence$/)

  const rows = page.getByTestId('evidence-findings-list').locator('li')
  await expect(rows).toHaveCount(3)

  const search = page.getByLabel('Search findings')
  await search.fill('newest')
  await expect(rows).toHaveCount(1)
  await expect(page.getByTestId('evidence-search-count')).toContainText('1 of 3 loaded findings')

  await search.fill('no-such-finding')
  await expect(page.getByText('No findings match')).toBeVisible()
  await expect(page.getByText('No findings recorded')).toHaveCount(0)
  await page.getByRole('button', { name: 'Clear search' }).first().click()
  await expect(rows).toHaveCount(3)

  // Risk estimates are labelled as local heuristics, not peer decisions, and
  // the link leads to the separate decision surface.
  const separation = page.getByTestId('risk-vs-peer')
  await expect(separation).toContainText('never peer decisions')
  await separation.getByRole('link', { name: 'Peer governance decisions are on Lattice' }).click()
  await expect(page).toHaveURL(/\/lattice$/)

  // Empty decisions read as empty, not as a failure.
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ proposals: [] }),
    }),
  )
  await page.getByLabel('Signed X-Agency-Grant header value').fill(GRANT)
  await page.getByRole('button', { name: 'Use grant' }).click()
  await expect(page.getByText('No open proposals.')).toBeVisible()
})

/* ------------------------------------------------------------------ */
/* Diagnostics: exceptions first, lazy reads, one-source retry         */
/* ------------------------------------------------------------------ */

test('diagnostics lead with exceptions, fetch a service only when opened, and retry one source alone', async ({
  page,
}) => {
  await signIn(page)

  // Hold the real snapshot, with exactly one section reporting itself
  // unavailable inside HTTP 200 - never invented rows.
  const overviewResponse = await page.request.get('/api/pilot/observe/overview', {
    headers: { Authorization: `Bearer ${OWNER_TOKEN}` },
  })
  expect(overviewResponse.ok()).toBeTruthy()
  const real = (await overviewResponse.json()) as {
    audit: Record<string, unknown>
    [key: string]: unknown
  }
  await page.route('**/api/pilot/observe/overview*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ...real, audit: { ...real.audit, available: false, reason: 'unavailable' } }),
    }),
  )

  const reads: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/pilot/observe/')) reads.push(url.pathname)
  })
  const count = (path: string) => reads.filter((read) => read === path).length

  await navigateViaSidebar(page, 'Observability', /\/observability$/)

  // Exceptions first: the unavailable snapshot source is named with its state.
  const exceptions = page.getByTestId('observe-exceptions')
  await expect(exceptions).toContainText('Audit (snapshot)')
  await expect(exceptions).toContainText('unavailable')

  // A page visit reads the one snapshot; no service detail is fetched.
  for (const endpoint of [
    '/api/pilot/observe/tasks',
    '/api/pilot/observe/audit',
    '/api/pilot/observe/memories',
    '/api/pilot/observe/owner',
    '/api/pilot/observe/runtime',
    '/api/pilot/observe/skills',
    '/api/pilot/observe/tools',
  ]) {
    expect(reads, `${endpoint} must stay unread until opened`).not.toContain(endpoint)
  }

  // Opening one service reads only that service.
  const tasksSection = page.getByTestId('observe-service-tasks')
  await tasksSection.locator('summary').click()
  await expect.poll(() => count('/api/pilot/observe/tasks')).toBeGreaterThan(0)
  expect(count('/api/pilot/observe/audit'), 'audit is still closed').toBe(0)

  // The audit read fails; tasks keeps its data and its state.
  await page.route(AUDIT, (route) =>
    route.fulfill({ status: 500, contentType: 'text/plain', body: 'audit exploded' }),
  )
  const auditSection = page.getByTestId('observe-service-audit')
  await auditSection.locator('summary').click()
  await expect(auditSection).toHaveAttribute('data-service-state', 'error')
  await expect(auditSection).toContainText('500: audit exploded')
  await expect(exceptions).toContainText('Audit endpoint')
  await expect(tasksSection).toHaveAttribute('data-service-state', 'ready')

  // Retry of the one source: audit is read again, tasks is not.
  await page.unroute(AUDIT)
  const auditBefore = count('/api/pilot/observe/audit')
  const tasksBefore = count('/api/pilot/observe/tasks')
  await page.getByRole('button', { name: 'Refresh audit endpoint' }).click()
  await expect.poll(() => count('/api/pilot/observe/audit')).toBeGreaterThan(auditBefore)
  expect(count('/api/pilot/observe/tasks'), 'retry never refetches another service').toBe(
    tasksBefore,
  )
  // The error clears; the real source then reports itself honestly (the echo
  // fixture has no audit log, so "unavailable" is its real answer).
  await expect(auditSection).not.toHaveAttribute('data-service-state', 'error')
  await expect(auditSection).not.toContainText('500: audit exploded')
})

/* ------------------------------------------------------------------ */
/* The composer keeps its draft across the three panels                */
/* ------------------------------------------------------------------ */

test('a Butler draft survives moving between decisions, evidence and diagnostics', async ({
  page,
}) => {
  const title = `E2E U11 draft ${uniqueId()}`
  await createThreadViaApi(page, title)
  await signIn(page)

  await page.getByTestId('butler-launcher').click()
  const window = page.getByTestId('butler-window')
  await window.getByTestId('butler-directory').getByText(title, { exact: true }).first().click()
  const draft = `draft kept across decision panels ${uniqueId()}`
  await window.getByTestId('butler-composer').fill(draft)
  // The mobile window is a modal sheet: minimize before navigating. On
  // desktop the same action only closes the non-modal dialog.
  await page.getByTestId('butler-minimize').click()

  await navigateViaSidebar(page, 'Lattice', /\/lattice$/)
  await expect(page.getByText('Owner read grant')).toBeVisible()
  await navigateViaSidebar(page, 'Evidence', /\/evidence$/)
  await expect(
    page.getByRole('main').getByRole('heading', { name: 'Evidence', exact: true }),
  ).toBeVisible()
  await navigateViaSidebar(page, 'Observability', /\/observability$/)
  await expect(page.getByTestId('observe-exceptions')).toBeVisible()

  await page.getByTestId('butler-launcher').click()
  const reopened = page.getByTestId('butler-window')
  const composer = reopened.getByTestId('butler-composer')
  await expect(composer, 'the draft is retained across panels').toHaveValue(draft)
  // Still usable: the draft can be extended after returning.
  await composer.fill(`${draft} and still editable`)
  await expect(composer).toHaveValue(`${draft} and still editable`)
})
