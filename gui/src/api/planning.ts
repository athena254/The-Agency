/*
  Owner-scoped planning board contract (/api/pilot/planning-items).

  This module is the single owned home for the additive planning and
  capability-discovery shapes shared by the phase-2 pages. It never fabricates
  a response: a missing endpoint surfaces as a PilotError with its HTTP status.
*/

import { pilotRequest } from '../stores/auth'
import type { PilotCapabilitiesView, OwnerTaskView } from './pilot'
import type { TaskView as ObserveTask } from './observe'

export type PlanningPriority = 'low' | 'medium' | 'high'
export type PlanningStatus = 'backlog' | 'ready' | 'in_progress' | 'done'
export type PlanningResourceKind = 'task' | 'thread' | 'forge_job' | 'planning_item'

export interface PlanningItem {
  id: string
  title: string
  description?: string | null
  status: PlanningStatus | string
  priority?: PlanningPriority | null
  planned_agent_id?: string | null
  due_date?: string | null
  related_resource?: { kind: PlanningResourceKind; id: string } | null
  version: number
  created_at?: string | null
  updated_at?: string | null
  /** Present only when the server exposes an authoritative history. */
  timeline?: { at: string; summary: string }[] | null
}

export interface PlanningListResponse {
  items: PlanningItem[]
  next_cursor?: string | null
  /** Set by the server when this is a bounded window rather than a full list. */
  limited?: boolean
}

export interface PlanningItemResponse {
  item: PlanningItem
}

export interface PlanningPatch {
  title?: string
  description?: string | null
  status?: PlanningStatus
  priority?: PlanningPriority | null
  planned_agent_id?: string | null
  due_date?: string | null
  related_resource?: { kind: PlanningResourceKind; id: string } | null
  /** Last observed version; the server applies compare-and-set. */
  version: number
}

export interface PlanningCreate {
  request_id: string
  title: string
  description?: string
  priority?: PlanningPriority
  planned_agent_id?: string
  due_date?: string
  related_resource?: { kind: PlanningResourceKind; id: string }
}

export function fetchPlanningItems(
  csrf: string | null,
  options: { cursor?: string | null; limit?: number } = {},
): Promise<PlanningListResponse> {
  const params = new URLSearchParams()
  if (options.limit) params.set('limit', String(options.limit))
  if (options.cursor) params.set('cursor', options.cursor)
  const query = params.toString()
  return pilotRequest<PlanningListResponse>(
    `/api/pilot/planning-items${query ? `?${query}` : ''}`,
    { csrf },
  )
}

/** GET /planning-items/{id} returns the bare item, not an envelope. */
export function fetchPlanningItem(csrf: string | null, id: string): Promise<PlanningItem> {
  return pilotRequest<PlanningItem>(`/api/pilot/planning-items/${encodeURIComponent(id)}`, { csrf })
}

export function createPlanningItem(
  csrf: string | null,
  body: PlanningCreate,
): Promise<PlanningItemResponse> {
  return pilotRequest<PlanningItemResponse>('/api/pilot/planning-items', {
    method: 'POST',
    body,
    csrf,
  })
}

