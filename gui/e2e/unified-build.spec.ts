/*
  Build, review and delivery (U09).

  Cross-surface acceptance for the Build area (Forge, Coding, IDE). Each
  journey asserts one product rule from the plan, never a fabricated state:

  - a record opens by its stable ID, and a link for another surface is
    explained instead of being mapped to a different record;
  - a Forge gate PASS is verification only: not-run checks stay not run,
    approval and delivery stay separate unavailable records, and no release
    badge or shipping action exists;
  - an unrelated job never borrows another job's evidence;
  - replaying one request ID creates one durable job, not a second build;
  - a disabled executor offers a real next action and the IDE offers no
    terminal input.

  Runs in the desktop and mobile projects against the real echo-provider app.
  The fixture claims jobs through the real queue but runs no coding model, so
  it can never prove a real release: the delivery projection is absent there
  and is asserted as unavailable, not simulated.
*/

import { expect, test, type Page } from '@playwright/test'
import { expectTokenAccepted, gotoMC } from './helpers.js'

const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'

function uniqueId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

function authHeaders(): Record<string, string> {
  return { Authorization: `Bearer ${OWNER_TOKEN}` }
}

async function csrfToken(page: Page): Promise<string> {
  const response = await page.request.get('/api/session')
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as { csrf_token: string }).csrf_token
}

/** Open `path` while locked, then unlock from Settings and return to it. */
async function unlockOn(page: Page, path: string, expectedUrl: RegExp): Promise<void> {
  await gotoMC(page, path)
  const openNav = page.getByRole('button', { name: 'Open navigation' })
  if (await openNav.isVisible()) await openNav.click()
  await page
    .getByRole('navigation', { name: 'Primary' })
    .getByRole('link', { name: 'Settings', exact: true })
    .click()
  await expect(page).toHaveURL(/\/settings$/)
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  await expect(page).toHaveURL(expectedUrl)
}

async function createJob(page: Page, title: string): Promise<string> {
  const response = await page.request.post('/api/pilot/forge/jobs', {
    headers: {
      ...authHeaders(),
      'X-Prototype-CSRF': await csrfToken(page),
      'Content-Type': 'application/json',
    },
    data: {
      request_id: `e2e-build-${uniqueId()}`,
      title,
      task: 'Inspect the bounded echo fixture.',
      acceptance: ['build'],
    },
  })
  expect([200, 202], await response.text()).toContain(response.status())
  return ((await response.json()) as { job: { job_id: string } }).job.job_id
}

interface DispatchStatus {
  running: boolean
  last: { ok: boolean; job_id: string | null; state: string | null; error: string | null } | null
}

async function dispatchStatus(page: Page): Promise<DispatchStatus> {
  const response = await page.request.get('/api/pilot/forge/dispatch', { headers: authHeaders() })
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as DispatchStatus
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
  expect(
    (await dispatchStatus(page)).last?.job_id,
    'the dispatcher never claimed the fixture job',
  ).toBe(jobId)
}

interface SeededEvidence {
  job_id: string
  check_evidence_id: string
  agent_run_evidence_id: string
  candidate_sha: string
}

/** Publish real Forge receipts over a claimed job (test-only seed endpoint). */
async function seedEvidence(page: Page, jobId: string): Promise<SeededEvidence> {
  const response = await page.request.post('/api/e2e/seed-forge-evidence', {
    headers: { ...authHeaders(), 'Content-Type': 'application/json' },
    data: { job_id: jobId },
  })
  expect(response.ok(), await response.text()).toBeTruthy()
  return (await response.json()) as SeededEvidence
}

async function openJob(page: Page, jobId: string): Promise<void> {
  await page.getByLabel('Inspect job by ID').fill(jobId)
  await page.getByRole('button', { name: 'Inspect', exact: true }).click()
  await expect.poll(() => new URL(page.url()).searchParams.get('job')).toBe(jobId)
}

function selectedJob(page: Page) {
  return page.getByRole('region', { name: 'Selected Forge job' })
}

function stationButton(page: Page, id: string) {
  return page.locator(`[data-station="${id}"]`).first()
}

function stationDetail(page: Page) {
  return page.getByTestId('forge-station-detail')
}

/* ------------------------------------------------------------------ */
/* Stable IDs and honest link explanations                             */
/* ------------------------------------------------------------------ */

test('a Forge record opens by its stable ID and a link for another surface is explained', async ({
  page,
}) => {
  test.setTimeout(120_000)

  // Locked: a parameter owned by another surface is named there, never
  // remapped to a Forge job.
  await gotoMC(page, '/forge?task=legacy-task-0001')
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'task links open on Tasks, not Forge',
  )

  // Locked: an ID that cannot be a record is explained instead of truncated
  // into a different one.
  await gotoMC(page, `/forge?job=${'x'.repeat(201)}`)
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'does not name a valid record',
  )

  const title = `E2E build record ${uniqueId()}`
  const job = await createJob(page, title)
  await unlockOn(page, `/forge?job=${job}`, new RegExp(`/forge\\?job=${job}$`))
  const selected = selectedJob(page)
  await expect(selected).toContainText(job.slice(0, 12))
  await expect(selected).toContainText(/State:/)

  // A well-formed but unknown ID is unavailable on its own; it never
  // silently selects the known job.
  await openJob(page, `missing-${uniqueId()}`)
  await expect(selected).toContainText('Job unavailable')
  await expect(selected).toContainText('404')
  await expect(selected).not.toContainText(job.slice(0, 12))

  // Back restores the exact record by ID.
  await page.goBack()
  await expect.poll(() => new URL(page.url()).searchParams.get('job')).toBe(job)
  await expect(selected).toContainText(job.slice(0, 12))
})

