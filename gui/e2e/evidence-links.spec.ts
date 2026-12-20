/*
  Evidence as traceable proof (R13).

  Two things are verified separately and never merged:
  - Findings from the local evidence store, with source, verification kind and
    the legacy heuristic risk labels (indicative only, never authority).
  - Exact Forge build receipts, opened by `?job=…&evidence=…`, with provenance,
    candidate, checks, freshness and a return link.

  The receipt journey runs against the real echo-provider app: a real work
  order is submitted and claimed, then its real evidence IDs are opened and
  compared with the Forge attempt record after a reload. The finding states
  that cannot be seeded through the API (offline source, limited window,
  known finding projection) are exercised by holding or replacing the
  observe response, never by inventing server data in the app.

  Runs on the desktop and mobile projects.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const SEED_TITLE_PREFIX = 'E2E evidence seed '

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
  await expectTokenAccepted(page)
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

/** Re-enter the in-memory bearer from wherever the page currently is. */
async function unlockCurrent(page: Page): Promise<void> {
  const inspectorUnlock = page
    .getByTestId('workspace-inspector')
    .getByRole('button', { name: 'Unlock in Settings' })
  if (await inspectorUnlock.isVisible()) await inspectorUnlock.click()
  else await page.getByRole('link', { name: 'Unlock in Settings' }).first().click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
}

/** Load a deep link (a reload drops the bearer) and unlock it in place. */
async function unlockHere(page: Page, route: string): Promise<void> {
  await gotoMC(page, route)
  await unlockCurrent(page)
  await expect.poll(() => page.url()).toContain(route)
}

/* ------------------------------------------------------------------ */
/* Findings (observe evidence)                                         */
/* ------------------------------------------------------------------ */

interface FindingPayload {
  id: string
  target: string
  verification_status: string
  severity: string | null
  risk_category: string
  risk_exposure: number
  timestamp: string | null
  provenance_source: string | null
  strongest_level: string | null
}

interface EvidencePayload {
  available: boolean
  reason: string | null
  findings: FindingPayload[]
  total: number
  limit: number
  by_verification_status: Record<string, number>
  by_severity: Record<string, number>
  by_risk_category: Record<string, number>
  by_strongest_level: Record<string, number>
  assessed: number
  unassessed: number
  max_score: number | null
}

async function observeEvidence(page: Page): Promise<EvidencePayload> {
  const response = await page.request.get('/api/pilot/observe/evidence', {
    headers: authHeaders(),
  })
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as EvidencePayload
}

const OBSERVE_EVIDENCE = '**/api/pilot/observe/evidence*'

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

function heldEvidence(page: Page, payload: Record<string, unknown>) {
  return page.route(OBSERVE_EVIDENCE, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) }),
  )
}

