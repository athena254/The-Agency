import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { api, isAuthRequired, type HealthResponse } from '../api/client'
import { fetchCapabilities, fetchForgeStatus, fetchTasks, useCsrf } from '../api/pilot'
import { fetchObserveOverview as fetchOverview } from '../api/observe'
import { fetchPlanningItems, failureLabel, type OwnerCapabilities } from '../api/planning'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useAuth } from '../stores/auth'
import { Badge, EmptyState, ErrorBlock, LoadingBlock, Notice, PageHeader, Panel } from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'
import { CapabilitiesPanel, SpendingPanel } from './PilotOverview'

/*
  Dashboard reads several independent sources. An unavailable source hides only
  its own section and removes the authoritative-count guarantee for attention.
*/

interface AttentionItem {
  key: string
  kind: 'task' | 'forge' | string
  title: string
  reason: string
  at: string | null
  href: string
}

interface AttentionSource {
  label: string
  available: boolean
  reason: string | null
}

/**
 * One Butler label for the runtime panel. In the single-owner pilot the pilot
 * service owns the Butler: /api/health ORs pilot_started into `butler`, while
 * Observability reports the raw butler_started=false + pilot_started=true, so
 * repeating the raw `butler` word here would contradict that page.
 */
function butlerConnectionLabel({
  hasToken,
  modeKnown,
  pilotMode,
  health,
}: {
  hasToken: boolean
  modeKnown: boolean
  pilotMode: boolean
  health: { isPending: boolean; isError: boolean; error: unknown; status?: string; butler?: string }
}): string {
  if (!hasToken) return 'not reported'
  if (health.isPending) return 'checking…'
  if (health.isError) {
    return isAuthRequired(health.error) ? 'owner token required' : 'unreachable'
  }
  if (!modeKnown) return 'hosting mode not reported'
  if (pilotMode) {
    if (health.status === 'ok') return 'Pilot service hosts Butler'
    if (health.status === 'starting') return 'Pilot service starting'
    return 'Pilot service degraded'
  }
  return health.butler ?? 'not reported'
}

