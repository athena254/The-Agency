/*
  Lattice decision inbox (R14).

  Two layers, same file:
  - The inbox facts (src/lib/latticeInbox.ts) are exercised directly with a
    fixed clock: deadline states, inbox ordering, quorum facts that never claim
    "met", envelope identity and verdict binding. No browser involved.
  - The live journeys stub only the authorized governance operations and check
    that every outcome renders as the distinct fact it is: no grant, a refused
    or expired grant, missing server authority, proxy down, upstream error,
    open, empty, closed and changed proposals. The ballot flow is a disposable
    in-test fixture: the exact pasted envelope is asserted on the request,
    cancellation sends nothing, duplicates are prevented, a rejected signature
    is shown verbatim, and a recorded ballot is read back from the listing.

  The /v1 governance surface is probed through the authorized proposals
  operation itself, never through a separate health endpoint.
*/

import { expect, test, type Page } from '@playwright/test'
import { gotoMC, watchConsole } from './helpers.js'
import {
  deadlineInfo,
  envelopeBytes,
  envelopeIdentity,
  orderProposals,
  quorumFacts,
  verdictMatches,
} from '../src/lib/latticeInbox.js'
import type {
  BallotVerdict,
  GovernanceProposal,
  GovernanceVote,
} from '../src/api/governance.js'

const PROPOSALS = '**/v1/governance/proposals'
const BALLOT = '**/v1/governance/ballot'
const GRANT = 'e2e-grant'

function proposal(
  over: Partial<GovernanceProposal> & { proposal_id: string },
): GovernanceProposal {
  return {
    proposal_type: 'spawn_agent',
    proposer_id: 'owner-peer-1',
    quorum_required: 0.66,
    status: 'open',
    vote_count: 0,
    eligible_voters: ['peer-a', 'peer-b', 'peer-c'],
    votes: [],
    expires_at: '2026-12-20T12:00:00Z',
    ...over,
  }
}

function vote(over: Partial<GovernanceVote> & { voter_id: string }): GovernanceVote {
  return {
    decision: 'approve',
    evidence: [],
    weight: 1,
    timestamp: '2026-12-19T10:00:00Z',
    ...over,
  }
}

/** ISO timestamp `offsetMs` from now, so ordering never depends on the date. */
function at(offsetMs: number): string {
  return new Date(Date.now() + offsetMs).toISOString()
}

function verdict(over: Partial<BallotVerdict> = {}): BallotVerdict {
  return {
    proposal_id: 'prop-ballot',
    voter_peer_id: 'peer-z',
    decision: 'approve',
    ballot_seq: 1,
    tally: { approve: 1, deny: 0, abstain: 0 },
    quorum_required: 3,
    quorum_met: false,
    outcome: 'open',
    ...over,
  }
}

async function setGrant(page: Page, grant: string): Promise<void> {
  await page.getByLabel('Signed X-Agency-Grant header value').fill(grant)
  await page.getByRole('button', { name: 'Use grant' }).click()
}

async function stubProposals(
  page: Page,
  body: () => { proposals: GovernanceProposal[] },
): Promise<void> {
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(body()),
    }),
  )
}

/* ------------------------------------------------------------------ */
/* Inbox facts: seeded states, no browser                              */
/* ------------------------------------------------------------------ */