test('findings show source, verification and indicative risk; empty, limited and unavailable read differently', async ({
  page,
}) => {
  await signIn(page)
  await navigateViaSidebar(page, 'Evidence', /\/evidence$/)
  const source = page.getByTestId('evidence-findings')

  // The real source first: the page must agree with the authorized response.
  const real = await observeEvidence(page)
  if (!real.available) {
    await expect(source.getByText('Evidence source unavailable')).toBeVisible()
  } else if (real.findings.length === 0) {
    await expect(source.getByText('No findings recorded')).toBeVisible()
    await expect(source.getByText('Evidence source unavailable')).toHaveCount(0)
  } else {
    await expect(source.getByTestId('evidence-findings-list').locator('li')).toHaveCount(
      real.findings.length,
    )
  }

  // Unavailable: the source did not answer. Never an empty success.
  await page.route(OBSERVE_EVIDENCE, (route) => route.abort('failed'))
  await source.getByRole('button', { name: 'Refresh findings' }).click()
  await expect(source.getByText('Evidence source unavailable')).toBeVisible({ timeout: 20_000 })
  await expect(source.getByText('No findings recorded')).toHaveCount(0)
  await page.unroute(OBSERVE_EVIDENCE)

  // Known finding + limited window: three rows, newest first, limit 2.
  const newest = finding({
    id: 'finding-newest',
    target: 'newest target',
    timestamp: '2026-12-20T12:00:00+00:00',
    verification_status: 'verified',
    severity: 'critical',
    risk_category: 'CRITICAL',
    risk_exposure: 0.91,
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
  await heldEvidence(page, riskView([newest, oldest, middle], { limit: 2 }))
  await source.getByRole('button', { name: 'Retry' }).click()
  const rows = source.getByTestId('evidence-findings-list').locator('li')
  await expect(rows).toHaveCount(3)
  await expect(rows.nth(0)).toContainText('newest target')
  await expect(rows.nth(1)).toContainText('middle target')
  await expect(rows.nth(2)).toContainText('oldest target')
  await expect(rows.nth(0)).toContainText('source: agency')
  await expect(rows.nth(0)).toContainText('verification · verified')
  await expect(rows.nth(0)).toContainText('risk · CRITICAL')
  await expect(rows.nth(0)).toContainText('exposure 0.91 · indicative only')
  await expect(source.getByTestId('evidence-window')).toContainText('Limited window')
  await page.unroute(OBSERVE_EVIDENCE)

  // One finding below the limit is not a limited window.
  await heldEvidence(page, riskView([newest]))
  await source.getByRole('button', { name: 'Refresh findings' }).click()
  await expect(rows).toHaveCount(1)
  await expect(source.getByTestId('evidence-window')).not.toContainText('Limited window')
  await page.unroute(OBSERVE_EVIDENCE)

  // Successful empty: its own words, never the unavailable claim.
  await heldEvidence(page, riskView([]))
  await source.getByRole('button', { name: 'Refresh findings' }).click()
  await expect(source.getByText('No findings recorded')).toBeVisible()
  await expect(source.getByText('Evidence source unavailable')).toHaveCount(0)
  await page.unroute(OBSERVE_EVIDENCE)
})

/* ------------------------------------------------------------------ */
/* Forge build receipts                                                */
/* ------------------------------------------------------------------ */

interface ForgeStatusRow {
  job_id: string
  title: string
  state: string
  attempts: number
  lease_gen: number
}

interface BundleCheck {
  kind: string
  result: string
  sha256: string | null
  evidence_id: string | null
}

interface AttemptBundle {
  job_id: string | null
  attempt: number | null
  candidate_sha: string | null
  checks: BundleCheck[]
}

interface EvidenceApi {
  evidence: {
    job_id: string
    kind: string
    report_id: string
    created_at: string | null
    gate?: string
    candidate_sha?: string | null
    checks?: Record<string, string>
    missing_evidence?: string[]
    caveats?: string[]
  }
  result_ref: string
  link: string
}

async function forgeStatusRows(page: Page): Promise<ForgeStatusRow[]> {
  const response = await page.request.get('/api/pilot/forge/status', {
    headers: authHeaders(),
  })
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { status: { recent: ForgeStatusRow[] } }).status.recent
}

async function attemptBundle(page: Page, jobId: string, attempt: number): Promise<AttemptBundle> {
  const response = await page.request.get(
    `/api/pilot/forge/jobs/${encodeURIComponent(jobId)}/attempts/${attempt}`,
    { headers: authHeaders() },
  )
  expect(response.ok(), `attempt bundle must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as AttemptBundle
}

async function tryEvidenceRecord(
  page: Page,
  jobId: string,
  evidenceId: string,
): Promise<EvidenceApi | null> {
  const response = await page.request.get(
    `/api/pilot/forge/evidence/${encodeURIComponent(evidenceId)}?job_id=${encodeURIComponent(jobId)}`,
    { headers: authHeaders() },
  )
  if (response.status() === 404) return null
  expect(response.ok(), `evidence read must be real: ${response.status()}`).toBeTruthy()
  return (await response.json()) as EvidenceApi
}

/** Submit one work order through the pilot API and return its durable job ID. */
async function submitForgeJob(page: Page, title: string): Promise<string> {
  const created = await page.request.post('/api/pilot/forge/jobs', {
    headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) },
    data: {
      request_id: uniqueId(),
      title,
      task: 'Inspect the bounded echo fixture.',
      acceptance: ['evidence'],
    },
  })
  expect([200, 201, 202]).toContain(created.status())
  await expect
    .poll(
      async () => (await forgeStatusRows(page)).find((row) => row.title === title)?.job_id ?? '',
      { timeout: 20_000 },
    )
    .toMatch(/^[0-9a-f-]{16,}$/)
  return (await forgeStatusRows(page)).find((row) => row.title === title)!.job_id
}

/** Let the real dispatcher claim the job, then return its recorded attempt count. */
async function dispatchUntilAttempt(page: Page, jobId: string): Promise<number> {
  const headers = { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) }
  const waitIdle = async () => {
    await expect
      .poll(
        async () => {
          const response = await page.request.get('/api/pilot/forge/dispatch', {
            headers: authHeaders(),
          })
          expect(response.ok()).toBeTruthy()
          return ((await response.json()) as { running: boolean }).running
        },
        { timeout: 90_000 },
      )
      .toBe(false)
  }
  await waitIdle()
  for (let round = 0; round < 6; round += 1) {
    const row = (await forgeStatusRows(page)).find((entry) => entry.job_id === jobId)
    if (row && row.attempts >= 1) return row.attempts
    const dispatch = await page.request.post('/api/pilot/forge/dispatch', {
      headers,
      data: {},
    })
    expect(dispatch.status(), await dispatch.text()).toBe(202)
    await waitIdle()
  }
  throw new Error(`the real dispatcher never claimed ${jobId}`)
}

test('two exact receipts stay exact after reload, match Forge, and never fall back to another record', async ({
  page,
}) => {
  test.setTimeout(360_000)
  await signIn(page)
  const jobA = await submitForgeJob(page, `${SEED_TITLE_PREFIX}A ${uniqueId()}`)
  const jobB = await submitForgeJob(page, `${SEED_TITLE_PREFIX}B ${uniqueId()}`)
  await dispatchUntilAttempt(page, jobA)
  await dispatchUntilAttempt(page, jobB)

  // Real records through the production stores (the e2e app seeds them, like
  // the repository map): a pipeline receipt with not-run checks, an inspection
  // receipt bound to a candidate, and an agent-run receipt.
  const seeded = await page.request.post('/api/e2e/seed-forge-evidence', {
    headers: authHeaders(),
    data: { job_id: jobA },
  })
  expect(seeded.ok(), `evidence seed must be real: ${seeded.status()} ${await seeded.text()}`).toBeTruthy()
  const seed = (await seeded.json()) as {
    pipeline_evidence_id: string
    check_evidence_id: string
    agent_run_evidence_id: string
    candidate_sha: string
  }
  const ids = [seed.pipeline_evidence_id, seed.check_evidence_id, seed.agent_run_evidence_id]
  const records: { id: string; record: EvidenceApi }[] = []
  for (const id of ids) {
    const record = await tryEvidenceRecord(page, jobA, id)
    if (record) records.push({ id, record })
  }
  expect(records.length, `seeded receipts must be readable: ${ids.join(', ')}`).toBeGreaterThanOrEqual(2)
  const first = records[0]
  const second = records.find((entry) => entry.record.evidence.kind !== first.record.evidence.kind) ?? records[1]
  const checkReceipt = records.find((entry) => entry.id === seed.check_evidence_id) ?? records[1]

  const panel = () => page.getByTestId('forge-evidence')
  const openReceipt = async (jobId: string, evidenceId: string) => {
    await unlockHere(page, `/evidence?job=${jobId}&evidence=${evidenceId}`)
    await expect(panel()).toBeVisible()
    return panel()
  }

  await test.step('the first receipt renders exactly its own record', async () => {
    const view = await openReceipt(jobA, first.id)
    await expect(view).toContainText(first.record.evidence.report_id)
    await expect(view).toContainText(first.record.evidence.kind)
    await expect(view).toContainText(`Job ${jobA.slice(0, 12)}`)
    await expect(view).toContainText('Return to Forge job')
    await expect(view).toContainText('Provenance')
    await expect(view).toContainText('Freshness')
  })

  await test.step('a second receipt replaces the first: no unrelated fallback', async () => {
    const view = await openReceipt(jobA, second.id)
    await expect(view).toContainText(second.record.evidence.report_id)
    await expect(view).toContainText(second.record.evidence.kind)
    if (first.record.evidence.kind !== second.record.evidence.kind) {
      expect(await view.innerText()).not.toContain(first.record.evidence.report_id)
    }
  })

  await test.step('after reload the same evidence and candidate come back, matching Forge', async () => {
    await openReceipt(jobA, checkReceipt.id)
    await page.reload()
    await unlockCurrent(page)
    await expect.poll(() => page.url()).toContain(checkReceipt.id)
    const view = panel()
    await expect(view).toContainText(checkReceipt.record.evidence.report_id)
    const afterReload = await attemptBundle(page, jobA, 1)
    const expectedCandidate =
      checkReceipt.record.evidence.candidate_sha ?? afterReload.candidate_sha
    expect(expectedCandidate, 'the Forge attempt must report the candidate').toBeTruthy()
    await expect(view).toContainText(expectedCandidate!)
  })

  await test.step('the return link lands on the owning Forge job', async () => {
    await panel().getByRole('link', { name: 'Return to Forge job' }).click()
    await expect(page).toHaveURL(new RegExp(`/forge\\?job=${jobA}`))
    await expect(page.getByRole('region', { name: 'Selected Forge job' })).toContainText(
      jobA.slice(0, 12),
    )
  })

  await test.step('wrong job: the same evidence ID under another job opens nothing', async () => {
    const view = await openReceipt(jobB, checkReceipt.id)
    await expect(view).toContainText('Forge evidence not found')
    await expect(view).toContainText(jobB)
    await expect(page.getByTestId('forge-evidence-checks')).toHaveCount(0)
    if (checkReceipt.record.evidence.candidate_sha) {
      expect(await view.innerText()).not.toContain(checkReceipt.record.evidence.candidate_sha)
    }
  })

  await test.step('unknown ID: an honest not-found, not another record', async () => {
    const view = await openReceipt(jobA, 'missing-evidence-0001')
    await expect(view).toContainText('Forge evidence not found')
    await expect(view).toContainText('missing-evidence-0001')
    await expect(page.getByTestId('forge-evidence-checks')).toHaveCount(0)
  })

  await test.step('revoked access keeps the last read visible but marked', async () => {
    await openReceipt(jobA, checkReceipt.id)
    await page.route('**/api/pilot/forge/evidence/**', (route) =>
      route.fulfill({
        status: 403,
        contentType: 'application/json',
        body: JSON.stringify({ error: 'forbidden' }),
      }),
    )
    try {
      await panel().getByRole('button', { name: 'Recheck receipt' }).click()
      const revoked = panel()
      await expect(revoked.getByText(/Access revoked/).first()).toBeVisible()
      await expect(revoked).toContainText(checkReceipt.record.evidence.report_id)
      await expect(revoked).toContainText(checkReceipt.record.evidence.kind)
      await expect(revoked).toContainText('last authorized read')
    } finally {
      await page.unroute('**/api/pilot/forge/evidence/**')
    }
  })

  await test.step('a pipeline receipt shows every not-run check as not run', async () => {
    const pipeline = records.find((entry) => entry.record.evidence.kind === 'pipeline') ?? records[0]
    const states = pipeline.record.evidence.checks ?? {}
    const missing = pipeline.record.evidence.missing_evidence ?? []
    test.skip(missing.length === 0, 'the seeded pipeline reports no missing evidence')
    const view = await openReceipt(jobA, pipeline.id)
    const checks = view.getByTestId('forge-evidence-checks')
    await expect(checks).toBeVisible()
    for (const name of missing) {
      const row = checks.getByRole('row').filter({ has: page.getByRole('cell', { name, exact: true }) })
      if ((states[name] ?? 'not_run') === 'not_run') {
        await expect(row, `check ${name} must not read as a pass`).toContainText('Not run')
      } else {
        await expect(row, `check ${name} keeps its real state`).toContainText(states[name], {
          ignoreCase: true,
        })
      }
    }
  })
})

/* ------------------------------------------------------------------ */
/* Incomplete links                                                    */
/* ------------------------------------------------------------------ */

test('an evidence link missing half of its IDs is incomplete and fires no receipt read', async ({
  page,
}) => {
  const reads: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/pilot/forge/evidence/')) reads.push(request.url())
  })
  await signIn(page)

  await unlockHere(page, '/evidence?evidence=lonely-evidence-0001')
  const panel = page.getByTestId('forge-evidence')
  await expect(panel).toContainText('Incomplete evidence link')
  await expect(panel).toContainText('Job ID missing')
  await expect(panel).toContainText('lonely-evidence-0001')

  await unlockHere(page, '/evidence?job=lonely-job-0001')
  await expect(panel).toContainText('Incomplete evidence link')
  await expect(panel).toContainText('Evidence ID missing')
  await expect(panel).toContainText('lonely-job-0001')

  expect(reads, 'an incomplete link must never read a receipt').toEqual([])
})
