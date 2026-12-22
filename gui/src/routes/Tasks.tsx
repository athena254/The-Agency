import { Link as DiscussionLink } from 'react-router-dom'
import { useEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from 'react'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { Check, Filter, Plus, RefreshCw, X } from 'lucide-react'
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
  fetchPlanningItems,
  planningCard,
  plainExcerpt,
  updatePlanningItem,
  type BoardCard,
  type OwnerCapabilities,
  type PlanningItem,
  type PlanningPatch,
  type PlanningPriority,
} from '../api/planning'
import {
  decideIncoming,
  decisionSummary,
  fetchIncoming,
  primaryDestination,
  type IncomingDecision,
  type IncomingItem,
} from '../api/intake'
import { PilotError, pilotRequest, useAuth } from '../stores/auth'
import { scopeKey, useRuns, useScope } from '../components/Butler/queries'
import { useToast } from '../components/toast'
import { Badge, ConfirmDialog, EmptyState, ErrorBlock, FieldError, LoadingBlock, Notice, ToggleGroup, fieldErrorProps, focusFirstInvalid, parseFieldErrors, type FieldErrors } from '../components/ui'
import { Inspector } from '../components/workspace/Inspector'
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

/** A rejected versioned planning move, kept for review until resolved. */
interface MoveConflict {
  id: string
  status: string
  label: string
  /** The server's current record from the 409 body, when it returned one. */
  server: PlanningItem | null
}