test.describe('lattice inbox facts', () => {
  const NOW = Date.parse('2026-12-20T12:00:00Z')

  test('deadline states are distinct and relative to the given time', () => {
    expect(deadlineInfo(null, NOW)).toMatchObject({ state: 'none', at: null })
    expect(deadlineInfo('not-a-date', NOW).state).toBe('none')
    expect(deadlineInfo('2026-12-20T11:00:00Z', NOW)).toMatchObject({
      state: 'expired',
      label: 'expired 1h ago',
    })
    expect(deadlineInfo('2026-12-20T12:30:00Z', NOW)).toMatchObject({
      state: 'due',
      label: 'due in 30m',
    })
    expect(deadlineInfo('2026-12-21T12:00:00Z', NOW)).toMatchObject({
      state: 'open',
      label: 'in 1d',
    })
  })

  test('ordering prefers decidable proposals by deadline, then expired, closed and undated', () => {
    const list = [
      proposal({ proposal_id: 'prop-none', expires_at: null }),
      proposal({ proposal_id: 'prop-closed', status: 'passed', expires_at: '2026-12-20T12:10:00Z' }),
      proposal({ proposal_id: 'prop-far', expires_at: '2026-12-22T12:00:00Z' }),
      proposal({ proposal_id: 'prop-expired', expires_at: '2026-12-20T11:00:00Z' }),
      proposal({ proposal_id: 'prop-soon', expires_at: '2026-12-20T13:00:00Z' }),
      proposal({ proposal_id: 'prop-soon-b', expires_at: '2026-12-20T13:00:00Z' }),
    ]
    expect(orderProposals(list, NOW).map((item) => item.proposal_id)).toEqual([
      'prop-soon',
      'prop-soon-b',
      'prop-far',
      'prop-none',
      'prop-expired',
      'prop-closed',
    ])
  })

  test('quorum is reported as facts, never as met', () => {
    const facts = quorumFacts(
      proposal({ proposal_id: 'prop-q', quorum_required: 0.66, vote_count: 2 }),
    )
    expect(facts).toEqual({ threshold: '66%', recordedVotes: 2, affectedParties: 3 })
  })

  test('envelope identity is stable and a verdict stays bound to its proposal', () => {
    expect(envelopeIdentity({ wire_hex: 'DEADBEEF' })).toBe('hex:deadbeef')
    expect(envelopeBytes({ wire_hex: 'deadbeef' })).toBe(4)
    expect(verdictMatches(verdict({ proposal_id: 'prop-a' }), 'prop-a')).toBe(true)
    expect(verdictMatches(verdict({ proposal_id: 'prop-a' }), 'prop-b')).toBe(false)
  })
})

/* ------------------------------------------------------------------ */
/* Live journeys                                                       */
/* ------------------------------------------------------------------ */

test('empty proposals render as a grant state, not an outage, though /v1/health does not exist', async ({
  page,
}) => {
  // Only the authorized operation is stubbed. The prototype app has no
  // GET /v1/health (it 404s), so a page that depends on it would show the
  // old "unreachable" panel and log the 404 to the console.
  await stubProposals(page, () => ({ proposals: [] }))
  const console = watchConsole(page)

  await gotoMC(page, '/lattice')
  await expect(page.getByText('Owner read grant')).toBeVisible()
  await expect(page.getByText(/Main API not reachable/)).toHaveCount(0)

  await setGrant(page, GRANT)
  await expect(page.getByText('No open proposals.')).toBeVisible()
  await expect(page.getByText(/Governance proxy unavailable/)).toHaveCount(0)
  console.assertClean()
})

test('without a grant nothing is requested and no proposal is invented', async ({ page }) => {
  let requests = 0
  await page.route(PROPOSALS, (route) => {
    requests += 1
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ proposals: [proposal({ proposal_id: 'prop-never' })] }),
    })
  })

  await gotoMC(page, '/lattice')
  await expect(page.getByText('No grant in this session')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Refresh proposals' })).toBeDisabled()
  await expect(page.getByTestId('proposal-card')).toHaveCount(0)
  expect(requests, 'no governance read without a grant').toBe(0)
})

test('proposals render as a deadline-ordered inbox with parties, quorum facts, votes, evidence and expiry', async ({
  page,
}) => {
  const soon = proposal({
    proposal_id: 'prop-soon',
    expires_at: at(60 * 60_000),
    vote_count: 2,
    votes: [
      vote({ voter_id: 'peer-a', decision: 'approve', evidence: ['check: tests pass'] }),
      vote({ voter_id: 'peer-b', decision: 'deny' }),
    ],
  })
  const far = proposal({
    proposal_id: 'prop-far',
    proposal_type: 'policy_change',
    expires_at: at(48 * 60 * 60_000),
  })
  const closed = proposal({
    proposal_id: 'prop-closed',
    status: 'passed',
    expires_at: null,
  })
  // Deliberately out of deadline order.
  await stubProposals(page, () => ({ proposals: [far, closed, soon] }))

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)

  const cards = page.getByTestId('proposal-card')
  await expect(cards).toHaveCount(3)
  await expect(cards.nth(0)).toHaveAttribute('data-proposal-id', 'prop-soon')
  await expect(cards.nth(1)).toHaveAttribute('data-proposal-id', 'prop-far')
  await expect(cards.nth(2)).toHaveAttribute('data-proposal-id', 'prop-closed')

  const first = cards.nth(0)
  await expect(first).toContainText('Quorum threshold')
  await expect(first).toContainText('66%')
  await expect(first).toContainText('Votes recorded')
  await expect(first).toContainText('3 named')
  await expect(first).toContainText('due in')
  await expect(first).toContainText('check: tests pass')
  await expect(first).toContainText('no evidence cited')
  // A vote count never turns into a quorum claim.
  await expect(page.getByText(/quorum met/i)).toHaveCount(0)
  await expect(cards.nth(2)).toContainText('no deadline recorded')
})

