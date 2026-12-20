/*
  Governance /v1 surface calls — proposals listing and signed ballot submission.

  Reads are grant-gated: GET /v1/governance/proposals requires the
  X-Agency-Grant header (a signed, task-scoped grant the OWNER mints outside
  the browser with `agency consensus-sign-grant`; see docs/SLICE_D_GUI_BALLOTS.md).
  The GUI only carries the minted grant bytes in memory and never holds key
  material.

  The authorized read is its own probe: there is no separate health endpoint
  to gate on. A read is classified into the discriminated ProposalsState so
  that an empty listing, a missing grant, a refused grant, an unavailable
  proxy and an upstream error stay distinct facts instead of collapsing into
  one boolean.

  Ballot submission carries no grant: POST /v1/governance/ballot is authorized
  exclusively by the Ed25519 signature inside the pasted envelope, produced by
  the human via `agency consensus-sign-ballot`. Nothing here fabricates,
  signs, or alters a ballot — the panel is a transport and verdict display.
  Ballot failures surface as GovError with the HTTP status and the backend
  `detail`.
*/

export class GovError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'GovError'
    this.status = status
    this.detail = detail
  }
}

function detailFrom(status: number, body: string): string {
  try {
    const parsed = JSON.parse(body) as { detail?: unknown }
    if (typeof parsed.detail === 'string') return parsed.detail
  } catch {
    /* body was not JSON */
  }
  return `HTTP ${status}: ${body.slice(0, 200) || 'no response body'}`
}

async function govRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { Accept: 'application/json', ...(init?.headers ?? {}) },
    ...init,
  })
  const text = await res.text()
  if (!res.ok) throw new GovError(res.status, detailFrom(res.status, text))
  if (!text) return undefined as T
  try {
    return JSON.parse(text) as T
  } catch {
    throw new GovError(res.status, `Unexpected non-JSON response: ${text.slice(0, 200)}`)
  }
}

/* ------------------------------- types ---------------------------------- */

export interface GovernanceVote {
  voter_id: string
  decision: string
  evidence: string[]
  weight: number
  timestamp: string
}

export interface GovernanceProposal {
  proposal_id: string
  proposal_type: string
  proposer_id: string
  quorum_required: number
  status: string
  vote_count: number
  eligible_voters: string[]
  votes: GovernanceVote[]
  expires_at: string | null
}

export interface ProposalsResponse {
  proposals: GovernanceProposal[]
}

/**
 * Outcome of one authorized proposals read. Every arm is a distinct fact:
 * - `ok`             the read succeeded; the list may legitimately be empty
 * - `no_grant`       nothing was requested because no grant is configured
 * - `denied`         the grant was refused (401/403, or the backend's 503
 *                    grant rejection) — a permission decision
 * - `authority_unavailable` the server has no pinned peer authority/grant
 *                    ledger (503) — a configuration fact, not the grant's fault
 * - `proxy_unavailable` the /v1 proxy or network is down (503/network)
 * - `upstream_error` the governance service answered with another error
 *
 * The backend overloads 503 for the middle three, so the exact detail string
 * decides; an unrecognized 503 is reported as an upstream error, never as a
 * permission decision and never as a clean bill of health.
 */
export type ProposalsState =
  | { kind: 'ok'; proposals: GovernanceProposal[] }
  | { kind: 'no_grant' }
  | { kind: 'denied'; status: number; detail: string }
  | { kind: 'authority_unavailable'; detail: string }
  | { kind: 'proxy_unavailable'; detail: string }
  | { kind: 'upstream_error'; status: number; detail: string }

/** Exact grant-refusal details raised by require_peer_authority (all 503). */
const GRANT_REFUSAL_PREFIXES = [
  'grant rejected',
  'signed grant is required',
  'malformed signed grant',
  'grant is not scoped',
] as const

