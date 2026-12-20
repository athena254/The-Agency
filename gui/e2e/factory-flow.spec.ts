/*
  Forge as the software factory (R07).

  Two layers, same file:
  - The station model (src/lib/forgeStations.ts) is exercised directly with
    seeded records: PASS never lights Review or Delivery, an approval never
    becomes a delivery, Not run / Unknown / Unavailable stay separate, stale
    and unbound checks are not passes, and a record from another job or
    attempt is rejected. No browser is involved.
  - The live journeys run against a dedicated server pair
    (playwright.config.ts factory-desktop/factory-mobile): two real jobs
    inspected out of order, a mid-fetch job switch, the request-only work
    order form with no implied dispatch/approval/release, and the 390 px
    vertical timeline with its always-available list view.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'
import {
  classifyCheck,
  currentStationId,
  forgeStations,
  parseStationId,
  type ForgeStationInput,
  type Station,
  type StationApproval,
  type StationAttempt,
  type StationCheckRow,
  type StationDelivery,
  type StationId,
  type StationJob,
} from '../src/lib/forgeStations.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

/* ------------------------------------------------------------------ */
/* Model fixtures                                                      */
/* ------------------------------------------------------------------ */

const JOB: StationJob = {
  job_id: 'job-aaaa',
  state: 'DISPATCHED',
  title: 'Factory job',
  scope: 'code',
  attempts: 1,
  worker: 'blacksmith-1',
  artifact_sha256: 'candidate-1',
  report_id: 'report-1',
  contract_sha256: 'contract-1',
  acceptance: ['one'],
  created_at: '2026-12-20T00:00:00Z',
  updated_at: '2026-12-20T00:01:00Z',
}

function check(name: string, result: string | null, over: Partial<StationCheckRow> = {}): StationCheckRow {
  return {
    name,
    result,
    candidate_sha: 'candidate-1',
    at: '2026-12-20T00:02:00Z',
    evidence_id: null,
    explicitly_not_run: false,
    ...over,
  }
}

function attemptRecord(over: Partial<StationAttempt> = {}): StationAttempt {
  return {
    job_id: JOB.job_id,
    attempt: 1,
    outcome: null,
    timeline: [],
    attempts: [
      {
        attempt: 1,
        at: '2026-12-20T00:01:00Z',
        actor: 'blacksmith-1',
        outcome: null,
        candidate_sha: 'candidate-1',
      },
    ],
    checks: [],
    candidate_sha: 'candidate-1',
    ...over,
  }
}

function approval(over: Partial<StationApproval> = {}): StationApproval {
  return {
    available: true,
    reason: null,
    scope: 'kind: forge_job · job_id: job-aaaa',
    actor: 'owner',
    result: 'approved',
    binding: 'candidate-1',
    at: '2026-12-20T00:03:00Z',
    evidence_id: 'evidence-approval',
    ...over,
  }
}

function delivery(over: Partial<StationDelivery> = {}): StationDelivery {
  return {
    available: true,
    reason: null,
    destination: 'main',
    result: 'PASS',
    receipt: 'receipt-1',
    scope: null,
    actor: 'owner',
    binding: 'candidate-1',
    at: '2026-12-20T00:04:00Z',
    evidence_id: 'evidence-delivery',
    ...over,
  }
}

/** An answered projection with no record: a known absence, not an outage. */
function emptyApproval(): StationApproval {
  return {
    available: true,
    reason: null,
    scope: null,
    actor: null,
    result: null,
    binding: null,
    at: null,
    evidence_id: null,
  }
}

function emptyDelivery(): StationDelivery {
  return {
    available: true,
    reason: null,
    destination: null,
    result: null,
    receipt: null,
    scope: null,
    actor: null,
    binding: null,
    at: null,
    evidence_id: null,
  }
}

function modelInput(over: Partial<ForgeStationInput> = {}): ForgeStationInput {
  return {
    job: JOB,
    jobState: 'available',
    selectedAttempt: 1,
    attemptCount: 1,
    attempt: { state: 'available', data: attemptRecord() },
    approval: { state: 'available', data: emptyApproval() },
    delivery: { state: 'available', data: emptyDelivery() },
    dispatch: { running: false, lastJobId: null },
    draft: false,
    ...over,
  }
}

