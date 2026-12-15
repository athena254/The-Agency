import { useQuery } from '@tanstack/react-query'
import { RefreshCw, ScrollText } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { pilotErrorMessage, useCsrf } from '../api/pilot'
import { fetchForgeEvidence, type ForgeEvidenceRecord } from '../api/forgeRecords'
import { fetchObserveEvidence, type FindingView, type RiskView } from '../api/observe'
import { scopeKey, useScope } from '../components/Butler/queries'
import {
  Badge,
  EmptyState,
  LoadingBlock,
  Notice,
  PageHeader as Header,
  Row,
  StateBadge,
} from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'
import { useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Read-only view over the evidence store and legacy risk engine (observe
  surface). Risk scores are heuristics and are always labelled as such; a
  finding is never presented as verified without an independent check.
*/

export function EvidencePage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const evidence = useQuery({
    queryKey: scopeKey(scope, 'observe-evidence'),
    queryFn: () => fetchObserveEvidence(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 30_000,
  })
  // Forge deep links land here as ?evidence=&job=; the by-ID endpoint needs
  // both, so an evidence-only link renders an explicit incomplete state.
  const [params] = useSearchParams()
  const linkedEvidenceId = params.get('evidence')?.trim() ?? ''
  const linkedJobId = params.get('job')?.trim() ?? ''
  const forgeEvidence = useQuery({
    queryKey: [...scopeKey(scope, 'forge-evidence'), linkedEvidenceId, linkedJobId],
    queryFn: () => fetchForgeEvidence(csrf, linkedEvidenceId, linkedJobId),
    enabled: Boolean(token && csrf && linkedEvidenceId && linkedJobId),
    retry: false,
  })

  const view = evidence.data

  return (
    <div className="space-y-4">
      <Header
        title="Evidence"
        detail="Findings, execution receipts and risk assessments with honest verification status."
      />

      <Notice tone="warning">
        <ScrollText size={14} className="mt-0.5 flex-none" aria-hidden="true" />
        <span>
          Risk scoring is the legacy heuristic engine — indicative only, never authorization.
          Writes to the evidence store remain peer-authority gated.
        </span>
      </Notice>

      <div className="flex items-center justify-end gap-2">
        <span className="mc-value text-xs text-text-3" aria-live="polite">
          {view?.available
            ? `${view.total} findings · ${view.assessed} assessed · max impact ${
                view.max_score === null ? '—' : view.max_score.toFixed(3)
              } · window up to ${view.limit || 100} findings`
            : ''}
        </span>
        <button
          type="button"
          className="mc-icon-btn"
          onClick={() => evidence.refetch()}
          disabled={evidence.isFetching || !token}
          aria-label="Refresh evidence"
        >
          <RefreshCw size={13} className={evidence.isFetching ? 'animate-spin' : ''} />
        </button>
      </div>

      {linkedEvidenceId ? (
        <ForgeEvidencePanel
          evidenceId={linkedEvidenceId}
          jobId={linkedJobId}
          record={forgeEvidence.data ?? null}
          pending={Boolean(token && forgeEvidence.isPending && linkedJobId)}
          error={forgeEvidence.error}
          retry={() => void forgeEvidence.refetch()}
        />
      ) : null}

      {view?.available ? <EvidenceSummary view={view} /> : null}

      <PilotGate>
        <EvidenceBody
          view={evidence.data}
          error={evidence.error}
          pending={evidence.isPending}
          retry={() => evidence.refetch()}
        />
      </PilotGate>
    </div>
  )
}

function ForgeEvidencePanel({
  evidenceId,
  jobId,
  record,
  pending,
  error,
  retry,
}: {
  evidenceId: string
  jobId: string
  record: ForgeEvidenceRecord | null
  pending: boolean
  error: unknown
  retry: () => void
}) {
  return (
    <section className="mc-panel px-5 py-4" data-testid="forge-evidence" aria-label="Linked Forge evidence">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h2 className="mc-card-title">Linked Forge evidence</h2>
        <Badge tone="muted">{evidenceId.slice(0, 12)}</Badge>
        {record?.kind ? <Badge tone="signal">{record.kind}</Badge> : null}
      </div>
      {!jobId ? (
        <Notice tone="warning">
          This evidence link is incomplete — the owning Forge job ID is missing, so the record cannot be
          read. Open the job from Forge and follow its evidence link.
        </Notice>
      ) : pending ? (
        <LoadingBlock label="Loading Forge evidence…" />
      ) : error ? (
        <div className="mc-notice mc-notice-warning" role="alert">
          <span>Forge evidence unavailable: {pilotErrorMessage(error)}</span>
          <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
            Retry
          </button>
        </div>
      ) : !record ? (
        <EmptyState
          title="Forge evidence not found"
          detail={`No evidence record ${evidenceId} is bound to job ${jobId}. It may belong to a different job or have been retired.`}
        />
      ) : (
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
          <Row label="Evidence ID" value={record.evidence_id ?? evidenceId} />
          <Row label="Forge job" value={record.job_id ?? jobId} />
          <Row label="Kind" value={record.kind ?? 'not reported'} />
          <Row label="Gate" value={record.gate ?? 'not reported'} />
          <Row label="Created" value={record.created_at ? formatDateTime(record.created_at, true) : 'not reported'} />
          <Row label="Candidate SHA" value={record.candidate_sha ?? 'not reported'} />
          {Object.entries(record.fields).map(([key, value]) => (
            <Row key={key} label={key.replace(/_/g, ' ')} value={value} />
          ))}
        </dl>
      )}
    </section>
  )
}

function EvidenceSummary({ view }: { view: RiskView }) {
  const rows: [string, Record<string, number>][] = [
    ['Severity', view.by_severity],
    ['Verification', view.by_verification_status],
    ['Risk category', view.by_risk_category],
  ]
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      {rows.map(([label, counts]) => (
        <div key={label} className="mc-panel px-4 py-3">
          <div className="mc-label mb-2">{label}</div>
          <div className="flex flex-wrap gap-1.5">
            {Object.entries(counts).length === 0 ? (
              <span className="mc-value text-[11px] text-text-3">none recorded</span>
            ) : (
              Object.entries(counts).map(([key, count]) => (
                <Badge key={key} tone="muted">
                  {key} · {count}
                </Badge>
              ))
            )}
          </div>
        </div>
      ))}
    </div>
  )
}