test('a refused grant renders as denied, not as an outage', async ({ page }) => {
  await page.route(PROPOSALS, (route) =>
    route.fulfill({
      status: 403,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'grant signature invalid' }),
    }),
  )

  await gotoMC(page, '/lattice')
  await setGrant(page, 'bad-grant')

  await expect(page.getByText('Grant refused (HTTP 403)')).toBeVisible()
  await expect(page.getByText('grant signature invalid')).toBeVisible()
  await expect(page.getByText(/Governance proxy unavailable/)).toHaveCount(0)
  await expect(page.getByText(/Main API not reachable/)).toHaveCount(0)
})

test('grant refusal, missing authority, proxy down and upstream error stay distinct facts', async ({
  page,
}) => {
  let mode: { status: number; detail: string } = {
    status: 503,
    detail: 'Grant rejected: expired',
  }
  const grantHeaders: (string | null)[] = []
  await page.route(PROPOSALS, (route) => {
    grantHeaders.push(route.request().headers()['x-agency-grant'] ?? null)
    return route.fulfill({
      status: mode.status,
      contentType: 'application/json',
      body: JSON.stringify({ detail: mode.detail }),
    })
  })

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)

  // An expired grant is the backend's 503 permission decision, not a proxy outage.
  await expect(page.getByText('Grant refused (HTTP 503)')).toBeVisible()
  await expect(page.getByText('Grant rejected: expired')).toBeVisible()
  await expect(page.getByText('Governance proxy unavailable')).toHaveCount(0)
  expect(grantHeaders.at(-1), 'the pasted grant is the header sent').toBe(GRANT)

  mode = { status: 503, detail: 'Peer authorization is unavailable.' }
  await page.getByRole('button', { name: 'Refresh proposals' }).click()
  await expect(page.getByText('Governance authority unavailable')).toBeVisible()
  await expect(page.getByText('Grant refused (HTTP 503)')).toHaveCount(0)

  mode = { status: 503, detail: 'Governance upstream unavailable.' }
  await page.getByRole('button', { name: 'Refresh proposals' }).click()
  await expect(page.getByText('Governance proxy unavailable')).toBeVisible()

  mode = { status: 500, detail: 'consensus exploded' }
  await page.getByRole('button', { name: 'Refresh proposals' }).click()
  await expect(page.getByText('Governance service error (HTTP 500)')).toBeVisible()
  await expect(page.getByText('consensus exploded')).toBeVisible()
})

test('a proposal link opens the shared inspector with the exact proposal and signing payload', async ({
  page,
}) => {
  await stubProposals(page, () => ({
    proposals: [
      proposal({
        proposal_id: 'prop-select-1',
        expires_at: at(2 * 60 * 60_000),
        vote_count: 1,
        votes: [vote({ voter_id: 'peer-a', evidence: ['audit: 42'] })],
      }),
    ],
  }))

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-select-1' }).click()

  await expect(page).toHaveURL(/\/lattice\?proposal=prop-select-1$/)
  const inspector = page.getByTestId('proposal-inspector')
  await expect(inspector).toBeVisible()
  await expect(inspector).toContainText('prop-select-1')
  await expect(inspector).toContainText('Quorum threshold (listing)')
  await expect(inspector).toContainText('audit: 42')
  // The exact proposal and payload are shown before any vote, and no decision
  // is preselected: the human picks one first.
  await expect(inspector).toContainText('Nothing is preselected')
  await expect(inspector).not.toContainText('--decision')
  await inspector.getByLabel('Decision to sign').selectOption('approve')
  await expect(inspector).toContainText('--proposal-id prop-select-1')
  await expect(inspector).toContainText('--decision approve --seq 1')

  await inspector.getByLabel('Decision to sign').selectOption('deny')
  await inspector.getByLabel('Monotonic seq').fill('3')
  await expect(inspector).toContainText('--decision deny --seq 3')

  await page.goBack()
  await expect(page.getByTestId('proposal-inspector')).toHaveCount(0)
  await expect(page).toHaveURL(/\/lattice$/)
})

