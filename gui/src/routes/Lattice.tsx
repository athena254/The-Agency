import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { FileSignature, KeyRound, RefreshCw, ShieldCheck, Vote } from 'lucide-react'
import {
  GovError,
  loadProposals,
  parseEnvelope,
  submitBallot,
  type BallotEnvelope,
  type BallotVerdict,
  type GovernanceProposal,
  type GovernanceVote,
} from '../api/governance'
import { useAuth } from '../stores/auth'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Notice, PageHeader as Header, Panel } from '../components/ui'
import { Inspector } from '../components/workspace/Inspector'
import { selectionForLocation } from '../lib/surfaces'
import { formatDateTime } from '../lib/format'
import {
  deadlineInfo,
  envelopeBytes,
  envelopeIdentity,
  orderProposals,
  proposalIsOpen,
  quorumFacts,
  verdictMatches,
} from '../lib/latticeInbox'
import { Chip, LoadingBlock, PanelRow, StateChip } from './PilotShared'

/**
  Lattice governance inbox (R14).

  The page is a decision inbox over the proposals the backend exposes: they
  are ordered by nearest deadline and each shows its affected parties, the
  server's quorum threshold, recorded votes with their cited evidence and the
  expiry. Selecting one (?proposal=) opens the shared inspector with the exact
  proposal and the exact signing payload BEFORE any vote.

  The panel never signs and holds no key material: the human signs the
  envelope OUTSIDE the browser with `agency consensus-sign-ballot` (D-06,
  separate-device attestation), pastes the signed bytes, and the backend's
  PeerAuthority is the only verifier. No synthetic, default, or demo ballots
  exist anywhere in this flow, and only the server's recorded verdict can
  change a displayed outcome - a vote count never decides one.
*/

const SIGN_HELPER =
  'PYTHONPATH=src .venv/Scripts/python.exe -c "from agency.cli import main; main()"'
const GENESIS_DEFAULT = 'data/consensus/genesis.json'
const BALLOT_DECISIONS = ['approve', 'deny', 'abstain'] as const

function decisionTone(decision: string): 'green' | 'red' | 'muted' | 'amber' {
  switch (decision.toLowerCase()) {
    case 'approve':
    case 'passed':
      return 'green'
    case 'deny':
    case 'denied':
      return 'red'
    case 'abstain':
      return 'amber'
    default:
      return 'muted'
  }
}

function CommandBlock({ children }: { children: ReactNode }) {
  return (
    <pre
      tabIndex={0}
      className="mc-value mt-2 overflow-x-auto rounded-control border border-line bg-ink-1 px-3 py-2 mc-text-2xs leading-relaxed text-text-2"
    >
      {children}
    </pre>
  )
}

