import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router-dom'
import { RefreshCw, ScrollText } from 'lucide-react'
import { isPilotAuthFailure, pilotErrorMessage, useCsrf } from '../api/pilot'
import {
  fetchForgeEvidence,
  type ForgeEvidenceCheck,
  type ForgeEvidenceRecord,
} from '../api/forgeRecords'
import {
  evidenceWindowLimited,
  fetchObserveEvidence,
  type FindingView,
  type RiskView,
} from '../api/observe'
import { scopeKey, useScope } from '../components/Butler/queries'
import { selectionForLocation } from '../lib/surfaces'
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Notice,
  PageHeader as Header,
  Panel,
  Row,
  StateBadge,
  type Tone,
} from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'
import { useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Evidence is two separate things, never merged: findings from the local
  evidence store (with the legacy heuristic risk assessment) and exact Forge
  build receipts opened by a `?job=…&evidence=…` link.

  Risk scores are indicative only and can never confer authority: a gate pass
  is not an approval and a risk score is not a permission. Every unavailable,
  empty, limited or revoked state is stated as itself; no state falls back to
  some other record.
*/

/** Newest first, stable by ID; a finding without a timestamp sorts last. */
function timeOrdered(findings: readonly FindingView[]): FindingView[] {
  return [...findings].sort((left, right) => {
    const leftTime = left.timestamp ? Date.parse(left.timestamp) : Number.NaN
    const rightTime = right.timestamp ? Date.parse(right.timestamp) : Number.NaN
    const leftValid = Number.isFinite(leftTime)
    const rightValid = Number.isFinite(rightTime)
    if (leftValid && rightValid && leftTime !== rightTime) return rightTime - leftTime
    if (leftValid !== rightValid) return leftValid ? -1 : 1
    return left.id.localeCompare(right.id)
  })
}

/**
 * Client-side search over the loaded findings window. The server exposes no
 * findings search, so this filters what was actually returned and is always
 * labelled as a loaded-window filter - never as a whole-store search.
 */
function matchesFinding(finding: FindingView, query: string): boolean {
  const needle = query.trim().toLowerCase()
  if (!needle) return true
  const fields = [
    finding.id,
    finding.target,
    finding.evidence,
    finding.provenance_source,
    finding.provenance_agent,
    finding.affected_component,
    finding.severity,
    finding.verification_status,
    finding.risk_category,
    finding.strongest_level,
    finding.methodology,
  ]
  return fields.some((value) => value?.toLowerCase().includes(needle))
}

function riskTone(category: string): Tone {
  switch (category.toLowerCase()) {
    case 'critical':
    case 'high':
      return 'red'
    case 'medium':
      return 'amber'
    case 'low':
      return 'neutral'
    default:
      return 'muted'
  }
}

function checkTone(result: string): Tone {
  const value = result.toUpperCase()
  if (value === 'PASS' || value === 'PASSED' || value === 'OK') return 'green'
  if (value === 'FAIL' || value === 'FAILED') return 'red'
  return 'amber'
}

export function EvidencePage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const location = useLocation()
  // The shared selection contract validates the record link (shape, surface,
  // authority). `job` is a qualifier of an evidence link, not a record link.
  const resolution = selectionForLocation(location.pathname, location.search, {
    ownerToken: Boolean(token),
  })
  const jobId = new URLSearchParams(location.search).get('job')?.trim() ?? ''
  const evidenceId = resolution.selection?.id ?? resolution.problem?.id ?? ''
  const linkInvalid = resolution.problem?.state === 'invalid_id'
  const hasEvidenceParam = new URLSearchParams(location.search).has('evidence')

  const evidence = useQuery({
    queryKey: scopeKey(scope, 'observe-evidence'),
    queryFn: () => fetchObserveEvidence(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 30_000,
  })
  const forgeEvidence = useQuery({
    queryKey: [...scopeKey(scope, 'forge-evidence'), evidenceId, jobId],
    queryFn: () => fetchForgeEvidence(csrf, evidenceId, jobId),
    enabled: Boolean(token && csrf && evidenceId && jobId && !linkInvalid),
    retry: false,
  })

  const view = evidence.data

  return (
    <div className="space-y-6">
      <Header
        title="Evidence"
        detail="Findings from the evidence store and exact Forge build receipts, each with its own verification state."
      />

      <Notice tone="warning">
        <ScrollText size={14} className="mt-0.5 flex-none" aria-hidden="true" />
        <span>
          Risk scoring is the legacy heuristic engine: indicative only, never authorization.
          A passing gate is evidence, not approval, and writes to the evidence store remain
          peer-authority gated.
        </span>
      </Notice>

      <p className="mc-caption" data-testid="risk-vs-peer">
        Risk numbers here are local heuristic estimates over findings - never peer
        decisions, votes or approvals.{' '}
        <Link className="mc-link" to="/lattice">
          Peer governance decisions are on Lattice
        </Link>
        .
      </p>

      <ReceiptsSection
        hasEvidenceParam={hasEvidenceParam}
        hasJobParam={jobId.length > 0}
        evidenceId={evidenceId}
        jobId={jobId}
        linkInvalid={linkInvalid}
        locked={!token}
        record={forgeEvidence.data ?? null}
        pending={Boolean(token && csrf) && forgeEvidence.isPending}
        error={forgeEvidence.error}
        retry={() => void forgeEvidence.refetch()}
      />

      <FindingsSection
        view={view}
        error={evidence.error}
        pending={evidence.isPending}
        retry={() => void evidence.refetch()}
        refreshing={evidence.isFetching}
        canRefresh={Boolean(token)}
      />
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Forge build receipts                                               */
/* ------------------------------------------------------------------ */

function ReceiptsSection({
  hasEvidenceParam,
  hasJobParam,
  evidenceId,
  jobId,
  linkInvalid,
  locked,
  record,
  pending,
  error,
  retry,
}: {
  hasEvidenceParam: boolean
  hasJobParam: boolean
  evidenceId: string
  jobId: string
  linkInvalid: boolean
  locked: boolean
  record: ForgeEvidenceRecord | null
  pending: boolean
  error: unknown
  retry: () => void
}) {
  return (
    <section aria-labelledby="evidence-receipts-title" data-testid="evidence-receipts">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 id="evidence-receipts-title" className="mc-card-title">
          Build receipts
        </h2>
        <span className="mc-caption">Opened by an exact link from Forge</span>
      </div>
      {!hasEvidenceParam && !hasJobParam ? (
        <Panel variant="section">
          <EmptyState
            title="No build receipt selected"
            detail="Receipts open from a Forge check, attempt or gate link. A receipt link carries both the Forge job and the evidence ID."
          />
        </Panel>
      ) : !hasEvidenceParam ? (
        <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="mc-card-title">Incomplete evidence link</h3>
            <Badge tone="amber">Evidence ID missing</Badge>
          </div>
          <p className="mc-body">
            This link names Forge job {jobId} but no evidence ID, so no receipt is opened.
            Follow the job&apos;s own evidence link from Forge.
          </p>
        </Panel>
      ) : linkInvalid ? (
        <Panel variant="section" data-testid="forge-evidence">
          <p className="mc-body" role="alert">
            This evidence link is not valid. Nothing was opened; the link explanation names
            the requested value.
          </p>
        </Panel>
      ) : !jobId ? (
        <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="mc-card-title">Incomplete evidence link</h3>
            <Badge tone="amber">Job ID missing</Badge>
          </div>
          <p className="mc-body">
            Evidence {evidenceId || '(empty)'} cannot be read without its owning Forge job ID.
            Open the job from Forge and follow its evidence link, or add the job ID to this URL.
          </p>
        </Panel>
      ) : locked ? (
        <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="mc-card-title">Linked Forge evidence</h3>
            <Badge tone="muted">{evidenceId.slice(0, 12)}</Badge>
          </div>
          <Notice tone="info">
            The owner token is required to read this receipt.{' '}
            <Link className="mc-link" to="/settings">
              Unlock in Settings
            </Link>
            .
          </Notice>
        </Panel>
      ) : pending ? (
        <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="mc-card-title">Linked Forge evidence</h3>
            <Badge tone="muted">{evidenceId.slice(0, 12)}</Badge>
          </div>
          <LoadingBlock label="Loading Forge evidence…" />
        </Panel>
      ) : error ? (
        isPilotAuthFailure(error) ? (
          <RevokedReceipt evidenceId={evidenceId} jobId={jobId} record={record} retry={retry} />
        ) : (
          <Panel variant="section" data-testid="forge-evidence">
            <ErrorBlock
              title="Evidence source unavailable"
              detail={pilotErrorMessage(error)}
              onRetry={retry}
            />
          </Panel>
        )
      ) : !record ? (
        <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
          <div className="mb-2 flex flex-wrap items-center gap-2">
            <h3 className="mc-card-title">Linked Forge evidence</h3>
            <Badge tone="muted">{evidenceId.slice(0, 12)}</Badge>
          </div>
          <EmptyState
            title="Forge evidence not found"
            detail={`No evidence record ${evidenceId} is bound to job ${jobId}. It may be unknown, belong to another job, or have been retired.`}
          />
        </Panel>
      ) : (
        <ReceiptDetail record={record} evidenceId={evidenceId} jobId={jobId} onRecheck={retry} />
      )}
    </section>
  )
}

/**
 * A 401/403 keeps the requested identity (and any already-read record) on
 * screen, marked as revoked, instead of pretending the record never existed.
 */
function RevokedReceipt({
  evidenceId,
  jobId,
  record,
  retry,
}: {
  evidenceId: string
  jobId: string
  record: ForgeEvidenceRecord | null
  retry: () => void
}) {
  if (record) {
    return <ReceiptDetail record={record} evidenceId={evidenceId} jobId={jobId} onRecheck={retry} revoked />
  }
  return (
    <Panel variant="section" data-testid="forge-evidence" aria-label="Linked Forge evidence">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h3 className="mc-card-title">Linked Forge evidence</h3>
        <Badge tone="red">Access revoked</Badge>
      </div>
      <p className="mc-body">
        The owner credential no longer authorizes this receipt, so its values cannot be read.
        The requested identity is kept below; nothing else was opened.
      </p>
      <dl className="mt-3 space-y-2">
        <Row label="Evidence ID" value={evidenceId} />
        <Row label="Forge job" value={jobId} />
      </dl>
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="mc-btn" onClick={retry}>
          Recheck access
        </button>
        <Link className="mc-btn" to="/settings">
          Unlock in Settings
        </Link>
      </div>
    </Panel>
  )
}

function ReceiptDetail({
  record,
  evidenceId,
  jobId,
  onRecheck,
  revoked = false,
}: {
  record: ForgeEvidenceRecord
  evidenceId: string
  jobId: string
  onRecheck: () => void
  revoked?: boolean
}) {
  const created = record.created_at
  const returnJob = record.job_id ?? jobId
  return (
    <Panel
      variant="section"
      data-testid="forge-evidence"
      aria-label="Linked Forge evidence"
      className="space-y-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="mc-card-title">Linked Forge evidence</h3>
        <Badge tone="signal">Forge</Badge>
        <Badge tone="muted">{record.kind ?? 'kind not reported'}</Badge>
        <Badge tone="muted">Job {returnJob.slice(0, 12)}</Badge>
        {revoked ? <Badge tone="red">Access revoked · last read</Badge> : null}
      </div>

      {revoked ? (
        <Notice tone="danger">
          These values are the last authorized read. They are shown for traceability only and
          may be stale; recheck access before relying on them.
        </Notice>
      ) : null}

      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        <Row label="Evidence ID" value={record.evidence_id ?? evidenceId} />
        <Row
          label="Forge job"
          value={
            <Link className="mc-link" to={`/forge?job=${encodeURIComponent(returnJob)}`}>
              {returnJob}
            </Link>
          }
        />
        <Row label="Verification kind" value={record.kind ?? 'not reported'} />
        <Row label="Gate" value={record.gate ?? 'not reported'} />
        <Row label="Candidate SHA" value={record.candidate_sha ?? 'not reported'} />
        <Row
          label="Created"
          value={created ? formatDateTime(created, true) : 'not reported'}
        />
        <Row
          label="Freshness"
          value={created ? `${formatAge(created)} ago` : 'not reported'}
        />
        <Row label="Provenance" value="Forge record store · owner-scoped read" />
        {Object.entries(record.fields).map(([key, value]) => (
          <Row key={key} label={key.replace(/_/g, ' ')} value={value} />
        ))}
      </dl>

      <div>
        <div className="mc-meta mb-2">Checks</div>
        {record.checks.length ? (
          <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Receipt checks">
            <table className="w-full text-left" data-testid="forge-evidence-checks">
              <caption className="sr-only">Checks recorded on this evidence receipt</caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Check</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Result</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Candidate SHA</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Time</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {record.checks.map((check: ForgeEvidenceCheck, index) => (
                  <tr key={`${check.name}-${index}`}>
                    <td className="px-2 py-2 text-xs text-text-1">{check.name}</td>
                    <td className="px-2 py-2 text-xs">
                      {check.explicitly_not_run ? (
                        <Badge tone="muted">Not run</Badge>
                      ) : check.result ? (
                        <Badge tone={checkTone(check.result)}>{check.result}</Badge>
                      ) : (
                        <span className="mc-caption">Result not reported</span>
                      )}
                    </td>
                    <td className="px-2 py-2 mc-value mc-text-xs text-text-2">
                      {check.candidate_sha ?? '—'}
                    </td>
                    <td className="px-2 py-2 mc-value mc-text-xs text-text-3">
                      {check.at ?? '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="mc-caption">
            No per-check rows were recorded on this receipt. That is not a pass.
          </p>
        )}
      </div>

      {record.missing_evidence.length ? (
        <Notice tone="warning">
          Missing evidence (failed, skipped or not run): {record.missing_evidence.join(', ')}.
          These checks cannot count as proof.
        </Notice>
      ) : null}
      {record.caveats.length ? (
        <p className="mc-caption">Caveats: {record.caveats.join(', ')}</p>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <Link className="mc-btn" to={`/forge?job=${encodeURIComponent(returnJob)}&tab=gates`}>
          Return to Forge job
        </Link>
        <button type="button" className="mc-btn" onClick={onRecheck}>
          <RefreshCw size={13} aria-hidden="true" /> Recheck receipt
        </button>
        <Link className="mc-btn" to="/evidence">
          Close receipt
        </Link>
      </div>
    </Panel>
  )
}

/* ------------------------------------------------------------------ */
/* Findings                                                           */
/* ------------------------------------------------------------------ */

function FindingsSection({
  view,
  error,
  pending,
  retry,
  refreshing,
  canRefresh,
}: {
  view: RiskView | undefined
  error: unknown
  pending: boolean
  retry: () => void
  refreshing: boolean
  canRefresh: boolean
}) {
  const findings = useMemo(() => timeOrdered(view?.findings ?? []), [view])
  // The search is local state: a refetch keeps the query, and switching panels
  // never loses it while this page stays mounted.
  const [search, setSearch] = useState('')
  const matches = useMemo(
    () => findings.filter((finding) => matchesFinding(finding, search)),
    [findings, search],
  )
  const searching = search.trim().length > 0
  return (
    <section aria-labelledby="evidence-findings-title" data-testid="evidence-findings">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 id="evidence-findings-title" className="mc-card-title">
          Findings
        </h2>
        <button
          type="button"
          className="mc-icon-btn"
          onClick={retry}
          disabled={!canRefresh || refreshing}
          aria-label="Refresh findings"
        >
          <RefreshCw size={13} className={refreshing ? 'animate-spin' : ''} aria-hidden="true" />
        </button>
      </div>

      <PilotGate>
        <div className="space-y-3">
          {view?.available ? <FindingsSummary view={view} /> : null}
          {view?.available ? (
            <div className="flex flex-wrap items-center gap-2">
              <label htmlFor="evidence-search" className="sr-only">
                Search findings
              </label>
              <input
                id="evidence-search"
                type="search"
                className="mc-input max-w-xs"
                placeholder="Search findings…"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
              {searching ? (
                <button type="button" className="mc-btn" onClick={() => setSearch('')}>
                  Clear search
                </button>
              ) : null}
              <span className="mc-caption" data-testid="evidence-search-count">
                {searching
                  ? `${matches.length} of ${findings.length} loaded findings`
                  : `${findings.length} loaded findings`}
              </span>
              {searching ? (
                <span className="mc-caption">
                  filters the loaded window only (the server returns at most {view.limit})
                </span>
              ) : null}
            </div>
          ) : null}
          <FindingsBody
            view={view}
            findings={matches}
            loaded={findings.length}
            searching={searching}
            onClearSearch={() => setSearch('')}
            error={error}
            pending={pending}
            retry={retry}
          />
        </div>
      </PilotGate>
    </section>
  )
}

function FindingsSummary({ view }: { view: RiskView }) {
  const groups: [string, Record<string, number>][] = [
    ['Verification', view.by_verification_status],
    ['Severity', view.by_severity],
    ['Risk category', view.by_risk_category],
  ]
  return (
    <Panel as="div" variant="toolbar" aria-label="Finding summary">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="mc-value text-xs text-text-2">{view.total} findings</span>
        <span className="mc-caption">
          {view.assessed} assessed · {view.unassessed} unassessed · max indicative impact{' '}
          {view.max_score === null ? '—' : view.max_score.toFixed(3)}
        </span>
      </div>
      <div className="mt-2 space-y-1">
        {groups.map(([label, counts]) => (
          <div key={label} className="flex flex-wrap items-center gap-1.5">
            <span className="mc-meta w-24 flex-none">{label}</span>
            {Object.entries(counts).length === 0 ? (
              <span className="mc-caption">none recorded</span>
            ) : (
              Object.entries(counts).map(([key, count]) => (
                <Badge key={key} tone={label === 'Risk category' ? riskTone(key) : 'muted'}>
                  {key} · {count}
                </Badge>
              ))
            )}
          </div>
        ))}
      </div>
    </Panel>
  )
}

function FindingsBody({
  view,
  findings,
  loaded,
  searching,
  onClearSearch,
  error,
  pending,
  retry,
}: {
  view: RiskView | undefined
  findings: FindingView[]
  loaded: number
  searching: boolean
  onClearSearch: () => void
  error: unknown
  pending: boolean
  retry: () => void
}) {
  if (pending) return <LoadingBlock label="Loading findings…" />
  if (error) {
    return (
      <ErrorBlock
        title="Evidence source unavailable"
        detail={pilotErrorMessage(error)}
        onRetry={retry}
      />
    )
  }
  if (!view?.available) {
    const reason = view?.reason?.trim()
    return (
      <ErrorBlock
        title="Evidence source unavailable"
        detail={
          !reason || reason === 'unavailable'
            ? 'The evidence source did not answer, so no findings are shown rather than sample data.'
            : `The evidence source is unavailable: ${reason}`
        }
        onRetry={retry}
      />
    )
  }
  const limited = evidenceWindowLimited(view)
  return (
    <>
      <p className="mc-caption" data-testid="evidence-window">
        {limited
          ? `Limited window: the newest ${loaded} of at most ${view.limit}. Older findings may exist outside this window and are not counted.`
          : `Window: ${loaded} findings, below the ${view.limit} limit.`}
      </p>
      {findings.length === 0 && searching ? (
        <Panel variant="section">
          <EmptyState
            title="No findings match"
            detail={`Nothing in the ${loaded} loaded findings matches this search. The search covers the loaded window only - older findings may exist outside it.`}
            action={
              <button type="button" className="mc-btn" onClick={onClearSearch}>
                Clear search
              </button>
            }
          />
        </Panel>
      ) : findings.length === 0 ? (
        <Panel variant="section">
          <EmptyState
            title="No findings recorded"
            detail="The evidence source answered successfully with no findings. Build receipts still open from their Forge links."
          />
        </Panel>
      ) : (
        <ul className="space-y-3" data-testid="evidence-findings-list">
          {findings.map((finding) => (
            <FindingRow key={finding.id} finding={finding} />
          ))}
        </ul>
      )}
    </>
  )
}

function FindingRow({ finding }: { finding: FindingView }) {
  const source = finding.provenance_source ?? 'source not reported'
  const ordered = finding.timestamp ? formatDateTime(finding.timestamp, true) : 'time not reported'
  return (
    <li className="mc-panel px-5 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="truncate text-sm text-text-1" title={finding.evidence}>
          {finding.target}
        </span>
        {finding.severity ? <StateBadge state={finding.severity} /> : null}
        <Badge tone="muted">verification · {finding.verification_status}</Badge>
        <Badge tone="muted">level · {finding.strongest_level ?? 'LEVEL_0_HYPOTHESIS'}</Badge>
        <Badge tone={riskTone(finding.risk_category)}>risk · {finding.risk_category}</Badge>
        <span className="mc-value ml-auto mc-text-xs text-text-3">
          exposure {finding.risk_exposure.toFixed(2)} · indicative only
        </span>
      </div>
      <p className="mc-body mt-2 line-clamp-2 text-xs">{finding.evidence}</p>
      <div className="mc-caption mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
        <span>source: {source}</span>
        {finding.provenance_agent ? <span>agent: {finding.provenance_agent}</span> : null}
        {finding.affected_component ? <span>component: {finding.affected_component}</span> : null}
        <span>confidence {finding.confidence.toFixed(2)}</span>
        <span>evidence entries {finding.evidence_count}</span>
        <span title={ordered}>{formatAge(finding.timestamp)} ago</span>
      </div>
      <p className="mc-caption mt-1">
        Risk is a heuristic assessment, not a permission or an approval.
      </p>
    </li>
  )
}