function station(input: ForgeStationInput, id: StationId): Station {
  const found = forgeStations(input).find((entry) => entry.id === id)
  expect(found, `station ${id} must exist`).toBeTruthy()
  return found as Station
}

/* ------------------------------------------------------------------ */
/* Model: the six stations only claim what their records say           */
/* ------------------------------------------------------------------ */

test.describe('forge factory stations', () => {
  test('a PASSED job state never lights Review or Delivery', () => {
    const input = modelInput({
      job: { ...JOB, state: 'PASSED' },
      attempt: {
        state: 'available',
        data: attemptRecord({ checks: [check('tests', 'PASS', { evidence_id: 'evidence-1' })] }),
      },
    })
    const stations = forgeStations(input)
    const deliveryStation = station(input, 'delivery')
    const reviewStation = station(input, 'review')
    expect(deliveryStation.state).toBe('No receipt')
    expect(deliveryStation.tone).not.toBe('positive')
    expect(reviewStation.state).toBe('Unknown')
    expect(reviewStation.tone).not.toBe('positive')
    // Verification can be positive, but the current stage stays Verify.
    expect(station(input, 'verify').tone).toBe('positive')
    expect(currentStationId(input)).toBe('verify')
    expect(stations.filter((entry) => entry.current).map((entry) => entry.id)).toEqual(['verify'])
  })

  test('an approval alone never becomes a delivery; a receipt is the only thing that lights it', () => {
    const approved = modelInput({ approval: { state: 'available', data: approval() } })
    expect(station(approved, 'review').state).toBe('APPROVED')
    expect(station(approved, 'delivery').state).toBe('No receipt')
    expect(currentStationId(approved)).toBe('review')

    const delivered = modelInput({
      approval: { state: 'available', data: approval() },
      delivery: { state: 'available', data: delivery() },
    })
    expect(station(delivered, 'delivery').state).toBe('PASS')
    expect(station(delivered, 'delivery').tone).toBe('positive')
    expect(currentStationId(delivered)).toBe('delivery')

    const absent = modelInput({
      delivery: { state: 'available', data: delivery({ available: false, reason: 'delivery_service_absent' }) },
    })
    expect(station(absent, 'delivery').state).toBe('Unavailable')
    expect(station(absent, 'delivery').tone).toBe('muted')
    expect(station(absent, 'delivery').summary).toContain('delivery_service_absent')
  })

  test('Not run, Unknown and Unavailable stay separate, with stale and unbound checks never passing', () => {
    const checks: StationCheckRow[] = [
      check('inspection', 'PASS'),
      check('tests', 'FAIL'),
      check('review', 'NOT_RUN', { explicitly_not_run: true }),
      check('holdout', null),
      check('extra', 'NO_EVIDENCE_AVAILABLE', { candidate_sha: null }),
      check('stale', 'PASS', { candidate_sha: 'other-candidate' }),
      check('unbound', 'PASS', { candidate_sha: null }),
    ]
    const input = modelInput({ attempt: { state: 'available', data: attemptRecord({ checks }) } })
    const verify = station(input, 'verify')
    expect(verify.checks?.tally).toEqual({
      passed: 1,
      failed: 1,
      notRun: 1,
      unknown: 2,
      unavailable: 1,
      stale: 1,
    })
    expect(verify.state).toBe('Failed')
    for (const phrase of ['1 passed', '1 failed', '1 not run', '2 unknown', '1 unavailable', '1 stale']) {
      expect(verify.summary, phrase).toContain(phrase)
    }
    expect(classifyCheck(checks[2], 'candidate-1').category).toBe('not_run')
    expect(classifyCheck(checks[3], 'candidate-1').category).toBe('unknown')
    expect(classifyCheck(checks[4], 'candidate-1').category).toBe('unavailable')
    expect(classifyCheck(checks[5], 'candidate-1').category).toBe('stale')
    expect(classifyCheck(checks[6], 'candidate-1').category).toBe('unknown')
  })

  test('one passing check set is verification, not approval or delivery', () => {
    const input = modelInput({
      attempt: { state: 'available', data: attemptRecord({ checks: [check('tests', 'PASS')] }) },
    })
    const verify = station(input, 'verify')
    expect(verify.state).toBe('Passed')
    expect(verify.summary).toContain('not approval and not delivery')
    expect(station(input, 'review').state).toBe('Unknown')
    expect(station(input, 'delivery').state).toBe('No receipt')
  })

  test('a record for another job or attempt is rejected, never merged', () => {
    const foreignJob = station(
      modelInput({ attempt: { state: 'available', data: attemptRecord({ job_id: 'job-bbbb' }) } }),
      'build',
    )
    expect(foreignJob.state).toBe('Unavailable')
    expect(foreignJob.summary).toContain('different job')
    expect(foreignJob.facts.map((fact) => fact.value).join(' ')).not.toContain('candidate-1')

    const wrongAttempt = station(
      modelInput({
        selectedAttempt: 1,
        attempt: { state: 'available', data: attemptRecord({ attempt: 2 }) },
      }),
      'verify',
    )
    expect(wrongAttempt.state).toBe('Unavailable')
    expect(wrongAttempt.summary).toContain('attempt 2')
  })

  test('a second attempt is its own record and never inherits the first', () => {
    const second = attemptRecord({
      attempt: 2,
      candidate_sha: 'candidate-2',
      attempts: [
        {
          attempt: 2,
          at: '2026-12-20T00:05:00Z',
          actor: 'blacksmith-2',
          outcome: 'PASS',
          candidate_sha: 'candidate-2',
        },
      ],
    })
    const input = modelInput({ selectedAttempt: 2, attemptCount: 2, attempt: { state: 'available', data: second } })
    const build = station(input, 'build')
    expect(build.facts).toContainEqual({ label: 'Attempt', value: '2 of 2' })
    expect(build.facts).toContainEqual({ label: 'Candidate SHA', value: 'candidate-2' })
    expect(build.facts).toContainEqual({ label: 'Worker', value: 'blacksmith-2' })
    expect(build.facts.map((fact) => fact.value).join(' ')).not.toContain('candidate-1')
  })

  test('a missing worker or candidate is Unknown, never a guessed value', () => {
    const input = modelInput({
      job: { ...JOB, worker: null, artifact_sha256: null },
      attempt: {
        state: 'available',
        data: attemptRecord({
          candidate_sha: null,
          attempts: [
            {
              attempt: 1,
              at: null,
              actor: null,
              outcome: null,
              candidate_sha: null,
            },
          ],
        }),
      },
    })
    const build = station(input, 'build')
    expect(build.facts).toContainEqual({ label: 'Worker', value: 'Unknown' })
    expect(build.facts).toContainEqual({ label: 'Candidate SHA', value: 'Unknown' })
  })

  test('the dispatch receipt is queue-wide, never proof of the inspected row', () => {
    const other = station(
      modelInput({ dispatch: { running: false, lastJobId: 'job-bbbb' } }),
      'queue',
    )
    expect(other.facts.map((fact) => fact.value).join(' ')).toContain('different job (job-bbbb)')
    expect(other.state).toBe('In progress')

    const own = station(
      modelInput({ dispatch: { running: false, lastJobId: JOB.job_id } }),
      'queue',
    )
    expect(own.facts.map((fact) => fact.value).join(' ')).toContain('names this job')
  })

  test('a draft stays a draft and is never an accepted work order', () => {
    const draft = station(modelInput({ job: null, draft: true }), 'intake')
    expect(draft.state).toBe('Draft')
    expect(draft.summary).toContain('not submitted')
    expect(currentStationId(modelInput({ job: null, draft: true }))).toBeNull()

    const empty = station(modelInput({ job: null, draft: false }), 'intake')
    expect(empty.state).toBe('Unknown')
  })

  test('an unavailable source is a reason, not an empty zero', () => {
    const input = modelInput({
      attempt: { state: 'unavailable', data: null, reason: 'Forbidden (403)' },
      approval: { state: 'unavailable', data: null, reason: 'Timeout' },
    })
    expect(station(input, 'build').state).toBe('Unavailable')
    expect(station(input, 'build').summary).toContain('Forbidden (403)')
    expect(station(input, 'verify').state).toBe('Unavailable')
    expect(station(input, 'review').state).toBe('Unavailable')
    expect(station(input, 'review').summary).toContain('Timeout')
  })

  test('an invalid station parameter degrades to none, never to another station', () => {
    expect(parseStationId('verify')).toBe('verify')
    expect(parseStationId('ship')).toBeNull()
    expect(parseStationId('')).toBeNull()
    expect(parseStationId(null)).toBeNull()
  })
})