function GrantGate() {
  const govGrant = useAuth((s) => s.govGrant)
  const setGovGrant = useAuth((s) => s.setGovGrant)
  const session = useAuth((s) => s.sessionId)
  const [draft, setDraft] = useState('')

  // A lock (new session) or an applied/cleared grant empties the pasted
  // grant preview: the header value is never left on screen without its
  // authority.
  useEffect(() => {
    setDraft('')
  }, [session, govGrant])

  return (
    <Panel variant="section">
      <div className="flex items-center gap-2">
        <KeyRound size={14} className="text-text-3" />
        <div className="mc-meta">Owner read grant</div>
        <span className="ml-auto">
          {govGrant ? (
            <Chip tone="green">grant set for session</Chip>
          ) : (
            <Chip tone="amber">no grant</Chip>
          )}
        </span>
      </div>
      <p className="mt-2 text-xs leading-relaxed text-text-3">
        Proposal data is grant-gated: every read must carry a signed, task-scoped grant bound to
        the exact route. Mint it outside this browser — the GUI holds no keys — then paste the{' '}
        <span className="mc-value">grant_header</span> value. It stays in memory for this session
        only. The pinned genesis must be the one the API server loaded (
        <span className="mc-value">AGENCY_GENESIS_PATH</span>, default{' '}
        <span className="mc-value">{GENESIS_DEFAULT}</span>).
      </p>
      <CommandBlock>
        {SIGN_HELPER} consensus-sign-grant \{'\n'}
        {'  '}--genesis {GENESIS_DEFAULT} \{'\n'}
        {'  '}--key $OWNER_KEY \{'\n'}
        {'  '}--task-id &quot;GET /v1/governance/proposals&quot; \{'\n'}
        {'  '}--proposal-id &lt;proposal-id&gt; --json
      </CommandBlock>
      <p className="mt-1 mc-text-2xs text-text-3">
        Run the signing commands in your own terminal, where the key lives. This page never asks
        for a private key and only accepts the public grant and the signed envelope.
      </p>
      <div className="mt-3 flex items-end gap-2">
        <div className="flex-1">
          <label htmlFor="mc-gov-grant" className="sr-only">
            Signed X-Agency-Grant header value
          </label>
          <textarea
            id="mc-gov-grant"
            className="mc-textarea"
            rows={3}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="paste the minted grant_header value (base64)"
            autoComplete="off"
            spellCheck={false}
          />
        </div>
        <button
          type="button"
          className="mc-btn mc-btn-primary flex-none"
          onClick={() => {
            setGovGrant(draft.trim() || null)
          }}
        >
          Use grant
        </button>
        {govGrant ? (
          <button
            type="button"
            className="mc-btn mc-btn-danger flex-none"
            onClick={() => {
              setGovGrant(null)
              setDraft('')
            }}
          >
            Clear
          </button>
        ) : null}
      </div>
    </Panel>
  )
}

function VoteRow({ vote }: { vote: GovernanceVote }) {
  return (
    <li className="px-1 py-2">
      <div className="flex items-center gap-2">
        <span className="mc-value truncate mc-text-xs text-text-2">{vote.voter_id}</span>
        <Chip tone={decisionTone(vote.decision)}>{vote.decision}</Chip>
        <span className="mc-value ml-auto flex-none mc-text-2xs text-text-3">
          weight {vote.weight}
        </span>
      </div>
      {vote.evidence.length > 0 ? (
        <ul className="mt-1 space-y-0.5">
          {vote.evidence.map((item) => (
            <li key={item} className="text-xs leading-relaxed text-text-2">
              · {item}
            </li>
          ))}
        </ul>
      ) : (
        <div className="mt-0.5 mc-text-2xs text-text-3">no evidence cited</div>
      )}
      <div className="mc-value mt-0.5 mc-text-2xs text-text-3">{vote.timestamp}</div>
    </li>
  )
}

/** Recorded votes with cited evidence, shared by the card and the inspector. */
function RecordedVotes({ proposal }: { proposal: GovernanceProposal }) {
  if (proposal.votes.length === 0) {
    return (
      <div className="mt-2 mc-text-2xs text-text-3">
        No votes recorded on the lattice for this proposal yet.
      </div>
    )
  }
  return (
    <div className="mt-2 border-t border-line pt-2">
      <div className="mc-meta mb-1">Recorded votes and cited evidence</div>
      <ul className="divide-y divide-line">
        {proposal.votes.map((vote) => (
          <VoteRow key={`${vote.voter_id}-${vote.timestamp}`} vote={vote} />
        ))}
      </ul>
    </div>
  )
}

function AffectedParties({ proposal }: { proposal: GovernanceProposal }) {
  if (proposal.eligible_voters.length === 0) {
    return <span className="mc-text-2xs text-text-3">none named by the server</span>
  }
  return (
    <div className="flex flex-wrap gap-1.5">
      {proposal.eligible_voters.map((voter) => (
        <Chip key={voter} tone="muted">
          {voter}
        </Chip>
      ))}
    </div>
  )
}