/** PATCH returns the bare item; a stale version returns 409 with `item` in the body. */
export function updatePlanningItem(
  csrf: string | null,
  id: string,
  patch: PlanningPatch,
): Promise<PlanningItem> {
  return pilotRequest<PlanningItem>(`/api/pilot/planning-items/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: patch,
    csrf,
  })
}

/* ------------------------------------------------------------------ */
/* Additive capability discovery (spec §6 / §7)                        */
/* ------------------------------------------------------------------ */

export type CapabilityStatus =
  | 'Available'
  | 'Read only'
  | 'Requires authority'
  | 'CLI only'
  | 'Unavailable'

export interface SubsystemAvailability {
  status?: string
  enabled?: boolean
  available?: boolean
  read_only?: boolean
  requires_authority?: boolean
  cli_only?: boolean
  reason?: string | null
  detail?: string | null
  href?: string | null
  /** Plain-English explanation from the server; preferred over `reason`. */
  message?: string | null
  /** Plain-English next step from the server, when there is one. */
  fix?: string | null
}

/**
 * Bare spaced phrase for a snake_case code/key ("prompt_library" →
 * "prompt library"). The redundant "owner" marker is dropped when other
 * words remain, so "owner_skill_read_unavailable" → "skill read
 * unavailable" and "owner_unavailable" → "unavailable". A lone "owner"
 * has nothing left after dropping the marker, so it is kept as "owner".
 * Text that is not a snake_case code (already a sentence) is returned
 * unchanged.
 */
export function humanizeCode(value: string): string {
  const text = value.trim()
  if (!/^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$/.test(text)) return text
  const words = text.split('_').filter((word) => word.toLowerCase() !== 'owner')
  return (words.length ? words : text.split('_')).join(' ').toLowerCase()
}

/** Sentence form of {@link humanizeCode}: "no_verified_channel_owner_mapping"
 * → "No verified channel mapping." Plain sentences pass through unchanged. */
export function humanizeReasonCode(code: string): string {
  const text = code.trim()
  if (!text || !/^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*$/.test(text)) return text
  const spaced = humanizeCode(text)
  const sentence = spaced.charAt(0).toUpperCase() + spaced.slice(1)
  return /[.!?]$/.test(sentence) ? sentence : `${sentence}.`
}

export interface OwnerCapabilities extends PilotCapabilitiesView {
  direct_chat?: boolean | SubsystemAvailability
  group_chat?: boolean | SubsystemAvailability
  collaboration_runs?: boolean | SubsystemAvailability
  /** Additive subsystem availability map; missing keys default to unavailable. */
  subsystems?: Record<string, boolean | SubsystemAvailability>
  availability?: Record<string, boolean | SubsystemAvailability>
}

export interface CapabilityState {
  status: CapabilityStatus
  /** Server `message` when present, else the humanized `reason`/`detail`. */
  reason: string
  message?: string | null
  fix?: string | null
  /** Original reason code, kept for a `title` attribute — never visible text. */
  rawReason?: string | null
}

function resolvedReason(
  value: SubsystemAvailability | undefined | null,
  documentedReason: string,
): Pick<CapabilityState, 'reason' | 'message' | 'fix' | 'rawReason'> {
  const message = value?.message?.trim() ? value.message.trim() : null
  const rawReason = value?.reason ?? value?.detail ?? null
  return {
    reason: message ?? (rawReason ? humanizeReasonCode(rawReason) : humanizeReasonCode(documentedReason)),
    message,
    fix: value?.fix?.trim() ? value.fix.trim() : null,
    rawReason,
  }
}

export function capabilityState(
  value: boolean | SubsystemAvailability | undefined | null,
  documentedReason: string,
): CapabilityState {
  const reason = (v: SubsystemAvailability | undefined | null) => resolvedReason(v, documentedReason)
  if (value === undefined || value === null) {
    return { status: 'Unavailable', ...reason(null) }
  }
  if (typeof value === 'boolean') {
    return value
      ? { status: 'Available', reason: 'Reported by the owner-pilot capability surface.' }
      : { status: 'Unavailable', ...reason(null) }
  }
  const raw = String(value.status ?? '').toLowerCase()
  const known: Record<string, CapabilityStatus> = {
    available: 'Available',
    read_only: 'Read only',
    'read only': 'Read only',
    readonly: 'Read only',
    requires_authority: 'Requires authority',
    cli_only: 'CLI only',
    'cli only': 'CLI only',
    unavailable: 'Unavailable',
  }
  if (known[raw]) return { status: known[raw], ...reason(value) }
  if (value.enabled === false || value.available === false) {
    return { status: 'Unavailable', ...reason(value) }
  }
  if (value.cli_only) return { status: 'CLI only', ...reason(value) }
  if (value.requires_authority) return { status: 'Requires authority', ...reason(value) }
  if (value.read_only) return { status: 'Read only', ...reason(value) }
  if (value.enabled === true || value.available === true) {
    return { status: 'Available', ...reason(value) }
  }
  return { status: 'Unavailable', ...reason(null) }
}

export function subsystemState(
  caps: OwnerCapabilities | undefined,
  keys: string[],
  documentedReason: string,
): CapabilityState {
  const map = { ...(caps?.subsystems ?? {}), ...(caps?.availability ?? {}) }
  for (const key of keys) {
    if (key in map) return capabilityState(map[key], documentedReason)
  }
  return capabilityState(undefined, documentedReason)
}

/** Preserve the HTTP status semantics supplied by the shared pilot client. */
export function failureLabel(error: unknown): string {
  const status = error && typeof error === 'object' && 'status' in error ? error.status : null
  switch (status) {
    case 401:
      return '401 — Sign in again to open owner data.'
    case 403:
      return '403 — Not authorized for this resource.'
    case 404:
      return '404 — This record is no longer available.'
    case 409:
      return '409 — The record changed on the server. Refresh and reapply.'
    case 429:
      return '429 — Too many requests. Retry shortly.'
    case 503:
      return '503 — The service is unavailable. Retry later.'
    default:
      return error instanceof Error ? error.message : String(error)
  }
}

/* ------------------------------------------------------------------ */
/* Task board read models                                              */
/* ------------------------------------------------------------------ */

export type CardType = 'execution' | 'run' | 'planning'

export interface BoardCard {
  id: string
  title: string
  excerpt: string | null
  type: CardType
  group: string
  status: string
  actualAgent: { id: string; label: string } | null
  plannedAgent: string | null
  dueDate: string | null
  priority: string | null
  updatedAt: string | null
  reason: string | null
  outcome: string | null
  stopRequested: boolean
  version?: number
  threadId: string | null
  jobId: string | null
  evidenceId: string | null
  /** Server-authorized related record, when the planning item supplied one. */
  related: { kind: PlanningResourceKind; id: string } | null
  source: 'execution' | 'planning'
}

export const PLANNING_STATUSES = ['backlog', 'ready', 'in_progress', 'done']

/**
 * Additive executor hints. An owner pilot may publish the agent that actually
 * executed a task separately from the thread creator; use that field only
 * when a server supplies it. The creator (`created_by`) is the requester,
 * never the actual executor, so it is not a fallback (MC-P0).
 */
type ExecutorFields = { executor_agent_id?: string | null; executed_by?: string | null }

/** Execution state mapping from spec �3.1; unknown labels stay raw in `status`. */
export function executionGroup(
  task: OwnerTaskView,
  observed: ObserveTask | undefined,
): BoardCard {
  const state = String(task.state ?? '').toUpperCase()
  const observedState = String(observed?.status ?? '').toLowerCase()
  const reason = task.error_code ?? observed?.error ?? null
  const terminal = ['COMPLETED', 'FAILED', 'CANCELLED', 'DENIED', 'UNCERTAIN']
  const taskExecutor = task as OwnerTaskView & ExecutorFields
  const observedExecutor = observed as (ObserveTask & ExecutorFields) | undefined
  const executorId =
    taskExecutor.executor_agent_id ??
    observedExecutor?.executor_agent_id ??
    taskExecutor.executed_by ??
    observedExecutor?.executed_by ??
    null
  let group = 'other'
  if (task.cancel_requested && !terminal.includes(state)) group = 'stop'
  else if (state === 'ADMITTED' || observedState === 'queued') group = 'queued'
  else if (state === 'RUNNING' || observedState === 'running') group = 'running'
  else if (['UNCERTAIN', 'DENIED'].includes(state) || ['blocked', 'uncertain'].includes(observedState))
    group = 'attention'
  // A server-settled cancellation is Stopped, not a live Stop request.
  else if (state === 'CANCELLED') group = 'stopped'
  else if (state === 'COMPLETED' || observedState === 'completed') group = 'completed'
  else if (['FAILED', 'REJECTED'].includes(state)) group = 'closed'
  return {
    id: task.task_id,
    title: observed?.title || task.request_id,
    excerpt: task.response ?? null,
    type: 'execution',
    group,
    status: task.state,
    actualAgent: executorId ? { id: executorId, label: executorId } : null,
    plannedAgent: null,
    dueDate: null,
    priority: null,
    updatedAt: task.updated_at ?? observed?.updated_at ?? null,
    reason: group === 'attention' ? reason ?? `Execution reported ${task.state}.` : null,
    outcome: terminal.includes(state) ? reason ?? state : null,
    // A settled cancellation stays as history, not a live request. Claiming an
    // active stop after settlement is misleading, so only non-terminal states show it.
    stopRequested: task.cancel_requested && !terminal.includes(state),
    threadId: task.thread_id,
    jobId: null,
    evidenceId: null,
    related: null,
    source: 'execution',
  }
}

export function planningCard(item: PlanningItem): BoardCard {
  return {
    id: item.id,
    title: item.title,
    excerpt: item.description ?? null,
    type: 'planning',
    group: PLANNING_STATUSES.includes(item.status) ? item.status : 'other',
    status: item.status,
    actualAgent: null,
    plannedAgent: item.planned_agent_id ?? null,
    dueDate: item.due_date ?? null,
    priority: item.priority == null ? null : String(item.priority),
    updatedAt: item.updated_at ?? null,
    reason: null,
    outcome: null,
    stopRequested: false,
    version: item.version,
    threadId: item.related_resource?.kind === 'thread' ? item.related_resource.id : null,
    jobId: item.related_resource?.kind === 'forge_job' ? item.related_resource.id : null,
    evidenceId: null,
    related: item.related_resource ?? null,
    source: 'planning',
  }
}

/** Inert plain-text excerpt: never render server HTML as markup. */
export function plainExcerpt(value: string | null | undefined, max = 110): string | null {
  if (!value) return null
  const text = value.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim()
  return text.length > max ? `${text.slice(0, max)}�` : text
}