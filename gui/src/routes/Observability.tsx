import { useQuery } from '@tanstack/react-query'
import type { LucideIcon } from 'lucide-react'
import {
  Activity,
  AlertTriangle,
  Bot,
  Brain,
  FolderKanban,
  Gauge,
  RefreshCw,
  ScrollText,
  ShieldCheck,
  Sparkles,
  Wrench,
} from 'lucide-react'
import { useState, type ReactNode } from 'react'
import {
  fetchObserveAudit,
  fetchObserveMemories,
  fetchObserveOverview,
  fetchObserveOwner,
  fetchObserveRuntime,
  fetchObserveSkills,
  fetchObserveTasks,
  fetchObserveTools,
  type AgentsView,
  type AuditView,
  type MemoryView,
  type OwnerView,
  type RiskView,
  type RuntimeStatusView,
  type SkillsView,
  type TasksView,
  type ToolsView,
} from '../api/observe'
import { useCsrf } from '../api/pilot'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useAuth } from '../stores/auth'
import { Panel } from '../components/ui'
import { Chip, LoadingBlock, PanelRow, PilotErrorNote, PilotGate, StateChip } from './PilotShared'
import { stateTone, type Tone } from '../components/tones'
import { formatDateTime } from '../lib/format'

/*
  Every source is read on its own and reported as itself:
  - the one bounded overview snapshot answers on open (it is the exception source),
  - each on-demand service read is fetched only after the person opens it,
  - a source that could not be read is "unavailable" with its reason, never zero,
  - a service that was never opened is "not queried", not "unavailable".
*/

type SectionState =
  | { kind: 'not_queried' }
  | { kind: 'loading' }
  | { kind: 'error'; error: unknown }
  | { kind: 'unavailable'; reason: string | null }
  | { kind: 'ready' }

function localState(available: boolean, reason: string | null): SectionState {
  return available ? { kind: 'ready' } : { kind: 'unavailable', reason }
}

/** State of an on-demand read: closed means no request has been made. */
function lazyState(
  open: boolean,
  query: { isPending: boolean; error: unknown; data: unknown },
): SectionState {
  if (!open) return { kind: 'not_queried' }
  if (query.error) return { kind: 'error', error: query.error }
  if (query.isPending || !query.data) return { kind: 'loading' }
  // Sections that report themselves unavailable stay unavailable; a view with
  // no availability field (the runtime status) is its own successful read.
  const view = query.data as { available?: boolean; reason?: string | null }
  return view.available === false
    ? { kind: 'unavailable', reason: view.reason ?? null }
    : { kind: 'ready' }
}

function stateChip(state: SectionState) {
  if (state.kind === 'ready') return <Chip tone="green">available</Chip>
  if (state.kind === 'loading') return <Chip tone="muted">loading</Chip>
  if (state.kind === 'error') return <Chip tone="red">error</Chip>
  if (state.kind === 'unavailable') return <Chip tone="amber">unavailable</Chip>
  return <Chip tone="muted">not queried</Chip>
}

function ServiceBody({
  state,
  children,
}: {
  state: SectionState
  children: ReactNode
}) {
  if (state.kind === 'not_queried') {
    return (
      <p className="text-xs leading-relaxed text-text-3">
        Not read yet. Opening this service reads it from the local runtime.
      </p>
    )
  }
  if (state.kind === 'loading') return <LoadingBlock />
  if (state.kind === 'error') return <PilotErrorNote error={state.error} />
  if (state.kind === 'unavailable') {
    return (
      <p className="text-xs leading-relaxed text-text-3">
        This component could not be read from the local runtime
        {state.reason ? ` (${state.reason})` : ''}. The rest of the snapshot is
        unaffected, and nothing here was written or retried.
      </p>
    )
  }
  return <>{children}</>
}

function RefreshButton({
  label,
  busy,
  onClick,
}: {
  label: string
  busy: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      className="mc-icon-btn"
      onClick={onClick}
      disabled={busy}
      aria-label={label}
      title={label}
    >
      <RefreshCw size={13} className={busy ? 'animate-spin' : ''} aria-hidden="true" />
    </button>
  )
}