/* ------------------------------------------------------------------ */
/* PASS is verification, never approval or release                     */
/* ------------------------------------------------------------------ */

test('a gate PASS never becomes a release, and an unrelated job never borrows its evidence', async ({
  page,
}) => {
  test.setTimeout(180_000)
  await unlockOn(page, '/forge', /\/forge$/)

  // The work order form opens on request. A request ID is generated for the
  // owner, and acceptance criteria and test paths are visible before submit.
  const toggle = page.locator('[data-testid="forge-work-order"]')
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.click()
  const intake = page.getByRole('region', { name: 'New work order' })
  await expect(intake).toBeVisible()
  await expect(intake.getByLabel('Request ID')).toHaveValue(
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
  )
  await expect(intake.getByLabel(/^Acceptance criteria/)).toBeVisible()
  await expect(intake.getByLabel('Test paths (one per line)')).toBeVisible()
  await expect(intake.getByRole('button', { name: 'Submit work order' })).toBeDisabled()
  await toggle.click()
  await expect(intake).toHaveCount(0)

  const aTitle = `E2E build A ${uniqueId()}`
  const bTitle = `E2E build B ${uniqueId()}`
  const a = await createJob(page, aTitle)
  const b = await createJob(page, bTitle)
  await claimJob(page, a)
  const seeded = await seedEvidence(page, a)

  // No write happens while inspecting or reviewing.
  const writes: string[] = []
  page.on('request', (request) => {
    if (!['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())) return
    writes.push(`${request.method()} ${new URL(request.url()).pathname}`)
  })

  // A denied approval read is a denial with its status, never dash rows.
  const approvalPath = `/api/pilot/forge/jobs/${b}/approval`
  const matchesApproval = (url: URL) => url.pathname === approvalPath
  await page.route(matchesApproval, (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'forbidden' }),
    }),
  )
  await openJob(page, b)
  const selected = selectedJob(page)
  await expect(selected).toContainText(b.slice(0, 12))
  await expect(selected).not.toContainText(aTitle)
  await expect(selected).not.toContainText(seeded.candidate_sha.slice(0, 12))
  await stationButton(page, 'verify').click()
  expect(await stationButton(page, 'verify').getAttribute('data-state')).not.toBe('Passed')
  await expect(stationDetail(page)).not.toContainText(seeded.candidate_sha.slice(0, 12))
  await selected.getByRole('tab', { name: 'Approval & delivery' }).click()
  await expect(page.getByTestId('forge-approval')).toContainText('403')
  await expect(page.getByTestId('forge-approval')).toContainText(
    'Not authorized for this resource',
  )
  await expect(page.getByTestId('forge-approval')).not.toContainText('Scope')
  await page.unroute(matchesApproval)

  // The claimed job A carries real inspection evidence; tests, review and
  // holdout were never run, so Verify is "Not run" - never "Passed".
  await openJob(page, a)
  await expect(selected).toContainText(a.slice(0, 12))
  await stationButton(page, 'verify').click()
  await expect(stationButton(page, 'verify')).toHaveAttribute('data-state', 'Not run')
  await expect(stationDetail(page)).toContainText('Passed 1')
  await expect(stationDetail(page)).toContainText('Not run 3')
  await expect(stationDetail(page)).not.toContainText('Passed 4')
  await expect(stationDetail(page)).toContainText(seeded.candidate_sha.slice(0, 12))
  const evidenceLink = stationDetail(page).getByRole('link', { name: /^Evidence / }).first()
  await expect(evidenceLink).toHaveAttribute(
    'href',
    `/mission-control/evidence?evidence=${seeded.check_evidence_id}&job=${a}`,
  )

  // Review and delivery are separate records, both unavailable here.
  await expect(stationButton(page, 'review')).toHaveAttribute('data-state', 'Unavailable')
  await expect(stationButton(page, 'delivery')).toHaveAttribute('data-state', 'Unavailable')
  await selected.getByRole('tab', { name: 'Approval & delivery' }).click()
  await expect(page.getByTestId('forge-approval')).toContainText('approval_service_absent')
  await expect(page.getByTestId('forge-delivery')).toContainText('delivery_service_absent')
  await expect(page.getByTestId('forge-delivery')).toContainText('Nothing is shipped by this UI')

  // No release badge and no shipping action exists, even with a PASS check.
  const badges = await page.locator('#main-content .mc-badge').allInnerTexts()
  expect(
    badges.filter((text) => /^(released|shipped|delivered)$/i.test(text.trim())),
    'a PASS check produces no release badge',
  ).toEqual([])
  const forbidden = await page
    .locator('#main-content')
    .getByRole('button', { name: /^(approve|ship|merge|release|deploy|terminal)\b/i })
    .allInnerTexts()
  expect(forbidden, 'no approval, release or terminal action is exposed').toEqual([])

  // Dispatch is queue-wide: it never promises to execute the inspected row.
  const dispatch = page.locator('[data-testid="forge-dispatch"]')
  await expect(dispatch).toContainText(/queue-wide/i)
  await dispatch.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('The receipt names the job actually claimed')
  await expect(dialog).toContainText('No ship, merge or release is performed')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toHaveCount(0)

  expect(writes, 'inspecting, reviewing and opening the dispatch dialog never write').toEqual([])
})