function ProposalCard({
  proposal,
  nowMs,
  selected,
  onOpen,
}: {
  proposal: GovernanceProposal
  nowMs: number
  selected: boolean
  onOpen: (proposalId: string) => void
}) {
  const facts = quorumFacts(proposal)
  const deadline = deadlineInfo(proposal.expires_at, nowMs)
  return (
    <li
      className="mc-panel px-5 py-4"
      data-testid="proposal-card"
      data-proposal-id={proposal.proposal_id}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="mc-value mc-text-xs text-text-1">{proposal.proposal_id}</span>
        <Chip tone="signal">{proposal.proposal_type}</Chip>
        <StateChip state={proposal.status} />
        {selected ? <Chip tone="muted">selected</Chip> : null}
        <span className="mc-value ml-auto flex-none mc-text-2xs text-text-3">
          proposer {proposal.proposer_id}
        </span>
      </div>
      <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        <PanelRow label="Deadline">
          {deadline.at === null
            ? deadline.label
            : `${formatDateTime(proposal.expires_at, true)} · ${deadline.label}`}
        </PanelRow>
        <PanelRow label="Quorum threshold">{facts.threshold}</PanelRow>
        <PanelRow label="Votes recorded">{facts.recordedVotes}</PanelRow>
        <PanelRow label="Affected parties">
          {facts.affectedParties > 0 ? `${facts.affectedParties} named` : 'none named'}
        </PanelRow>
      </dl>
      {deadline.state === 'expired' && proposalIsOpen(proposal) ? (
        <p className="mt-2 text-xs text-amber" role="status">
          The deadline has passed, but the server still lists this proposal as open. Only its
          recorded verdict closes it.
        </p>
      ) : null}
      <div className="mt-2">
        <AffectedParties proposal={proposal} />
      </div>
      <RecordedVotes proposal={proposal} />
      <div className="mt-3">
        <button
          type="button"
          className="mc-btn"
          aria-label={`Open proposal ${proposal.proposal_id}`}
          aria-expanded={selected}
          onClick={() => onOpen(proposal.proposal_id)}
        >
          Open proposal
        </button>
      </div>
    </li>
  )
}