test('a proposal link that cannot resolve is explained and never substituted', async ({ page }) => {
  await stubProposals(page, () => ({ proposals: [proposal({ proposal_id: 'prop-real' })] }))

  await gotoMC(page, '/lattice?proposal=prop-missing')
  const selection = page.getByTestId('proposal-selection')
  await expect(selection).toContainText('A grant is needed')

  await setGrant(page, GRANT)
  await expect(selection).toContainText('not in the open proposals')
  await expect(page.getByTestId('proposal-inspector')).toHaveCount(0)
  await expect(page.getByTestId('proposal-card')).toContainText('prop-real')

  // Clearing drops only the record parameter.
  await page.getByRole('button', { name: 'Clear selection' }).click()
  await expect(page).toHaveURL(/\/lattice$/)
})

test('an invalid or foreign record link is explained by the shared inspector', async ({ page }) => {
  await gotoMC(page, `/lattice?proposal=${'x'.repeat(201)}`)
  await expect(page.getByTestId('workspace-inspector')).toBeVisible()
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'does not name a valid record',
  )

  await gotoMC(page, '/lattice?task=some-task')
  await expect(page.getByTestId('selection-explanation')).toContainText(
    'task links open on Tasks, not Lattice',
  )
})

test('a signed envelope is submitted unchanged, cannot be resubmitted, and the recorded ballot is read back', async ({
  page,
}) => {
  const votes: GovernanceVote[] = [vote({ voter_id: 'peer-a', decision: 'approve' })]
  await stubProposals(page, () => ({
    proposals: [
      proposal({
        proposal_id: 'prop-ballot',
        expires_at: at(2 * 60 * 60_000),
        vote_count: votes.length,
        votes: [...votes],
      }),
    ],
  }))
  const posts: unknown[] = []
  await page.route(BALLOT, (route) => {
    posts.push(route.request().postDataJSON())
    // The authority records the ballot before the page reads the listing back.
    votes.push(vote({ voter_id: 'peer-z', evidence: ['recorded by authority'] }))
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(verdict()),
    })
  })

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-ballot' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  await inspector.getByLabel(/Paste the signed envelope/).fill('{"wire_hex":"deadbeef"}')
  await expect(page.getByTestId('envelope-summary')).toContainText('hex · 4 bytes')

  await inspector.getByRole('button', { name: 'Submit ballot for verification' }).click()
  const shown = page.getByTestId('ballot-verdict')
  await expect(shown).toBeVisible()
  expect(posts, 'the exact parsed envelope is sent, unmodified').toEqual([
    { wire_hex: 'deadbeef' },
  ])
  await expect(shown).toContainText('prop-ballot')
  await expect(shown).toContainText('3 approvals')
  await expect(shown).toContainText('open')

  // Duplicate prevention: the same bytes cannot be submitted twice.
  await expect(
    inspector.getByRole('button', { name: 'Submit ballot for verification' }),
  ).toBeDisabled()
  await expect(inspector).toContainText('already submitted')

  // Readback: the newly recorded lattice vote comes from the refetched listing.
  await expect(inspector).toContainText('recorded by authority')
  await expect(inspector).toContainText('peer-z')
})

test('discarding or closing the composer submits nothing', async ({ page }) => {
  await stubProposals(page, () => ({
    proposals: [proposal({ proposal_id: 'prop-cancel', expires_at: at(2 * 60 * 60_000) })],
  }))
  let posts = 0
  await page.route(BALLOT, (route) => {
    posts += 1
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(verdict({ proposal_id: 'prop-cancel' })),
    })
  })

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-cancel' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  const envelope = inspector.getByLabel(/Paste the signed envelope/)
  await envelope.fill('{"wire_hex":"deadbeef"}')

  await inspector.getByRole('button', { name: 'Discard paste' }).click()
  await expect(envelope).toHaveValue('')

  await inspector.getByRole('button', { name: 'Close details' }).click()
  await expect(inspector).toHaveCount(0)
  expect(posts, 'cancellation never submits').toBe(0)
})

