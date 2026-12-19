import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { api, isAuthRequired, type HealthResponse } from '../api/client'
import { fetchCapabilities, fetchForgeStatus, fetchTasks, useCsrf, type ForgeJob } from '../api/pilot'
import {
  fetchObserveOverview as fetchOverview,
  type TaskView as ObservedTask,
  type ThreadView,
} from '../api/observe'
import {
  capabilityState,
  fetchPlanningItems,
  failureLabel,
  humanizeReasonCode,
  type OwnerCapabilities,
  type PlanningItem,
} from '../api/planning'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useAuth } from '../stores/auth'
import { Badge, Notice } from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'
import {
  dashboardModel,
  type DashboardChange,
  type DashboardRecord,
  type DashboardSource,
  type DashboardSourceId,
  type WindowNote,
} from '../lib/dashboardHero'
import { CapabilitiesPanel, SpendingPanel } from './PilotOverview'

/*
  Dashboard as hero (R04).

  Every source is an independent read: an unavailable one is named beside the
  hero and never counted as zero. The hero itself is chosen by the pure
  priority function in lib/dashboardHero.ts, so the JSX only renders its
  decision and supplies the real destinations and capabilities.
*/

interface OwnerTaskLike {
  task_id: string
  request_id?: string | null
  state: string
  uncertain?: boolean
  error_code?: string | null
  created_at?: string | null
  updated_at?: string | null
}

/** Additive executor hints; the requester is never presented as the executor. */
type ExecutorFields = { executor_agent_id?: string | null; executed_by?: string | null }

function taskHref(taskId: string): string {
  return `/tasks?task=${encodeURIComponent(taskId)}`
}

function planningHref(id: string): string {
  return `/tasks?scope=planning&task=${encodeURIComponent(id)}`
}

function forgeHref(jobId: string): string {
  return `/forge?job=${encodeURIComponent(jobId)}`
}

function threadHref(id: string): string {
  return `/threads?thread=${encodeURIComponent(id)}`
}

function ownerTaskRecord(task: OwnerTaskLike, source: DashboardSourceId): DashboardRecord | null {
  const state = String(task.state || '').toUpperCase()
  const at = task.updated_at ?? task.created_at ?? null
  const href = taskHref(task.task_id)
  const title = task.request_id || task.task_id
  if (task.uncertain || state === 'UNCERTAIN') {
    return {
      source,
      id: task.task_id,
      bucket: 'uncertain',
      title,
      reason: task.error_code
        ? humanizeReasonCode(task.error_code)
        : 'The server marked this task uncertain.',
      at,
      href,
      event: state,
    }
  }
  if (['DENIED', 'FAILED', 'BLOCKED'].includes(state)) {
    return {
      source,
      id: task.task_id,
      bucket: 'blocked',
      title,
      reason: task.error_code
        ? humanizeReasonCode(task.error_code)
        : `Reported state ${state}.`,
      at,
      href,
      event: state,
    }
  }
  if (['RUNNING', 'ADMITTED'].includes(state)) {
    return { source, id: task.task_id, bucket: 'working', title, at, href, event: state }
  }
  return null
}

function observedTaskRecord(task: ObservedTask): DashboardRecord | null {
  const status = String(task.status || '').toLowerCase()
  const at = task.updated_at ?? task.created_at ?? null
  const href = taskHref(task.task_id)
  const hints = task as ObservedTask & ExecutorFields
  const agent = hints.executor_agent_id ?? hints.executed_by ?? null
  if (status === 'uncertain') {
    return {
      source: 'observed-tasks',
      id: task.task_id,
      bucket: 'uncertain',
      title: task.title || task.task_id,
      reason: task.error ?? 'The observed ledger marked this task uncertain.',
      at,
      href,
      event: task.status,
    }
  }
  if (['blocked', 'failed', 'denied'].includes(status)) {
    return {
      source: 'observed-tasks',
      id: task.task_id,
      bucket: 'blocked',
      title: task.title || task.task_id,
      reason: task.error ?? `Reported status ${task.status}.`,
      at,
      href,
      event: task.status,
    }
  }
  if (['running', 'queued', 'in_progress'].includes(status)) {
    return {
      source: 'observed-tasks',
      id: task.task_id,
      bucket: 'working',
      title: task.title || task.task_id,
      at,
      href,
      agent,
      event: task.status,
    }
  }
  return null
}

