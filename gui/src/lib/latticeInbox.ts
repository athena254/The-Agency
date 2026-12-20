/*
  Lattice decision-inbox facts (R14).

  Pure functions only: no clock, no DOM, no network. The page passes the
  current time in, so deadline grouping and ordering are deterministic and
  can be exercised from the Playwright spec exactly as they run in the
  browser.

  These helpers never decide an outcome. The listing's quorum_required is a
  threshold (a fraction), while a ballot verdict's quorum_required is an
  approval count - two different server facts that are never merged. "Quorum
  met" exists only when the server's verdict says so.
*/

import type { BallotEnvelope, BallotVerdict, GovernanceProposal } from '../api/governance.js'

const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

/** Human span, e.g. `45s`, `5m`, `2h`, `3d`; never negative. */
function span(ms: number): string {
  const value = Math.max(0, ms)
  if (value < MINUTE) return `${Math.round(value / 1000)}s`
  if (value < HOUR) return `${Math.round(value / MINUTE)}m`
  if (value < DAY) return `${Math.round(value / HOUR)}h`
  return `${Math.round(value / DAY)}d`
}

export interface DeadlineInfo {
  /** Parsed deadline in epoch ms, or null when none/not readable. */
  at: number | null
  state: 'none' | 'open' | 'due' | 'expired'
  /** Relative label; the absolute time is rendered separately from `at`. */
  label: string
}

/** Deadline of a proposal relative to `nowMs`. The server keeps the status. */
export function deadlineInfo(
  expiresAt: string | null | undefined,
  nowMs: number,
): DeadlineInfo {
  if (!expiresAt) return { at: null, state: 'none', label: 'no deadline recorded' }
  const at = Date.parse(expiresAt)
  if (Number.isNaN(at)) {
    return {
      at: null,
      state: 'none',
      label: `deadline not readable (${expiresAt.slice(0, 40)})`,
    }
  }
  const delta = at - nowMs
  if (delta <= 0) return { at, state: 'expired', label: `expired ${span(-delta)} ago` }
  if (delta <= HOUR) return { at, state: 'due', label: `due in ${span(delta)}` }
  return { at, state: 'open', label: `in ${span(delta)}` }
}

/** Whether the server still lists this proposal as open. */
export function proposalIsOpen(proposal: GovernanceProposal): boolean {
  return proposal.status.trim().toLowerCase() === 'open'
}

/**
 * Decision-inbox order: proposals that still need a decision first, by the
 * nearest deadline; then open-but-expired ones; then closed ones. Missing or
 * unreadable deadlines sort last, and the proposal ID is the stable tie-break.
 */
export function orderProposals(
  proposals: readonly GovernanceProposal[],
  nowMs: number,
): GovernanceProposal[] {
  const rank = (proposal: GovernanceProposal): number => {
    const open = proposalIsOpen(proposal)
    const deadline = deadlineInfo(proposal.expires_at, nowMs)
    if (open && deadline.state !== 'expired') return 0
    if (open) return 1
    return 2
  }
  const deadlineAt = (proposal: GovernanceProposal): number =>
    deadlineInfo(proposal.expires_at, nowMs).at ?? Number.MAX_SAFE_INTEGER
  return [...proposals].sort(
    (a, b) =>
      rank(a) - rank(b) ||
      deadlineAt(a) - deadlineAt(b) ||
      a.proposal_id.localeCompare(b.proposal_id),
  )
}

export interface QuorumFacts {
  /** The listing's threshold as a percentage, or `not reported`. */
  threshold: string
  /** Lattice votes the listing recorded (a count, not a quorum decision). */
  recordedVotes: number
  /** Affected parties the server named for this proposal. */
  affectedParties: number
}

/** Facts the listing supplies around quorum. Never a "met" claim. */
export function quorumFacts(proposal: GovernanceProposal): QuorumFacts {
  const raw = Number(proposal.quorum_required)
  return {
    threshold: Number.isFinite(raw) ? `${Math.round(raw * 100)}%` : 'not reported',
    recordedVotes: proposal.vote_count,
    affectedParties: proposal.eligible_voters.length,
  }
}

/** Stable identity of the exact pasted bytes, for duplicate prevention. */
export function envelopeIdentity(envelope: BallotEnvelope): string {
  if (envelope.wire_hex) return `hex:${envelope.wire_hex.toLowerCase()}`
  return `base64:${envelope.wire_base64 ?? ''}`
}

/** Size of the pasted envelope in bytes (base64 is an upper bound). */
export function envelopeBytes(envelope: BallotEnvelope): number {
  if (envelope.wire_hex) return Math.floor(envelope.wire_hex.length / 2)
  const base64 = (envelope.wire_base64 ?? '').replace(/\s+/g, '')
  return Math.floor((base64.length * 3) / 4)
}

/**
 * Whether the backend's recorded verdict belongs to `proposalId`. A verdict
 * for another proposal is never presented as this proposal's outcome.
 */
export function verdictMatches(verdict: BallotVerdict, proposalId: string): boolean {
  return verdict.proposal_id === proposalId
}