export function DashboardPage() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const tokenVerified = useAuth((s) => s.tokenVerified)
  const csrf = useCsrf()
  const health = useQuery({
    queryKey: scopeKey(scope, 'health'),
    queryFn: () => api.get<HealthResponse>('/api/health'),
    // Locked: do not poll a 401-gated surface; the panel names the lock instead.
    enabled: Boolean(token),
    refetchInterval: 10_000,
  })
  const overview = useQuery({
    queryKey: scopeKey(scope, 'observe-overview'),
    queryFn: () => fetchOverview(csrf, 50),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
  })
  const tasks = useQuery({
    queryKey: scopeKey(scope, 'pilot-tasks'),
    queryFn: () => fetchTasks(csrf, 50),
    enabled: Boolean(token),
    refetchInterval: 15_000,
  })
  const planning = useQuery({
    queryKey: scopeKey(scope, 'planning-items'),
    queryFn: () => fetchPlanningItems(csrf, { limit: 50 }),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
  })
  const forge = useQuery({
    queryKey: scopeKey(scope, 'pilot-forge-status'),
    queryFn: () => fetchForgeStatus(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
  })
  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf) as Promise<OwnerCapabilities>,
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })

  const attention = useMemo<AttentionItem[]>(() => {
    const items: AttentionItem[] = []
    const snapshot = overview.data
    const ownerTasks = snapshot?.owner.available ? snapshot.owner.tasks : []
    for (const task of ownerTasks) {
      if (task.uncertain || task.error_code || ['UNCERTAIN', 'DENIED', 'FAILED'].includes(task.state)) {
        items.push({
          key: `task:${task.task_id}`,
          kind: 'task',
          title: task.task_id,
          reason: task.error_code ?? `Reported state ${task.state} with uncertainty ${String(task.uncertain)}.`,
          at: task.updated_at ?? task.created_at,
          href: `/tasks?task=${encodeURIComponent(task.task_id)}`,
        })
      }
    }
    const observedTasks = snapshot?.tasks.available ? snapshot.tasks.tasks : []
    for (const task of observedTasks) {
      if (['blocked', 'uncertain', 'failed', 'denied'].includes(task.status.toLowerCase())) {
        items.push({
          key: `task:${task.task_id}`,
          kind: 'task',
          title: task.title || task.task_id,
          reason: task.error ?? `Reported status ${task.status}.`,
          at: task.updated_at ?? task.created_at,
          href: `/tasks?task=${encodeURIComponent(task.task_id)}`,
        })
      }
    }
    for (const job of forge.data?.status.recent ?? []) {
      const state = String(job.state).toUpperCase()
      if (['BLOCKED', 'UNCERTAIN', 'AWAITING_HUMAN'].includes(state)) {
        items.push({
          key: `forge:${job.job_id}`,
          kind: 'forge',
          title: job.title || job.job_id,
          reason:
            state === 'AWAITING_HUMAN'
              ? 'Pending human decision'
              : state === 'BLOCKED'
                ? 'Blocked work'
                : 'Uncertain outcome',
          at: job.updated_at,
          href: `/forge?job=${encodeURIComponent(job.job_id)}`,
        })
      }
    }
    const unique = new Map(items.map((item) => [item.key, item]))
    return [...unique.values()].sort((a, b) => (b.at ?? '').localeCompare(a.at ?? ''))
  }, [forge.data, overview.data])

  // A count is authoritative only when every named attention source (owner
  // snapshot, observed task ledger, recent Forge jobs) completed a successful
  // read. A local subset is reported as "N shown", never rounded to a total,
  // and a missing source is never converted to zero.
  const attentionSources = useMemo<AttentionSource[]>(() => {
    if (!token) return []
    const snapshot = overview.data
    const overviewReason = overview.error
      ? failureLabel(overview.error)
      : snapshot
        ? null
        : 'not loaded yet'
    const ownerReason = overviewReason
      ? overviewReason
      : snapshot?.owner.available
        ? null
        : (snapshot?.owner.reason ?? 'not collected')
    const tasksReason = overviewReason
      ? overviewReason
      : snapshot?.tasks.available
        ? null
        : (snapshot?.tasks.reason ?? 'not collected')
    return [
      {
        label: 'Owner snapshot',
        available: !overview.error && Boolean(snapshot?.owner.available),
        reason: ownerReason,
      },
      {
        label: 'Observed tasks',
        available: !overview.error && Boolean(snapshot?.tasks.available),
        reason: tasksReason,
      },
      {
        label: 'Forge jobs',
        available: Boolean(forge.data) && !forge.error,
        reason: forge.error ? failureLabel(forge.error) : forge.data ? null : 'not loaded yet',
      },
    ]
  }, [token, overview.data, overview.error, forge.data, forge.error])
  const attentionComplete =
    attentionSources.length > 0 && attentionSources.every((source) => source.available)
  const unavailableSources = attentionSources.filter((source) => !source.available)
  const attentionLimited = Boolean(token && !attentionComplete)
  // Items actually rendered below: error blocks take precedence over the list.
  const shownAttention =
    token && !overview.error && !forge.error && !overview.isPending ? attention : []
  const activeTasks = (tasks.data?.tasks ?? []).filter((task) =>
    ['RUNNING', 'ADMITTED'].includes(String(task.state).toUpperCase()),
  )
  const activePlanning = (planning.data?.items ?? []).filter((item) => item.status === 'in_progress')
  const recentJobs = forge.data?.status.recent ?? []
  const threads = overview.data?.owner.available ? overview.data.owner.threads.slice(0, 5) : []
  const findings = overview.data?.evidence.available ? overview.data.evidence.findings.slice(0, 3) : []
  const refresh = () => {
    if (token) {
      void health.refetch()
      void overview.refetch()
      void tasks.refetch()
      void planning.refetch()
      void forge.refetch()
    }
  }

  return (
    <div className="space-y-5">
      <PageHeader title="Mission control" detail="Owner workspace: connection, work needing a decision, and links into each surface." />

      <Panel
        variant="section"
        className="flex flex-wrap items-center gap-x-6 gap-y-3"
        aria-label="Runtime status"
      >
        <div>
          <div className="mc-meta">Connection</div>
          <div className="text-sm text-text-1" aria-live="polite">
            {!token
              ? 'Owner token required'
              : health.isPending
                ? 'Checking runtime'
                : health.isError
                  ? isAuthRequired(health.error)
                    ? 'Owner token required'
                    : 'Runtime unreachable'
                  : health.data?.status === 'ok'
                    ? 'Runtime healthy'
                    : health.data?.status === 'starting'
                      ? 'Pilot starting'
                      : 'Runtime degraded'}
          </div>
        </div>
        <div>
          <div className="mc-meta">Owner mode</div>
          <div className="text-sm text-text-1">
            {tokenVerified
              ? `Connected · ${capabilities.data?.mode ?? 'mode not reported'}`
              : token
                ? 'Token present — not verified'
                : 'Not connected'}
          </div>
        </div>
        <div>
          <div className="mc-meta">Butler</div>
          <div className="text-sm text-text-1">
            {butlerConnectionLabel({
              hasToken: Boolean(token),
              modeKnown: capabilities.data !== undefined,
              pilotMode: capabilities.data?.mode === 'single_owner_pilot',
              health: {
                isPending: health.isPending,
                isError: health.isError,
                error: health.error,
                status: health.data?.status,
                butler: health.data?.butler,
              },
            })}
          </div>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <button type="button" className="mc-icon-btn" onClick={refresh} aria-label="Refresh dashboard">
            <RefreshCw size={14} className={health.isFetching ? 'animate-spin' : ''} />
          </button>
          {!token ? <Link className="mc-btn mc-btn-primary" to="/settings">Add owner token</Link> : null}
        </div>
      </Panel>

      <section className="mc-panel" data-testid="needs-attention" aria-label="Needs attention">
        <div className="flex flex-wrap items-center gap-3 border-b border-line px-5 py-3">
          <h2 className="mc-section-title mr-auto">Needs attention</h2>
          {!token ? (
            <Badge tone="muted">Recent items</Badge>
          ) : attentionComplete ? (
            <Badge tone={attention.length ? 'amber' : 'green'}>{attention.length} authoritative</Badge>
          ) : (
            <Badge tone="muted">{shownAttention.length} shown</Badge>
          )}
        </div>
        {attentionLimited ? (
          <div className="border-b border-line px-5 py-3">
            <Notice tone="warning">
              Showing {shownAttention.length} attention item{shownAttention.length === 1 ? '' : 's'} from
              the sources that responded. Scope: owner task snapshot, observed task ledger, recent
              Forge jobs. No total is claimed while these sources are unavailable:{' '}
              {unavailableSources.map((source) => `${source.label} (${source.reason})`).join('; ')}.{' '}
              <Link className="mc-link" to="/tasks">Tasks</Link> · <Link className="mc-link" to="/forge">Forge</Link> ·{' '}
              <Link className="mc-link" to="/observability">Observability</Link>
            </Notice>
          </div>
        ) : null}
        {overview.error ? (
          <div className="p-4">
            <ErrorBlock title="Owner snapshot unavailable" detail={failureLabel(overview.error)} onRetry={() => void overview.refetch()} />
          </div>
        ) : forge.error ? (
          <div className="p-4">
            <ErrorBlock title="Forge source unavailable" detail={failureLabel(forge.error)} onRetry={() => void forge.refetch()} />
          </div>
        ) : !token ? (
          <div className="px-5 py-4">
            <p className="mc-caption">Sign in with an owner token to read uncertainty, blocked work and pending decisions.</p>
          </div>
        ) : overview.isPending ? (
          <LoadingBlock label="Loading attention items…" />
        ) : attention.length === 0 ? (
          <EmptyState
            title={
              attentionComplete
                ? 'No attention items reported'
                : 'No attention items from the sources that responded'
            }
            detail={
              attentionComplete
                ? 'Uncertainty, blocked work, pending decisions and failures appear here when a source reports them.'
                : `Not a zero total: ${unavailableSources.map((source) => source.label).join(', ')} unavailable.`
            }
          />
        ) : (
          <ul className="divide-y divide-line">
            {attention.map((item) => (
              <li key={item.key} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-5 py-3">
                <Badge tone={item.kind === 'forge' ? 'purple' : 'amber'}>{item.kind}</Badge>
                <div className="min-w-0 flex-1">
                  <Link className="mc-link text-xs" to={item.href}>{item.title}</Link>
                  <p className="mt-0.5 text-xs text-text-2">{item.reason}</p>
                </div>
                <time className="mc-value mc-text-xs text-text-3" dateTime={item.at ?? undefined} title={item.at ? formatDateTime(item.at, true) : undefined}>
                  {formatAge(item.at)}
                </time>
              </li>
            ))}
          </ul>
        )}
        <p className="border-t border-line px-5 py-2 mc-caption">
          Attention is kept separate from unseen message counts. Links use stable server IDs.
          {overview.dataUpdatedAt
            ? ` Updated ${formatDateTime(new Date(overview.dataUpdatedAt).toISOString(), true)}.`
            : ''}
        </p>
      </section>

      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="mc-panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">Active tasks</h2>
            <Link className="mc-meta hover:text-signal" to="/tasks">view tasks</Link>
          </div>
          {tasks.error ? (
            <div className="p-4"><ErrorBlock detail={failureLabel(tasks.error)} onRetry={() => void tasks.refetch()} /></div>
          ) : planning.error ? (
            <div className="p-4"><ErrorBlock title="Planning source unavailable" detail={failureLabel(planning.error)} onRetry={() => void planning.refetch()} /></div>
          ) : !token ? (
            <p className="px-5 py-4 text-xs text-text-3">Owner token required.</p>
          ) : tasks.isPending || planning.isPending ? (
            <LoadingBlock label="Loading active tasks…" />
          ) : activeTasks.length + activePlanning.length === 0 ? (
            <EmptyState title="No active work" detail="Running execution and in-progress planning items appear here." />
          ) : (
            <ul className="divide-y divide-line">
              {activeTasks.map((task) => (
                <li key={task.task_id} className="flex items-center gap-3 px-5 py-2.5">
                  <Badge tone="signal">{task.state}</Badge>
                  <Link className="mc-link min-w-0 flex-1 truncate text-xs" to={`/tasks?task=${encodeURIComponent(task.task_id)}`}>{task.request_id}</Link>
                  <span className="mc-value mc-text-xs text-text-3">{formatAge(task.updated_at)}</span>
                </li>
              ))}
              {activePlanning.map((item) => (
                <li key={item.id} className="flex items-center gap-3 px-5 py-2.5">
                  <Badge tone="muted">planning</Badge>
                  <Link className="mc-link min-w-0 flex-1 truncate text-xs" to={`/tasks?scope=planning&task=${encodeURIComponent(item.id)}`}>{item.title}</Link>
                  <span className="mc-value mc-text-xs text-text-3">{formatAge(item.updated_at)}</span>
                </li>
              ))}
            </ul>
          )}
          {(tasks.data?.tasks.length ?? 0) >= 50 || (planning.data?.items.length ?? 0) >= 50 ? (
            <p className="border-t border-line px-5 py-2 mc-caption">
              Loaded window only — this panel reads up to 50 tasks and 50 planning items.
            </p>
          ) : null}
        </div>

        <div className="mc-panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">Forge jobs</h2>
            <Link className="mc-meta hover:text-signal" to="/forge">view forge</Link>
          </div>
          {forge.error ? (
            <div className="p-4"><ErrorBlock detail={failureLabel(forge.error)} onRetry={() => void forge.refetch()} /></div>
          ) : !token ? (
            <p className="px-5 py-4 text-xs text-text-3">Owner token required.</p>
          ) : forge.isPending ? (
            <LoadingBlock label="Loading Forge jobs…" />
          ) : recentJobs.length === 0 ? (
            <EmptyState title="No recent jobs" detail="Only server-reported recent jobs are shown; no sample data is generated." />
          ) : (
            <ul className="divide-y divide-line">
              {recentJobs.slice(0, 5).map((job) => (
                <li key={job.job_id} className="flex items-center gap-3 px-5 py-2.5">
                  <Badge tone="muted">{job.state}</Badge>
                  <Link className="mc-link min-w-0 flex-1 truncate text-xs" to={`/forge?job=${encodeURIComponent(job.job_id)}`}>{job.title}</Link>
                  <span className="mc-value mc-text-xs text-text-3">{formatAge(job.updated_at)}</span>
                </li>
              ))}
            </ul>
          )}
          {recentJobs.length > 5 ? (
            <p className="border-t border-line px-5 py-2 mc-caption">
              Showing the first 5 of {recentJobs.length} recent jobs reported by the server.
            </p>
          ) : null}
        </div>
      </section>

      <section className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="mc-panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">Recent threads</h2>
            <Link className="mc-meta hover:text-signal" to="/threads">view threads</Link>
          </div>
          {!token ? (
            <p className="px-5 py-4 text-xs text-text-3">Sign in to open your threads.</p>
          ) : overview.error ? (
            <div className="p-4"><ErrorBlock detail={failureLabel(overview.error)} onRetry={() => void overview.refetch()} /></div>
          ) : overview.isPending ? (
            <LoadingBlock label="Loading recent threads…" />
          ) : !overview.data?.owner.available ? (
            <p className="px-5 py-4 text-xs text-amber">Thread inventory unavailable: {overview.data?.owner.reason ?? 'not collected'}</p>
          ) : threads.length === 0 ? (
            <EmptyState title="No recent threads" detail="Owner threads will appear here when the server reports them." />
          ) : (
            <ul className="divide-y divide-line">
              {threads.map((thread) => (
                <li key={thread.id} className="flex items-center gap-3 px-5 py-2.5">
                  <span className="min-w-0 flex-1 truncate text-xs text-text-1">{thread.title}</span>
                  <Link className="mc-link text-xs" to={`/threads?thread=${encodeURIComponent(thread.id)}`}>Open</Link>
                  <span className="mc-value mc-text-xs text-text-3">{formatAge(thread.updated_at)}</span>
                </li>
              ))}
            </ul>
          )}
          {overview.data?.owner.available ? (
            <p className="border-t border-line px-5 py-2 mc-caption">
              Showing the first {threads.length} threads from the overview window (up to 50).
            </p>
          ) : null}
        </div>

        <div className="mc-panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">Evidence</h2>
            <Link className="mc-meta hover:text-signal" to="/evidence">view evidence</Link>
          </div>
          {token && overview.isPending ? (
            <LoadingBlock label="Loading evidence…" />
          ) : !overview.data?.evidence.available ? (
            <p className="px-5 py-4 text-xs text-amber">
              {!token
                ? 'Sign in to read evidence.'
                : !overview.data?.evidence.reason || overview.data.evidence.reason === 'unavailable'
                  ? 'Evidence source unavailable right now — open Evidence to retry.'
                  : `Evidence unavailable: ${overview.data.evidence.reason}`}
            </p>
          ) : findings.length === 0 ? (
            <EmptyState title="No findings reported" detail="Findings and verification receipts appear in Evidence." />
          ) : (
            <ul className="divide-y divide-line">
              {findings.map((finding) => (
                <li key={finding.id} className="flex items-center gap-3 px-5 py-2.5">
                  <span className="min-w-0 flex-1 truncate text-xs text-text-1">{finding.target}</span>
                  <Link className="mc-link text-xs" to="/evidence">Finding</Link>
                  <span className="mc-value mc-text-xs text-text-3">{formatAge(finding.timestamp)}</span>
                </li>
              ))}
            </ul>
          )}
          {overview.data?.evidence.available ? (
            <p className="border-t border-line px-5 py-2 mc-caption">
              Showing the first {findings.length} findings from the overview window (up to 50).
            </p>
          ) : null}
        </div>
      </section>

      <details className="mc-panel p-5">
        <summary className="mc-meta cursor-pointer">Owner pilot diagnostics</summary>
        <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
          <CapabilitiesPanel />
          <SpendingPanel />
        </div>
      </details>
    </div>
  )
}