interface StoredTasksView {
  scope?: Scope
  layout?: Layout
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
  { key: 'stopped', label: 'Stopped', tone: 'muted' },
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

/*
  Presentation choices are not data: remember the last authorized scope and
  Board/List position for this browser session so returning to Tasks puts the
  owner back where they left. Nothing private is stored - the URL still carries
  the authoritative scope, filters and selection.
*/
const TASKS_VIEW_KEY = 'mc:tasks-view'

function readStoredTasksView(): StoredTasksView {
  try {
    const raw = window.sessionStorage.getItem(TASKS_VIEW_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, unknown>
    const scope =
      parsed.scope === 'execution' || parsed.scope === 'planning' || parsed.scope === 'incoming'
        ? parsed.scope
        : undefined
    const layout =
      parsed.layout === 'board' || parsed.layout === 'list' ? parsed.layout : undefined
    return { scope, layout }
  } catch {
    return {}
  }
}

function rememberTasksView(next: StoredTasksView): void {
  try {
    window.sessionStorage.setItem(TASKS_VIEW_KEY, JSON.stringify({ ...readStoredTasksView(), ...next }))
  } catch {
    // Storage unavailable (private mode / quota): remembering is a nicety.
  }
}

/** Link to a planning item's related record on the surface that owns it. */
function relatedHref(related: { kind: string; id: string }): string {
  switch (related.kind) {
    case 'thread':
      return `/threads?thread=${encodeURIComponent(related.id)}`
    case 'forge_job':
      return `/forge?job=${encodeURIComponent(related.id)}`
    case 'planning_item':
      return `/tasks?scope=planning&task=${encodeURIComponent(related.id)}`
    default:
      return `/tasks?task=${encodeURIComponent(related.id)}`
  }
}

/** The record a 409 planning response carries for review, when present. */
function conflictRecord(error: PilotError): PlanningItem | null {
  try {
    const body = JSON.parse(error.body) as { item?: PlanningItem }
    return body.item ?? null
  } catch {
    return null
  }
}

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

  const stored = useMemo(() => readStoredTasksView(), [])
  const rawScope = params.get('scope')
  const scope: Scope =
    rawScope === 'planning' || rawScope === 'incoming' || rawScope === 'execution'
      ? rawScope
      : stored.scope ?? 'execution'
  const isMobile =
    typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
  const viewParam = params.get('view')
  const layout: Layout =
    viewParam === 'board' || viewParam === 'list'
      ? viewParam
      : isMobile
        ? 'list'
        : stored.layout ?? 'board'
  // Date-only planning deadlines carry no offset; name the display zone so a
  // reader never assumes the value is in another timezone.
  const timeZone = useMemo(() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || 'local time'
    } catch {
      return 'local time'
    }
  }, [])
  const selectedId = params.get('task')
  const search = params.get('q') ?? ''
  const statusFilter = params.get('status') ?? ''
  const agentFilter = params.get('assignee') ?? ''
  const typeFilter = params.get('type') ?? ''
  const workspace = selectedWorkspace ?? params.get('workspace') ?? ''
  const incomingStatus = params.get('incoming_status') ?? ''
  const requesterKind = params.get('requester_kind') ?? ''
  const connectionFilter = params.get('connection') ?? ''
  const selectedIncomingId = params.get('request')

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
  const [moveConflict, setMoveConflict] = useState<MoveConflict | null>(null)
  const [editOpen, setEditOpen] = useState(false)
  const [editTitle, setEditTitle] = useState('')
  const [editDescription, setEditDescription] = useState('')
  const [editDue, setEditDue] = useState('')
  const [editPriority, setEditPriority] = useState('')
  const [editPending, setEditPending] = useState(false)
  const [editError, setEditError] = useState<string | null>(null)
  const [editConflict, setEditConflict] = useState<{ server: PlanningItem | null } | null>(null)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [draggingId, setDraggingId] = useState<string | null>(null)
  const [dropTarget, setDropTarget] = useState<string | null>(null)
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

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value === null || value === '') next.delete(key)
    else next.set(key, value)
    setParams(next)
  }

  // Restore the remembered scope into the URL once (replace, so Back is not
  // polluted) when this entry arrived without one. Execution is the default,
  // so it needs no parameter.
  useEffect(() => {
    if (rawScope || !stored.scope || stored.scope === 'execution') return
    const next = new URLSearchParams(params)
    next.set('scope', stored.scope)
    setParams(next, { replace: true })
    // Mount-only restore; later URL edits are the owner's explicit choice.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // An edit draft belongs to one record: opening another record discards it
  // rather than risking a save against the wrong item.
  useEffect(() => {
    setEditOpen(false)
    setEditConflict(null)
    setEditError(null)
  }, [selectedId])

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
  const planning = useInfiniteQuery({
    // Distinct from Dashboard's plain planning list: this cache holds
    // InfiniteData ({pages}), and sharing one key across two shapes crashes.
    queryKey: [...scopeKey(mcScope, 'planning-items'), 'infinite'],
    queryFn: ({ pageParam }) => fetchPlanningItems(csrf, { limit: 100, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: Boolean(token && csrf),
    placeholderData: (previous) => previous,
  })
  const planningItems = useMemo(
    () => planning.data?.pages.flatMap((page) => page.items) ?? [],
    [planning.data],
  )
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
    for (const item of planningItems) map.set(item.id, item)
    return map
  }, [planningItems])

  const cards = useMemo<BoardCard[]>(() => {
    const list: BoardCard[] = []
    if (execution.data) {
      for (const task of execution.data.tasks) list.push(executionGroup(task, observedById.get(task.task_id)))
    }
    for (const item of planningItems) list.push(planningCard(item))
    return list
  }, [execution.data, observedById, planningItems])

  const selected = cards.find((card) => card.id === selectedId) ?? null
  // The full server record behind a selected planning card (the board card is
  // a projection and does not carry every editable field).
  const selectedPlan = selected?.source === 'planning' ? planningById.get(selected.id) ?? null : null
  const groups = scope === 'execution' ? EXECUTION_GROUPS : PLANNING_GROUPS
  const planningHasMore = Boolean(planning.hasNextPage)
  const loadedInScope = cards.filter((card) => card.source === scope).length
  const hasRecordsInScope = cards.some((card) => card.source === scope)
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
  const incomingNeedle = search.trim().toLowerCase()
  const visibleIncoming = allIncoming.filter(
    (item) =>
      !incomingNeedle ||
      [item.id, item.goal ?? '', item.requested_by ?? '', item.status].some((value) =>
        value.toLowerCase().includes(incomingNeedle),
      ),
  )

  const statusKey = scope === 'incoming' ? 'incoming_status' : 'status'
  const statusValue = scope === 'incoming' ? incomingStatus : statusFilter
  const appliedFilters: { key: string; label: string; display: string }[] = []
  if (search) appliedFilters.push({ key: 'q', label: 'Search', display: search })
  if (statusValue) {
    appliedFilters.push({
      key: statusKey,
      label: 'Status',
      display:
        scope === 'incoming'
          ? statusValue
          : groups.find((group) => group.key === statusValue)?.label ?? statusValue,
    })
  }
  if (scope === 'incoming') {
    if (requesterKind) appliedFilters.push({ key: 'requester_kind', label: 'Requester', display: requesterKind })
    if (connectionFilter) appliedFilters.push({ key: 'connection', label: 'Connector', display: connectionFilter })
    if (workspace) appliedFilters.push({ key: 'workspace', label: 'Workspace', display: workspace })
  } else {
    if (agentFilter) appliedFilters.push({ key: 'assignee', label: 'Agent', display: agentFilter })
    if (typeFilter) appliedFilters.push({ key: 'type', label: 'Type', display: typeFilter })
  }

  const removeFilter = (key: string) => {
    if (key === 'workspace') setSelectedWorkspace(null)
    setParam(key, null)
  }
  const clearFilters = () => {
    const next = new URLSearchParams(params)
    for (const key of ['q', 'status', 'assignee', 'type', 'incoming_status', 'requester_kind', 'connection', 'workspace']) {
      next.delete(key)
    }
    if (params.has('workspace')) setSelectedWorkspace(null)
    setParams(next)
  }
  const chooseScope = (item: Scope) => {
    rememberTasksView({ scope: item })
    const next = new URLSearchParams(params)
    if (item === 'execution') next.delete('scope')
    else next.set('scope', item)
    if (item === 'incoming') {
      next.delete('task')
      setNewMode(null)
      setMoveConflict(null)
    } else next.delete('request')
    setParams(next)
  }
  const chooseLayout = (item: Layout) => {
    rememberTasksView({ layout: item })
    setParam('view', item === (isMobile ? 'list' : 'board') ? null : item)
  }
  const openIncoming = (item: IncomingItem) => {
    setParam('task', null)
    setParam('request', item.id)
    setDecisionDraft(null)
    setDecisionError(null)
    setStaleDecision(null)
  }

  const selectCard = (card: BoardCard) => {
    scrollPosition.current = boardRef.current?.scrollTop ?? 0
    setSelectedRunId(null)
    setParam('task', card.id)
  }
  const closeDetail = () => {
    setSelectedRunId(null)
    setParam('task', null)
    const position = scrollPosition.current
    window.requestAnimationFrame(() => {
      if (boardRef.current) boardRef.current.scrollTop = position
    })
  }

  // Current scope preselection: the first thread available to this owner.
  const effectiveThread = draftThread || threads.data?.threads[0]?.id || ''

  const applyMove = async (id: string, status: string, version: number, label: string) => {
    setMoveConflict(null)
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
      setPendingMove(null)
      handleAuthFailure(error)
      if (error instanceof PilotError && error.status === 409) {
        // Another editor won the version race: show the server position and
        // keep this move as a reviewable draft. Never retry it automatically.
        setMoveConflict({ id, status, label, server: conflictRecord(error) })
        setParam('task', id)
        void planning.refetch()
      } else {
        toast(failureLabel(error), 'danger')
      }
    }
  }

  /** Explicit overwrite after the owner reviewed the refreshed server version. */
  const applyConflict = async () => {
    if (!moveConflict?.server) return
    await applyMove(moveConflict.id, moveConflict.status, moveConflict.server.version, moveConflict.label)
  }

  const beginPlanEdit = (item: PlanningItem) => {
    setEditOpen(true)
    setEditTitle(item.title)
    setEditDescription(item.description ?? '')
    setEditDue(item.due_date ?? '')
    setEditPriority(item.priority ?? '')
    setEditError(null)
    setEditConflict(null)
  }

  /**
   * Save the plan details with compare-and-set. A 409 keeps this edit as a
   * reviewable draft and never retries on its own; the owner must see the
   * server's version before choosing to reapply.
   */
  const savePlanEdit = async (version: number) => {
    if (!selectedPlan || editPending) return
    if (!editTitle.trim()) {
      setEditError('A title is required to save the plan.')
      return
    }
    const patch: PlanningPatch = {
      title: editTitle.trim(),
      description: editDescription.trim() || null,
      due_date: editDue || null,
      priority: editPriority === '' ? null : (editPriority as PlanningPriority),
      version,
    }
    setEditPending(true)
    setEditError(null)
    try {
      await updatePlanningItem(csrf, selectedPlan.id, patch)
      setEditOpen(false)
      setEditConflict(null)
      void planning.refetch()
      toast('Plan changes saved. No execution was started.', 'success')
    } catch (error) {
      handleAuthFailure(error)
      if (error instanceof PilotError && error.status === 409) {
        setEditConflict({ server: conflictRecord(error) })
        void planning.refetch()
      } else {
        setEditError(failureLabel(error))
      }
    } finally {
      setEditPending(false)
    }
  }

  const canDrag = (card: BoardCard) =>
    scope === 'planning' &&
    layout === 'board' &&
    card.source === 'planning' &&
    card.version !== undefined &&
    !pendingMove

  const onCardDragStart = (event: DragEvent<HTMLButtonElement>, card: BoardCard) => {
    if (!canDrag(card)) {
      event.preventDefault()
      return
    }
    event.dataTransfer.setData('text/plain', card.id)
    event.dataTransfer.effectAllowed = 'move'
    setDraggingId(card.id)
  }

  const onGroupDragOver = (event: DragEvent<HTMLElement>, group: Group) => {
    if (scope !== 'planning' || !draggingId || group.key === 'other') return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'move'
    setDropTarget(group.key)
  }

  const onGroupDrop = (event: DragEvent<HTMLElement>, group: Group) => {
    event.preventDefault()
    const id = event.dataTransfer.getData('text/plain') || draggingId
    setDraggingId(null)
    setDropTarget(null)
    const card = cards.find((entry) => entry.id === id)
    if (!card || card.source !== 'planning' || card.version === undefined) return
    if (card.group === group.key || group.key === 'other') return
    void applyMove(card.id, group.key, card.version, group.label)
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

  // The shared Inspector owns drawer focus discipline (heading focus, Escape,
  // nested-modal guard, focus restoration); the page keeps only the URL state.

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

  // One conflict surface, rendered where the owner is looking: inside the
  // open record when it matches, otherwise as a page notice.
  const conflictNotice = moveConflict ? (
    <div data-testid="move-conflict">
      <Notice tone="warning">
        <span className="min-w-0">
          Another editor changed <span className="mc-value">{moveConflict.id}</span> on the
          server
          {moveConflict.server ? (
            <>
              : it is now <strong>{moveConflict.server.status}</strong> at version{' '}
              {moveConflict.server.version}
            </>
          ) : null}
          . Your move to <strong>{moveConflict.label}</strong> was not applied, and the board
          shows the server position.
        </span>
        {moveConflict.server ? (
          <button type="button" className="mc-btn ml-2" onClick={() => void applyConflict()}>
            Apply my move to version {moveConflict.server.version}
          </button>
        ) : null}
        <button type="button" className="mc-btn ml-2" onClick={() => setMoveConflict(null)}>
          Discard my move
        </button>
      </Notice>
    </div>
  ) : null

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mc-section-title mr-auto">Tasks</h2>
        <DiscussionLink className="mc-link" to="/board">Discussions</DiscussionLink>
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
          onChange={chooseScope}
        />
        {scope === 'incoming' ? null : (
          <ToggleGroup
            ariaLabel="Task layout"
            items={[{ key: 'board', label: 'Board' }, { key: 'list', label: 'List' }]}
            value={layout}
            onChange={chooseLayout}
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

      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor="task-search" className="sr-only">Search tasks</label>
        <input
          id="task-search"
          className="mc-input max-w-xs"
          placeholder={scope === 'incoming' ? 'Search loaded requests' : 'Search title, excerpt or ID'}
          value={search}
          onChange={(event) => setParam('q', event.target.value)}
        />
        <label htmlFor="task-status" className="sr-only">Filter by status</label>
        <select
          id="task-status"
          data-testid="task-status-filter"
          className="mc-select w-auto"
          value={statusValue}
          onChange={(event) => setParam(statusKey, event.target.value)}
        >
          <option value="">All statuses</option>
          {scope === 'incoming'
            ? incomingStatuses.map((status) => <option key={status} value={status}>{status}</option>)
            : groups.map((group) => <option key={group.key} value={group.key}>{group.label}</option>)}
        </select>
        <button
          type="button"
          className="mc-btn"
          aria-expanded={filtersOpen}
          aria-controls="task-filter-drawer"
          onClick={() => setFiltersOpen((open) => !open)}
        >
          <Filter size={13} aria-hidden="true" /> Filters
          {appliedFilters.length ? ` (${appliedFilters.length})` : ''}
        </button>
      </div>

      {filtersOpen ? (
        <section
          id="task-filter-drawer"
          data-testid="task-filter-drawer"
          aria-label="Task filters"
          className="mc-panel p-4"
        >
          <div className="flex flex-wrap items-end gap-3">
            {scope === 'incoming' ? (
              <>
                <div>
                  <label htmlFor="incoming-requester" className="mc-label mb-1 block">Requester</label>
                  <select id="incoming-requester" className="mc-select" value={requesterKind} onChange={(event) => setParam('requester_kind', event.target.value)}>
                    <option value="">All requesters</option>
                    <option value="human">Human</option>
                    <option value="external_agent">External agent</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="incoming-connection" className="mc-label mb-1 block">Connector instance</label>
                  <select id="incoming-connection" className="mc-select" value={connectionFilter} onChange={(event) => setParam('connection', event.target.value)}>
                    <option value="">All connector instances</option>
                    {incomingConnections.map((id) => <option key={id} value={id}>{id}</option>)}
                  </select>
                </div>
                <div>
                  <label htmlFor="incoming-workspace" className="mc-label mb-1 block">Workspace</label>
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
              </>
            ) : (
              <>
                <div>
                  <label htmlFor="task-agent" className="mc-label mb-1 block">Agent</label>
                  <select id="task-agent" className="mc-select" value={agentFilter} onChange={(event) => setParam('assignee', event.target.value)}>
                    <option value="">All agents</option>
                    {availableAgents.map((id) => <option key={id} value={id}>{id}</option>)}
                  </select>
                </div>
                <div>
                  <label htmlFor="task-type" className="mc-label mb-1 block">Item type</label>
                  <select id="task-type" className="mc-select" value={typeFilter} onChange={(event) => setParam('type', event.target.value)}>
                    <option value="">All types</option>
                    <option value="execution">Execution</option>
                    <option value="run">Run</option>
                    <option value="planning">Planning</option>
                  </select>
                </div>
              </>
            )}
            <button type="button" className="mc-btn" onClick={clearFilters} disabled={appliedFilters.length === 0}>
              Clear all filters
            </button>
          </div>
          <p className="mc-caption mt-2">
            Filters live in the URL, so closing the details or using Back keeps them.
          </p>
        </section>
      ) : null}

      {appliedFilters.length ? (
        <ul aria-label="Applied filters" className="flex flex-wrap gap-1">
          {appliedFilters.map((chip) => (
            <li key={chip.key}>
              <button
                type="button"
                data-testid="filter-chip"
                className="mc-badge inline-flex items-center gap-1 border-line bg-ink-1 text-text-2 hover:text-text-1"
                aria-label={`Remove filter ${chip.label}: ${chip.display}`}
                onClick={() => removeFilter(chip.key)}
              >
                {chip.label}: {chip.display}
                <X size={10} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      ) : null}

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
                  Save plan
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

      {moveConflict && moveConflict.id !== selectedId ? conflictNotice : null}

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
            <>
            {/*
              Phones get a stacked list: nine table columns cannot fit 412 px,
              and their min-content width made Chrome shrink the whole page.
              The table stays the wide-screen layout with the same records.
            */}
            <ul
              data-testid="incoming-list"
              aria-label="Incoming requests"
              className="mc-panel divide-y divide-line md:hidden"
            >
              {visibleIncoming.map((item) => (
                <li key={item.id} className="p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="break-words text-sm text-text-1">
                        {item.goal ?? 'No goal reported'}
                      </p>
                      <p className="mc-caption mt-1 break-words">
                        {item.requested_by ?? 'Requester not reported'} ·{' '}
                        {item.requester_kind ?? 'Requester type not reported'} ·{' '}
                        {item.source ?? 'Source not reported'}
                      </p>
                      <p className="mc-caption break-words">
                        Task class: {item.work_type ?? 'Not reported'} · Scope:{' '}
                        {item.scope ?? 'Not reported'}
                      </p>
                      <p className="mc-caption">
                        Submitted: {item.submitted_at ? formatDateTime(item.submitted_at, true) : 'Not reported'}
                      </p>
                      <p className="mc-caption">
                        {decisionSummary(item)} · Status: {item.status}
                      </p>
                    </div>
                    <Badge tone="muted">{item.work_type ?? 'Request'}</Badge>
                  </div>
                  <button
                    type="button"
                    className="mc-btn mt-2"
                    aria-label={`Review incoming request ${item.id}`}
                    onClick={() => openIncoming(item)}
                  >
                    Review
                  </button>
                </li>
              ))}
            </ul>
            <div className="mc-panel mc-table-wrap hidden md:block" tabIndex={0} role="region" aria-label="Incoming requests table">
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
                          onClick={() => openIncoming(item)}
                        >
                          Review
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            </>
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

      {token ? (
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <p className="mc-caption" data-testid="tasks-window-note">
            {scope === 'execution'
              ? `Execution window: ${execution.data?.tasks.length ?? 0} loaded (up to 100)${
                  (execution.data?.tasks.length ?? 0) >= 100 ? '; the server may hold more' : ''
                }.`
              : `Planning window: ${planningItems.length} loaded${
                  planningHasMore ? '; more exist on the server' : ''
                }.`}
          </p>
          <p className="mc-caption" data-testid="tasks-count">
            Showing {visible.length} of {loadedInScope} loaded.
          </p>
        </div>
      ) : null}

      {!token ? (
        // Queries are token-gated, so without a token the loading branch
        // would never resolve — show the sign-in gate instead (as Threads does).
        <PilotGate>
          <span aria-hidden="true" />
        </PilotGate>
      ) : (scope === 'execution' ? execution.isPending : planning.isPending) ? (
        <LoadingBlock label="Loading tasks…" />
      ) : grouped.every((group) => group.items.length === 0) ? (
        hasRecordsInScope ? (
          <EmptyState
            title="No tasks match the current search and filters"
            detail={`${loadedInScope} item${loadedInScope === 1 ? '' : 's'} loaded in this scope; nothing matches the applied filters. Counts describe the loaded window, not the server total.`}
            action={
              <button type="button" className="mc-btn" onClick={clearFilters}>
                Clear filters
              </button>
            }
          />
        ) : sourceError ? null : (
          <EmptyState
            title={scope === 'execution' ? 'No execution items' : 'No planning items'}
            detail={
              scope === 'execution'
                ? 'Submitted owner tasks will appear here. A source outage hides only the affected type.'
                : 'Plan work from New task. Saving a planning item never starts execution.'
            }
          />
        )
      ) : (
        <>
          {scope === 'planning' ? (
            <p id="planning-drag-hint" className="sr-only">
              Drag a planning card to another planning column, or open it and use Move to.
              Execution cards cannot be moved.
            </p>
          ) : null}
          <div
            ref={boardRef}
            data-testid={layout === 'board' ? 'tasks-board' : 'tasks-list'}
            className={layout === 'board' ? 'grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3' : 'space-y-3'}
          >
            {grouped.map((group) => (
              <section
                key={group.key}
                data-testid="task-group"
                data-group-key={group.key}
                className={`mc-panel overflow-hidden${dropTarget === group.key ? ' ring-2 ring-signal' : ''}`}
                aria-label={group.label}
                onDragOver={scope === 'planning' ? (event) => onGroupDragOver(event, group) : undefined}
                onDragLeave={
                  scope === 'planning'
                    ? () => setDropTarget((current) => (current === group.key ? null : current))
                    : undefined
                }
                onDrop={scope === 'planning' ? (event) => onGroupDrop(event, group) : undefined}
              >
                <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2">
                  <h3 className="mc-card-title">{group.label}</h3>
                  <span className="mc-meta" data-testid="task-group-count">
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
                          data-task-id={card.id}
                          draggable={canDrag(card)}
                          onDragStart={(event) => onCardDragStart(event, card)}
                          onDragEnd={() => {
                            setDraggingId(null)
                            setDropTarget(null)
                          }}
                          aria-describedby={
                            scope === 'planning' && layout === 'board' ? 'planning-drag-hint' : undefined
                          }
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
                            {card.dueDate ? <span>Due {card.dueDate} · {timeZone}</span> : null}
                            {card.priority ? <span>Priority {card.priority}</span> : null}
                            {card.stopRequested ? <Badge tone="amber">Stop requested</Badge> : null}
                            {card.related ? (
                              <span className="min-w-0 truncate" title={card.related.id}>
                                Source: {card.related.kind} {card.related.id}
                              </span>
                            ) : null}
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
                        {card.source === 'planning' && card.version !== undefined ? (
                          // Touch and keyboard use this explicit move; drag stays
                          // an optional desktop shortcut with the same mutation.
                          <div className="mt-1.5 md:hidden">
                            <label htmlFor={`move-${card.id}`} className="mc-label mb-1 block">
                              Move {card.title}
                            </label>
                            <select
                              id={`move-${card.id}`}
                              data-testid="task-move-mobile"
                              data-task-id={card.id}
                              className="mc-select"
                              value={card.group}
                              disabled={Boolean(pendingMove)}
                              onChange={(event) => {
                                const next = PLANNING_GROUPS.find((entry) => entry.key === event.target.value)
                                if (next && next.key !== card.group && card.version !== undefined) {
                                  void applyMove(card.id, next.key, card.version, next.label)
                                }
                              }}
                            >
                              {PLANNING_GROUPS.filter((entry) => entry.key !== 'other').map((entry) => (
                                <option key={entry.key} value={entry.key}>{entry.label}</option>
                              ))}
                            </select>
                          </div>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </div>
        </>
      )}
        </>
      )}

      {scope === 'planning' && planningHasMore ? (
        <button
          type="button"
          className="mc-btn"
          disabled={planning.isFetchingNextPage}
          onClick={() => void planning.fetchNextPage()}
        >
          {planning.isFetchingNextPage ? 'Loading more planning items…' : 'Load more planning items'}
        </button>
      ) : null}

      <Inspector
        open={Boolean(selected)}
        title={selected?.title ?? 'Task details'}
        onClose={closeDetail}
        testId="task-detail"
      >
        {selected ? (
          <div className="mc-panel p-5">
            <p className="mc-caption">{selected.id} · {selected.type}</p>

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

            {selectedPlan ? (
              <div className="mt-4 border-t border-line pt-4" data-testid="plan-edit">
                <div className="flex items-center justify-between gap-2">
                  <div className="mc-meta">Plan details</div>
                  {!editOpen ? (
                    <button
                      type="button"
                      className="mc-btn"
                      data-testid="plan-edit-open"
                      onClick={() => beginPlanEdit(selectedPlan)}
                    >
                      Edit plan
                    </button>
                  ) : null}
                </div>
                {editOpen ? (
                  <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div className="sm:col-span-2">
                      <label htmlFor="plan-edit-title" className="mc-label mb-1 block">Title</label>
                      <input
                        id="plan-edit-title"
                        className="mc-input"
                        value={editTitle}
                        onChange={(event) => setEditTitle(event.target.value)}
                      />
                    </div>
                    <div className="sm:col-span-2">
                      <label htmlFor="plan-edit-description" className="mc-label mb-1 block">Description</label>
                      <textarea
                        id="plan-edit-description"
                        className="mc-textarea"
                        value={editDescription}
                        onChange={(event) => setEditDescription(event.target.value)}
                      />
                    </div>
                    <div>
                      <label htmlFor="plan-edit-due" className="mc-label mb-1 block">Due date</label>
                      <input
                        id="plan-edit-due"
                        type="date"
                        className="mc-input"
                        value={editDue}
                        onChange={(event) => setEditDue(event.target.value)}
                      />
                    </div>
                    <div>
                      <label htmlFor="plan-edit-priority" className="mc-label mb-1 block">Priority</label>
                      <select
                        id="plan-edit-priority"
                        className="mc-select"
                        value={editPriority}
                        onChange={(event) => setEditPriority(event.target.value)}
                      >
                        <option value="">Not set</option>
                        <option value="low">low</option>
                        <option value="medium">medium</option>
                        <option value="high">high</option>
                      </select>
                    </div>
                    {editConflict ? (
                      <div className="sm:col-span-2">
                        <Notice tone="warning">
                          <span className="min-w-0">
                            Another editor changed this plan: the server is at version{' '}
                            {editConflict.server?.version ?? 'an unknown version'}. Your changes
                            were not applied.
                          </span>
                          {editConflict.server ? (
                            <button
                              type="button"
                              className="mc-btn ml-2"
                              data-testid="plan-edit-reapply"
                              onClick={() => void savePlanEdit(editConflict.server?.version ?? 0)}
                            >
                              Apply my changes to version {editConflict.server.version}
                            </button>
                          ) : (
                            <button type="button" className="mc-btn ml-2" onClick={() => void planning.refetch()}>
                              Refresh plan
                            </button>
                          )}
                        </Notice>
                      </div>
                    ) : null}
                    {editError ? (
                      <div className="sm:col-span-2">
                        <ErrorBlock detail={editError} onRetry={() => setEditError(null)} />
                      </div>
                    ) : null}
                    <div className="flex gap-2 sm:col-span-2">
                      <button
                        type="button"
                        className="mc-btn mc-btn-primary"
                        data-testid="plan-edit-save"
                        disabled={editPending}
                        onClick={() => void savePlanEdit(selectedPlan.version)}
                      >
                        {editPending ? 'Saving…' : 'Save plan'}
                      </button>
                      <button
                        type="button"
                        className="mc-btn"
                        onClick={() => {
                          setEditOpen(false)
                          setEditConflict(null)
                          setEditError(null)
                        }}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>
            ) : null}

            {moveConflict?.id === selected.id ? <div className="mt-4">{conflictNotice}</div> : null}

            <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
              <Detail label="Actual agent" value={selected.actualAgent?.label ?? 'Not reported'} />
              <Detail label="Requested by" value={attributionById.get(selected.id)?.requestedBy ?? 'Not reported'} />
              <Detail label="Routed to" value={attributionById.get(selected.id)?.routedTo ?? 'Not reported'} />
              <Detail label="Executed by" value={attributionById.get(selected.id)?.executedBy ?? selected.actualAgent?.label ?? 'Not reported'} />
              <Detail label="Reviewed by" value={attributionById.get(selected.id)?.reviewedBy ?? 'Not reported'} />
              <Detail label="Planned assignee" value={selected.plannedAgent ?? 'None saved'} />
              <Detail label="Due date" value={selected.dueDate ? `${selected.dueDate} · ${timeZone}` : 'Not saved'} />
              <Detail
                label="Linked source"
                value={
                  selected.related ? (
                    <Link className="mc-link" to={relatedHref(selected.related)}>
                      {selected.related.kind} · {selected.related.id}
                    </Link>
                  ) : (
                    'None reported'
                  )
                }
              />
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
        ) : null}
      </Inspector>

      <Inspector
        open={Boolean(selectedIncoming)}
        title={selectedIncoming?.goal ?? 'Incoming request'}
        onClose={closeIncoming}
        testId="incoming-detail"
      >
        {selectedIncoming ? (
          <div className="mc-panel p-5">
            <p className="mc-caption">
              {selectedIncoming.id} · {selectedIncoming.work_type ?? 'Task class not reported'}
            </p>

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
        ) : null}
      </Inspector>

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
