import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Bot, RefreshCw } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api/client'
import { fetchCapabilities, useCsrf } from '../api/pilot'
import {
  AGENT_CAPABILITY_SECTIONS,
  fetchAgentCapabilities,
  readCapabilitySection,
  type AgentCapabilitiesResponse,
  type AgentCapabilitySectionKey,
} from '../api/agentCapabilities'
import { fetchObserveAgents, type AgentView } from '../api/observe'
import {
  capabilityState,
  failureLabel,
  type OwnerCapabilities,
  type SubsystemAvailability,
} from '../api/planning'
import { useButler } from '../stores/butler'
import { pilotRequest, useAuth } from '../stores/auth'
import { scopeKey, useScope } from '../components/Butler/queries'
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Notice,
  PageHeader,
  TabPanel,
  Tabs,
  type Tone,
} from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'

/*
  Agent directory. Lifecycle and activity are two independent signals (spec
  §4.3): lifecycle comes from identity metadata, activity from the runtime
  record. A missing runtime record is Unknown even when `available` is false.
*/

type AgentRecord = AgentView & {
  version?: string | null
  allowed_tools?: string[]
  can_message?: boolean
  message_unavailable_reason?: string | null
  conversation_links?: { label: string; href: string }[]
  lifecycle?: string | null
}

type Lifecycle = 'Revoked' | 'Registered' | 'Unknown'
type Activity =
  | 'Working'
  | 'Available'
  | 'Idle'
  | 'Inactive'
  | 'Draining'
  | 'Offline'
  | 'Error'
  | 'Unknown'
/**
 * Runtime freshness is derived from the heartbeat snapshot's fetch time:
 * a runtime record whose heartbeat is missing or older than the threshold
 * is Stale, and an identity with no runtime record has no freshness at all -
 * never a fresh default.
 */
type RuntimeFreshness = 'Fresh' | 'Stale' | 'No runtime record'
type Eligibility = 'Can message' | 'Cannot message' | 'Not reported'
type LifecycleFilter = 'All' | Lifecycle
type RuntimeFilter = 'All' | RuntimeFreshness
type EligibilityFilter = 'All' | Eligibility
type DetailTab = 'overview' | 'activity' | 'capabilities'

interface Row {
  id: string
  name: string
  domain: string
  role: string | null
  lifecycle: Lifecycle
  activity: Activity
  runtime: RuntimeFreshness
  eligibility: Eligibility
  rawLifecycle: string
  rawRuntime: string
  trust: string
  capabilities: string[]
  tools: string[]
  version: string | null
  currentTaskId: string | null
  lastHeartbeat: string | null
  stale: boolean
  canMessage: boolean | null
  messageReason: string | null
  links: { label: string; href: string }[]
  identitySource: string
  fromObserve: boolean
}

const STALE_AFTER_MS = 120_000
/** Bounded table window; search always covers every loaded row first. */
const PAGE_SIZE = 25
const LIFECYCLE_FILTERS: LifecycleFilter[] = ['All', 'Registered', 'Revoked', 'Unknown']
const RUNTIME_FILTERS: RuntimeFilter[] = ['All', 'Fresh', 'Stale', 'No runtime record']
const ELIGIBILITY_FILTERS: EligibilityFilter[] = ['All', 'Can message', 'Cannot message', 'Not reported']
const DETAIL_TABS: { key: DetailTab; label: string }[] = [
  { key: 'overview', label: 'Overview' },
  { key: 'activity', label: 'Activity' },
  { key: 'capabilities', label: 'Capabilities' },
]
const SECTION_LINKS: Record<
  AgentCapabilitySectionKey,
  (agentId: string) => { label: string; to: string }[]
> = {
  personalization: () => [{ label: 'Butler preferences in Settings', to: '/settings' }],
  behavior_tools: () => [
    { label: 'Tool readiness in Observability', to: '/observability' },
    { label: 'Settings', to: '/settings' },
  ],
  memory: (agentId) => [
    { label: 'Memories (filtered)', to: `/memories?agent=${encodeURIComponent(agentId)}` },
  ],
  subagents: () => [
    { label: 'Agents directory', to: '/agents' },
    { label: 'Collaboration history', to: '/threads' },
  ],
  plugins: () => [{ label: 'Shared inventory in Settings', to: '/settings' }],
  mcp_servers: () => [{ label: 'MCP settings', to: '/settings' }],
  skills: () => [{ label: 'Skills catalog', to: '/skills' }],
  commands: () => [{ label: 'Butler conversations', to: '/threads' }],
  hooks: () => [{ label: 'Settings', to: '/settings' }],
}
const PROTECTED_LABEL =
  /(secret|token|password|credential|api[\s_-]*key|private[\s_-]*key|env(ironment)?[\s_-]*(var|variable)|launch[\s_-]*args?|command[\s_-]*line)/i