/* ------------------------------------------------------------------ */
/* Live journeys                                                       */
/* ------------------------------------------------------------------ */

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

async function signInToForge(page: Page): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page.getByRole('link', { name: 'Forge', exact: true }).click()
  await expect(page).toHaveURL(/\/forge/)
}

interface ForgeStatusRow {
  job_id: string
  title: string
  state: string
  attempts: number
}

interface DispatchStatus {
  running: boolean
  last: { ok: boolean; job_id: string | null; state: string | null; error: string | null } | null
}

async function statusRows(page: Page): Promise<ForgeStatusRow[]> {
  const response = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { status: { recent: ForgeStatusRow[] } }
  return body.status.recent
}

async function dispatchStatus(page: Page): Promise<DispatchStatus> {
  const response = await page.request.get('/api/pilot/forge/dispatch', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as DispatchStatus
}

async function createJob(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/forge/jobs', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: {
      request_id: `e2e-factory-${uniqueId()}`,
      title,
      task: 'Inspect the bounded echo fixture.',
      acceptance: ['factory'],
    },
  })
  expect([200, 202], await response.text()).toContain(response.status())
  const body = (await response.json()) as { job: { job_id: string } }
  return body.job.job_id
}

/** Dispatch until the queue-wide claim names this job (other fixtures may be ahead). */
async function claimJob(page: Page, jobId: string): Promise<void> {
  for (let round = 0; round < 10; round += 1) {
    await expect
      .poll(async () => (await dispatchStatus(page)).running, { timeout: 30_000 })
      .toBe(false)
    const before = (await dispatchStatus(page)).last?.job_id ?? null
    if (before === jobId) return
    const response = await page.request.post('/api/pilot/forge/dispatch', {
      headers: { ...authHeaders(), 'X-Prototype-CSRF': await csrfToken(page) },
      data: {},
    })
    expect(response.status(), await response.text()).toBe(202)
    await expect
      .poll(
        async () => {
          const status = await dispatchStatus(page)
          return status.running === false && (status.last?.job_id ?? null) !== before
        },
        { timeout: 60_000 },
      )
      .toBe(true)
  }
  expect((await dispatchStatus(page)).last?.job_id, 'the dispatcher never claimed the fixture job').toBe(jobId)
}