function classify503(detail: string): ProposalsState {
  const lowered = detail.trim().toLowerCase()
  if (GRANT_REFUSAL_PREFIXES.some((prefix) => lowered.startsWith(prefix))) {
    return { kind: 'denied', status: 503, detail }
  }
  if (
    lowered.startsWith('peer authorization is unavailable') ||
    lowered.startsWith('no committed bft time')
  ) {
    return { kind: 'authority_unavailable', detail }
  }
  if (lowered.includes('governance upstream unavailable')) {
    return { kind: 'proxy_unavailable', detail }
  }
  return { kind: 'upstream_error', status: 503, detail }
}

export interface BallotTally {
  approve: number
  deny: number
  abstain: number
}

export interface BallotVerdict {
  proposal_id: string
  voter_peer_id: string
  decision: string
  ballot_seq: number
  tally: BallotTally
  quorum_required: number
  quorum_met: boolean
  outcome: string
}

export interface BallotEnvelope {
  wire_hex?: string
  wire_base64?: string
}

/* ------------------------------ requests -------------------------------- */

/**
 * Read the proposal listing, classifying the outcome instead of throwing.
 * With no grant nothing is requested (`no_grant`); otherwise the read itself
 * is the probe of the /v1 governance surface.
 */
export async function loadProposals(grant: string | null): Promise<ProposalsState> {
  if (!grant) return { kind: 'no_grant' }

  let res: Response
  try {
    res = await fetch('/v1/governance/proposals', {
      headers: { Accept: 'application/json', 'X-Agency-Grant': grant },
    })
  } catch (error) {
    return {
      kind: 'proxy_unavailable',
      detail: error instanceof Error ? error.message : String(error),
    }
  }

  const text = await res.text()
  if (res.ok) {
    try {
      const parsed = JSON.parse(text) as Partial<ProposalsResponse>
      if (!Array.isArray(parsed.proposals)) {
        return {
          kind: 'upstream_error',
          status: res.status,
          detail: 'The response did not contain a proposals list.',
        }
      }
      return { kind: 'ok', proposals: parsed.proposals }
    } catch {
      return {
        kind: 'upstream_error',
        status: res.status,
        detail: `Unexpected non-JSON response: ${text.slice(0, 200)}`,
      }
    }
  }

  const detail = detailFrom(res.status, text)
  if (res.status === 401 || res.status === 403) {
    return { kind: 'denied', status: res.status, detail }
  }
  if (res.status === 503) return classify503(detail)
  return { kind: 'upstream_error', status: res.status, detail }
}

/** Submit a pasted, human-signed ballot envelope for backend verification. */
export function submitBallot(envelope: BallotEnvelope): Promise<BallotVerdict> {
  return govRequest<BallotVerdict>('/v1/governance/ballot', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(envelope),
  })
}

/* --------------------------- paste handling ------------------------------ */

const HEX_RE = /^[0-9a-fA-F\s]+$/

/**
  Parse the owner's pasted signing output. Accepts:
  - the `consensus-sign-ballot --json` blob: {"wire_hex": "..."}
  - raw wire hex (tolerates Rich's line wrapping / stray whitespace)
  - raw wire base64
  Returns null when nothing usable was pasted. Never mutates the envelope:
  the bytes are submitted exactly as the human's signer produced them.
*/
export function parseEnvelope(text: string): BallotEnvelope | null {
  const trimmed = text.trim()
  if (!trimmed) return null
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed) as Record<string, unknown>
      if (typeof parsed.wire_hex === 'string' && parsed.wire_hex) return { wire_hex: parsed.wire_hex }
      if (typeof parsed.wire_base64 === 'string' && parsed.wire_base64) {
        return { wire_base64: parsed.wire_base64 }
      }
      return null
    } catch {
      return null
    }
  }
  const squashed = trimmed.replace(/\s+/g, '')
  if (HEX_RE.test(squashed) && squashed.length % 2 === 0) return { wire_hex: squashed }
  if (squashed.length > 0) return { wire_base64: squashed }
  return null
}