function lifecycleOf(record: AgentRecord | null): { label: Lifecycle; raw: string } {
  const raw =
    record?.lifecycle ??
    (record ? (record.revoked ? 'revoked' : 'registered') : 'absent')
  if (!record) return { label: 'Unknown', raw: 'absent' }
  if (record.revoked) return { label: 'Revoked', raw }
  if (record.revoked === false) return { label: 'Registered', raw }
  return { label: 'Unknown', raw }
}

function activityOf(record: AgentRecord | null): { label: Activity; raw: string } {
  if (!record || !record.runtime_status) return { label: 'Unknown', raw: record?.runtime_status ?? 'absent' }
  const raw = record.runtime_status
  switch (raw) {
    case 'busy':
      return { label: 'Working', raw }
    case 'idle':
      return { label: record.available === true ? 'Available' : 'Idle', raw }
    case 'draining':
      return { label: 'Draining', raw }
    case 'offline':
      return { label: 'Offline', raw }
    case 'error':
      return { label: 'Error', raw }
    default:
      return raw.toLowerCase().includes('inactive') ? { label: 'Inactive', raw } : { label: 'Unknown', raw }
  }
}

function toneFor(activity: Activity): 'green' | 'signal' | 'muted' | 'amber' | 'red' {
  switch (activity) {
    case 'Available':
      return 'green'
    case 'Working':
      return 'signal'
    case 'Draining':
    case 'Inactive':
      return 'amber'
    case 'Error':
      return 'red'
    default:
      return 'muted'
  }
}

function matchesFilters(
  row: Row,
  lifecycle: LifecycleFilter,
  runtime: RuntimeFilter,
  eligibility: EligibilityFilter,
): boolean {
  if (lifecycle !== 'All' && row.lifecycle !== lifecycle) return false
  if (runtime !== 'All' && row.runtime !== runtime) return false
  if (eligibility !== 'All' && row.eligibility !== eligibility) return false
  return true
}

function detailTab(value: string | null): DetailTab {
  return DETAIL_TABS.find((item) => item.key === value)?.key ?? 'overview'
}

function capabilitySection(value: string | null): AgentCapabilitySectionKey {
  return AGENT_CAPABILITY_SECTIONS.find((item) => item.key === value)?.key ?? AGENT_CAPABILITY_SECTIONS[0].key
}

function capabilityErrorText(error: unknown): string {
  const status = error && typeof error === 'object' && 'status' in error ? error.status : null
  if ([404, 405, 501].includes(status as number)) {
    return 'This endpoint is not exposed by the connected server. No capability rows are shown.'
  }
  return failureLabel(error)
}

type ActionKind = 'View source' | 'Request change' | 'Edit'

function actionKind(raw: string | null | undefined): ActionKind | null {
  const key = (raw ?? '').trim().toLowerCase().replace(/[\s_-]+/g, '_')
  if (['view_source', 'view', 'source', 'inspect'].includes(key)) return 'View source'
  if (['request_change', 'request', 'propose_change'].includes(key)) return 'Request change'
  if (['edit', 'change', 'modify'].includes(key)) return 'Edit'
  return null
}