async function openJob(page: Page, jobId: string): Promise<void> {
  await page.getByLabel('Inspect job by ID').fill(jobId)
  await page.getByRole('button', { name: 'Inspect', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Selected Forge job' })).toBeVisible()
  await expect.poll(() => new URL(page.url()).searchParams.get('job')).toBe(jobId)
}

function stationButton(page: Page, id: StationId) {
  return page.locator(`[data-station="${id}"]`).first()
}

function stationDetail(page: Page) {
  return page.getByTestId('forge-station-detail')
}

test('two jobs inspected out of order keep their own records and deep links', async ({ page }) => {
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInToForge(page)
  const firstTitle = `E2E factory A ${uniqueId()}`
  const secondTitle = `E2E factory B ${uniqueId()}`
  const first = await createJob(page, firstTitle)
  const second = await createJob(page, secondTitle)
  expect(first).not.toBe(second)
  await claimJob(page, first)

  const rows = await statusRows(page)
  expect(rows.find((row) => row.job_id === first)?.state).toBe('DISPATCHED')
  expect(rows.find((row) => row.job_id === second)?.state).toBe('QUEUED')

  // Inspect the unclaimed job first: it must not borrow the claimed job's
  // attempt, worker or checks.
  await openJob(page, second)
  const selected = page.getByRole('region', { name: 'Selected Forge job' })
  await expect(selected).toContainText(second.slice(0, 12))
  await expect(selected).not.toContainText(first.slice(0, 12))
  await expect(stationButton(page, 'queue')).toHaveAttribute('data-state', 'Queued')
  await expect(stationButton(page, 'build')).toHaveAttribute('data-state', 'Not recorded')
  await expect(page.getByTestId('forge-factory')).not.toContainText(firstTitle)

  // Now the claimed job: its exact attempt is shown, and its checks are
  // explicitly Unavailable (the fixture records no external report) - never
  // a pass and never a release.
  await openJob(page, first)
  await expect(selected).toContainText(first.slice(0, 12))
  await expect(stationButton(page, 'queue')).toHaveAttribute('data-state', 'In progress')
  await expect(stationButton(page, 'build')).toHaveAttribute('data-state', 'Events recorded')
  await stationButton(page, 'verify').click()
  expect(new URL(page.url()).searchParams.get('station')).toBe('verify')
  await expect(stationDetail(page)).toContainText('Verify station')
  await expect(stationDetail(page)).toContainText('Unavailable 4')
  await expect(stationDetail(page)).toContainText('Passed 0')
  await expect(stationDetail(page)).not.toContainText('Passed 4')
  await expect(stationDetail(page)).toContainText('candidate')

  // Only one station can be the current recorded stage, and a section change
  // stays a qualifier of the same job.
  await expect(page.locator('[data-current="true"]')).toHaveCount(1)
  expect(new URL(page.url()).searchParams.get('job')).toBe(first)

  // Back/Forward restore the exact job and station selection.
  await openJob(page, second)
  await page.goBack()
  await expect.poll(() => new URL(page.url()).searchParams.get('job')).toBe(first)
  await expect(stationButton(page, 'verify')).toHaveAttribute('aria-pressed', 'true')
  await page.goForward()
  await expect.poll(() => new URL(page.url()).searchParams.get('job')).toBe(second)
})

test('switching jobs mid-fetch never paints the previous job under the new one', async ({ page }) => {
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInToForge(page)
  const slowTitle = `E2E factory slow ${uniqueId()}`
  const fastTitle = `E2E factory fast ${uniqueId()}`
  const slow = await createJob(page, slowTitle)
  const fast = await createJob(page, fastTitle)

  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const matchesSlow = (url: URL) => url.pathname === `/api/pilot/forge/jobs/${slow}`
  await page.route(matchesSlow, async (route) => {
    await gate
    await route.continue()
  })
  const slowResponse = page.waitForResponse((response) => matchesSlow(new URL(response.url())))

  await openJob(page, slow)
  await expect(stationButton(page, 'queue')).toHaveAttribute('data-state', 'Loading')
  await openJob(page, fast)
  await expect(stationButton(page, 'queue')).toHaveAttribute('data-state', 'Queued')
  const selected = page.getByRole('region', { name: 'Selected Forge job' })
  await expect(selected).toContainText(fast.slice(0, 12))

  release()
  await slowResponse
  // The late response belongs to the other query key and must not repaint.
  await page.waitForTimeout(250)
  await expect(selected).toContainText(fast.slice(0, 12))
  await expect(selected).not.toContainText(slow.slice(0, 12))
  await expect(page.getByTestId('forge-factory')).not.toContainText(slowTitle)
  await page.unroute(matchesSlow)
})

test('the work order form opens on request and submitting implies no dispatch, approval or release', async ({ page }) => {
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  await signInToForge(page)

  const writes: string[] = []
  page.on('request', (request) => {
    if (!['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())) return
    writes.push(`${request.method()} ${new URL(request.url()).pathname}`)
  })

  await expect(page.getByRole('region', { name: 'New work order' })).toHaveCount(0)
  // The label changes to "Close work order" when open, so select by the
  // stable test id and assert the expanded state.
  const toggle = page.locator('[data-testid="forge-work-order"]')
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  const intake = page.getByRole('region', { name: 'New work order' })
  await expect(intake).toBeVisible()

  const title = `E2E factory submit ${uniqueId()}`
  await intake.getByLabel('Title', { exact: true }).fill(title)
  await intake.getByLabel('Task', { exact: true }).fill('Inspect the bounded echo fixture.')
  await intake.getByLabel(/^Acceptance criteria \(one per line\)/).fill('factory')
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/pilot/forge/jobs') && response.request().method() === 'POST',
  )
  await intake.getByRole('button', { name: 'Submit work order' }).click()
  const createdResponse = await created
  expect([200, 202]).toContain(createdResponse.status())
  const jobId = ((await createdResponse.json()) as { job: { job_id: string } }).job.job_id
  // A submitted request closes the form; no submitted draft stays behind.
  await expect(page.getByRole('region', { name: 'New work order' })).toHaveCount(0)

  await openJob(page, jobId)
  await expect(stationButton(page, 'intake')).toHaveAttribute('data-state', 'Accepted')
  await expect(stationButton(page, 'delivery')).toHaveAttribute('data-state', 'Unavailable')
  await expect(page.getByTestId('forge-factory')).not.toContainText(/released|shipped/i)
  await stationButton(page, 'verify').click()
  await expect(stationDetail(page)).toContainText('Verify station')
  await page.getByRole('button', { name: 'Refresh Forge status' }).click()

  const implied = writes.filter((write) =>
    /\/forge\/(dispatch|approval|delivery)|ship|merge|release/.test(write),
  )
  expect(implied, 'inspecting, refreshing and submitting never imply another action').toEqual([])
  // "Delivery" is a station name, not an action: a one-shot count keeps the
  // check deterministic and names any real offending control.
  const forbiddenButtons = await page
    .locator('#main-content')
    .getByRole('button', { name: /^(approve|reject|ship|merge|release)\b/i })
    .allInnerTexts()
  expect(forbiddenButtons, 'no approval or release action is exposed').toEqual([])
})

test('the station line is vertical at 390 px, horizontal on desktop, and the list view is always available', async ({ page }) => {
  test.setTimeout(120_000)
  await signInToForge(page)
  const job = await createJob(page, `E2E factory layout ${uniqueId()}`)
  await openJob(page, job)

  await page.setViewportSize({ width: 390, height: 844 })
  const box = async (id: StationId) => {
    const found = await stationButton(page, id).boundingBox()
    expect(found, `${id} must be visible`).not.toBeNull()
    return found as { x: number; y: number; width: number; height: number }
  }
  const intake = await box('intake')
  const build = await box('build')
  expect(Math.abs(intake.x - build.x), '390 px: one vertical column').toBeLessThan(4)
  expect(build.y, '390 px: ordered downward').toBeGreaterThan(intake.y)

  await page.getByRole('button', { name: 'List', exact: true }).click()
  const list = page.getByTestId('forge-stations-list')
  await expect(list).toBeVisible()
  for (const label of ['Intake', 'Queue', 'Build', 'Verify', 'Review', 'Delivery']) {
    await expect(list).toContainText(label)
  }
  await list.locator('[data-station="review"]').click()
  expect(new URL(page.url()).searchParams.get('station')).toBe('review')
  await expect(stationDetail(page)).toContainText('Review station')
  await page.getByRole('button', { name: 'Timeline', exact: true }).click()
  await expect(stationButton(page, 'review')).toHaveAttribute('aria-pressed', 'true')

  await page.setViewportSize({ width: 1440, height: 900 })
  const wideIntake = await box('intake')
  const wideBuild = await box('build')
  expect(wideBuild.x, '1440 px: stations progress to the right').toBeGreaterThan(wideIntake.x)
  expect(Math.abs(wideBuild.y - wideIntake.y), '1440 px: one row').toBeLessThan(40)
})