function VerdictView({
  verdict,
  proposalId,
}: {
  verdict: BallotVerdict
  proposalId: string
}) {
  const matches = verdictMatches(verdict, proposalId)
  const tally = verdict.tally ?? { approve: 0, deny: 0, abstain: 0 }
  return (
    <div
      data-testid="ballot-verdict"
      className={`mt-3 rounded-control border px-3 py-3 ${
        matches ? 'border-signal/30 bg-signal/10' : 'border-amber/30 bg-amber/10'
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Chip tone="signal">server verdict</Chip>
        <span className="text-xs text-text-2">
          signed by <span className="mc-value">{verdict.voter_peer_id}</span>
        </span>
        <Chip tone={decisionTone(verdict.decision)}>{verdict.decision}</Chip>
        <span className="mc-value mc-text-2xs text-text-3">seq {verdict.ballot_seq}</span>
      </div>
      {matches ? null : (
        <p role="alert" className="mt-2 text-xs leading-relaxed text-amber">
          This verdict is recorded for proposal{' '}
          <span className="mc-value">{verdict.proposal_id}</span>, not the selected{' '}
          <span className="mc-value">{proposalId}</span>. It is shown exactly as the server
          returned it and changes nothing about the selected proposal.
        </p>
      )}
      <dl className="mt-2 grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
        <PanelRow label="Proposal (server)">
          <span className="mc-value break-all">{verdict.proposal_id}</span>
        </PanelRow>
        <PanelRow label="Peer tally (approve/deny/abstain)">
          {`${tally.approve}/${tally.deny}/${tally.abstain}`}
        </PanelRow>
        <PanelRow label="Quorum required (validators)">
          {`${verdict.quorum_required} approvals`}
        </PanelRow>
        <PanelRow label="Quorum met (server)">
          {verdict.quorum_met ? 'yes' : 'no'}
        </PanelRow>
        <PanelRow label="Outcome (server)">
          <Chip tone={decisionTone(verdict.outcome)}>{verdict.outcome}</Chip>
        </PanelRow>
      </dl>
      <p className="mt-2 mc-text-2xs text-text-3">
        Only this recorded verdict reports an outcome; a vote count in the listing never does.
      </p>
    </div>
  )
}

function BallotSection({
  proposal,
  verdict,
  submitted,
  onRecorded,
}: {
  proposal: GovernanceProposal
  verdict: BallotVerdict | null
  submitted: readonly string[]
  onRecorded: (verdict: BallotVerdict, envelopeIdentity: string) => void
}) {
  const [decision, setDecision] = useState<(typeof BALLOT_DECISIONS)[number] | ''>('')
  const [seq, setSeq] = useState(1)
  const [pasted, setPasted] = useState('')

  const submit = useMutation({
    mutationFn: (envelope: BallotEnvelope) => submitBallot(envelope),
    onSuccess: (result, envelope) => onRecorded(result, envelopeIdentity(envelope)),
  })

  const envelope = parseEnvelope(pasted)
  const pasteError = pasted.trim().length > 0 && envelope === null
  const alreadySubmitted = envelope !== null && submitted.includes(envelopeIdentity(envelope))
  const open = proposalIsOpen(proposal)

  if (!open) {
    return (
      <div className="mt-3 border-t border-line pt-3">
        <Notice tone="info">
          <div className="text-xs font-medium">
            No ballot action for this proposal
          </div>
          <p className="mt-1">
            The server lists it as <span className="mc-value">{proposal.status}</span>, so this
            page offers no vote. The backend exposes no other approval action for it.
          </p>
        </Notice>
      </div>
    )
  }

  return (
    <div className="mt-3 border-t border-line pt-3">
      <div className="flex items-center gap-2">
        <FileSignature size={13} className="text-text-3" />
        <h3 className="mc-card-title">Cast a ballot on this proposal</h3>
      </div>

      <p className="mt-2 text-xs leading-relaxed text-text-3">
        Your vote must be a real Ed25519 ballot signed by you, outside this browser — the GUI
        never holds keys and never fabricates votes. Run the signing command on the machine that
        holds your owner key, then paste the signed output below. The backend verifies the
        envelope and its verdict is shown as-is.
      </p>

      <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label htmlFor={`mc-ballot-decision-${proposal.proposal_id}`} className="mc-label">
            Decision to sign
          </label>
          <select
            id={`mc-ballot-decision-${proposal.proposal_id}`}
            className="mc-input mt-1"
            value={decision}
            onChange={(e) => setDecision(e.target.value as (typeof BALLOT_DECISIONS)[number])}
          >
            <option value="" disabled>
              Choose a decision
            </option>
            {BALLOT_DECISIONS.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor={`mc-ballot-seq-${proposal.proposal_id}`} className="mc-label">
            Monotonic seq
          </label>
          <input
            id={`mc-ballot-seq-${proposal.proposal_id}`}
            className="mc-input mt-1"
            type="number"
            min={1}
            value={seq}
            onChange={(e) => setSeq(Math.max(1, Number(e.target.value) || 1))}
          />
        </div>
      </div>

      {decision ? (
        <>
          <div className="mc-meta mt-3">The exact proposal and payload you are about to sign</div>
          <dl className="mt-1 grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
            <PanelRow label="Proposal ID">
              <span className="mc-value break-all">{proposal.proposal_id}</span>
            </PanelRow>
            <PanelRow label="Decision">{decision}</PanelRow>
            <PanelRow label="Seq">{seq}</PanelRow>
            <PanelRow label="Genesis">{GENESIS_DEFAULT}</PanelRow>
          </dl>
          <CommandBlock>
            {SIGN_HELPER} consensus-sign-ballot \{'\n'}
            {'  '}--genesis {GENESIS_DEFAULT} \{'\n'}
            {'  '}--key $OWNER_KEY \{'\n'}
            {'  '}--proposal-id {proposal.proposal_id} \{'\n'}
            {'  '}--decision {decision} --seq {seq} --json
          </CommandBlock>
          <p className="mt-1 mc-text-2xs text-text-3">
            The envelope binds your peer identity, the proposal id, this decision and seq under
            the pinned membership epoch — change any of them and the backend rejects the ballot.
          </p>
        </>
      ) : (
        <p className="mt-3 mc-text-2xs text-text-3">
          Choose a decision to see the exact payload you would sign. Nothing is preselected.
        </p>
      )}

      <div className="mt-3">
        <label htmlFor={`mc-ballot-envelope-${proposal.proposal_id}`} className="mc-label">
          Paste the signed envelope (wire_hex from the --json output)
        </label>
        <textarea
          id={`mc-ballot-envelope-${proposal.proposal_id}`}
          className="mc-textarea mt-1"
          rows={4}
          value={pasted}
          onChange={(e) => setPasted(e.target.value)}
          placeholder='{"wire_hex": "…"} — or the raw hex / base64 line'
          autoComplete="off"
          spellCheck={false}
        />
        {pasteError ? (
          <p className="mt-1 text-xs text-amber" role="alert">
            Could not read an envelope from that paste.
          </p>
        ) : envelope ? (
          <p className="mt-1 mc-text-2xs text-text-3" data-testid="envelope-summary">
            Parsed envelope · {envelope.wire_hex ? 'hex' : 'base64'} ·{' '}
            {envelopeBytes(envelope)} bytes · submitted unchanged
          </p>
        ) : null}
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="mc-btn mc-btn-primary"
          disabled={!envelope || submit.isPending || alreadySubmitted}
          onClick={() => {
            if (envelope) submit.mutate(envelope)
          }}
        >
          <Vote size={13} /> Submit ballot for verification
        </button>
        <button
          type="button"
          className="mc-btn"
          disabled={!pasted}
          onClick={() => setPasted('')}
        >
          Discard paste
        </button>
        {submit.isPending ? <Chip tone="muted">verifying…</Chip> : null}
        {alreadySubmitted ? (
          <Chip tone="amber">this exact envelope was already submitted</Chip>
        ) : null}
      </div>

      <div aria-live="polite">
        {submit.error ? (
          <div
            role="alert"
            className="mt-3 flex items-start gap-2 rounded-control border border-red/30 bg-red/10 px-3 py-2 text-xs text-red"
          >
            <ShieldCheck size={13} className="mt-0.5 flex-none" />
            <span>
              Backend rejected the ballot:{' '}
              {submit.error instanceof GovError ? submit.error.detail : String(submit.error)}
            </span>
          </div>
        ) : null}
        {verdict ? <VerdictView verdict={verdict} proposalId={proposal.proposal_id} /> : null}
      </div>
    </div>
  )
}

function ProposalDetail({
  proposal,
  nowMs,
  verdict,
  submitted,
  onRecorded,
}: {
  proposal: GovernanceProposal
  nowMs: number
  verdict: BallotVerdict | null
  submitted: readonly string[]
  onRecorded: (verdict: BallotVerdict, envelopeIdentity: string) => void
}) {
  const facts = quorumFacts(proposal)
  const deadline = deadlineInfo(proposal.expires_at, nowMs)
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2">
        <PanelRow label="Proposal ID">
          <span className="mc-value break-all">{proposal.proposal_id}</span>
        </PanelRow>
        <PanelRow label="Type">{proposal.proposal_type}</PanelRow>
        <PanelRow label="Status">
          <StateChip state={proposal.status} />
        </PanelRow>
        <PanelRow label="Proposer">{proposal.proposer_id}</PanelRow>
        <PanelRow label="Deadline">
          {deadline.at === null
            ? deadline.label
            : `${formatDateTime(proposal.expires_at, true)} · ${deadline.label}`}
        </PanelRow>
        <PanelRow label="Quorum threshold (listing)">{facts.threshold}</PanelRow>
        <PanelRow label="Votes recorded (listing)">{facts.recordedVotes}</PanelRow>
      </dl>

      <div>
        <div className="mc-meta mb-1">Affected parties</div>
        <AffectedParties proposal={proposal} />
      </div>

      <RecordedVotes proposal={proposal} />

      <BallotSection
        key={proposal.proposal_id}
        proposal={proposal}
        verdict={verdict}
        submitted={submitted}
        onRecorded={onRecorded}
      />
    </div>
  )
}

function ProposalsPanel({ grant }: { grant: string | null }) {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const queryClient = useQueryClient()
  const location = useLocation()
  const [params, setParams] = useSearchParams()

  // The grant is part of the key: a new grant is a new authorized read, not a
  // silent refetch of the old one. The authorized read is the probe - no
  // separate health gate decides whether this panel can work.
  const key = useMemo(() => [...scopeKey(scope, 'gov-proposals'), grant], [scope, grant])

  useEffect(
    () => () => {
      void queryClient.cancelQueries({ queryKey: key })
      queryClient.removeQueries({ queryKey: key })
    },
    [key, queryClient],
  )

  const proposalsQuery = useQuery({
    queryKey: key,
    queryFn: () => loadProposals(grant),
    refetchInterval: grant ? 15_000 : false,
  })
  const state = proposalsQuery.data
  // Relative deadline labels are measured against the last successful read
  // (the server data's own client timestamp), not an impure clock read in
  // render; the 15 s refetch keeps them current while a grant is set.
  const nowMs = proposalsQuery.dataUpdatedAt || 0

  // The shared selection registry resolves the URL; an invalid or unpermitted
  // link is explained by the shared inspector, so this page only acts on a
  // selection the registry accepted.
  const { selection } = selectionForLocation(location.pathname, location.search, {
    ownerToken: Boolean(token),
  })
  const selectedId = selection?.kind === 'proposal' ? selection.id : null
  const ordered = useMemo(
    () => (state?.kind === 'ok' ? orderProposals(state.proposals, nowMs) : []),
    [state, nowMs],
  )
  const selected = selectedId
    ? ordered.find((proposal) => proposal.proposal_id === selectedId) ?? null
    : null

  // Verdicts and submitted envelopes outlive the inspector: a recorded verdict
  // stays readable after the listing closes the proposal and the paste is
  // remembered so the same bytes cannot be submitted twice.
  const [verdicts, setVerdicts] = useState<Record<string, BallotVerdict>>({})
  const [lastVerdict, setLastVerdict] = useState<BallotVerdict | null>(null)
  const [submitted, setSubmitted] = useState<string[]>([])
  const recorded = selectedId ? verdicts[selectedId] ?? null : null
  // A verdict the server recorded for a DIFFERENT proposal is still shown (the
  // human pasted those exact bytes), but only with an explicit mismatch
  // warning and never as the selected proposal's outcome.
  const shownVerdict =
    recorded ??
    (lastVerdict && selectedId && !verdictMatches(lastVerdict, selectedId)
      ? lastVerdict
      : null)

  const setParam = (value: string | null) => {
    const next = new URLSearchParams(params)
    if (value === null) next.delete('proposal')
    else next.set('proposal', value)
    setParams(next)
  }

  const retry = () => {
    void proposalsQuery.refetch()
  }

  let selectionExplanation: string | null = null
  if (selectedId && !selected) {
    if (!grant) {
      selectionExplanation =
        'A grant is needed to look this proposal up. Paste one above; nothing is requested until then.'
    } else if (proposalsQuery.isPending) {
      selectionExplanation = 'Looking it up in the authorized proposals read…'
    } else if (state?.kind === 'ok') {
      selectionExplanation =
        'It is not in the open proposals the server returned. It may have been closed, expired or never existed; nothing else was opened.'
    } else {
      selectionExplanation =
        'It cannot be checked while the proposals read is unavailable. No other proposal was opened.'
    }
  }

  return (
    <section className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-text-1">Proposals</h3>
        <div className="flex items-center gap-2">
          <span className="mc-meta">GET /v1/governance/proposals</span>
          {state?.kind === 'ok' ? (
            <Chip tone="green">{state.proposals.length} open</Chip>
          ) : null}
          <button
            type="button"
            className="mc-icon-btn"
            onClick={retry}
            disabled={proposalsQuery.isFetching || !grant}
            aria-label="Refresh proposals"
            title="Refresh proposals"
          >
            <RefreshCw
              size={13}
              className={proposalsQuery.isFetching ? 'animate-spin' : ''}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>

      {proposalsQuery.isPending ? (
        <div className="mc-panel" aria-live="polite">
          <LoadingBlock
            label={grant ? 'Reading proposals with your grant…' : 'Waiting for a grant…'}
          />
        </div>
      ) : proposalsQuery.isError ? (
        <div className="mc-panel p-4" role="alert">
          <p className="text-xs leading-relaxed text-text-2">
            The proposals read failed unexpectedly — nothing was shown.
          </p>
          <p className="mt-2 text-xs text-red">
            {proposalsQuery.error instanceof Error
              ? proposalsQuery.error.message
              : String(proposalsQuery.error)}
          </p>
          <button type="button" className="mc-btn mt-3" onClick={retry} disabled={!grant}>
            Retry
          </button>
        </div>
      ) : !state ? (
        <div className="mc-panel" aria-live="polite">
          <LoadingBlock label="Waiting for a response…" />
        </div>
      ) : state.kind === 'no_grant' ? (
        <Panel as="div" variant="section">
          <Notice tone="info">
            <div className="text-xs font-medium">No grant in this session</div>
            <p className="mt-1">
              Proposal reads are grant-gated. Paste the signed{' '}
              <span className="mc-value">X-Agency-Grant</span> value above to read the lattice;
              nothing is requested until then.
            </p>
          </Notice>
        </Panel>
      ) : state.kind === 'denied' ? (
        <Panel as="div" variant="section">
          <Notice tone="danger">
            <div className="text-xs font-medium">Grant refused (HTTP {state.status})</div>
            <p className="mt-1 break-words">{state.detail}</p>
            <p className="mt-2 mc-text-2xs opacity-90">
              This is a permission decision, not an outage. Re-mint the grant with{' '}
              <span className="mc-value">consensus-sign-grant</span> against the genesis the
              server loaded, then paste it above.
            </p>
          </Notice>
        </Panel>
      ) : state.kind === 'authority_unavailable' ? (
        <Panel as="div" variant="section">
          <Notice tone="warning">
            <div className="text-xs font-medium">Governance authority unavailable</div>
            <p className="mt-1 break-words">{state.detail}</p>
            <p className="mt-2 mc-text-2xs opacity-90">
              The server has no pinned genesis, grant ledger or committed BFT time, so it cannot
              verify any grant. This is a server configuration fact, not a refusal of yours.
            </p>
          </Notice>
        </Panel>
      ) : state.kind === 'proxy_unavailable' ? (
        <Panel as="div" variant="section">
          <Notice tone="warning">
            <div className="text-xs font-medium">Governance proxy unavailable</div>
            <p className="mt-1 break-words">{state.detail}</p>
            <p className="mt-2 mc-text-2xs opacity-90">
              This is a transport problem, not a permission decision. Start the main API with{' '}
              <span className="mc-value">agency start</span> on :8000, or open this page through
              the dev proxy (vite forwards <span className="mc-value">/v1</span> to :8000).
            </p>
          </Notice>
        </Panel>
      ) : state.kind === 'upstream_error' ? (
        <Panel as="div" variant="section">
          <Notice tone="danger">
            <div className="text-xs font-medium">
              Governance service error (HTTP {state.status})
            </div>
            <p className="mt-1 break-words">{state.detail}</p>
            <p className="mt-2 mc-text-2xs opacity-90">
              {state.status === 404
                ? 'The /v1 governance surface is not mounted on this origin, or the upstream does not expose this route.'
                : 'The upstream answered with an error; the grant itself was not refused.'}
            </p>
          </Notice>
        </Panel>
      ) : state.proposals.length > 0 ? (
        <ul className="space-y-3" aria-label="Open proposals">
          {ordered.map((proposal) => (
            <ProposalCard
              key={proposal.proposal_id}
              proposal={proposal}
              nowMs={nowMs}
              selected={proposal.proposal_id === selectedId}
              onOpen={setParam}
            />
          ))}
        </ul>
      ) : (
        <div className="mc-panel px-5 py-6 text-center text-xs text-text-3" role="status">
          No open proposals. Proposals appear here once submitted on the lattice (
          <span className="mc-value">POST /v1/governance/propose</span> stays grant+finality gated
          to writes by the owner).
        </div>
      )}

      {state?.kind === 'ok' ? (
        <div className="mc-caption flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>
            {state.proposals.length} proposal{state.proposals.length === 1 ? '' : 's'} in this read
          </span>
          <span>ordered by nearest deadline</span>
          <span>
            client read{' '}
            {formatDateTime(new Date(proposalsQuery.dataUpdatedAt).toISOString(), true)}
          </span>
        </div>
      ) : null}

      {selectedId && !selected ? (
        <Panel as="div" variant="section" data-testid="proposal-selection">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="mc-value break-all text-xs text-text-1">{selectedId}</div>
              <p className="mt-1 text-xs leading-relaxed text-text-2">{selectionExplanation}</p>
            </div>
            <button type="button" className="mc-btn flex-none" onClick={() => setParam(null)}>
              Clear selection
            </button>
          </div>
          {recorded ? <VerdictView verdict={recorded} proposalId={selectedId} /> : null}
        </Panel>
      ) : null}

      {selected ? (
        <Inspector
          open
          docked
          title="Proposal detail"
          testId="proposal-inspector"
          onClose={() => setParam(null)}
        >
          <ProposalDetail
            proposal={selected}
            nowMs={nowMs}
            verdict={shownVerdict}
            submitted={submitted}
            onRecorded={(verdict, identity) => {
              setVerdicts((previous) => ({ ...previous, [verdict.proposal_id]: verdict }))
              setLastVerdict(verdict)
              setSubmitted((previous) =>
                previous.includes(identity) ? previous : [...previous, identity],
              )
              // Read back the listing so a recorded ballot is reflected from
              // the server, never from local guesswork.
              void proposalsQuery.refetch()
            }}
          />
        </Inspector>
      ) : null}
    </section>
  )
}

export function LatticePage() {
  const govGrant = useAuth((s) => s.govGrant)

  return (
    <div className="space-y-4">
      <Header
        title="Lattice"
        detail="Governance: open proposals, affected parties, evidence, and real human ballots."
      />

      <Panel as="div" variant="section" className="flex items-start gap-3">
        <ShieldCheck size={15} className="mt-0.5 flex-none text-green" />
        <div className="min-w-0 text-xs leading-relaxed text-text-3">
          <span className="text-text-1">Real ballots only.</span> This panel is a transport and a
          verdict display: it shows the exact payload and signing command, accepts the envelope
          you signed on your own machine, and submits it to the backend for Ed25519 verification.
          It never signs, never defaults a decision, and holds no key material — every ballot is
          explicit human attestation (decision D-06). Local risk estimates are not peer
          decisions and never count as votes; they live on{' '}
          <Link className="mc-link" to="/evidence">
            Evidence
          </Link>
          .
        </div>
      </Panel>

      <GrantGate />
      <ProposalsPanel grant={govGrant} />
    </div>
  )
}