function LimitSelect({
  label,
  value,
  onChange,
}: {
  label: string
  value: number
  onChange: (limit: number) => void
}) {
  return (
    <label className="flex items-center gap-1.5">
      <span className="mc-meta">limit</span>
      <select
        className="mc-input w-auto py-1"
        aria-label={label}
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
      >
        {[10, 25, 50, 100].map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    </label>
  )
}

function Section({
  title,
  icon: Icon,
  endpoint,
  state,
  action,
  children,
}: {
  title: string
  icon: LucideIcon
  endpoint: string
  state: SectionState
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <Panel variant="padded" className="flex flex-col">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-text-1">
          <Icon size={14} className="flex-none text-text-3" /> {title}
        </h3>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {action}
          <span className="mc-meta min-w-0 [overflow-wrap:anywhere]" title={endpoint}>{endpoint}</span>
          {state.kind === 'ready' ? <Chip tone="green">available</Chip> : null}
          {state.kind === 'loading' ? <Chip tone="muted">loading</Chip> : null}
          {state.kind === 'error' ? <Chip tone="red">error</Chip> : null}
          {state.kind === 'unavailable' ? <Chip tone="amber">unavailable</Chip> : null}
        </div>
      </div>
      {state.kind === 'loading' ? (
        <LoadingBlock />
      ) : state.kind === 'error' ? (
        <PilotErrorNote error={state.error} />
      ) : state.kind === 'unavailable' ? (
        <p className="text-xs leading-relaxed text-text-3">
          This component could not be read from the local runtime
          {state.reason ? ` (${state.reason})` : ''}. The rest of the snapshot is
          unaffected, and nothing here was written or retried.
        </p>
      ) : (
        children
      )}
    </Panel>
  )
}

/**
 * One on-demand service read. The disclosure is the request trigger: while it
 * is closed the owning query stays disabled, so a page visit never reads every
 * raw record. The summary states the service, its endpoint, its availability
 * and when it was last read.
 */
function LazySection({
  id,
  title,
  icon: Icon,
  endpoint,
  state,
  readAt,
  open,
  onToggle,
  action,
  children,
}: {
  id: string
  title: string
  icon: LucideIcon
  endpoint: string
  state: SectionState
  readAt: number
  open: boolean
  onToggle: (open: boolean) => void
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <details
      open={open}
      onToggle={(event) => onToggle(event.currentTarget.open)}
      className="mc-panel"
      id={`observe-${id}`}
      data-testid={`observe-service-${id}`}
      data-service-state={state.kind}
    >
      <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-x-3 gap-y-1 px-5 py-4">
        <h3 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-text-1">
          <Icon size={14} className="flex-none text-text-3" /> {title}
        </h3>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="mc-meta min-w-0 [overflow-wrap:anywhere]">{endpoint}</span>
          {stateChip(state)}
          {readAt ? (
            <span className="mc-caption">
              read {formatDateTime(new Date(readAt).toISOString(), true)}
            </span>
          ) : null}
        </div>
      </summary>
      <div className="border-t border-line px-5 py-4">
        {action ? (
          <div className="mb-3 flex flex-wrap items-center justify-end gap-2">{action}</div>
        ) : null}
        <ServiceBody state={state}>{children}</ServiceBody>
      </div>
    </details>
  )
}

interface ServiceRow {
  id: string
  label: string
  state: SectionState
}

/**
 * Exceptions first: every source that failed or reported itself unavailable,
 * from the snapshot and from the on-demand reads that were actually opened.
 * An unopened service is not an exception and is not counted as read.
 */
function ExceptionsSummary({
  collectedAt,
  services,
}: {
  collectedAt: string
  services: ServiceRow[]
}) {
  const exceptions = services.filter(
    (service) => service.state.kind === 'error' || service.state.kind === 'unavailable',
  )
  const queried = services.filter((service) => service.state.kind !== 'not_queried').length
  return (
    <section
      aria-labelledby="observe-exceptions-title"
      data-testid="observe-exceptions"
      className="mc-panel px-5 py-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <AlertTriangle
          size={14}
          className={exceptions.length ? 'text-amber' : 'text-text-3'}
          aria-hidden="true"
        />
        <h3 id="observe-exceptions-title" className="text-sm font-semibold text-text-1">
          Exceptions
        </h3>
        <Chip tone={exceptions.length ? 'amber' : 'muted'}>
          {exceptions.length
            ? `${exceptions.length} source${exceptions.length === 1 ? '' : 's'}`
            : 'none'}
        </Chip>
        <span className="mc-caption ml-auto" role="status">
          {queried} of {services.length} services read
        </span>
      </div>
      {exceptions.length ? (
        <ul className="mt-2 space-y-1" data-testid="observe-exception-list">
          {exceptions.map((exception) => (
            <li key={exception.id} className="flex flex-wrap items-center gap-2 text-xs">
              {exception.id.startsWith('snapshot-') ? (
                <span className="text-text-2">{exception.label}</span>
              ) : (
                <a className="text-text-2 underline" href={`#observe-${exception.id}`}>
                  {exception.label}
                </a>
              )}
              <Chip tone={exception.state.kind === 'error' ? 'red' : 'amber'}>
                {exception.state.kind === 'error' ? 'error' : 'unavailable'}
              </Chip>
              <span className="mc-value mc-text-2xs text-text-3">
                {exception.state.kind === 'unavailable'
                  ? (exception.state.reason ?? 'no reason reported')
                  : exception.state.kind === 'error'
                    ? 'read failed'
                    : ''}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-xs text-text-3">
          No exceptions: every loaded source answered. A closed service has not been
          read and is not counted as healthy.
        </p>
      )}
      <p className="mt-2 mc-caption">
        Snapshot collected {collectedAt} · each service is read independently; opening
        one never refetches the others.
      </p>
    </section>
  )
}

function EmptyRow({ label }: { label: string }) {
  return <div className="px-1 py-6 text-center text-xs text-text-3">{label}</div>
}

function yesNo(value: boolean) {
  return value ? <span className="text-green">yes</span> : <span className="text-amber">no</span>
}

function RuntimeBody({ view }: { view: RuntimeStatusView }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
      <PanelRow label="Status">
        <StateChip state={view.status} />
      </PanelRow>
      <PanelRow label="Butler started">{yesNo(view.butler_started)}</PanelRow>
      <PanelRow label="Pilot started">{yesNo(view.pilot_started)}</PanelRow>
      <PanelRow label="Pilot configured">{yesNo(view.pilot_configured)}</PanelRow>
    </dl>
  )
}

function OwnerBody({ view }: { view: OwnerView }) {
  return (
    <>
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        <PanelRow label="Owner">{view.owner_id}</PanelRow>
        <PanelRow label="Subject">{view.subject_id}</PanelRow>
        <PanelRow label="Owner tasks">{view.total}</PanelRow>
        <PanelRow label="Uncertain">{view.uncertain}</PanelRow>
        <PanelRow label="Threads">{view.thread_total}</PanelRow>
      </dl>
      {view.threads.length > 0 ? (
        <div className="mt-4 border-t border-line pt-3">
          <div className="mc-meta mb-2">Threads</div>
          <ul className="space-y-1">
            {view.threads.map((thread) => (
              <li key={thread.id} className="flex items-center gap-2 text-xs">
                <span className="truncate text-text-2">{thread.title}</span>
                <StateChip state={thread.state} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </>
  )
}

function AgentsBody({ view }: { view: AgentsView }) {
  if (view.agents.length === 0) {
    return <EmptyRow label="No agents are registered in the local identity registry." />
  }
  return (
    <>
      <div className="mc-value mb-2 mc-text-xs text-text-3">
        {view.total} agents · {view.revoked} revoked
      </div>
      <ul className="divide-y divide-line">
        {view.agents.map((agent) => (
          <li key={agent.id} className="flex items-start gap-3 px-1 py-2.5">
            <Bot size={14} className="mt-0.5 flex-none text-text-3" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm text-text-1">{agent.name}</span>
                {agent.revoked ? <Chip tone="red">revoked</Chip> : null}
              </div>
              <div className="mc-value mt-0.5 mc-text-xs text-text-3">
                {agent.domain} · {agent.trust_level} ·{' '}
                {agent.runtime_status ?? 'no runtime record'}
              </div>
              {agent.capabilities.length > 0 ? (
                <div className="mt-1.5 flex flex-wrap gap-1">
                  {agent.capabilities.map((cap) => (
                    <Chip key={cap.name} tone="muted">
                      {cap.name} · {cap.max_level}
                    </Chip>
                  ))}
                </div>
              ) : null}
            </div>
            <div className="flex-none text-right">
              <div className="mc-value mc-text-xs text-text-3">
                failures {agent.consecutive_failures}
              </div>
              {agent.current_task_id ? (
                <div className="mc-value mc-text-2xs text-text-3">
                  {agent.current_task_id}
                </div>
              ) : null}
            </div>
          </li>
        ))}
      </ul>
    </>
  )
}

function TasksBody({ view }: { view: TasksView }) {
  if (view.tasks.length === 0) {
    return <EmptyRow label="No local tasks have been created yet." />
  }
  return (
    <ul className="divide-y divide-line">
      {view.tasks.map((task) => (
        <li key={task.task_id} className="flex items-center gap-3 px-1 py-2.5">
          <FolderKanban size={14} className="flex-none text-text-3" />
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm text-text-1">{task.title}</div>
            <div className="mc-value mc-text-xs text-text-3">
              {task.task_id} · {task.created_by} · {task.message_count} messages
            </div>
          </div>
          <Chip tone="muted">priority {task.priority}</Chip>
          <StateChip state={task.status} />
        </li>
      ))}
    </ul>
  )
}

function MemoriesBody({ view }: { view: MemoryView }) {
  if (view.items.length === 0) {
    return <EmptyRow label="The local memory store returned no items." />
  }
  return (
    <ul className="divide-y divide-line">
      {view.items.map((item) => (
        <li key={item.record_id} className="break-words px-1 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <Chip tone="signal">{item.kind}</Chip>
            <span className="mc-value mc-text-xs text-text-3">{item.scope_label}</span>
            <span className="mc-meta">Revision {item.revision} · {item.freshness}</span>
          </div>
          <div className="mt-1 text-sm font-medium">{item.title}</div>
          <p className="mt-1 text-xs leading-relaxed text-text-2">{item.snippet}</p>
        </li>
      ))}
    </ul>
  )
}

function severityTone(severity: string): Tone {
  return stateTone(severity)
}

function EvidenceBody({ view }: { view: RiskView }) {
  return (
    <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Chip tone="muted">{view.method}</Chip>
        <Chip tone="amber">heuristic only</Chip>
        <span className="mc-value mc-text-xs text-text-3">
          {view.total} findings · {view.assessed} assessed · max impact{' '}
          {view.max_score === null ? '—' : view.max_score.toFixed(3)}
        </span>
      </div>
      {view.dimensions.length > 0 ? (
        <div className="mb-4 flex flex-wrap gap-1.5">
          {view.dimensions.map((dim) => (
            <Chip key={dim.label} tone="muted">
              {dim.label} {dim.value.toFixed(3)}
            </Chip>
          ))}
        </div>
      ) : null}
      {view.findings.length === 0 ? (
        <EmptyRow label="No local findings are stored." />
      ) : (
        <ul className="divide-y divide-line">
          {view.findings.map((finding) => (
            <li key={finding.id} className="px-1 py-2.5">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm text-text-1">{finding.target}</span>
                {finding.severity ? (
                  <Chip tone={severityTone(finding.severity)}>{finding.severity}</Chip>
                ) : null}
                <Chip tone="muted">
                  {finding.strongest_level ?? 'LEVEL_0_HYPOTHESIS'}
                </Chip>
                <span className="mc-value ml-auto flex-none mc-text-xs text-text-3">
                  {finding.risk_category} · exposure {finding.risk_exposure.toFixed(2)}
                </span>
              </div>
              <div className="mt-1 text-xs leading-relaxed text-text-2">
                {finding.evidence}
              </div>
              <div className="mc-value mt-1 mc-text-2xs text-text-3">
                {finding.verification_status} · {finding.evidence_count} evidence ·
                confidence {finding.confidence.toFixed(2)}
              </div>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}

function AuditBody({ view }: { view: AuditView }) {
  if (view.entries.length === 0) {
    return <EmptyRow label="The local audit log returned no entries." />
  }
  return (
    <ul className="divide-y divide-line">
      {view.entries.map((entry) => (
        <li key={entry.entry_id} className="flex items-center gap-3 px-1 py-2">
          <ScrollText size={14} className="flex-none text-text-3" />
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm text-text-1">
              {entry.action ?? 'unclassified'}
            </div>
            <div className="mc-value mc-text-xs text-text-3">
              {entry.agent ?? '—'} · {entry.target ?? '—'} · {entry.timestamp ?? '—'}
            </div>
          </div>
          <Chip
            tone={
              entry.result === 'allowed'
                ? 'green'
                : entry.result === 'denied'
                  ? 'red'
                  : 'muted'
            }
          >
            {entry.result}
          </Chip>
        </li>
      ))}
    </ul>
  )
}

function SkillsBody({ view }: { view: SkillsView }) {
  if (view.skills.length === 0) {
    return <EmptyRow label="No local skill versions are registered." />
  }
  return (
    <>
      {view.truncated ? (
        <p className="mb-3 text-xs text-amber">
          Showing the first {view.total} skill versions; the local registry is larger.
        </p>
      ) : null}
      <ul className="divide-y divide-line">
        {view.skills.map((skill) => (
          <li key={`${skill.skill_id}@${skill.version}`} className="px-1 py-2.5">
            <div className="flex items-center gap-2">
              <span className="truncate text-sm text-text-1">{skill.name}</span>
              <Chip tone="muted">{skill.version}</Chip>
              <Chip tone="signal">{skill.status}</Chip>
            </div>
            <div className="mt-1 text-xs leading-relaxed text-text-2">
              {skill.description}
            </div>
            <div className="mc-value mt-1 mc-text-2xs text-text-3">
              {skill.skill_id} · {skill.provenance}
              {skill.permissions.length > 0 ? ` · ${skill.permissions.join(', ')}` : ''}
            </div>
          </li>
        ))}
      </ul>
    </>
  )
}

function ToolsBody({ view }: { view: ToolsView }) {
  if (view.tools.length === 0) {
    return <EmptyRow label="No local tool specs are registered." />
  }
  return (
    <ul className="divide-y divide-line">
      {view.tools.map((tool) => (
        <li key={tool.name} className="flex items-center gap-3 px-1 py-2.5">
          <Wrench size={14} className="flex-none text-text-3" />
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm text-text-1">{tool.name}</div>
            <div className="text-xs text-text-3">{tool.description}</div>
          </div>
          <Chip tone="muted">{tool.risk}</Chip>
        </li>
      ))}
    </ul>
  )
}

type ServiceId = 'tasks' | 'audit' | 'memories' | 'owner' | 'runtime' | 'skills' | 'tools'

const CLOSED_SERVICES: Record<ServiceId, boolean> = {
  tasks: false,
  audit: false,
  memories: false,
  owner: false,
  runtime: false,
  skills: false,
  tools: false,
}

export function ObservabilityPage() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const enabled = Boolean(token)
  const [taskLimit, setTaskLimit] = useState(50)
  const [auditLimit, setAuditLimit] = useState(50)
  const [memoryLimit, setMemoryLimit] = useState(100)
  // An on-demand read is fetched only after its service is opened; closing it
  // keeps the already-read data instead of discarding it.
  const [openServices, setOpenServices] = useState<Record<ServiceId, boolean>>(CLOSED_SERVICES)
  const opened = (id: ServiceId) => Boolean(openServices[id])
  const setOpened = (id: ServiceId, open: boolean) =>
    setOpenServices((previous) =>
      previous[id] === open ? previous : { ...previous, [id]: open },
    )

  const directTasks = useQuery({
    queryKey: scopeKey(scope, 'observe-tasks-direct', String(taskLimit)),
    queryFn: () => fetchObserveTasks(csrf, taskLimit),
    enabled: enabled && opened('tasks'),
  })
  const directAudit = useQuery({
    queryKey: scopeKey(scope, 'observe-audit-direct', String(auditLimit)),
    queryFn: () => fetchObserveAudit(csrf, auditLimit),
    enabled: enabled && opened('audit'),
  })
  const directMemories = useQuery({
    queryKey: scopeKey(scope, 'observe-memories-direct', String(memoryLimit)),
    queryFn: () => fetchObserveMemories(csrf, memoryLimit),
    enabled: enabled && opened('memories'),
  })
  const directOwner = useQuery({
    queryKey: scopeKey(scope, 'observe-owner-direct'),
    queryFn: () => fetchObserveOwner(csrf),
    enabled: enabled && opened('owner'),
  })
  const directRuntime = useQuery({
    queryKey: scopeKey(scope, 'observe-runtime-direct'),
    queryFn: () => fetchObserveRuntime(csrf),
    enabled: enabled && opened('runtime'),
  })

  const overview = useQuery({
    queryKey: scopeKey(scope, 'observe-overview'),
    queryFn: () => fetchObserveOverview(csrf),
    enabled,
    refetchInterval: 15_000,
  })
  const skills = useQuery({
    queryKey: scopeKey(scope, 'observe-skills'),
    queryFn: () => fetchObserveSkills(csrf),
    enabled: enabled && opened('skills'),
  })
  const tools = useQuery({
    queryKey: scopeKey(scope, 'observe-tools'),
    queryFn: () => fetchObserveTools(csrf),
    enabled: enabled && opened('tools'),
  })

  const data = overview.data

  const detailStates: Record<ServiceId, SectionState> = {
    tasks: lazyState(opened('tasks'), directTasks),
    audit: lazyState(opened('audit'), directAudit),
    memories: lazyState(opened('memories'), directMemories),
    owner: lazyState(opened('owner'), directOwner),
    runtime: lazyState(opened('runtime'), directRuntime),
    skills: lazyState(opened('skills'), skills),
    tools: lazyState(opened('tools'), tools),
  }
  const services: ServiceRow[] = [
    ...(data
      ? [
          { id: 'snapshot-evidence', label: 'Evidence & risk (snapshot)', state: localState(data.evidence.available, data.evidence.reason) },
          { id: 'snapshot-agents', label: 'Agents (snapshot)', state: localState(data.agents.available, data.agents.reason) },
          { id: 'snapshot-tasks', label: 'Tasks (snapshot)', state: localState(data.tasks.available, data.tasks.reason) },
          { id: 'snapshot-memories', label: 'Memories (snapshot)', state: localState(data.memories.available, data.memories.reason) },
          { id: 'snapshot-audit', label: 'Audit (snapshot)', state: localState(data.audit.available, data.audit.reason) },
          { id: 'snapshot-owner', label: 'Owner (snapshot)', state: localState(data.owner.available, data.owner.reason) },
        ]
      : []),
    { id: 'tasks', label: 'Tasks endpoint', state: detailStates.tasks },
    { id: 'audit', label: 'Audit endpoint', state: detailStates.audit },
    { id: 'memories', label: 'Memories endpoint', state: detailStates.memories },
    { id: 'owner', label: 'Owner endpoint', state: detailStates.owner },
    { id: 'runtime', label: 'Runtime endpoint', state: detailStates.runtime },
    { id: 'skills', label: 'Skills endpoint', state: detailStates.skills },
    { id: 'tools', label: 'Tools endpoint', state: detailStates.tools },
  ]

  // Manual refresh reads the snapshot again and only the services already
  // opened: a closed service is still never fetched.
  const refresh = () => {
    void overview.refetch()
    if (opened('skills')) void skills.refetch()
    if (opened('tools')) void tools.refetch()
    if (opened('tasks')) void directTasks.refetch()
    if (opened('audit')) void directAudit.refetch()
    if (opened('memories')) void directMemories.refetch()
    if (opened('owner')) void directOwner.refetch()
    if (opened('runtime')) void directRuntime.refetch()
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-text-1">Observability</h2>
          <p className="mt-0.5 text-xs text-text-3">
            Local read-only runtime state. No writes, no authority, no independent
            verification.
          </p>
        </div>
        <button
          type="button"
          className="mc-icon-btn"
          onClick={refresh}
          disabled={overview.isFetching}
          aria-label="Refresh observability data"
          title="Refresh observability data"
        >
          <RefreshCw
            size={13}
            className={overview.isFetching ? 'animate-spin' : ''}
            aria-hidden="true"
          />
        </button>
      </div>

      <Panel as="div" variant="section" className="flex flex-wrap items-start gap-3">
        <AlertTriangle size={15} className="mt-0.5 flex-none text-amber" />
        <div className="min-w-0 text-xs leading-relaxed text-text-3">
          <span className="text-text-1">Read-only local snapshot.</span> Peer authority is
          unavailable: the <span className="mc-value">/v1</span> business boundary stays
          closed, and no value here is independently verified or authorized. Risk numbers
          are the local legacy heuristic&apos;s estimate over local findings; memory text
          is the local store&apos;s own.
        </div>
        <div className="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-1.5">
          <Chip tone="amber">read_only</Chip>
          <Chip tone="muted">peer authority unavailable</Chip>
          <Chip tone="muted">write_controls false</Chip>
        </div>
      </Panel>

      <PilotGate>
        {overview.isLoading ? (
          <div aria-live="polite">
            <LoadingBlock label="Reading local runtime state…" />
          </div>
        ) : overview.error ? (
          <div className="mc-panel p-4" aria-live="polite">
            <PilotErrorNote error={overview.error} />
          </div>
        ) : !data ? null : (
          <div className="space-y-4">
            <ExceptionsSummary collectedAt={data.collected_at} services={services} />
            <p className="mc-caption" role="status">
              Overview window: each snapshot section below shows up to 50 rows (limit 50).
            </p>
            <Section
              title="Evidence & risk"
              icon={ShieldCheck}
              endpoint="GET /api/pilot/observe/overview"
              state={localState(data.evidence.available, data.evidence.reason)}
            >
              <EvidenceBody view={data.evidence} />
            </Section>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <Section
                title="Runtime"
                icon={Activity}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(true, null)}
              >
                <RuntimeBody view={data.runtime} />
              </Section>
              <Section
                title="Owner"
                icon={Gauge}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.owner.available, data.owner.reason)}
              >
                <OwnerBody view={data.owner} />
              </Section>
              <Section
                title="Agents"
                icon={Bot}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.agents.available, data.agents.reason)}
              >
                <AgentsBody view={data.agents} />
              </Section>
              <Section
                title="Tasks"
                icon={FolderKanban}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.tasks.available, data.tasks.reason)}
              >
                <TasksBody view={data.tasks} />
              </Section>
              <Section
                title="Memories"
                icon={Brain}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.memories.available, data.memories.reason)}
              >
                <MemoriesBody view={data.memories} />
              </Section>
              <Section
                title="Audit"
                icon={ScrollText}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.audit.available, data.audit.reason)}
              >
                <AuditBody view={data.audit} />
              </Section>
              <LazySection
                id="skills"
                title="Skills"
                icon={Sparkles}
                endpoint="GET /api/pilot/observe/skills"
                state={detailStates.skills}
                readAt={skills.dataUpdatedAt}
                open={opened('skills')}
                onToggle={(open) => setOpened('skills', open)}
              >
                {skills.data ? <SkillsBody view={skills.data} /> : null}
              </LazySection>
              <LazySection
                id="tools"
                title="Tools"
                icon={Wrench}
                endpoint="GET /api/pilot/observe/tools"
                state={detailStates.tools}
                readAt={tools.dataUpdatedAt}
                open={opened('tools')}
                onToggle={(open) => setOpened('tools', open)}
              >
                {tools.data ? <ToolsBody view={tools.data} /> : null}
              </LazySection>
            </div>
            <div className="space-y-4">
              <div className="mc-meta">
                On-demand service reads · read-only · no write controls · a closed
                service is not fetched
              </div>
              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <LazySection
                  id="tasks"
                  title="Tasks (direct)"
                  icon={FolderKanban}
                  endpoint="GET /api/pilot/observe/tasks"
                  state={detailStates.tasks}
                  readAt={directTasks.dataUpdatedAt}
                  open={opened('tasks')}
                  onToggle={(open) => setOpened('tasks', open)}
                  action={
                    <>
                      <LimitSelect
                        label="Tasks limit"
                        value={taskLimit}
                        onChange={setTaskLimit}
                      />
                      <RefreshButton
                        label="Refresh tasks endpoint"
                        busy={directTasks.isFetching}
                        onClick={() => void directTasks.refetch()}
                      />
                    </>
                  }
                >
                  {directTasks.data ? <TasksBody view={directTasks.data} /> : null}
                </LazySection>
                <LazySection
                  id="audit"
                  title="Audit (direct)"
                  icon={ScrollText}
                  endpoint="GET /api/pilot/observe/audit"
                  state={detailStates.audit}
                  readAt={directAudit.dataUpdatedAt}
                  open={opened('audit')}
                  onToggle={(open) => setOpened('audit', open)}
                  action={
                    <>
                      <LimitSelect
                        label="Audit limit"
                        value={auditLimit}
                        onChange={setAuditLimit}
                      />
                      <RefreshButton
                        label="Refresh audit endpoint"
                        busy={directAudit.isFetching}
                        onClick={() => void directAudit.refetch()}
                      />
                    </>
                  }
                >
                  {directAudit.data ? <AuditBody view={directAudit.data} /> : null}
                </LazySection>
                <LazySection
                  id="memories"
                  title="Memories (direct)"
                  icon={Brain}
                  endpoint="GET /api/pilot/observe/memories"
                  state={detailStates.memories}
                  readAt={directMemories.dataUpdatedAt}
                  open={opened('memories')}
                  onToggle={(open) => setOpened('memories', open)}
                  action={
                    <>
                      <LimitSelect
                        label="Memories limit"
                        value={memoryLimit}
                        onChange={setMemoryLimit}
                      />
                      <RefreshButton
                        label="Refresh memories endpoint"
                        busy={directMemories.isFetching}
                        onClick={() => void directMemories.refetch()}
                      />
                    </>
                  }
                >
                  {directMemories.data ? <MemoriesBody view={directMemories.data} /> : null}
                </LazySection>
                <LazySection
                  id="owner"
                  title="Owner (direct)"
                  icon={Gauge}
                  endpoint="GET /api/pilot/observe/owner"
                  state={detailStates.owner}
                  readAt={directOwner.dataUpdatedAt}
                  open={opened('owner')}
                  onToggle={(open) => setOpened('owner', open)}
                  action={
                    <RefreshButton
                      label="Refresh owner endpoint"
                      busy={directOwner.isFetching}
                      onClick={() => void directOwner.refetch()}
                    />
                  }
                >
                  {directOwner.data ? <OwnerBody view={directOwner.data} /> : null}
                </LazySection>
                <LazySection
                  id="runtime"
                  title="Runtime (direct)"
                  icon={Activity}
                  endpoint="GET /api/pilot/observe/runtime"
                  state={detailStates.runtime}
                  readAt={directRuntime.dataUpdatedAt}
                  open={opened('runtime')}
                  onToggle={(open) => setOpened('runtime', open)}
                  action={
                    <RefreshButton
                      label="Refresh runtime endpoint"
                      busy={directRuntime.isFetching}
                      onClick={() => void directRuntime.refetch()}
                    />
                  }
                >
                  {directRuntime.data ? <RuntimeBody view={directRuntime.data} /> : null}
                </LazySection>
              </div>
            </div>
            <div className="mc-meta text-right" role="status">
              collected {data.collected_at} · read-only · no write controls
            </div>
          </div>
        )}
      </PilotGate>
    </div>
  )
}
