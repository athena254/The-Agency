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

type SectionState =
  | { kind: 'loading' }
  | { kind: 'error'; error: unknown }
  | { kind: 'unavailable'; reason: string | null }
  | { kind: 'ready' }

/** One row of the component summary; `key` is its anchor suffix. */
interface ComponentEntry {
  key: string
  title: string
  state: SectionState
  lastSuccess: number | null
}

function localState(available: boolean, reason: string | null): SectionState {
  return available ? { kind: 'ready' } : { kind: 'unavailable', reason }
}

function queryState(query: {
  isLoading: boolean
  error: unknown
  data: { available: boolean; reason: string | null } | undefined
}): SectionState {
  if (query.isLoading) return { kind: 'loading' }
  if (query.error) return { kind: 'error', error: query.error }
  if (!query.data) return { kind: 'loading' }
  return localState(query.data.available, query.data.reason)
}

function directState(query: {
  isLoading: boolean
  error: unknown
  data: unknown
}): SectionState {
  if (query.error) return { kind: 'error', error: query.error }
  if (query.isLoading || !query.data) return { kind: 'loading' }
  return { kind: 'ready' }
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
  id,
  title,
  icon: Icon,
  endpoint,
  state,
  lastSuccess,
  action,
  children,
}: {
  /** Anchor the component summary links to. */
  id: string
  title: string
  icon: LucideIcon
  endpoint: string
  state: SectionState
  /** Client time of the last successful read for this section, if any. */
  lastSuccess?: number | null
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <Panel id={id} variant="padded" className="flex scroll-mt-4 flex-col">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-text-1">
          <Icon size={14} className="flex-none text-text-3" /> {title}
        </h3>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {action}
          <span className="mc-meta min-w-0 [overflow-wrap:anywhere]" title={endpoint}>{endpoint}</span>
          {lastSuccess ? (
            <span className="mc-caption">
              last success {formatDateTime(new Date(lastSuccess).toISOString(), true)}
            </span>
          ) : state.kind === 'error' ? (
            <span className="mc-caption">no successful read</span>
          ) : null}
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
        <li key={item.id} className="px-1 py-2.5">
          <div className="flex items-center gap-2">
            <span className="mc-value mc-text-xs text-text-3">{item.agent_id}</span>
            <Chip tone="signal">{item.tier}</Chip>
            <span className="mc-value mc-text-xs text-text-3">
              importance {item.importance.toFixed(2)}
            </span>
          </div>
          <div className="mt-1 text-xs leading-relaxed text-text-2">{item.content}</div>
          {item.tags.length > 0 ? (
            <div className="mt-1 flex flex-wrap gap-1">
              {item.tags.map((tag) => (
                <Chip key={tag}>{tag}</Chip>
              ))}
            </div>
          ) : null}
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

export function ObservabilityPage() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const enabled = Boolean(token)
  const [taskLimit, setTaskLimit] = useState(50)
  const [auditLimit, setAuditLimit] = useState(50)
  const [memoryLimit, setMemoryLimit] = useState(100)

  const directTasks = useQuery({
    queryKey: scopeKey(scope, 'observe-tasks-direct', String(taskLimit)),
    queryFn: () => fetchObserveTasks(csrf, taskLimit),
    enabled,
  })
  const directAudit = useQuery({
    queryKey: scopeKey(scope, 'observe-audit-direct', String(auditLimit)),
    queryFn: () => fetchObserveAudit(csrf, auditLimit),
    enabled,
  })
  const directMemories = useQuery({
    queryKey: scopeKey(scope, 'observe-memories-direct', String(memoryLimit)),
    queryFn: () => fetchObserveMemories(csrf, memoryLimit),
    enabled,
  })
  const directOwner = useQuery({
    queryKey: scopeKey(scope, 'observe-owner-direct'),
    queryFn: () => fetchObserveOwner(csrf),
    enabled,
  })
  const directRuntime = useQuery({
    queryKey: scopeKey(scope, 'observe-runtime-direct'),
    queryFn: () => fetchObserveRuntime(csrf),
    enabled,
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
    enabled,
    refetchInterval: 30_000,
  })
  const tools = useQuery({
    queryKey: scopeKey(scope, 'observe-tools'),
    queryFn: () => fetchObserveTools(csrf),
    enabled,
    refetchInterval: 30_000,
  })

  const data = overview.data

  // One descriptor per readable component: the eight overview sections plus
  // the skills/tools registries and the five direct endpoint views. Counts are
  // over what has reported - a pending source is never counted as unavailable
  // or as zero, and a failed source is never counted as readable.
  const components: ComponentEntry[] = data
    ? [
        { key: 'evidence', title: 'Evidence & risk', state: localState(data.evidence.available, data.evidence.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'runtime', title: 'Runtime', state: localState(true, null), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'owner', title: 'Owner', state: localState(data.owner.available, data.owner.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'agents', title: 'Agents', state: localState(data.agents.available, data.agents.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'tasks', title: 'Tasks', state: localState(data.tasks.available, data.tasks.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'memories', title: 'Memories', state: localState(data.memories.available, data.memories.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'audit', title: 'Audit', state: localState(data.audit.available, data.audit.reason), lastSuccess: overview.dataUpdatedAt || null },
        { key: 'skills', title: 'Skills', state: queryState(skills), lastSuccess: skills.dataUpdatedAt || null },
        { key: 'tools', title: 'Tools', state: queryState(tools), lastSuccess: tools.dataUpdatedAt || null },
        { key: 'tasks-direct', title: 'Tasks (direct)', state: queryState(directTasks), lastSuccess: directTasks.dataUpdatedAt || null },
        { key: 'audit-direct', title: 'Audit (direct)', state: queryState(directAudit), lastSuccess: directAudit.dataUpdatedAt || null },
        { key: 'memories-direct', title: 'Memories (direct)', state: queryState(directMemories), lastSuccess: directMemories.dataUpdatedAt || null },
        { key: 'owner-direct', title: 'Owner (direct)', state: queryState(directOwner), lastSuccess: directOwner.dataUpdatedAt || null },
        { key: 'runtime-direct', title: 'Runtime (direct)', state: directState(directRuntime), lastSuccess: directRuntime.dataUpdatedAt || null },
      ]
    : []
  const reported = components.filter((entry) => entry.state.kind !== 'loading')
  const readable = reported.filter((entry) => entry.state.kind === 'ready').length
  const unavailable = reported.filter((entry) => entry.state.kind === 'unavailable').length
  const failedReads = reported.filter((entry) => entry.state.kind === 'error').length
  const stillLoading = components.length - reported.length
  const problems = components.filter(
    (entry) => entry.state.kind === 'unavailable' || entry.state.kind === 'error',
  )

  const refresh = () => {
    void overview.refetch()
    void skills.refetch()
    void tools.refetch()
    void directTasks.refetch()
    void directAudit.refetch()
    void directMemories.refetch()
    void directOwner.refetch()
    void directRuntime.refetch()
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
            <Panel variant="padded" aria-label="Component summary" data-testid="observe-summary">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="mc-section-title">Component summary</h3>
                <Chip tone="muted">read-only</Chip>
                <span className="ml-auto flex items-center gap-2 text-xs text-text-2">
                  Runtime health <StateChip state={data.runtime.status} />
                </span>
              </div>
              <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
                <PanelRow label="Availability">
                  {readable} of {reported.length} reported components readable
                  {unavailable ? ` · ${unavailable} unavailable` : ''}
                  {failedReads ? ` · ${failedReads} failed to read` : ''}
                  {stillLoading ? ` · ${stillLoading} still loading` : ''}
                </PanelRow>
                <PanelRow label="Last successful read">
                  {overview.dataUpdatedAt
                    ? formatDateTime(new Date(overview.dataUpdatedAt).toISOString(), true)
                    : 'None'}
                </PanelRow>
              </dl>
              <p className="mc-caption mt-2">
                Health is the runtime status; availability is whether each component answered.
                They are separate: a started runtime can still have an unreadable component.
              </p>
              {problems.length ? (
                <div className="mt-3 border-t border-line pt-3">
                  <div className="mc-label mb-2">Needs attention before the logs</div>
                  <ul className="space-y-1">
                    {problems.map((entry) => (
                      <li key={entry.key} className="text-xs text-text-2">
                        <a className="mc-link" href={`#observe-${entry.key}`}>{entry.title}</a>
                        <span className="text-text-3">
                          {' '}—{' '}
                          {entry.state.kind === 'unavailable'
                            ? entry.state.reason?.trim() || 'unavailable; the server reported no reason'
                            : 'the read failed; open the section for the error'}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : (
                <p className="mc-caption mt-2">Every reported component is readable.</p>
              )}
            </Panel>
            <p className="mc-caption" role="status">
              Overview window: each section below shows up to 50 rows (limit 50).
            </p>
            <Section
              id="observe-evidence"
              title="Evidence & risk"
              icon={ShieldCheck}
              endpoint="GET /api/pilot/observe/overview"
              state={localState(data.evidence.available, data.evidence.reason)}
              lastSuccess={overview.dataUpdatedAt}
            >
              <EvidenceBody view={data.evidence} />
            </Section>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <Section
                id="observe-runtime"
                title="Runtime"
                icon={Activity}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(true, null)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <RuntimeBody view={data.runtime} />
              </Section>
              <Section
                id="observe-owner"
                title="Owner"
                icon={Gauge}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.owner.available, data.owner.reason)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <OwnerBody view={data.owner} />
              </Section>
              <Section
                id="observe-agents"
                title="Agents"
                icon={Bot}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.agents.available, data.agents.reason)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <AgentsBody view={data.agents} />
              </Section>
              <Section
                id="observe-tasks"
                title="Tasks"
                icon={FolderKanban}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.tasks.available, data.tasks.reason)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <TasksBody view={data.tasks} />
              </Section>
              <Section
                id="observe-memories"
                title="Memories"
                icon={Brain}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.memories.available, data.memories.reason)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <MemoriesBody view={data.memories} />
              </Section>
              <Section
                id="observe-audit"
                title="Audit"
                icon={ScrollText}
                endpoint="GET /api/pilot/observe/overview"
                state={localState(data.audit.available, data.audit.reason)}
                lastSuccess={overview.dataUpdatedAt}
              >
                <AuditBody view={data.audit} />
              </Section>
              <Section
                id="observe-skills"
                title="Skills"
                icon={Sparkles}
                endpoint="GET /api/pilot/observe/skills"
                state={queryState(skills)}
                lastSuccess={skills.dataUpdatedAt}
              >
                {skills.data ? <SkillsBody view={skills.data} /> : null}
              </Section>
              <Section
                id="observe-tools"
                title="Tools"
                icon={Wrench}
                endpoint="GET /api/pilot/observe/tools"
                state={queryState(tools)}
                lastSuccess={tools.dataUpdatedAt}
              >
                {tools.data ? <ToolsBody view={tools.data} /> : null}
              </Section>
            </div>
            <div className="space-y-4">
              <div className="mc-meta">
                Direct endpoint views · read-only · no write controls
              </div>
              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <Section
                  id="observe-tasks-direct"
                  title="Tasks (direct)"
                  icon={FolderKanban}
                  endpoint="GET /api/pilot/observe/tasks"
                  state={queryState(directTasks)}
                  lastSuccess={directTasks.dataUpdatedAt}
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
                </Section>
                <Section
                  id="observe-audit-direct"
                  title="Audit (direct)"
                  icon={ScrollText}
                  endpoint="GET /api/pilot/observe/audit"
                  state={queryState(directAudit)}
                  lastSuccess={directAudit.dataUpdatedAt}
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
                </Section>
                <Section
                  id="observe-memories-direct"
                  title="Memories (direct)"
                  icon={Brain}
                  endpoint="GET /api/pilot/observe/memories"
                  state={queryState(directMemories)}
                  lastSuccess={directMemories.dataUpdatedAt}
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
                </Section>
                <Section
                  id="observe-owner-direct"
                  title="Owner (direct)"
                  icon={Gauge}
                  endpoint="GET /api/pilot/observe/owner"
                  state={queryState(directOwner)}
                  lastSuccess={directOwner.dataUpdatedAt}
                  action={
                    <RefreshButton
                      label="Refresh owner endpoint"
                      busy={directOwner.isFetching}
                      onClick={() => void directOwner.refetch()}
                    />
                  }
                >
                  {directOwner.data ? <OwnerBody view={directOwner.data} /> : null}
                </Section>
                <Section
                  id="observe-runtime-direct"
                  title="Runtime (direct)"
                  icon={Activity}
                  endpoint="GET /api/pilot/observe/runtime"
                  state={directState(directRuntime)}
                  lastSuccess={directRuntime.dataUpdatedAt}
                  action={
                    <RefreshButton
                      label="Refresh runtime endpoint"
                      busy={directRuntime.isFetching}
                      onClick={() => void directRuntime.refetch()}
                    />
                  }
                >
                  {directRuntime.data ? <RuntimeBody view={directRuntime.data} /> : null}
                </Section>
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