function forgeChecks(job: ForgeJob): string | null {
  const parts = [
    job.gate ? `gate ${job.gate}` : null,
    job.report_id ? `report ${job.report_id.slice(0, 12)}` : null,
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : null
}

function forgeRecord(job: ForgeJob): DashboardRecord | null {
  const state = String(job.state || '').toUpperCase()
  const at = job.updated_at ?? job.created_at ?? null
  const href = forgeHref(job.job_id)
  const title = job.title || job.job_id
  if (state === 'AWAITING_HUMAN') {
    return {
      source: 'forge-jobs',
      id: job.job_id,
      bucket: 'review',
      title,
      reason: 'A candidate is waiting for a human decision.',
      at,
      href,
      attempt: job.attempts,
      checks: forgeChecks(job),
      event: state,
    }
  }
  if (state === 'UNCERTAIN') {
    return {
      source: 'forge-jobs',
      id: job.job_id,
      bucket: 'uncertain',
      title,
      reason: job.failure_detail || 'The Forge reported an uncertain outcome.',
      at,
      href,
      event: state,
    }
  }
  if (state === 'BLOCKED' || state === 'FAILED') {
    return {
      source: 'forge-jobs',
      id: job.job_id,
      bucket: 'blocked',
      title,
      reason: job.failure_detail || `Reported state ${state}.`,
      at,
      href,
      event: state,
    }
  }
  if (state === 'QUEUED' || state === 'DISPATCHED') {
    return {
      source: 'forge-jobs',
      id: job.job_id,
      bucket: 'working',
      title,
      at,
      href,
      agent: job.worker ?? null,
      event: state,
    }
  }
  return null
}

function planningRecord(item: PlanningItem): DashboardRecord | null {
  if (item.status !== 'in_progress') return null
  return {
    source: 'planning-items',
    id: item.id,
    bucket: 'working',
    title: item.title,
    at: item.updated_at ?? item.created_at ?? null,
    href: planningHref(item.id),
    event: item.planned_agent_id ? `in progress · planned ${item.planned_agent_id}` : 'in progress',
  }
}

function threadRecord(thread: ThreadView): DashboardRecord {
  return {
    source: 'owner-snapshot',
    id: thread.id,
    bucket: 'conversation',
    title: thread.title || thread.id,
    at: thread.updated_at ?? thread.created_at ?? null,
    href: threadHref(thread.id),
    event: thread.state,
  }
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

const SOURCE_SHORT: Record<DashboardSourceId, string> = {
  'owner-snapshot': 'owner',
  'observed-tasks': 'observed',
  'forge-jobs': 'forge',
  'pilot-tasks': 'execution',
  'planning-items': 'planning',
  evidence: 'evidence',
}

function HeroActionLink({ to, children }: { to: string; children: string }) {
  return (
    <Link className="mc-btn mc-btn-primary" to={to}>
      {children}
    </Link>
  )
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

  const sources = useMemo<DashboardSource[]>(() => {
    if (!token) return []
    const overviewState = (): Pick<DashboardSource, 'state' | 'reason'> => {
      if (overview.error) return { state: 'unavailable', reason: failureLabel(overview.error) }
      if (!overview.data) return { state: 'loading', reason: null }
      return { state: 'available', reason: null }
    }
    const base = overviewState()
    const owner: DashboardSource =
      base.state === 'available'
        ? overview.data?.owner.available
          ? { id: 'owner-snapshot', label: 'Owner snapshot', state: 'available', reason: null }
          : {
              id: 'owner-snapshot',
              label: 'Owner snapshot',
              state: 'unavailable',
              reason: overview.data?.owner.reason ?? 'not collected',
            }
        : { id: 'owner-snapshot', label: 'Owner snapshot', ...base }
    const observed: DashboardSource =
      base.state === 'available'
        ? overview.data?.tasks.available
          ? { id: 'observed-tasks', label: 'Observed tasks', state: 'available', reason: null }
          : {
              id: 'observed-tasks',
              label: 'Observed tasks',
              state: 'unavailable',
              reason: overview.data?.tasks.reason ?? 'not collected',
            }
        : { id: 'observed-tasks', label: 'Observed tasks', ...base }
    const evidence: DashboardSource =
      base.state === 'available'
        ? overview.data?.evidence.available
          ? { id: 'evidence', label: 'Evidence', state: 'available', reason: null, required: false }
          : {
              id: 'evidence',
              label: 'Evidence',
              state: 'unavailable',
              reason: overview.data?.evidence.reason ?? 'not collected',
              required: false,
            }
        : { id: 'evidence', label: 'Evidence', ...base, required: false }
    const forgeSource: DashboardSource = forge.error
      ? { id: 'forge-jobs', label: 'Forge jobs', state: 'unavailable', reason: failureLabel(forge.error) }
      : forge.data
        ? { id: 'forge-jobs', label: 'Forge jobs', state: 'available', reason: null }
        : { id: 'forge-jobs', label: 'Forge jobs', state: 'loading', reason: null }
    const tasksSource: DashboardSource = tasks.error
      ? { id: 'pilot-tasks', label: 'Execution tasks', state: 'unavailable', reason: failureLabel(tasks.error) }
      : tasks.data
        ? { id: 'pilot-tasks', label: 'Execution tasks', state: 'available', reason: null }
        : { id: 'pilot-tasks', label: 'Execution tasks', state: 'loading', reason: null }
    const planningSource: DashboardSource = planning.error
      ? { id: 'planning-items', label: 'Planning items', state: 'unavailable', reason: failureLabel(planning.error) }
      : planning.data
        ? { id: 'planning-items', label: 'Planning items', state: 'available', reason: null }
        : { id: 'planning-items', label: 'Planning items', state: 'loading', reason: null }
    return [owner, observed, forgeSource, tasksSource, planningSource, evidence]
  }, [token, overview.data, overview.error, forge.data, forge.error, tasks.data, tasks.error, planning.data, planning.error])

  const threads = useMemo<ThreadView[]>(() => {
    const rows = overview.data?.owner.available ? overview.data.owner.threads : []
    return [...rows]
      .sort((a, b) => String(b.updated_at ?? '').localeCompare(String(a.updated_at ?? '')))
      .slice(0, 10)
  }, [overview.data])

  const records = useMemo<DashboardRecord[]>(() => {
    const out: DashboardRecord[] = []
    const snapshot = overview.data
    if (snapshot?.owner.available) {
      for (const task of snapshot.owner.tasks) {
        const record = ownerTaskRecord(task, 'owner-snapshot')
        if (record) out.push(record)
      }
    }
    if (snapshot?.tasks.available) {
      for (const task of snapshot.tasks.tasks) {
        const record = observedTaskRecord(task)
        if (record) out.push(record)
      }
    }
    for (const task of tasks.data?.tasks ?? []) {
      const record = ownerTaskRecord(task, 'pilot-tasks')
      if (record) out.push(record)
    }
    for (const job of forge.data?.status.recent ?? []) {
      const record = forgeRecord(job)
      if (record) out.push(record)
    }
    for (const item of planning.data?.items ?? []) {
      const record = planningRecord(item)
      if (record) out.push(record)
    }
    for (const thread of threads) out.push(threadRecord(thread))
    return out
  }, [overview.data, tasks.data, forge.data, planning.data, threads])

  const changes = useMemo<DashboardChange[]>(() => {
    const out: DashboardChange[] = []
    const snapshot = overview.data
    if (snapshot?.owner.available) {
      for (const task of snapshot.owner.tasks) {
        const state = String(task.state || '').toUpperCase()
        if (['COMPLETED', 'CANCELLED'].includes(state)) {
          out.push({
            source: 'owner-snapshot',
            id: task.task_id,
            title: task.request_id || task.task_id,
            state,
            at: task.updated_at ?? task.created_at ?? null,
            href: taskHref(task.task_id),
          })
        }
      }
    }
    if (snapshot?.tasks.available) {
      for (const task of snapshot.tasks.tasks) {
        if (String(task.status || '').toLowerCase() === 'completed') {
          out.push({
            source: 'observed-tasks',
            id: task.task_id,
            title: task.title || task.task_id,
            state: task.status,
            at: task.updated_at ?? task.created_at ?? null,
            href: taskHref(task.task_id),
          })
        }
      }
    }
    for (const task of tasks.data?.tasks ?? []) {
      const state = String(task.state || '').toUpperCase()
      if (['COMPLETED', 'CANCELLED'].includes(state)) {
        out.push({
          source: 'pilot-tasks',
          id: task.task_id,
          title: task.request_id || task.task_id,
          state,
          at: task.updated_at ?? task.created_at ?? null,
          href: taskHref(task.task_id),
        })
      }
    }
    for (const job of forge.data?.status.recent ?? []) {
      if (String(job.state).toUpperCase() === 'PASSED') {
        out.push({
          source: 'forge-jobs',
          id: job.job_id,
          title: job.title || job.job_id,
          state: 'PASSED',
          at: job.updated_at ?? job.created_at ?? null,
          href: forgeHref(job.job_id),
        })
      }
    }
    for (const item of planning.data?.items ?? []) {
      if (item.status === 'done') {
        out.push({
          source: 'planning-items',
          id: item.id,
          title: item.title,
          state: 'done',
          at: item.updated_at ?? item.created_at ?? null,
          href: planningHref(item.id),
        })
      }
    }
    if (snapshot?.evidence.available) {
      for (const finding of snapshot.evidence.findings) {
        // No exact finding selection exists yet, so the link is labelled for
        // what it really does: open the evidence inventory.
        out.push({
          source: 'evidence',
          id: finding.id,
          title: finding.target,
          state: finding.verification_status,
          at: finding.timestamp,
          href: '/evidence',
          linkLabel: 'Browse evidence',
        })
      }
    }
    return out
  }, [overview.data, tasks.data, forge.data, planning.data])

  const windows = useMemo<WindowNote[]>(() => {
    const out: WindowNote[] = []
    if (tasks.data && tasks.data.tasks.length >= 50) {
      out.push({ label: 'Execution tasks', loaded: tasks.data.tasks.length })
    }
    if (planning.data && planning.data.items.length >= 50) {
      out.push({ label: 'Planning items', loaded: planning.data.items.length })
    }
    if (forge.data && forge.data.status.recent.length < forge.data.status.total) {
      out.push({
        label: 'Forge jobs',
        loaded: forge.data.status.recent.length,
        total: forge.data.status.total,
      })
    }
    if (overview.data?.owner.available && overview.data.owner.thread_total > threads.length) {
      out.push({ label: 'Threads', loaded: threads.length, total: overview.data.owner.thread_total })
    }
    return out
  }, [tasks.data, planning.data, forge.data, overview.data, threads.length])

  const chat = useMemo(
    () =>
      capabilities.data
        ? capabilityState(
            capabilities.data.direct_chat,
            'Direct chat is not reported by the owner-pilot capability surface.',
          )
        : null,
    [capabilities.data],
  )

  const model = useMemo(
    () =>
      dashboardModel({
        locked: !token,
        sources,
        records,
        changes,
        windows,
        chat: chat ? { available: chat.status === 'Available', reason: chat.reason } : null,
      }),
    [token, sources, records, changes, windows, chat],
  )

  const retry = () => {
    void health.refetch()
    void overview.refetch()
    void tasks.refetch()
    void planning.refetch()
    void forge.refetch()
    void capabilities.refetch()
  }

  const connection = !token
    ? { tone: 'bg-amber', label: 'Session locked', text: 'Session locked' }
    : health.isPending
      ? { tone: 'bg-text-3 animate-pulse', label: 'Checking runtime', text: 'Checking runtime…' }
      : health.isError
        ? isAuthRequired(health.error)
          ? { tone: 'bg-amber', label: 'Owner token required', text: 'Owner token required' }
          : { tone: 'bg-red', label: 'Runtime unreachable', text: 'Runtime unreachable' }
        : health.data?.status === 'ok'
          ? { tone: 'bg-green', label: 'Runtime healthy', text: 'Runtime healthy' }
          : health.data?.status === 'starting'
            ? { tone: 'bg-amber', label: 'Runtime starting', text: 'Pilot starting' }
            : { tone: 'bg-amber', label: 'Runtime degraded', text: 'Runtime degraded' }
  const mode = tokenVerified
    ? (capabilities.data?.mode ?? 'mode not reported')
    : token
      ? 'Token present — not verified'
      : 'Not connected'
  const butler = butlerConnectionLabel({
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
  })
  const fetchedAt = Math.max(
    overview.dataUpdatedAt,
    tasks.dataUpdatedAt,
    planning.dataUpdatedAt,
    forge.dataUpdatedAt,
  )
  const snapshotAt = overview.data?.collected_at ?? null
  const busy =
    health.isFetching ||
    overview.isFetching ||
    tasks.isFetching ||
    planning.isFetching ||
    forge.isFetching ||
    capabilities.isFetching

  const hero = model.hero
  const heroTime = hero.record?.at ?? null

  return (
    <div className="space-y-5">
      <section
        className="mc-panel overflow-hidden"
        aria-labelledby="dashboard-hero-title"
        data-testid="dashboard-hero"
        data-hero-state={hero.state}
        data-record-id={hero.record?.id}
      >
        <div
          role="region"
          aria-label="Runtime status"
          className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b border-line px-5 py-3"
        >
          <div className="flex min-w-0 items-center gap-2">
            <span className={`mc-status-dot ${connection.tone}`} aria-hidden="true" />
            <span className="text-sm text-text-1" aria-live="polite">
              {connection.text}
            </span>
            <span className="sr-only">{connection.label}</span>
          </div>
          <div className="mc-meta flex min-w-0 items-center gap-1.5">
            Mode <span className="truncate text-text-2">{mode}</span>
          </div>
          <div className="mc-meta flex min-w-0 items-center gap-1.5">
            Butler <span className="truncate text-text-2">{butler}</span>
          </div>
          <div
            className="mc-meta flex flex-wrap items-center gap-1.5"
            data-testid="dashboard-freshness"
          >
            Snapshot{' '}
            <span className="text-text-2" title={snapshotAt ? formatDateTime(snapshotAt, true) : undefined}>
              {snapshotAt ? `${formatAge(snapshotAt)} ago` : 'not loaded'}
            </span>
            <span aria-hidden="true">·</span>
            Fetched{' '}
            <span
              className="text-text-2"
              title={fetchedAt ? formatDateTime(new Date(fetchedAt).toISOString(), true) : undefined}
            >
              {fetchedAt ? `${formatAge(new Date(fetchedAt).toISOString())} ago` : 'not yet'}
            </span>
          </div>
          <button
            type="button"
            className="mc-icon-btn ml-auto"
            onClick={retry}
            aria-label="Refresh dashboard"
          >
            <RefreshCw size={14} className={busy ? 'animate-spin' : ''} aria-hidden="true" />
          </button>
        </div>

        <div className="px-5 py-6">
          <p className="mc-meta" data-testid="dashboard-hero-eyebrow">
            {hero.eyebrow}
          </p>
          <h2 id="dashboard-hero-title" className="mc-hero-title mt-1 [overflow-wrap:anywhere]">
            {hero.title}
          </h2>
          {hero.detail ? <p className="mc-body mt-2 max-w-prose">{hero.detail}</p> : null}
          {hero.record ? (
            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1">
              <Badge tone="muted">{SOURCE_SHORT[hero.record.source]}</Badge>
              {hero.record.event ? (
                <span className="mc-value mc-text-xs text-text-2">{hero.record.event}</span>
              ) : null}
              {heroTime ? (
                <time
                  className="mc-value mc-text-xs text-text-3"
                  dateTime={heroTime}
                  title={formatDateTime(heroTime, true)}
                >
                  reported {formatAge(heroTime)} ago
                </time>
              ) : (
                <span className="mc-value mc-text-xs text-text-3">no timestamp reported</span>
              )}
            </div>
          ) : null}
          {hero.action ? (
            <div className="mt-4">
              {hero.action.retry ? (
                <button type="button" className="mc-btn mc-btn-primary" onClick={retry}>
                  {hero.action.label}
                </button>
              ) : (
                <HeroActionLink to={hero.action.to ?? '/'}>{hero.action.label}</HeroActionLink>
              )}
            </div>
          ) : null}
        </div>
      </section>

      {model.sourceFailures.length > 0 && (hero.record !== null || hero.state === 'empty') ? (
        <Notice tone="warning">
          <span className="min-w-0">
            Some sources did not respond, so this is not a complete picture:{' '}
            {model.sourceFailures
              .map((source) => `${source.label} (${source.reason ?? 'not reported'})`)
              .join('; ')}
            .
          </span>
          <button type="button" className="mc-btn ml-2 flex-none" onClick={retry}>
            Retry sources
          </button>
        </Notice>
      ) : null}

      {model.continueWorking.length > 0 ? (
        <section
          className="mc-panel overflow-hidden"
          aria-label="Continue working"
          data-testid="continue-working"
        >
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">Continue working</h2>
            <span className="mc-meta">resume, not a total</span>
          </div>
          <ul className="divide-y divide-line">
            {model.continueWorking.map((record) => (
              <li
                key={`${record.source}:${record.id}`}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 px-5 py-2.5"
              >
                <Badge tone="muted">{SOURCE_SHORT[record.source]}</Badge>
                <Link className="mc-link min-w-0 flex-1 truncate text-xs" to={record.href}>
                  {record.title}
                </Link>
                <span className="mc-value mc-text-xs text-text-3">
                  {record.event ?? record.bucket}
                </span>
                <time
                  className="mc-value mc-text-xs text-text-3"
                  dateTime={record.at ?? undefined}
                  title={record.at ? formatDateTime(record.at, true) : undefined}
                >
                  {formatAge(record.at)}
                </time>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {model.whatChanged.length > 0 ? (
        <section
          className="mc-panel overflow-hidden"
          aria-label="What changed"
          data-testid="what-changed"
        >
          <div className="flex items-center justify-between border-b border-line px-5 py-3">
            <h2 className="mc-card-title">What changed</h2>
            <span className="mc-meta">recent outcomes, not a total</span>
          </div>
          <ul className="divide-y divide-line">
            {model.whatChanged.map((change) => (
              <li
                key={`${change.source}:${change.id}`}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 px-5 py-2.5"
              >
                <Badge tone="muted">{SOURCE_SHORT[change.source]}</Badge>
                <Link className="mc-link min-w-0 truncate text-xs" to={change.href}>
                  {change.linkLabel ?? change.title}
                </Link>
                {change.linkLabel ? (
                  <span className="min-w-0 flex-1 truncate text-xs text-text-2">
                    {change.title}
                  </span>
                ) : null}
                <span className="mc-value mc-text-xs text-text-3">{change.state}</span>
                <time
                  className="mc-value mc-text-xs text-text-3"
                  dateTime={change.at ?? undefined}
                  title={change.at ? formatDateTime(change.at, true) : undefined}
                >
                  {formatAge(change.at)}
                </time>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {model.windowNotes.length > 0 ? (
        <p className="mc-caption" data-testid="dashboard-window-notes">
          {model.windowNotes.join(' ')}
        </p>
      ) : null}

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