test('a rejected signature shows the backend detail and records no verdict', async ({ page }) => {
  await stubProposals(page, () => ({
    proposals: [proposal({ proposal_id: 'prop-reject', expires_at: at(2 * 60 * 60_000) })],
  }))
  await page.route(BALLOT, (route) =>
    route.fulfill({
      status: 400,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'ballot signature invalid' }),
    }),
  )

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-reject' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  await inspector.getByLabel(/Paste the signed envelope/).fill('{"wire_hex":"deadbeef"}')
  await inspector.getByRole('button', { name: 'Submit ballot for verification' }).click()

  await expect(
    page.getByText('Backend rejected the ballot: ballot signature invalid'),
  ).toBeVisible()
  await expect(page.getByTestId('ballot-verdict')).toHaveCount(0)
})

test('a verdict recorded for another proposal is never presented as this outcome', async ({
  page,
}) => {
  await stubProposals(page, () => ({
    proposals: [proposal({ proposal_id: 'prop-mine', expires_at: at(2 * 60 * 60_000) })],
  }))
  await page.route(BALLOT, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(verdict({ proposal_id: 'prop-elsewhere' })),
    }),
  )

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-mine' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  await inspector.getByLabel(/Paste the signed envelope/).fill('{"wire_hex":"deadbeef"}')
  await inspector.getByRole('button', { name: 'Submit ballot for verification' }).click()

  const shown = page.getByTestId('ballot-verdict')
  await expect(shown).toContainText('prop-elsewhere')
  await expect(shown).toContainText('not the selected')
  await expect(shown).toContainText('prop-mine')
})

test('a closed proposal offers no ballot action', async ({ page }) => {
  await stubProposals(page, () => ({
    proposals: [
      proposal({
        proposal_id: 'prop-closed',
        status: 'passed',
        expires_at: at(2 * 60 * 60_000),
      }),
    ],
  }))

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-closed' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  await expect(inspector).toContainText('No ballot action for this proposal')
  await expect(
    inspector.getByRole('button', { name: 'Submit ballot for verification' }),
  ).toHaveCount(0)
})

test('a selected proposal that closes on the server stops rendering as open but keeps its recorded verdict', async ({
  page,
}) => {
  let proposals = [
    proposal({ proposal_id: 'prop-closing', expires_at: at(2 * 60 * 60_000) }),
  ]
  await stubProposals(page, () => ({ proposals }))
  await page.route(BALLOT, (route) => {
    // The authority closes the proposal on this ballot; the page's own
    // readback of the listing is what must notice it.
    proposals = []
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        verdict({ proposal_id: 'prop-closing', quorum_met: true, outcome: 'passed' }),
      ),
    })
  })

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-closing' }).click()
  const inspector = page.getByTestId('proposal-inspector')
  await inspector.getByLabel(/Paste the signed envelope/).fill('{"wire_hex":"deadbeef"}')
  await inspector.getByRole('button', { name: 'Submit ballot for verification' }).click()

  // The server closed it: the readback no longer lists it and the inspector
  // closes, but the recorded verdict stays readable with the explanation.
  await expect(inspector).toHaveCount(0)
  const selection = page.getByTestId('proposal-selection')
  await expect(selection).toContainText('not in the open proposals')
  await expect(selection.getByTestId('ballot-verdict')).toContainText('passed')
})

test('the page never asks for a private signing key', async ({ page }) => {
  await stubProposals(page, () => ({
    proposals: [proposal({ proposal_id: 'prop-keys', expires_at: at(2 * 60 * 60_000) })],
  }))

  await gotoMC(page, '/lattice')
  await setGrant(page, GRANT)
  await page.getByRole('button', { name: 'Open proposal prop-keys' }).click()

  await expect(page.getByLabel(/private key|secret key|seed phrase/i)).toHaveCount(0)
  await expect(page.getByText(/never asks for a private key/i)).toBeVisible()
})