function EvidenceBody({
  view,
  error,
  pending,
  retry,
}: {
  view: RiskView | undefined
  error: unknown
  pending: boolean
  retry: () => void
}) {
  if (pending) {
    return (
      <div className="mc-panel px-5 py-10 text-center text-sm text-text-3" role="status">
        Loading findings…
      </div>
    )
  }
  if (error) {
    return (
      <div className="mc-notice mc-notice-warning" role="alert">
        <span>Evidence unavailable: {pilotErrorMessage(error)}</span>
        <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
          Retry
        </button>
      </div>
    )
  }
  if (!view?.available) {
    const reason = view?.reason?.trim()
    const detail =
      !reason || reason === 'unavailable'
        ? 'The evidence source is unavailable right now, so no findings are shown rather than sample data. Retry once the source responds.'
        : `Evidence is not available: ${reason}`
    return (
      <div className="mc-notice mc-notice-warning" role="alert">
        <span>{detail}</span>
        <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
          Retry
        </button>
      </div>
    )
  }
  if (view.findings.length === 0) {
    return (
      <div className="mc-panel">
        <EmptyState
          title="No findings recorded"
          detail="Execution findings and risk assessments will appear here as tasks run."
        />
      </div>
    )
  }

  return (
    <ul className="space-y-3">
      {view.findings.map((finding) => (
        <FindingRow key={finding.id} finding={finding} />
      ))}
    </ul>
  )
}

function FindingRow({ finding }: { finding: FindingView }) {
  return (
    <li className="mc-panel px-5 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="truncate text-sm text-text-1" title={finding.evidence}>
          {finding.target}
        </span>
        {finding.severity ? <StateBadge state={finding.severity} /> : null}
        <StateBadge state={finding.verification_status} />
        <Badge tone="muted">{finding.strongest_level ?? 'LEVEL_0_HYPOTHESIS'}</Badge>
        <span className="mc-value ml-auto text-[11px] text-text-3">
          {finding.risk_category} · exposure {finding.risk_exposure.toFixed(2)}
        </span>
      </div>
      <p className="mc-body mt-2 line-clamp-2 text-xs">{finding.evidence}</p>
      <div className="mc-caption mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
        {finding.affected_component ? <span>component: {finding.affected_component}</span> : null}
        <span>confidence {finding.confidence.toFixed(2)}</span>
        <span>evidence entries {finding.evidence_count}</span>
        {finding.timestamp ? (
          <span
            title={formatDateTime(finding.timestamp, true)}
          >
            {formatAge(finding.timestamp)} ago
          </span>
        ) : null}
        {finding.provenance_source ? <span>source: {finding.provenance_source}</span> : null}
      </div>
    </li>
  )
}
