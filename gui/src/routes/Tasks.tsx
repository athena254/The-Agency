import { useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { Check, Plus, RefreshCw } from 'lucide-react'
import {
  cancelTask,
  fetchCapabilities,
  fetchTasks,
  fetchThreads,
  fetchVerification,
  isPilotAuthFailure,
  pilotErrorMessage,
  useCsrf,
} from '../api/pilot'
import { fetchObserveTasks, type TaskView as ObserveTask } from '../api/observe'
import {
  capabilityState,
  createPlanningItem,
  executionGroup,
  failureLabel,
  fetchPlanningItem,
  fetchPlanningItems,
  planningCard,
  plainExcerpt,
  updatePlanningItem,
  type BoardCard,
  type OwnerCapabilities,
  type PlanningItem,
} from '../api/planning'
import {
  decideIncoming,
  decisionSummary,
  fetchIncoming,
  primaryDestination,
  type IncomingDecision,
  type IncomingItem,
} from '../api/intake'
import { useAuth, pilotRequest } from '../stores/auth'
import { scopeKey, useRuns, useScope } from '../components/Butler/queries'
import { useToast } from '../components/toast'
import { Badge, ConfirmDialog, EmptyState, ErrorBlock, FieldError, LoadingBlock, Notice, ToggleGroup, fieldErrorProps, focusFirstInvalid, parseFieldErrors, useModalDialog, type FieldErrors } from '../components/ui'
import { RunDetailPanel } from '../components/RunDetailPanel'
import { formatDateTime } from '../lib/format'
import { PilotGate } from './PilotShared'

/*
  Tasks: one URL-controlled board/list over two honest sources. Execution comes
  from owner pilot tasks (plus observe status when available); planning comes
  from durable owner-scoped planning records. Moving a planning item never
  dispatches work, and dragging execution cards is not offered.
*/

type Scope = 'execution' | 'planning' | 'incoming'
type Layout = 'board' | 'list'

interface Attribution {
  requestedBy: string | null
  routedTo: string | null
  executedBy: string | null
  reviewedBy: string | null
  requestId: string | null
}

interface StaleDecision {
  id: string
  action: IncomingDecision
  reason: string
  item: IncomingItem | null
}

interface Group {
  key: string
  label: string
  tone: 'muted' | 'signal' | 'amber' | 'green' | 'red'
}

const EXECUTION_GROUPS: Group[] = [
  { key: 'queued', label: 'Queued', tone: 'signal' },
  { key: 'running', label: 'Running', tone: 'signal' },
  { key: 'attention', label: 'Needs attention', tone: 'amber' },
  { key: 'stop', label: 'Stop requested', tone: 'amber' },
  { key: 'completed', label: 'Completed', tone: 'green' },
  { key: 'closed', label: 'Closed', tone: 'muted' },
  { key: 'other', label: 'Other', tone: 'muted' },
]
const PLANNING_GROUPS: Group[] = [
  { key: 'backlog', label: 'Backlog', tone: 'muted' },
  { key: 'ready', label: 'Ready', tone: 'signal' },
  { key: 'in_progress', label: 'In progress', tone: 'signal' },
  { key: 'done', label: 'Done', tone: 'green' },
  { key: 'other', label: 'Other', tone: 'muted' },
]
export function TasksPage() {
  const mcScope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const csrf = useCsrf()
  const toast = useToast()
  const [params, setParams] = useSearchParams()
  const selectedWorkspace = useAuth((state) => state.workspaceId)
  const setSelectedWorkspace = useAuth((state) => state.setWorkspaceId)

  const rawScope = params.get('scope')
  const scope: Scope = rawScope === 'planning' || rawScope === 'incoming' ? rawScope : 'execution'
  const mobileDefault =
    typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
  const viewParam = params.get('view')
  const layout: Layout =
    viewParam === 'board' || viewParam === 'list' ? viewParam : mobileDefault ? 'list' : 'board'
  const selectedId = params.get('task')
  const search = params.get('q') ?? ''
  const statusFilter = params.get('status') ?? ''
  const agentFilter = params.get('agent') ?? ''
  const typeFilter = params.get('type') ?? ''
  const workspace = selectedWorkspace ?? params.get('workspace') ?? ''
  const incomingStatus = params.get('incoming_status') ?? ''
  const requesterKind = params.get('requester_kind') ?? ''
  const connectionFilter = params.get('connection') ?? ''
  const selectedIncomingId = params.get('request')

  const [cursor, setCursor] = useState<string | null>(null)
  const [newOpen, setNewOpen] = useState(false)
  const [newMode, setNewMode] = useState<'plan' | 'run' | null>(null)
  const [planTitle, setPlanTitle] = useState('')
  const [planDescription, setPlanDescription] = useState('')
  const [planDue, setPlanDue] = useState('')
  const [planPriority, setPlanPriority] = useState('')
  const [draftThread, setDraftThread] = useState('')
  const [draftMessage, setDraftMessage] = useState('')
  const [draftReviewed, setDraftReviewed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [planFieldErrors, setPlanFieldErrors] = useState<FieldErrors>({})
  const [reasonFieldError, setReasonFieldError] = useState<string | null>(null)
  const [cancelTarget, setCancelTarget] = useState<BoardCard | null>(null)
  const [pendingMove, setPendingMove] = useState<{ id: string; status: string; label: string } | null>(null)
  const [moveError, setMoveError] = useState<string | null>(null)
  const [decisionDraft, setDecisionDraft] = useState<{
    item: IncomingItem
    decision: IncomingDecision
  } | null>(null)
  const [decisionReason, setDecisionReason] = useState('')
  const [decisionError, setDecisionError] = useState<string | null>(null)
  const [staleDecision, setStaleDecision] = useState<StaleDecision | null>(null)
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)

  const boardRef = useRef<HTMLDivElement>(null)
  const scrollPosition = useRef(0)
  const cardRefs = useRef(new Map<string, HTMLButtonElement>())
  const taskDetailRef = useRef<HTMLElement>(null)
  const incomingDetailRef = useRef<HTMLElement>(null)
  const taskHeadingRef = useRef<HTMLHeadingElement>(null)
  const incomingHeadingRef = useRef<HTMLHeadingElement>(null)

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value === null || value === '') next.delete(key)
    else next.set(key, value)
    setParams(next)
  }

  const handleAuthFailure = (error: unknown) => {
    if (isPilotAuthFailure(error)) {
      setAuthNotice(pilotErrorMessage(error))
      setOwnerToken(null)
    }
  }

  const execution = useQuery({
    queryKey: scopeKey(mcScope, 'pilot-tasks'),
    queryFn: () => fetchTasks(csrf, 100),
    enabled: Boolean(token),
    refetchInterval: 10_000,
  })
  const observed = useQuery({
    queryKey: scopeKey(mcScope, 'observe-tasks'),
    queryFn: () => fetchObserveTasks(csrf, 100),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
  })
  const planning = useQuery({
    queryKey: [...scopeKey(mcScope, 'planning-items'), cursor],
    queryFn: () => fetchPlanningItems(csrf, { limit: 100, cursor }),
    enabled: Boolean(token && csrf),
    placeholderData: (previous) => previous,
  })
  const incoming = useQuery({
    queryKey: [...scopeKey(mcScope, 'incoming'), workspace, incomingStatus, requesterKind, connectionFilter],
    queryFn: () =>
      fetchIncoming(csrf, {
        workspace: workspace || undefined,
        status: incomingStatus || undefined,
        kind: requesterKind || undefined,
        connection: connectionFilter || undefined,
      }),
    enabled: Boolean(token && csrf),
    refetchInterval: 15_000,
    placeholderData: (previous) => previous,
  })
  const incomingAttribution = useQuery({
    queryKey: [...scopeKey(mcScope, 'incoming-attribution'), workspace],
    queryFn: () => fetchIncoming(csrf, { workspace: workspace || undefined }),
    enabled: Boolean(token && csrf),
    staleTime: 30_000,
  })
  const threads = useQuery({
    queryKey: scopeKey(mcScope, 'pilot-threads'),
    queryFn: () => fetchThreads(csrf),
    enabled: Boolean(token && newMode === 'run'),
  })
  const capabilities = useQuery({
    queryKey: scopeKey(mcScope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf) as Promise<OwnerCapabilities>,
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  const verification = useQuery({
    queryKey: scopeKey(mcScope, 'pilot-verification', selectedId),
    queryFn: () => fetchVerification(csrf, selectedId as string),
    enabled: Boolean(token && csrf && selectedId),
  })

  const observedById = useMemo(() => {
    const map = new Map<string, ObserveTask>()
    for (const task of observed.data?.tasks ?? []) map.set(task.task_id, task)
    return map
  }, [observed.data])
  const planningById = useMemo(() => {
    const map = new Map<string, PlanningItem>()
    for (const item of planning.data?.items ?? []) map.set(item.id, item)
    return map
  }, [planning.data])

  const cards = useMemo<BoardCard[]>(() => {
    const list: BoardCard[] = []
    if (execution.data) {
      for (const task of execution.data.tasks) list.push(executionGroup(task, observedById.get(task.task_id)))
    }
    if (planning.data) for (const item of planning.data.items) list.push(planningCard(item))
    return list
  }, [execution.data, observedById, planning.data])

  const selected = cards.find((card) => card.id === selectedId) ?? null
  const groups = scope === 'execution' ? EXECUTION_GROUPS : PLANNING_GROUPS
  const limited = Boolean(
    planning.data?.limited ||
      planning.data?.next_cursor ||
      (execution.data?.tasks.length ?? 0) >= 100,
  )
  const visible = cards.filter((card) => {
    if (card.source !== scope) return false
    if (statusFilter && card.group !== statusFilter) return false
    if (typeFilter && card.type !== typeFilter) return false
    if (agentFilter) {
      const id = card.actualAgent?.id ?? card.plannedAgent
      if (id !== agentFilter) return false
    }
    const needle = search.trim().toLowerCase()
    return !needle || [card.title, card.excerpt ?? '', card.id].some((v) => v.toLowerCase().includes(needle))
  })
  const grouped = groups.map((group) => ({
    ...group,
    items: visible.filter((card) => card.group === group.key),
  }))
  const availableAgents = [...new Set(cards.map((card) => card.actualAgent?.id ?? card.plannedAgent).filter(Boolean))] as string[]
  const runsCapability = capabilityState(
    capabilities.data?.collaboration_runs,
    'Collaboration runs are not reported by this owner pilot; execution cards below stay owner tasks only.',
  )
  const runsAvailable = runsCapability.status === 'Available'
  // Scoped to the selected task's own thread; never a global or cross-owner run list.
  const selectedRuns = useRuns(
    csrf,
    token,
    runsAvailable && selected?.source === 'execution' ? selected.threadId : null,
  )

  const attributionById = useMemo(() => {
    const map = new Map<string, Attribution>()
    for (const item of incomingAttribution.data?.items ?? []) {
      const attribution: Attribution = {
        requestedBy: item.requested_by,
        routedTo: item.routed_to,
        executedBy: item.executed_by,
        reviewedBy: item.reviewed_by,
        requestId: item.id,
      }
      for (const target of [item.primary_task_id, item.primary_work_order_id, item.result_ref].filter(
        (value): value is string => Boolean(value),
      )) {
        map.set(target, attribution)
      }
    }
    return map
  }, [incomingAttribution.data])
  const allIncoming = incoming.data?.items ?? []
  const selectedIncoming = allIncoming.find((item) => item.id === selectedIncomingId) ?? null
  const canDecideIncoming = Boolean(
    selectedIncoming &&
      (selectedIncoming.available_actions.length === 0 ||
        selectedIncoming.available_actions.some((action) =>
          /decid|review|accept|clarif|declin/i.test(action),
        )),
  )
  const attributionItems = incomingAttribution.data?.items ?? []
  const incomingStatuses = [...new Set(attributionItems.map((item) => item.status))].sort()
  const incomingConnections = [...new Set(attributionItems.map((item) => item.connector_id).filter(
    (value): value is string => Boolean(value),
  ))].sort()
  const visibleIncoming = allIncoming

  const selectCard = (card: BoardCard) => {
    scrollPosition.current = boardRef.current?.scrollTop ?? 0
    setSelectedRunId(null)
    setParam('task', card.id)
  }
  const closeDetail = () => {
    setSelectedRunId(null)
    setParam('task', null)
    const id = selectedId
    window.requestAnimationFrame(() => {
      if (boardRef.current) boardRef.current.scrollTop = scrollPosition.current
      if (id) cardRefs.current.get(id)?.focus()
    })
  }

  // Current scope preselection: the first thread available to this owner.
  const effectiveThread = draftThread || threads.data?.threads[0]?.id || ''

  const applyMove = async (id: string, status: string, version: number, label: string) => {
    setMoveError(null)
    setPendingMove({ id, status, label })
    try {
      await updatePlanningItem(csrf, id, {
        status: status as 'backlog' | 'ready' | 'in_progress' | 'done',
        version,
      })
      setPendingMove(null)
      void planning.refetch()
      toast(`Moved to ${label}. No execution was started.`, 'success')
    } catch (error) {
      handleAuthFailure(error)
      if (error && typeof error === 'object' && 'status' in error && error.status === 409) {
        setMoveError('This item changed on the server. Refresh and reapply the move.')
      } else {
        setMoveError(failureLabel(error))
      }
    }
  }

  const reapplyMove = async () => {
    if (!pendingMove) return
    try {
      const fresh = await fetchPlanningItem(csrf, pendingMove.id)
      await updatePlanningItem(csrf, pendingMove.id, {
        status: pendingMove.status as 'backlog' | 'ready' | 'in_progress' | 'done',
        version: fresh.version,
      })
      setPendingMove(null)
      setMoveError(null)
      void planning.refetch()
      toast(`Moved to ${pendingMove.label}.`, 'success')
    } catch (error) {
      handleAuthFailure(error)
      setMoveError(failureLabel(error))
    }
  }

  const createPlan = async () => {
    if (!planTitle.trim()) {
      setPlanFieldErrors({ title: 'A title is required to save a planning item.' })
      setFormError('A title is required to save a planning item.')
      window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('plan-form')))
      return
    }
    setBusy(true)
    setFormError(null)
    setPlanFieldErrors({})
    try {
      await createPlanningItem(csrf, {
        request_id: crypto.randomUUID(),
        title: planTitle.trim(),
        description: planDescription.trim() || undefined,
        due_date: planDue || undefined,
        priority: planPriority === '' ? undefined : (planPriority as 'low' | 'medium' | 'high'),
      })
      setPlanTitle('')
      setPlanDescription('')
      setPlanDue('')
      setPlanPriority('')
      setNewOpen(false)
      setNewMode(null)
      void planning.refetch()
      toast('Planning item saved. It was not dispatched.', 'success')
    } catch (error) {
      handleAuthFailure(error)
      setFormError(failureLabel(error))
      const parsed = parseFieldErrors(error)
      if (parsed.title) {
        setPlanFieldErrors({ title: parsed.title })
        window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('plan-form')))
      }
    } finally {
      setBusy(false)
    }
  }

  const sendDraft = async () => {
    if (!effectiveThread || !draftMessage.trim() || busy) return
    setBusy(true)
    setFormError(null)
    try {
      const receipt = await pilotRequest<{ state: string; task_id: string | null }>(
        '/api/pilot/tasks',
        {
          method: 'POST',
          body: {
            request_id: crypto.randomUUID(),
            thread_id: effectiveThread,
            message: draftMessage.trim(),
          },
          csrf,
        },
      )
      setDraftReviewed(false)
      setDraftMessage('')
      setNewOpen(false)
      setNewMode(null)
      void execution.refetch()
      toast(
        `Request accepted (${receipt.state}). Execution result is not implied by acceptance.`,
        'success',
      )
    } catch (error) {
      handleAuthFailure(error)
      setFormError(failureLabel(error))
    } finally {
      setBusy(false)
    }
  }

  const confirmCancel = async () => {
    if (!cancelTarget) return
    setBusy(true)
    try {
      await cancelTask(csrf, cancelTarget.id, crypto.randomUUID())
      setCancelTarget(null)
      void execution.refetch()
      toast('Cancellation requested. Waiting for the server to confirm settlement.', 'success')
    } catch (error) {
      handleAuthFailure(error)
      toast(failureLabel(error), 'danger')
    } finally {
      setBusy(false)
    }
  }

  const closeIncoming = () => {
    setParam('request', null)
    setDecisionDraft(null)
    setDecisionError(null)
    setReasonFieldError(null)
    setStaleDecision(null)
  }

  // Drawer focus discipline (non-modal side/full-screen drawers): focus
  // lands on the heading, Escape closes, and focus returns to the invoking
  // card / Review button captured by the shared hook. The page behind a
  // desktop side drawer stays usable, so no inert background or Tab trap.
  // A nested modal (e.g. cancel ConfirmDialog) owns Escape while open.
  const drawerEscape = (close: () => void) => () => {
    if (document.querySelector('[role="dialog"][aria-modal="true"]')) return
    close()
  }
  useModalDialog(taskDetailRef, {
    active: Boolean(selected),
    initialFocusRef: taskHeadingRef,
    inertBackground: false,
    trapTab: false,
    onEscape: drawerEscape(closeDetail),
  })
  useModalDialog(incomingDetailRef, {
    active: Boolean(selectedIncoming),
    initialFocusRef: incomingHeadingRef,
    inertBackground: false,
    trapTab: false,
    onEscape: drawerEscape(closeIncoming),
  })

  const applyDecision = async (
    target: { id: string; version: number },
    decision: IncomingDecision,
    reason: string,
  ) => {
    if (busy) return
    if (decision !== 'accept' && !reason.trim()) {
      setReasonFieldError('A reason is required for this decision.')
      window.requestAnimationFrame(() => document.getElementById('incoming-reason')?.focus())
      return
    }
    setBusy(true)
    setDecisionError(null)
    setReasonFieldError(null)
    try {
      const result = await decideIncoming(csrf, target.id, {
        version: target.version,
        decision,
        reason: reason.trim(),
      })
      if (!result.ok) {
        setStaleDecision({ id: target.id, action: decision, reason, item: result.item })
        return
      }
      setStaleDecision(null)
      setDecisionDraft(null)
      setDecisionReason('')
      closeIncoming()
      void incoming.refetch()
      void incomingAttribution.refetch()
      void execution.refetch()
      toast(
        `${decision.replace(/_/g, ' ')} recorded. Acceptance does not imply execution or release.`,
        'success',
      )
    } catch (error) {
      handleAuthFailure(error)
      setDecisionError(failureLabel(error))
      const parsed = parseFieldErrors(error)
      const reasonMessage = parsed.reason
      if (reasonMessage) {
        setReasonFieldError(reasonMessage)
        window.requestAnimationFrame(() => document.getElementById('incoming-reason')?.focus())
      }
    } finally {
      setBusy(false)
    }
  }

  const reapplyDecision = async () => {
    if (!staleDecision) return
    if (staleDecision.item?.decision) {
      setDecisionError('A decision is already recorded on the refreshed request. No reapply was sent.')
      return
    }
    if (!staleDecision.item) {
      setDecisionError('409 — the refreshed record was not returned. Reload and review before reapplying.')
      void incoming.refetch()
      return
    }
    await applyDecision(
      { id: staleDecision.id, version: staleDecision.item.version },
      staleDecision.action,
      staleDecision.reason,
    )
  }

  const sourceError =
    scope === 'incoming'
      ? incoming.error
      : ((scope === 'execution' ? execution.error : planning.error) ?? observed.error)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mc-section-title mr-auto">Tasks</h2>
        {scope === 'incoming' ? null : <div className="relative">
          <button
            type="button"
            className="mc-btn mc-btn-primary"
            aria-expanded={newOpen}
            onClick={() => setNewOpen((open) => !open)}
          >
            <Plus size={13} /> New task
          </button>
          {newOpen ? (
            <div className="mc-panel-raised absolute right-0 z-30 mt-1 w-56 p-1 shadow-[var(--mc-shadow-overlay)]">
              <button type="button" className="mc-nav-item w-full" onClick={() => { setNewMode('plan'); setFormError(null) }}>
                Plan work
              </button>
              <button type="button" className="mc-nav-item w-full" onClick={() => { setNewMode('run'); setFormError(null) }}>
                Run with Butler
              </button>
              <Link
                className="mc-nav-item w-full"
                to={`/forge?work_order=${encodeURIComponent(planTitle.trim() || 'New scoped work order')}`}
                onClick={() => setNewOpen(false)}
              >
                Forge work
              </Link>
            </div>
          ) : null}
         </div>}
       </div>

       <div className="flex flex-wrap items-center gap-2">
         <ToggleGroup
          ariaLabel="Task scope"
          items={[
            { key: 'execution', label: 'Execution' },
            { key: 'planning', label: 'Planning' },
            { key: 'incoming', label: 'Incoming', testId: 'incoming-tab' },
          ]}
          value={scope}
          onChange={(item) => {
            const next = new URLSearchParams(params)
            if (item === 'execution') next.delete('scope')
            else next.set('scope', item)
            if (item === 'incoming') {
              next.delete('task')
              setNewMode(null)
              setMoveError(null)
            } else next.delete('request')
            setParams(next)
          }}
        />
        {scope === 'incoming' ? null : (
          <ToggleGroup
            ariaLabel="Task layout"
            items={[{ key: 'board', label: 'Board' }, { key: 'list', label: 'List' }]}
            value={layout}
            onChange={(item) => setParam('view', item === (mobileDefault ? 'list' : 'board') ? null : item)}
          />
        )}
        <button
          type="button"
          className="mc-icon-btn"
          aria-label="Refresh tasks"
          onClick={() => {
            void execution.refetch()
            void observed.refetch()
            void planning.refetch()
            void incoming.refetch()
            void incomingAttribution.refetch()
          }}
          disabled={execution.isFetching || planning.isFetching}
        >
          <RefreshCw size={13} className={execution.isFetching ? 'animate-spin' : ''} />
        </button>
      </div>

      {scope === 'incoming' ? (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="incoming-requester" className="sr-only">Filter incoming requests by requester</label>
          <select id="incoming-requester" className="mc-select w-auto" value={requesterKind} onChange={(event) => setParam('requester_kind', event.target.value)}>
            <option value="">All requesters</option>
            <option value="human">Human</option>
            <option value="external_agent">External agent</option>
          </select>
          <label htmlFor="incoming-connection" className="sr-only">Filter incoming requests by connector instance</label>
          <select id="incoming-connection" className="mc-select w-auto" value={connectionFilter} onChange={(event) => setParam('connection', event.target.value)}>
            <option value="">All connector instances</option>
            {incomingConnections.map((id) => <option key={id} value={id}>{id}</option>)}
          </select>
          <label htmlFor="incoming-status" className="sr-only">Filter incoming requests by status</label>
          <select id="incoming-status" className="mc-select w-auto" value={incomingStatus} onChange={(event) => setParam('incoming_status', event.target.value)}>
            <option value="">All statuses</option>
            {incomingStatuses.map((status) => <option key={status} value={status}>{status}</option>)}
          </select>
          <label htmlFor="incoming-workspace" className="sr-only">Workspace for incoming requests</label>
          <input
            id="incoming-workspace"
            className="mc-input max-w-[14rem]"
            placeholder="Workspace ID (optional)"
            value={workspace}
            onChange={(event) => {
              const value = event.target.value.trim()
              setSelectedWorkspace(value || null)
              setParam('workspace', value || null)
            }}
          />
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="task-search" className="sr-only">Search tasks</label>
          <input
            id="task-search"
            className="mc-input max-w-xs"
            placeholder="Search title, excerpt or ID"
            value={search}
            onChange={(event) => setParam('q', event.target.value)}
          />
          <label htmlFor="task-status" className="sr-only">Filter by status</label>
          <select id="task-status" className="mc-select w-auto" value={statusFilter} onChange={(event) => setParam('status', event.target.value)}>
            <option value="">All statuses</option>
            {groups.map((group) => <option key={group.key} value={group.key}>{group.label}</option>)}
          </select>
          <label htmlFor="task-agent" className="sr-only">Filter by agent</label>
          <select id="task-agent" className="mc-select w-auto" value={agentFilter} onChange={(event) => setParam('agent', event.target.value)}>
            <option value="">All agents</option>
            {availableAgents.map((id) => <option key={id} value={id}>{id}</option>)}
          </select>
          <label htmlFor="task-type" className="sr-only">Filter by item type</label>
          <select id="task-type" className="mc-select w-auto" value={typeFilter} onChange={(event) => setParam('type', event.target.value)}>
            <option value="">All types</option>
            <option value="execution">Execution</option>
            <option value="run">Run</option>
            <option value="planning">Planning</option>
          </select>
        </div>
      )}

      {newMode ? (
        <section className="mc-panel p-5" aria-label={newMode === 'plan' ? 'Plan work' : 'Run with Butler'}>
          <div className="mb-3 flex items-center justify-between gap-2">
            <h3 className="mc-card-title">{newMode === 'plan' ? 'Plan work' : 'Run with Butler'}</h3>
            <button type="button" className="mc-btn" onClick={() => { setNewMode(null); setDraftReviewed(false) }}>
              Close
            </button>
          </div>
          {newMode === 'plan' ? (
            <form id="plan-form" className="grid grid-cols-1 gap-3 sm:grid-cols-2" onSubmit={(event) => { event.preventDefault(); void createPlan() }}>
              <div className="sm:col-span-2">
                <label htmlFor="plan-title" className="mc-label mb-1 block">Title</label>
                <input id="plan-title" className="mc-input" value={planTitle} {...fieldErrorProps('plan-title-error', planFieldErrors.title)} onChange={(e) => { setPlanTitle(e.target.value); setPlanFieldErrors({}) }} />
                <FieldError id="plan-title-error" message={planFieldErrors.title} />
              </div>
              <div className="sm:col-span-2">
                <label htmlFor="plan-description" className="mc-label mb-1 block">Description</label>
                <textarea id="plan-description" className="mc-textarea" value={planDescription} onChange={(e) => setPlanDescription(e.target.value)} />
              </div>
              <div>
                <label htmlFor="plan-due" className="mc-label mb-1 block">Due date (saved explicitly)</label>
                <input id="plan-due" type="date" className="mc-input" value={planDue} onChange={(e) => setPlanDue(e.target.value)} />
              </div>
              <div>
                <label htmlFor="plan-priority" className="mc-label mb-1 block">Priority (saved explicitly)</label>
                <select id="plan-priority" className="mc-select" value={planPriority} onChange={(e) => setPlanPriority(e.target.value)}>
                  <option value="">Not saved</option>
                  <option value="low">low</option>
                  <option value="medium">medium</option>
                  <option value="high">high</option>
                </select>
              </div>
              <div className="sm:col-span-2">
                <p className="mc-caption mb-2">Scope: owner planning board · saving does not dispatch.</p>
                <button type="submit" className="mc-btn mc-btn-primary" disabled={busy || !planTitle.trim()}>
                  Save planning item
                </button>
              </div>
            </form>
          ) : (
            <div className="space-y-3">
              <p className="mc-caption">Review the draft before sending. Nothing is dispatched by saving or moving a planning item.</p>
              <label htmlFor="draft-thread" className="mc-label block">Thread</label>
              <select id="draft-thread" className="mc-select" value={effectiveThread} onChange={(e) => setDraftThread(e.target.value)}>
                <option value="">— select thread —</option>
                {(threads.data?.threads ?? []).map((thread) => <option key={thread.id} value={thread.id}>{thread.title}</option>)}
              </select>
              <label htmlFor="draft-message" className="mc-label block">Message</label>
              <textarea id="draft-message" className="mc-textarea" value={draftMessage} onChange={(e) => setDraftMessage(e.target.value)} />
              {!draftReviewed ? (
                <button type="button" className="mc-btn mc-btn-primary" disabled={!effectiveThread || !draftMessage.trim()} onClick={() => setDraftReviewed(true)}>
                  Review draft
                </button>
              ) : (
                <div className="mc-panel-raised p-3">
                  <div className="mc-meta mb-1">Reviewable draft</div>
                  <p className="whitespace-pre-wrap text-xs text-text-1">{draftMessage}</p>
                  <div className="mt-3 flex gap-2">
                    <button type="button" className="mc-btn mc-btn-primary" disabled={busy} onClick={() => void sendDraft()}>
                      <Check size={13} /> Send to Butler
                    </button>
                    <button type="button" className="mc-btn" onClick={() => setDraftReviewed(false)}>Edit</button>
                  </div>
                </div>
              )}
            </div>
          )}
          {formError ? <div className="mt-3"><ErrorBlock detail={formError} onRetry={() => setFormError(null)} /></div> : null}
        </section>
      ) : null}

      {moveError ? (
        <Notice tone="warning">
          {moveError}{' '}
          {pendingMove ? (
            <button type="button" className="mc-btn ml-2" onClick={() => void reapplyMove()}>
              Refresh and reapply
            </button>
          ) : null}
        </Notice>
      ) : null}

      {scope === 'execution' && !runsAvailable ? (
        <p className="mc-caption">
          Collaboration runs: unavailable — reported capability does not include collaboration_runs.
          Execution cards below are owner tasks only. {runsCapability.reason}
        </p>
      ) : null}

      {scope === 'incoming' ? (
        <div className="space-y-3">
          <p className="mc-caption">
            Requester kind is filtered by the server. This endpoint does not report a per-row requester type.
          </p>
          {!token ? (
            <Notice tone="info">Sign in to open incoming requests.</Notice>
          ) : incoming.isPending ? (
            <LoadingBlock label="Loading incoming requests…" />
          ) : incoming.error ? (
            <ErrorBlock
              title="Incoming requests unavailable"
              detail={failureLabel(incoming.error)}
              onRetry={() => void incoming.refetch()}
            />
          ) : visibleIncoming.length === 0 ? (
            <EmptyState
              title="No incoming requests"
              detail={
                (incomingAttribution.data?.items.length ?? 0) === 0
                  ? 'Requests from authorized humans and external agents will appear here. No sample data is shown.'
                  : 'No requests match the selected requester, connector or status filters.'
              }
            />
          ) : (
            <div className="mc-panel mc-table-wrap" tabIndex={0} role="region" aria-label="Incoming requests table">
              <table data-testid="incoming-table" className="w-full text-left">
                <caption className="sr-only">Incoming work requests awaiting review</caption>
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Requested by</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Source</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Task class</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Goal</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Proposed destination</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Scope</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Submitted</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Decision</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal"><span className="sr-only">Review</span></th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {visibleIncoming.map((item) => (
                    <tr key={item.id}>
                      <td className="px-2 py-2 text-xs text-text-1">
                        {item.requested_by ?? 'Not reported'}
                        <div className="mc-caption">{item.requester_kind ?? 'Requester type not reported'}</div>
                      </td>
                      <td className="px-2 py-2 text-xs text-text-2">{item.source ?? '—'}</td>
                      <td className="px-2 py-2 text-xs text-text-2">{item.work_type ?? 'Not reported'}</td>
                      <td className="max-w-[18rem] px-2 py-2 text-xs text-text-1">
                        <span className="block truncate" title={item.goal ?? undefined}>{item.goal ?? 'No goal reported'}</span>
                      </td>
                      <td className="px-2 py-2 text-xs text-text-2">{item.proposed_destination ?? 'Not reported'}</td>
                      <td className="max-w-[16rem] px-2 py-2 text-xs text-text-2">
                        <span className="block truncate" title={item.scope ?? undefined}>{item.scope ?? 'Not reported'}</span>
                      </td>
                      <td className="whitespace-nowrap px-2 py-2 mc-value text-xs text-text-2">
                        {item.submitted_at ? formatDateTime(item.submitted_at, true) : 'Not reported'}
                      </td>
                      <td className="px-2 py-2 text-xs text-text-2">
                        <span>{decisionSummary(item)}</span>
                        <div className="mc-caption">Status: {item.status}</div>
                      </td>
                      <td className="px-2 py-2">
                        <button
                          type="button"
                          className="mc-btn"
                          aria-label={`Review incoming request ${item.id}`}
                          onClick={() => {
                            setParam('task', null)
                            setParam('request', item.id)
                            setDecisionDraft(null)
                            setDecisionError(null)
                            setStaleDecision(null)
                          }}
                        >
                          Review
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {incoming.data?.next_cursor || incoming.data?.limited ? (
            <p className="mc-caption">Loaded window — additional requests may exist on the server.</p>
          ) : null}
          {token && selectedIncomingId && !selectedIncoming && !incoming.isPending && !incoming.error ? (
            <Notice tone="info">
              <span className="min-w-0">
                Incoming request <span className="mc-value">{selectedIncomingId}</span> is not in
                the loaded window. It may belong to another workspace, sit on an unloaded page, or
                no longer exist. Nothing was selected.
              </span>
              <button type="button" className="mc-btn ml-2" onClick={() => setParam('request', null)}>
                Clear selection
              </button>
            </Notice>
          ) : null}
        </div>
      ) : (
        <>
      {sourceError ? (
        <ErrorBlock
          title={`${scope === 'execution' ? 'Execution' : 'Planning'} source unavailable`}
          detail={failureLabel(sourceError)}
          onRetry={() => {
            if (scope === 'execution') void execution.refetch()
            else void planning.refetch()
          }}
        />
      ) : null}

      {token && selectedId && !selected && !execution.isPending && !planning.isPending && !sourceError ? (
        <Notice tone="info">
          <span className="min-w-0">
            Task <span className="mc-value">{selectedId}</span> is not in the loaded window. It may
            belong to another workspace, sit on an unloaded page, or no longer exist. Nothing was
            selected.
          </span>
          <button type="button" className="mc-btn ml-2" onClick={() => setParam('task', null)}>
            Clear selection
          </button>
        </Notice>
      ) : null}

      {!token ? (
        // Queries are token-gated, so without a token the loading branch
        // would never resolve — show the sign-in gate instead (as Threads does).
        <PilotGate>
          <span aria-hidden="true" />
        </PilotGate>
      ) : (scope === 'execution' ? execution.isPending : planning.isPending) ? (
        <LoadingBlock label="Loading tasks…" />
      ) : grouped.every((group) => group.items.length === 0) && !sourceError ? (
        <EmptyState
          title={scope === 'execution' ? 'No execution items' : 'No planning items'}
          detail={
            scope === 'execution'
              ? 'Submitted owner tasks will appear here. A source outage hides only the affected type.'
              : 'Plan work from New task. Saving a planning item never starts execution.'
          }
        />
      ) : (
        <div
          ref={boardRef}
          data-testid={layout === 'board' ? 'tasks-board' : 'tasks-list'}
          className={layout === 'board' ? 'grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3' : 'space-y-3'}
        >
          {grouped.map((group) => (
            <section key={group.key} className="mc-panel overflow-hidden" aria-label={group.label}>
              <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2">
                <h3 className="mc-card-title">{group.label}</h3>
                <span className="mc-meta">
                  {scope === 'execution'
                    ? `Loaded window (up to 100) `
                    : limited
                      ? 'Loaded '
                      : ''}
                  {group.items.length}
                </span>
              </div>
              {group.items.length === 0 ? (
                <p className="px-3 py-4 text-xs text-text-3">No items in this group.</p>
              ) : (
                <ul className="divide-y divide-line">
                  {group.items.map((card) => (
                    <li key={card.id} className="px-3 py-2.5">
                      <button
                        ref={(node) => {
                          if (node) cardRefs.current.set(card.id, node)
                          else cardRefs.current.delete(card.id)
                        }}
                        type="button"
                        data-testid="task-card"
                        className="w-full rounded-control px-1 py-1 text-left hover:bg-ink-1"
                        aria-expanded={selectedId === card.id}
                        onClick={() => selectCard(card)}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="min-w-0 flex-1 truncate text-sm text-text-1">{card.title}</span>
                          <Badge tone={group.tone}>{card.status}</Badge>
                        </div>
                        {card.excerpt ? (
                          <p className="mt-1 line-clamp-2 text-xs text-text-2">{plainExcerpt(card.excerpt)}</p>
                        ) : null}
                        <div className="mt-1.5 flex flex-wrap items-center gap-2 mc-caption">
                          <Badge tone="muted">{card.type}</Badge>
                          {card.actualAgent ? (
                            <span>Actual: {card.actualAgent.label}</span>
                          ) : card.plannedAgent ? (
                            <span>Planned: {card.plannedAgent}</span>
                          ) : (
                            <span>Assignee unknown</span>
                          )}
                          {card.dueDate ? <span>Due {card.dueDate}</span> : null}
                          {card.priority ? <span>Priority {card.priority}</span> : null}
                          {card.stopRequested ? <Badge tone="amber">Stop requested</Badge> : null}
                        </div>
                        {card.reason || card.outcome ? (
                          <p className="mt-1 mc-text-xs text-amber">
                            {card.reason ?? card.outcome}
                          </p>
                        ) : null}
                        {attributionById.get(card.id) ? (
                          <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 mc-caption">
                            {attributionById.get(card.id)?.requestedBy ? (
                              <span>Requested by: {attributionById.get(card.id)?.requestedBy}</span>
                            ) : null}
                            {attributionById.get(card.id)?.routedTo ? (
                              <span>Routed to: {attributionById.get(card.id)?.routedTo}</span>
                            ) : null}
                            {attributionById.get(card.id)?.executedBy ? (
                              <span>Executed by: {attributionById.get(card.id)?.executedBy}</span>
                            ) : null}
                            {attributionById.get(card.id)?.reviewedBy ? (
                              <span>Reviewed by: {attributionById.get(card.id)?.reviewedBy}</span>
                            ) : null}
                          </div>
                        ) : null}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          ))}
        </div>
      )}
        </>
      )}

      {scope !== 'incoming' && planning.data?.next_cursor ? (
        <button
          type="button"
          className="mc-btn"
          onClick={() => setCursor(planning.data?.next_cursor ?? null)}
        >
          Load next page of planning items
        </button>
      ) : null}

      {selected ? (
        <aside
          ref={taskDetailRef}
          data-testid="task-detail"
          aria-label={`Details for ${selected.title}`}
          className="fixed inset-0 z-40 overflow-y-auto bg-ink-1 p-5 md:inset-y-0 md:left-auto md:right-0 md:w-[min(480px,50vw)] md:border-l md:border-line md:p-4"
        >
          <div className="mc-panel p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <h3 ref={taskHeadingRef} tabIndex={-1} className="mc-section-title break-words">{selected.title}</h3>
                <p className="mc-caption mt-1">{selected.id} · {selected.type}</p>
              </div>
              <button type="button" className="mc-btn" onClick={closeDetail}>Close details</button>
            </div>

            <div className="mt-4 flex flex-wrap gap-2">
              <Badge tone="signal">Status: {selected.status}</Badge>
              <Badge tone="muted">Type: {selected.type}</Badge>
              {selected.stopRequested ? <Badge tone="amber">Stop requested</Badge> : null}
            </div>

            {selected.source === 'planning' ? (
              <div className="mt-4">
                <label htmlFor="task-move-to" className="mc-label mb-1 block">Move to</label>
                <select
                  id="task-move-to"
                  data-testid="task-move-to"
                  className="mc-select"
                  value={selected.group}
                  disabled={Boolean(pendingMove)}
                  onChange={(event) => {
                    const next = PLANNING_GROUPS.find((g) => g.key === event.target.value)
                    if (next && selected.version !== undefined && next.key !== selected.group) {
                      void applyMove(selected.id, next.key, selected.version, next.label)
                    }
                  }}
                >
                  {PLANNING_GROUPS.filter((g) => g.key !== 'other').map((g) => (
                    <option key={g.key} value={g.key}>{g.label}</option>
                  ))}
                </select>
                <p className="mc-caption mt-1">Keyboard and touch use the same update and failure handling. No execution is started.</p>
              </div>
            ) : null}

            <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
              <Detail label="Actual agent" value={selected.actualAgent?.label ?? 'Not reported'} />
              <Detail label="Requested by" value={attributionById.get(selected.id)?.requestedBy ?? 'Not reported'} />
              <Detail label="Routed to" value={attributionById.get(selected.id)?.routedTo ?? 'Not reported'} />
              <Detail label="Executed by" value={attributionById.get(selected.id)?.executedBy ?? selected.actualAgent?.label ?? 'Not reported'} />
              <Detail label="Reviewed by" value={attributionById.get(selected.id)?.reviewedBy ?? 'Not reported'} />
              <Detail label="Planned assignee" value={selected.plannedAgent ?? 'None saved'} />
              <Detail label="Due date" value={selected.dueDate ?? 'Not saved'} />
              <Detail label="Priority" value={selected.priority ?? 'Not saved'} />
              <Detail label="Updated" value={selected.updatedAt ? formatDateTime(selected.updatedAt, true) : '—'} />
              <Detail label="Raw status" value={selected.status} />
            </dl>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-1">{selected.source === 'planning' ? 'Owner notes' : 'Execution output'}</div>
              <div className="whitespace-pre-wrap rounded-control border border-line bg-ink-1 px-3 py-2 text-xs text-text-1">
                {selected.excerpt ?? 'No notes or output reported.'}
              </div>
            </div>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-1">Timeline</div>
              <p className="mc-caption">
                {planningById.get(selected.id)?.timeline?.length
                  ? planningById.get(selected.id)?.timeline?.map((event) => `${event.at} ${event.summary}`).join(' · ')
                  : 'Timeline unavailable — the server did not return events for this item.'}
              </p>
            </div>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-1">Verification (separate from execution)</div>
              {selected.source === 'execution' ? (
                verification.isPending ? (
                  <LoadingBlock label="Loading verification…" />
                ) : verification.error ? (
                  <ErrorBlock detail={failureLabel(verification.error)} onRetry={() => void verification.refetch()} />
                ) : verification.data ? (
                  <div className="text-xs text-text-1">
                    <p>Verdict: {verification.data.receipt?.status ?? verification.data.reason}</p>
                    <p className="mc-caption mt-1">
                      {verification.data.receipt
                        ? `Evidence: ${verification.data.receipt.output_sha256} · criteria ${verification.data.receipt.criteria_sha256}`
                        : 'Verification unavailable — no receipt is bound to this task.'}
                    </p>
                  </div>
                ) : (
                  <p className="mc-caption">Verification unavailable.</p>
                )
              ) : (
                <p className="mc-caption">Verification unavailable for a planning record. Link a related execution to inspect its verdict.</p>
              )}
            </div>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-2">Links</div>
              <ul className="flex flex-wrap gap-3 text-xs">
                {selected.threadId ? <li><Link className="mc-link" to={`/threads?thread=${encodeURIComponent(selected.threadId)}`}>Thread</Link></li> : null}
                {selected.threadId && runsAvailable ? <li><Link className="mc-link" to={`/threads?thread=${encodeURIComponent(selected.threadId)}`}>Runs</Link></li> : null}
                {selected.actualAgent ? <li><Link className="mc-link" to={`/agents?agent=${encodeURIComponent(selected.actualAgent.id)}`}>Agent</Link></li> : null}
                {selected.jobId ? <li><Link className="mc-link" to={`/forge?job=${encodeURIComponent(selected.jobId)}`}>Forge job</Link></li> : null}
                {selected.dueDate ? <li><Link className="mc-link" to={`/calendar?view=agenda&date=${encodeURIComponent(selected.dueDate)}`}>Calendar</Link></li> : null}
                {selected.evidenceId ? <li><Link className="mc-link" to="/evidence">Evidence</Link></li> : null}
                {attributionById.get(selected.id)?.requestId ? (
                  <li>
                    <Link
                      className="mc-link"
                      to={`/tasks?scope=incoming&request=${encodeURIComponent(attributionById.get(selected.id)?.requestId ?? '')}`}
                    >
                      Incoming request
                    </Link>
                  </li>
                ) : null}
                {!selected.threadId && !selected.actualAgent && !selected.jobId && !selected.dueDate && !selected.evidenceId && !attributionById.get(selected.id)?.requestId ? (
                  <li className="mc-caption">No linked records reported.</li>
                ) : null}
              </ul>
            </div>

            {selected.source === 'execution' && runsAvailable && selected.threadId ? (
              <div className="mt-4 border-t border-line pt-4">
                <div className="mc-meta mb-1">Collaboration runs (scoped to this thread)</div>
                {selectedRuns.isPending ? (
                  <LoadingBlock label="Loading run summaries…" />
                ) : selectedRuns.error ? (
                  <ErrorBlock
                    detail={failureLabel(selectedRuns.error)}
                    onRetry={() => void selectedRuns.refetch()}
                  />
                ) : (selectedRuns.data?.runs.length ?? 0) > 0 ? (
                  <ul className="flex flex-wrap gap-3 text-xs">
                    {(selectedRuns.data?.runs ?? []).map((run) => (
                      <li key={run.id}>
                        <button
                          type="button"
                          className="mc-link"
                          onClick={() => setSelectedRunId(run.id)}
                          title="Open run detail in this console"
                        >
                          Run {run.id.slice(0, 12)} · {run.state}
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="mc-caption">No run summaries reported for this thread.</p>
                )}
              </div>
            ) : null}

            {selected.source === 'execution' && ['RUNNING', 'ADMITTED'].includes(selected.status.toUpperCase()) ? (
              <div className="mt-4 border-t border-line pt-4">
                <button
                  type="button"
                  className="mc-btn mc-btn-danger"
                  onClick={() => setCancelTarget(selected)}
                >
                  Cancel task
                </button>
                <p className="mc-caption mt-1">Requests cancellation explicitly; authoritative state changes only when the server settles it.</p>
              </div>
            ) : null}

            {selectedRunId && selected.threadId ? (
              <RunDetailPanel
                threadId={selected.threadId}
                runId={selectedRunId}
                csrf={csrf}
                onClose={() => setSelectedRunId(null)}
              />
            ) : null}
          </div>
        </aside>
      ) : null}

      {selectedIncoming ? (
        <aside
          ref={incomingDetailRef}
          data-testid="incoming-detail"
          aria-label={`Incoming request ${selectedIncoming.id}`}
          className="fixed inset-0 z-40 overflow-y-auto bg-ink-1 p-5 md:inset-y-0 md:left-auto md:right-0 md:w-[min(480px,50vw)] md:border-l md:border-line md:p-4"
        >
          <div className="mc-panel p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0">
                <h3 ref={incomingHeadingRef} tabIndex={-1} className="mc-section-title break-words">{selectedIncoming.goal ?? 'Incoming request'}</h3>
                <p className="mc-caption mt-1">
                  {selectedIncoming.id} · {selectedIncoming.work_type ?? 'Task class not reported'}
                </p>
              </div>
              <button type="button" className="mc-btn" onClick={closeIncoming}>Close details</button>
            </div>

            <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
              <Detail label="Requested by" value={selectedIncoming.requested_by ?? 'Not reported'} />
              <Detail label="Requester type" value={selectedIncoming.requester_kind ?? 'Not reported'} />
              <Detail label="Source" value={selectedIncoming.source ?? 'Not reported'} />
              <Detail label="Connector instance" value={selectedIncoming.connector_id ?? 'Not reported'} />
              <Detail label="Requested task class" value={selectedIncoming.work_type ?? 'Not reported'} />
              <Detail label="Proposed destination" value={selectedIncoming.proposed_destination ?? 'Not reported'} />
              <Detail label="Submitted" value={selectedIncoming.submitted_at ? formatDateTime(selectedIncoming.submitted_at, true) : 'Not reported'} />
              <Detail label="Status" value={selectedIncoming.status} />
              <Detail label="Decision" value={decisionSummary(selectedIncoming)} />
              <Detail label="Decision reason" value={selectedIncoming.decision_reason ?? 'Not reported'} />
              <Detail label="Decided at" value={selectedIncoming.decided_at ? formatDateTime(selectedIncoming.decided_at, true) : 'Not reported'} />
              <Detail label="Routed to" value={selectedIncoming.routed_to ?? 'Not reported'} />
              <Detail label="Executed by" value={selectedIncoming.executed_by ?? 'Not reported'} />
              <Detail label="Reviewed by" value={selectedIncoming.reviewed_by ?? 'Not reported'} />
            </dl>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-1">Goal</div>
              <p className="whitespace-pre-wrap text-xs text-text-1">{selectedIncoming.goal ?? 'No goal reported.'}</p>
              <div className="mc-meta mb-1 mt-3">Scope</div>
              <p className="whitespace-pre-wrap text-xs text-text-1">{selectedIncoming.scope ?? 'No scope reported.'}</p>
            </div>

            <div className="mt-4 border-t border-line pt-4">
              <div className="mc-meta mb-2">Primary linked work</div>
              {primaryDestination(selectedIncoming) ? (
                <ul className="flex flex-wrap gap-3 text-xs">
                  <li>
                    <Link
                      className="mc-link"
                      to={
                        primaryDestination(selectedIncoming)?.kind === 'forge'
                          ? `/forge?job=${encodeURIComponent(primaryDestination(selectedIncoming)?.id ?? '')}`
                          : `/tasks?task=${encodeURIComponent(primaryDestination(selectedIncoming)?.id ?? '')}`
                      }
                    >
                      {primaryDestination(selectedIncoming)?.kind === 'forge' ? 'Primary work order' : 'Primary task'}
                    </Link>
                  </li>
                </ul>
              ) : (
                <p className="mc-caption">No primary task or work order reported by the server.</p>
              )}
            </div>

            {!selectedIncoming.decision ? (
              <div className="mt-4 border-t border-line pt-4">
                <div className="mc-meta mb-2">Decision</div>
                {canDecideIncoming ? (
                  decisionDraft ? (
                    <div className="mc-panel-raised p-3">
                      <label htmlFor="incoming-reason" className="mc-label mb-1 block">
                        Reason {decisionDraft.decision === 'accept' ? '(optional)' : '(required)'}
                      </label>
                      <textarea
                        id="incoming-reason"
                        className="mc-textarea"
                        value={decisionReason}
                        {...fieldErrorProps('incoming-reason-error', reasonFieldError)}
                        onChange={(event) => {
                          setDecisionReason(event.target.value)
                          setReasonFieldError(null)
                        }}
                      />
                      <FieldError id="incoming-reason-error" message={reasonFieldError} />
                      <div className="mt-2 flex flex-wrap gap-2">
                        <button
                          type="button"
                          className="mc-btn mc-btn-primary"
                          disabled={
                            busy ||
                            (decisionDraft.decision !== 'accept' && !decisionReason.trim())
                          }
                          onClick={() =>
                            void applyDecision(
                              { id: decisionDraft.item.id, version: decisionDraft.item.version },
                              decisionDraft.decision,
                              decisionReason,
                            )
                          }
                        >
                          {busy ? 'Recording…' : `Confirm ${decisionDraft.decision.replace(/_/g, ' ')}`}
                        </button>
                        <button type="button" className="mc-btn" onClick={() => setDecisionDraft(null)}>
                          Cancel
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="mc-btn mc-btn-primary"
                        onClick={() => { setDecisionDraft({ item: selectedIncoming, decision: 'accept' }); setDecisionReason('') }}
                      >
                        Accept
                      </button>
                      <button
                        type="button"
                        className="mc-btn"
                        onClick={() => { setDecisionDraft({ item: selectedIncoming, decision: 'request_clarification' }); setDecisionReason('') }}
                      >
                        Request clarification
                      </button>
                      <button
                        type="button"
                        className="mc-btn"
                        onClick={() => { setDecisionDraft({ item: selectedIncoming, decision: 'decline' }); setDecisionReason('') }}
                      >
                        Decline
                      </button>
                    </div>
                  )
                ) : (
                  <p className="mc-caption">Requires authority — the server did not grant decision actions on this request.</p>
                )}
              </div>
            ) : null}

            {staleDecision ? (
              <div className="mt-4">
                <Notice tone="warning">
                  409 — this request changed on the server. Review the refreshed version and reapply; no decision was sent twice.
                  {staleDecision.item?.decision ? null : staleDecision.item ? (
                    <button type="button" className="mc-btn ml-2" disabled={busy} onClick={() => void reapplyDecision()}>
                      Reapply decision
                    </button>
                  ) : (
                    <button type="button" className="mc-btn ml-2" onClick={() => void incoming.refetch()}>
                      Refresh request
                    </button>
                  )}
                </Notice>
                {staleDecision.item ? (
                  <p className="mc-caption mt-1">
                    Refreshed status: {staleDecision.item.status} · {decisionSummary(staleDecision.item)} · version {staleDecision.item.version}
                  </p>
                ) : null}
              </div>
            ) : null}

            {decisionError ? (
              <div className="mt-4">
                <ErrorBlock
                  detail={decisionError}
                  onRetry={() => {
                    if (decisionDraft) {
                      void applyDecision(
                        { id: decisionDraft.item.id, version: decisionDraft.item.version },
                        decisionDraft.decision,
                        decisionReason,
                      )
                    } else {
                      setDecisionError(null)
                    }
                  }}
                />
              </div>
            ) : null}
          </div>
        </aside>
      ) : null}

      <ConfirmDialog
        open={cancelTarget !== null}
        title="Cancel this task?"
        body={`Request cancellation of ${cancelTarget?.id ?? ''}. The UI will show Stop requested until the server confirms settlement.`}
        confirmLabel="Request cancellation"
        busy={busy}
        onConfirm={() => void confirmCancel()}
        onCancel={() => setCancelTarget(null)}
      />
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