/* ------------------------------------------------------------------ */
/* Replay                                                              */
/* ------------------------------------------------------------------ */

test('replaying one request ID creates one durable job, never a second build', async ({ page }) => {
  const title = `E2E build replay ${uniqueId()}`
  const payload = {
    request_id: `e2e-build-${uniqueId()}`,
    title,
    task: 'Inspect the bounded echo fixture.',
    acceptance: ['replay'],
  }
  const csrf = await csrfToken(page)
  const post = () =>
    page.request.post('/api/pilot/forge/jobs', {
      headers: {
        ...authHeaders(),
        'X-Prototype-CSRF': csrf,
        'Content-Type': 'application/json',
      },
      data: payload,
    })

  const first = await post()
  expect(first.status(), await first.text()).toBe(202)
  const firstBody = (await first.json()) as { job: { job_id: string }; replayed: boolean }
  expect(firstBody.replayed).toBe(false)

  const second = await post()
  expect(second.status(), await second.text()).toBe(200)
  const secondBody = (await second.json()) as { job: { job_id: string }; replayed: boolean }
  expect(secondBody.replayed).toBe(true)
  expect(secondBody.job.job_id).toBe(firstBody.job.job_id)

  const status = await page.request.get('/api/pilot/forge/status', { headers: authHeaders() })
  expect(status.ok()).toBeTruthy()
  const body = (await status.json()) as { status: { recent: { job_id: string; title: string }[] } }
  expect(
    body.status.recent.filter((row) => row.title === title).map((row) => row.job_id),
    'one request ID is one durable job',
  ).toEqual([firstBody.job.job_id])
})

/* ------------------------------------------------------------------ */
/* Disabled executors and the read-only IDE                             */
/* ------------------------------------------------------------------ */

test('a disabled executor offers an available next action and the IDE offers no terminal', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await unlockOn(page, '/coding', /\/coding$/)

  await expect(page.getByRole('heading', { level: 2, name: 'Coding is unavailable' })).toBeVisible()
  await expect(page.getByText(/Reason reported by the server:/)).toContainText('not_configured')
  // Unsupported controls stay absent instead of being rendered disabled.
  await expect(page.getByRole('button', { name: 'Submit coding task' })).toHaveCount(0)
  await expect(page.getByLabel('Request', { exact: true })).toHaveCount(0)

  // The offered next action is real and leaves for a usable surface.
  await page
    .locator('section[aria-labelledby="coding-unavailable-next"]')
    .getByRole('link', { name: 'Open Threads' })
    .click()
  await expect(page).toHaveURL(/\/threads$/)
  await expect(page.locator('[data-testid="thread-directory"]')).toBeVisible()

  // The IDE is a read-only workbench: no terminal input, no shipping action,
  // and bounded plain-text output only.
  await gotoMC(page, '/ide')
  const workbench = page.getByTestId('ide-workbench')
  await expect(workbench).toBeVisible()
  await expect(
    page.getByText('Editing, commands and terminals are not part of this workbench.'),
  ).toBeVisible()
  await expect(workbench.getByRole('textbox')).toHaveCount(0)
  for (const name of ['Terminal', 'Ship', 'Release', 'Merge', 'Deploy']) {
    await expect(workbench.getByRole('button', { name, exact: true })).toHaveCount(0)
  }
  await page.getByRole('button', { name: 'Checks / Output' }).click()
  await expect(page.getByLabel('Workbench output')).toContainText('No session is selected')
  await expect(page.getByTestId('ide-output-panel')).toContainText(
    'terminal control sequences are removed',
  )
})

test('Build switches between interactive sessions and the Forge pipeline', async ({ page }) => {
  await gotoMC(page, '/build')
  const ide = page.getByRole('tab', { name: 'IDE (Interactive)' })
  const forge = page.getByRole('tab', { name: 'Forge (Pipeline)' })
  await expect(ide).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('link', { name: 'Unlock sessions in Settings' })).toBeVisible()
  await forge.click()
  await expect(forge).toHaveAttribute('aria-selected', 'true')
  await expect(page).toHaveURL(/build\?tab=forge/)
  await ide.click()
  await expect(ide).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('button', { name: 'Checks / Output' })).toBeVisible()
})