export function AgentsPage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const startDirectMessage = useButler((state) => state.startDirectMessage)
  const [params, setParams] = useSearchParams()
  const selectedId = params.get('agent')
  const workspaceParam = params.get('workspace')?.trim() || null
  const tab = detailTab(params.get('tab'))
  const sectionKey = capabilitySection(params.get('section'))
  const [query, setQuery] = useState('')
  const [lifecycleFilter, setLifecycleFilter] = useState<LifecycleFilter>('All')
  const [runtimeFilter, setRuntimeFilter] = useState<RuntimeFilter>('All')
  const [eligibilityFilter, setEligibilityFilter] = useState<EligibilityFilter>('All')
  const [limit, setLimit] = useState(PAGE_SIZE)
  const lastTrigger = useRef<HTMLElement | null>(null)

  type RosterEntry = {
    id: string
    name: string
    domain: string
    status?: string
    role?: string
    parent_id?: string | null
    identity_source?: string
  }
  const roster = useQuery({
    queryKey: scopeKey(scope, 'agent-roster'),
    queryFn: () => api.get<{ agents: RosterEntry[] }>('/api/agents'),
    enabled: Boolean(token),
    refetchInterval: 15_000,
  })
  // The durable installed-agent manifest: re-read server-side on every poll,
  // so agents added or removed by an operator appear without a reload.
  const manifest = useQuery({
    queryKey: scopeKey(scope, 'pilot-agent-manifest'),
    queryFn: () => pilotRequest<{ agents: RosterEntry[]; total: number }>('/api/pilot/agents'),
    enabled: Boolean(token),
    refetchInterval: 15_000,
  })
  const observe = useQuery({
    queryKey: scopeKey(scope, 'observe-agents'),
    queryFn: () => fetchObserveAgents(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
  })
  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf) as Promise<OwnerCapabilities>,
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  const agentCaps = useQuery({
    queryKey: [...scopeKey(scope, 'agent-capabilities', selectedId), workspaceParam],
    queryFn: () => fetchAgentCapabilities(csrf, selectedId as string, workspaceParam),
    enabled: Boolean(token && selectedId && tab === 'capabilities'),
    staleTime: 60_000,
    retry: 1,
  })

  const directChat = capabilityState(
    capabilities.data?.direct_chat as boolean | SubsystemAvailability | undefined,
    'Direct chat is not reported by /api/pilot/capabilities.',
  )
  const directChatEnabled = directChat.status === 'Available'

  const rows = useMemo<Row[]>(() => {
    const observed = observe.data?.available ? observe.data.agents : []
    const byId = new Map(observed.map((agent) => [agent.id, agent as AgentRecord]))
    const rosterById = new Map<string, RosterEntry>()
    for (const entry of roster.data?.agents ?? []) rosterById.set(entry.id, entry)
    for (const entry of manifest.data?.agents ?? []) {
      if (!rosterById.has(entry.id)) rosterById.set(entry.id, entry)
    }
    const rosterRows = [...rosterById.values()]
    const ids = [...new Set([...rosterRows.map((agent) => agent.id), ...observed.map((a) => a.id)])]

    return ids.map((id) => {
      const record = byId.get(id) ?? null
      const rosterEntry = rosterById.get(id)
      // Manifest rows are durable registrations with no runtime record yet:
      // report Registered honestly instead of Unknown.
      const lifecycle =
        !record && rosterEntry?.role
          ? { label: 'Registered' as Lifecycle, raw: `manifest:${rosterEntry.role}` }
          : lifecycleOf(record)
      const activity = activityOf(record)
      const heartbeat = record?.last_heartbeat ?? null
      // Use the snapshot's fetch time, not the render clock, so staleness is pure.
      const reference = observe.dataUpdatedAt
      const heartbeatAge = heartbeat && reference ? reference - new Date(heartbeat).getTime() : Number.NaN
      const stale = Boolean(record?.runtime_status) && (Number.isNaN(heartbeatAge) || heartbeatAge > STALE_AFTER_MS)
      const canMessage =
        typeof record?.can_message === 'boolean' ? record.can_message : null
      const messageReason =
        record?.message_unavailable_reason ??
        (canMessage === null ? 'Eligibility is not reported for this identity.' : null)
      // Freshness needs a runtime record: an identity with none is "No
      // runtime record", never Fresh, and a stale heartbeat never reads fresh.
      const runtime: RuntimeFreshness = record?.runtime_status
        ? stale
          ? 'Stale'
          : 'Fresh'
        : 'No runtime record'
      const eligibility: Eligibility =
        canMessage === true ? 'Can message' : canMessage === false ? 'Cannot message' : 'Not reported'
      return {
        id,
        name: record?.name ?? rosterEntry?.name ?? id,
        domain: record?.domain ?? rosterEntry?.domain ?? '—',
        role: rosterEntry?.role ?? null,
        lifecycle: lifecycle.label,
        activity: activity.label,
        runtime,
        eligibility,
        rawLifecycle: lifecycle.raw,
        rawRuntime: activity.raw,
        trust: record?.trust_level ?? '—',
        capabilities: (record?.capabilities ?? []).map((cap) => cap.name),
        tools: record?.allowed_tools ?? [],
        version: record?.version ?? null,
        currentTaskId: record?.current_task_id ?? null,
        lastHeartbeat: heartbeat,
        stale,
        canMessage,
        messageReason,
        links: record?.conversation_links ?? [],
        identitySource: rosterEntry?.identity_source ?? (record ? 'runtime observation' : 'Not reported'),
        fromObserve: Boolean(record),
      }
    })
  }, [observe.data, observe.dataUpdatedAt, roster.data, manifest.data])

  // Search covers every loaded row (name, ID, domain, capability, trust);
  // the table then renders a bounded window so a large directory cannot
  // become hundreds of focus stops.
  const visible = rows.filter((row) => {
    const needle = query.trim().toLowerCase()
    const matchesQuery =
      !needle ||
      [row.name, row.id, row.domain, row.role ?? '', row.trust, ...row.capabilities, ...row.tools].some(
        (value) => value.toLowerCase().includes(needle),
      )
    return (
      matchesQuery &&
      matchesFilters(row, lifecycleFilter, runtimeFilter, eligibilityFilter)
    )
  })
  const shown = visible.slice(0, limit)
  const selected = rows.find((row) => row.id === selectedId) ?? null
  const updatedAt = observe.dataUpdatedAt
    ? formatDateTime(new Date(observe.dataUpdatedAt).toISOString(), true)
    : null
  const versionLabel = agentCaps.data?.agent_version || selected?.version || 'Not reported'
  const workspaceLabel = agentCaps.data?.workspace_id || workspaceParam || 'Not reported'

  const select = (id: string, trigger: HTMLElement) => {
    lastTrigger.current = trigger
    const next = new URLSearchParams(params)
    next.set('agent', id)
    setParams(next)
  }
  const close = () => {
    const next = new URLSearchParams(params)
    for (const key of ['agent', 'tab', 'section']) next.delete(key)
    setParams(next)
    window.setTimeout(() => lastTrigger.current?.focus(), 0)
  }
  // Escape closes the open record from anywhere on the page (focus stays on
  // the row button that opened it) and restores focus to that row.
  useEffect(() => {
    if (!selectedId) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      const next = new URLSearchParams(params)
      for (const key of ['agent', 'tab', 'section']) next.delete(key)
      setParams(next)
      window.setTimeout(() => lastTrigger.current?.focus(), 0)
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [selectedId, params, setParams])
  const setTab = (key: DetailTab) => {
    const next = new URLSearchParams(params)
    next.set('tab', key)
    setParams(next)
  }
  const setSection = (key: AgentCapabilitySectionKey) => {
    const next = new URLSearchParams(params)
    next.set('tab', 'capabilities')
    next.set('section', key)
    setParams(next)
  }
  // Roving-tabindex keyboard handling now lives in the shared Tabs primitive.
  const refresh = () => {
    void roster.refetch()
    if (token) void observe.refetch()
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Registered agents"
        detail="Lifecycle comes from identity metadata; activity comes from the runtime record. Both are shown separately."
      />

      {!token ? (
        <Notice tone="info">
          The roster, trust, runtime activity and message eligibility are owner-scoped — add a token
          in Settings to see them.
        </Notice>
      ) : null}
      {selectedId && !selected ? (
        <Notice tone="warning">
          Agent {selectedId} is not in the current directory. Select a listed agent to inspect it.
        </Notice>
      ) : null}
      {observe.error ? (
        <ErrorBlock
          title="Runtime status unavailable"
          detail={failureLabel(observe.error)}
          onRetry={() => void observe.refetch()}
        />
      ) : observe.data && !observe.data.available ? (
        <Notice tone="warning">Runtime view: {observe.data.reason ?? 'Unavailable'}</Notice>
      ) : null}
      {capabilities.error ? (
        <Notice tone="warning">Capability discovery unavailable: {failureLabel(capabilities.error)}</Notice>
      ) : !directChatEnabled ? (
        <Notice tone="warning">
          Direct chat: {directChat.status} — {directChat.reason} Registered identities stay visible.
        </Notice>
      ) : null}

      <section className="mc-panel overflow-hidden">
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
          <label htmlFor="agent-search" className="sr-only">
            Search agents
          </label>
          <input
            id="agent-search"
            className="mc-input max-w-xs"
            placeholder="Search name, ID, domain or capability"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value)
              setLimit(PAGE_SIZE)
            }}
          />
          <label className="sr-only" htmlFor="agent-lifecycle-filter">
            Lifecycle filter
          </label>
          <select
            id="agent-lifecycle-filter"
            className="mc-select w-auto"
            value={lifecycleFilter}
            onChange={(event) => {
              setLifecycleFilter(event.target.value as LifecycleFilter)
              setLimit(PAGE_SIZE)
            }}
          >
            {LIFECYCLE_FILTERS.map((item) => (
              <option key={item} value={item}>
                Lifecycle: {item}
              </option>
            ))}
          </select>
          <label className="sr-only" htmlFor="agent-runtime-filter">
            Runtime freshness filter
          </label>
          <select
            id="agent-runtime-filter"
            className="mc-select w-auto"
            value={runtimeFilter}
            onChange={(event) => {
              setRuntimeFilter(event.target.value as RuntimeFilter)
              setLimit(PAGE_SIZE)
            }}
          >
            {RUNTIME_FILTERS.map((item) => (
              <option key={item} value={item}>
                Runtime: {item}
              </option>
            ))}
          </select>
          <label className="sr-only" htmlFor="agent-eligibility-filter">
            Message eligibility filter
          </label>
          <select
            id="agent-eligibility-filter"
            className="mc-select w-auto"
            value={eligibilityFilter}
            onChange={(event) => {
              setEligibilityFilter(event.target.value as EligibilityFilter)
              setLimit(PAGE_SIZE)
            }}
          >
            {ELIGIBILITY_FILTERS.map((item) => (
              <option key={item} value={item}>
                Eligibility: {item}
              </option>
            ))}
          </select>
          <span className="mc-value ml-auto text-xs text-text-3" data-testid="agents-window">
            Showing {shown.length} of {visible.length} matching · {rows.length} loaded
          </span>
          <button
            type="button"
            className="mc-icon-btn"
            onClick={refresh}
            disabled={roster.isFetching}
            aria-label="Refresh agents"
          >
            <RefreshCw size={13} className={roster.isFetching ? 'animate-spin' : ''} />
          </button>
        </div>

        {!token ? (
          <EmptyState
            title="Owner token required"
            detail="Add an owner token in Settings to load the agent roster."
          />
        ) : roster.isPending && !observe.data ? (
          <LoadingBlock label="Loading agents…" />
        ) : roster.isError && !observe.data ? (
          <div className="p-4">
            <ErrorBlock
              title="Agent roster unavailable"
              detail={failureLabel(roster.error)}
              onRetry={() => void roster.refetch()}
            />
          </div>
        ) : visible.length === 0 ? (
          <EmptyState
            title="No agents match this view"
            detail="Change the search or filter. Revoked, inactive, unavailable and unknown identities are included under All."
          />
        ) : (
          <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Agent directory">
            <table className="w-full text-left" data-testid="agents-table">
              <caption className="sr-only">Agent directory with lifecycle and activity</caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta px-4 py-2.5 font-normal">Agent</th>
                  <th scope="col" className="mc-meta px-3 py-2.5 font-normal">Lifecycle</th>
                  <th scope="col" className="mc-meta px-3 py-2.5 font-normal">Activity</th>
                  <th scope="col" className="mc-meta px-3 py-2.5 font-normal">Eligibility</th>
                  <th scope="col" className="mc-meta px-3 py-2.5 font-normal">Trust</th>
                  <th scope="col" className="mc-meta px-3 py-2.5 font-normal">Last heartbeat</th>
                  <th scope="col" className="mc-meta px-4 py-2.5 font-normal">ID</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {shown.map((row) => (
                  <tr
                    key={row.id}
                    id={`agent-row-${row.id}`}
                    className={`hover:bg-ink-1${selectedId === row.id ? ' bg-ink-1' : ''}`}
                  >
                    <td className="px-4 py-2.5">
                      <button
                        type="button"
                        className="flex min-h-11 items-center gap-2 text-left text-sm text-text-1 hover:underline"
                        onClick={(event) => select(row.id, event.currentTarget)}
                        aria-expanded={selectedId === row.id}
                      >
                        <Bot size={14} className="flex-none text-text-3" aria-hidden="true" />
                        <span className="truncate">{row.name}</span>
                        <span className="mc-value hidden mc-text-2xs text-text-3 sm:inline">
                          {row.domain}
                        </span>
                      </button>
                    </td>
                    <td className="px-3 py-2.5">
                      <Badge tone={row.lifecycle === 'Revoked' ? 'red' : row.lifecycle === 'Registered' ? 'green' : 'muted'}>
                        {row.lifecycle}
                      </Badge>
                    </td>
                    <td className="px-3 py-2.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className={`mc-status-dot ${toneFor(row.activity) === 'green' ? 'bg-green' : toneFor(row.activity) === 'signal' ? 'bg-signal' : toneFor(row.activity) === 'amber' ? 'bg-amber' : toneFor(row.activity) === 'red' ? 'bg-red' : 'bg-text-3'}`} aria-hidden="true" />
                        <span className="text-xs text-text-2">{row.activity}</span>
                        {row.stale ? <Badge tone="amber">stale snapshot</Badge> : null}
                      </div>
                    </td>
                    <td className="px-3 py-2.5">
                      <Badge
                        tone={
                          row.eligibility === 'Can message'
                            ? 'green'
                            : row.eligibility === 'Cannot message'
                              ? 'amber'
                              : 'muted'
                        }
                      >
                        {row.eligibility}
                      </Badge>
                    </td>
                    <td className="mc-value px-3 py-2.5 mc-text-xs text-text-2">{row.trust}</td>
                    <td className="px-3 py-2.5">
                      <span
                        className="mc-value mc-text-xs text-text-3"
                        title={row.lastHeartbeat ? formatDateTime(row.lastHeartbeat, true) : undefined}
                      >
                        {formatAge(row.lastHeartbeat)}
                      </span>
                    </td>
                    <td className="mc-value px-4 py-2.5 mc-text-xs text-text-3">{row.id}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {token && rows.length > 0 ? (
          <div className="border-t border-line px-4 py-2" data-testid="agents-window-note">
            <div className="flex flex-wrap items-center gap-2">
              <p className="mc-caption flex-1">
                Search covers all {rows.length} loaded agents; the table renders {PAGE_SIZE} at a
                time.
              </p>
              {visible.length > limit ? (
                <button
                  type="button"
                  className="mc-btn"
                  data-testid="agents-load-more"
                  onClick={() => setLimit((value) => value + PAGE_SIZE)}
                >
                  Load more ({visible.length - shown.length} remaining)
                </button>
              ) : null}
            </div>
            {updatedAt ? <div className="mc-caption mt-1">Updated {updatedAt}</div> : null}
          </div>
        ) : updatedAt ? (
          <div className="border-t border-line px-4 py-2 mc-caption">Updated {updatedAt}</div>
        ) : null}
      </section>

      {selected ? (
        <aside
          className="mc-panel p-5"
          aria-label={`Details for ${selected.name}`}
          data-testid="agent-detail"
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="mc-section-title">{selected.name}</h3>
              <p className="mc-caption mt-1">{selected.id} · {selected.domain}</p>
            </div>
            <button type="button" className="mc-btn" onClick={close}>Close details</button>
          </div>

          <div className="mt-4 flex flex-wrap gap-2">
            <Badge tone={selected.lifecycle === 'Revoked' ? 'red' : selected.lifecycle === 'Registered' ? 'green' : 'muted'}>Lifecycle: {selected.lifecycle}</Badge>
            <Badge tone={toneFor(selected.activity)}>Activity: {selected.activity}</Badge>
            {selected.stale ? <Badge tone="amber">stale snapshot</Badge> : null}
          </div>

          <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-3">
            <Detail label="Agent" value={selected.id} />
            <Detail label="Workspace" value={workspaceLabel} />
            <Detail label="Version" value={versionLabel} />
          </dl>

          <div className="mt-4 border-t border-line pt-3">
            <Tabs
              items={DETAIL_TABS}
              value={tab}
              onChange={setTab}
              idPrefix="agent"
              ariaLabel="Agent detail tabs"
              controlsId="agent-detail-panel"
            />
          </div>

          <TabPanel id="agent-detail-panel" labelledBy={`agent-tab-${tab}`} className="mt-4">
            {tab === 'overview' ? (
              <OverviewTab row={selected} workspaceLabel={workspaceLabel} versionLabel={versionLabel} />
            ) : tab === 'activity' ? (
              <ActivityTab row={selected} />
            ) : (
              <AgentCapabilitiesPanel agentId={selected.id} agentName={selected.name} token={token} sectionKey={sectionKey} payload={agentCaps.data} pending={agentCaps.isPending} error={agentCaps.error} onRetry={() => void agentCaps.refetch()} onSection={setSection} onDraft={() => startDirectMessage(selected.id, selected.name)} />
            )}
          </TabPanel>

          <div className="mt-4 border-t border-line pt-4">
            {directChatEnabled && selected.canMessage === true ? (
              <>
                <button type="button" className="mc-btn mc-btn-primary" data-testid="agent-message" onClick={() => startDirectMessage(selected.id, selected.name)}>
                  Message {selected.name}
                </button>
                <p className="mc-caption mt-1">
                  Opens a draft in Butler. Nothing is sent until you send it there.
                </p>
              </>
            ) : (
              <p className="mc-caption">Message unavailable — {!directChatEnabled ? `${directChat.status}: ${directChat.reason}` : (selected.messageReason ?? 'Server did not report eligibility.')}. {selected.lifecycle === 'Revoked' ? 'This identity is revoked.' : ''}</p>
            )}
            <p className="mc-caption mt-1">
              Group collaboration runs start from a group thread in Threads and stay read-only
              here; a requested specialist is never replaced by another worker silently.
            </p>
          </div>
        </aside>
      ) : null}
    </div>
  )
}

function OverviewTab({ row, workspaceLabel, versionLabel }: { row: Row; workspaceLabel: string; versionLabel: string }) {
  const details: [string, ReactNode][] = [
    ['Purpose (role)', row.role ?? 'Not reported by the server'],
    ['Provenance', row.identitySource],
    ['Raw lifecycle', row.rawLifecycle],
    ['Raw runtime state', row.rawRuntime],
    ['Version', versionLabel],
    ['Workspace', workspaceLabel],
    ['Trust', row.trust],
    ['Capabilities', row.capabilities.join(', ') || 'Not reported'],
    ['Allowed tools', row.tools.join(', ') || 'Not published'],
    ['Eligibility', `${row.eligibility}${row.messageReason ? ` — ${row.messageReason}` : ''}`],
    ['Permitted actions', permittedActions(row)],
    ['Last heartbeat', heartbeatText(row.lastHeartbeat)],
    ['Current task', taskLink(row.currentTaskId)],
  ]
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        {details.map(([label, value]) => <Detail key={label} label={label} value={value} />)}
      </dl>
      <Conversations links={row.links} />
    </div>
  )
}

function ActivityTab({ row }: { row: Row }) {
  const details: [string, ReactNode][] = [
    ['Activity', `${row.activity} (${row.rawRuntime})`],
    ['Runtime freshness', row.runtime],
    ['Lifecycle', `${row.lifecycle} (${row.rawLifecycle})`],
    ['Last heartbeat', heartbeatText(row.lastHeartbeat)],
    ['Current task', taskLink(row.currentTaskId)],
  ]
  return (
    <div className="space-y-3">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        {details.map(([label, value]) => <Detail key={label} label={label} value={value} />)}
      </dl>
      {row.stale ? <Notice tone="warning">Heartbeat snapshot is stale.</Notice> : null}
      <Conversations links={row.links} />
      <div className="flex flex-wrap gap-2 border-t border-line pt-3">
        <Link className="mc-btn" to="/tasks">Open tasks</Link>
        <Link className="mc-btn" to="/threads">Collaboration history</Link>
      </div>
    </div>
  )
}

function AgentCapabilitiesPanel({ agentId, agentName, token, sectionKey, payload, pending, error, onRetry, onSection, onDraft }: {
  agentId: string
  agentName: string
  token: string | null
  sectionKey: AgentCapabilitySectionKey
  payload: AgentCapabilitiesResponse | undefined
  pending: boolean
  error: unknown
  onRetry: () => void
  onSection: (key: AgentCapabilitySectionKey) => void
  onDraft: () => void
}) {
  const definition = AGENT_CAPABILITY_SECTIONS.find((item) => item.key === sectionKey) ?? AGENT_CAPABILITY_SECTIONS[0]
  const scope = payload?.workspace_scope
  const state = payload?.agent_capabilities
  const scopeText = scope
    ? `${scope.mode} · ${scope.workspace_id ?? '—'}${scope.available ? '' : ` (${scope.reason ?? 'unavailable'})`}`
    : 'Not reported'
  return (
    <section data-testid="agent-capabilities" aria-label={`Capabilities for ${agentName}`} className="space-y-3">
      <p className="mc-caption">Read-only inspection. Opening a section or an action never invokes a tool, tests a connection, or runs a command or hook. Request change and Edit open Butler with this agent selected; nothing is sent until you send in Butler.</p>
      <p className="mc-caption">Scope: {scopeText}. Capability projection: {state ? `${state.available ? 'available' : 'unavailable'} — ${state.reason}` : 'Not reported'}.</p>
      {!token ? <Notice tone="info">Add an owner token in Settings to read the agent capability projection.</Notice> : null}
      {token && pending ? <LoadingBlock label="Loading agent capabilities…" /> : null}
      {token && error ? <ErrorBlock title="Agent capabilities unavailable" detail={capabilityErrorText(error)} onRetry={onRetry} /> : null}
      {token && !pending && !error && !payload ? <Notice tone="warning">The server returned no capability projection for this agent.</Notice> : null}
      {token && payload ? (
        <div className="grid min-w-0 gap-3 md:grid-cols-[168px_minmax(0,1fr)]">
          <nav aria-label="Capability sections" className="hidden md:block">
            <ul className="space-y-1">
              {AGENT_CAPABILITY_SECTIONS.map((item) => {
                const active = item.key === sectionKey
                const available = readCapabilitySection(payload, item.key).available
                return (
                  <li key={item.key}>
                    <button type="button" className={`mc-btn w-full justify-start${active ? ' mc-btn-primary' : ''}`} aria-current={active ? 'true' : undefined} onClick={() => onSection(item.key)}>
                      {item.label}{available ? null : <span className="sr-only"> (unavailable)</span>}
                    </button>
                  </li>
                )
              })}
            </ul>
          </nav>
          <div className="min-w-0">
            <label className="sr-only" htmlFor="agent-capability-section-picker">Capability section</label>
            <select id="agent-capability-section-picker" className="mc-select md:hidden" value={sectionKey} onChange={(event) => onSection(event.target.value as AgentCapabilitySectionKey)}>
              {AGENT_CAPABILITY_SECTIONS.map((item) => <option key={item.key} value={item.key}>{item.label}</option>)}
            </select>
            <CapabilitySectionBody definition={definition} section={readCapabilitySection(payload, sectionKey)} agentId={agentId} onDraft={onDraft} />
          </div>
        </div>
      ) : null}
    </section>
  )
}

function CapabilitySectionBody({ definition, section, agentId, onDraft }: {
  definition: (typeof AGENT_CAPABILITY_SECTIONS)[number]
  section: ReturnType<typeof readCapabilitySection>
  agentId: string
  onDraft: () => void
}) {
  const links = SECTION_LINKS[definition.key](agentId)
  const reason = section.reason?.trim() || 'The server did not report a reason.'
  return (
    <article data-testid="agent-capabilities-section" aria-labelledby={`cap-section-${definition.key}`} className="mc-panel mt-3 min-w-0 p-4 md:mt-0">
      <h4 id={`cap-section-${definition.key}`} className="mc-card-title">{definition.label}</h4>
      <p className="mc-caption mt-1">{definition.note}</p>
      {!section.available ? (
        <div className="mt-3"><Notice tone="warning">Unavailable — {reason}</Notice></div>
      ) : section.rows.length === 0 ? (
        <div className="mt-3"><EmptyState title="No rows reported" detail="The projection returned no entries for this section." /></div>
      ) : (
        <>
          <div className="mc-table-wrap mt-3" tabIndex={0} role="region" aria-label={`${definition.label} rows`}>
            <table className="w-full text-left">
              <caption className="sr-only">{definition.label} effective settings</caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta px-3 py-2 font-normal">Setting</th>
                  <th scope="col" className="mc-meta px-3 py-2 font-normal">Effective value</th>
                  <th scope="col" className="mc-meta px-3 py-2 font-normal">Source</th>
                  <th scope="col" className="mc-meta px-3 py-2 font-normal">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {section.rows.map((row, index) => (
                  <CapabilityRow key={`${row.label}-${index}`} row={row} viewSourceHref={links[0]?.to ?? '/settings'} onDraft={onDraft} />
                ))}
              </tbody>
            </table>
          </div>
          <p className="mc-caption mt-2">Request change and Edit open Butler with this agent selected. Nothing is sent until you send.</p>
        </>
      )}
      <div className="mt-3 flex flex-wrap gap-2 border-t border-line pt-3">
        {links.map((link) => <Link key={link.to} className="mc-link inline-flex items-center" to={link.to}>{link.label}</Link>)}
      </div>
    </article>
  )
}

function CapabilityRow({ row, viewSourceHref, onDraft }: {
  row: ReturnType<typeof readCapabilitySection>['rows'][number]
  viewSourceHref: string
  onDraft: () => void
}) {
  const withheld = PROTECTED_LABEL.test(row.label)
  const value = withheld || typeof row.value !== 'string' ? '' : row.value.trim()
  const reason = withheld
    ? 'Value withheld — secret values and raw process environment or launch arguments are not displayed.'
    : row.unavailable_reason?.trim() || null
  const rawAction = row.available_action?.trim() ?? ''
  const action = actionKind(rawAction)
  return (
    <tr data-testid="agent-capabilities-row">
      <td className="px-3 py-2.5 align-top text-xs text-text-1">
        <div className="break-words">{row.label}</div>
        {reason ? <div className="mc-caption mt-0.5 break-words">{reason}</div> : null}
      </td>
      <td className="px-3 py-2.5 align-top text-xs text-text-2">
        {value ? (
          <div className="break-words">{value}</div>
        ) : (
          <span className="text-text-3">Unknown{reason ? '' : ' — no effective value reported'}</span>
        )}
      </td>
      <td className="px-3 py-2.5 align-top"><SourceBadge source={row.source} /></td>
      <td className="px-3 py-2.5 align-top">
        {!value ? (
          <span className="mc-caption">Unknown</span>
        ) : action === 'View source' ? (
          <Link className="mc-link inline-flex items-center" to={viewSourceHref}>View source</Link>
        ) : action ? (
          <button type="button" className="mc-btn" onClick={onDraft} aria-label={`${action} — draft in Butler; nothing is sent until you send`}>
            {action}
          </button>
        ) : rawAction ? (
          <span className="mc-caption">{rawAction} — no supported console action</span>
        ) : (
          <span className="mc-caption">Read only</span>
        )}
      </td>
    </tr>
  )
}

function SourceBadge({ source }: { source: string | null | undefined }) {
  const raw = typeof source === 'string' ? source.trim() : ''
  if (!raw) return <span className="mc-caption">Unknown</span>
  const key = raw.toLowerCase()
  const tone: Tone =
    key.includes('agent') ? 'amber'
      : key.includes('workspace') || key.includes('blueprint') ? 'signal'
        : key.includes('runtime') ? 'green'
          : 'muted'
  return <Badge tone={tone}>{raw}</Badge>
}

function heartbeatText(iso: string | null): string {
  return iso ? `${formatDateTime(iso, true)} (${formatAge(iso)})` : 'Not reported'
}

/** Only actions the server actually reports; everything else is read-only. */
function permittedActions(row: Row): string {
  if (row.canMessage === true && row.lifecycle !== 'Revoked') {
    return 'Draft a direct Butler request; nothing is sent until you send it there'
  }
  if (row.lifecycle === 'Revoked') return 'Read-only: this identity is revoked'
  if (row.canMessage === false) return 'Read-only: the server reports messaging is unavailable'
  return 'Read-only: message eligibility is not reported'
}

function taskLink(taskId: string | null): ReactNode {
  return taskId ? (
    <Link className="mc-link" to={`/tasks?task=${encodeURIComponent(taskId)}`}>{taskId}</Link>
  ) : (
    'None reported'
  )
}

function Conversations({ links }: { links: { label: string; href: string }[] }) {
  return (
    <div className="border-t border-line pt-4">
      <div className="mc-label mb-2">Conversations</div>
      {links.length > 0 ? (
        <ul className="space-y-1">
          {links.map((link) => <li key={`${link.label}-${link.href}`}><a className="mc-link text-xs" href={link.href}>{link.label}</a></li>)}
        </ul>
      ) : (
        <p className="mc-caption">No conversation links reported by the server.</p>
      )}
    </div>
  )
}

function Detail({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div>
      <dt className="mc-label">{label}</dt>
      <dd className="mt-0.5 break-words text-xs text-text-1">{value}</dd>
    </div>
  )
}
