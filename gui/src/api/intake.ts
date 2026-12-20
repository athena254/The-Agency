import { pilotRequest, PilotError } from '../stores/auth'

export type IncomingDecision = 'accept' | 'request_clarification' | 'decline'

export interface IncomingItem {
  id: string
  version: number
  status: string
  requested_by: string | null
  requester_kind: 'human' | 'external_agent' | null
  source: string | null
  connector_id: string | null
  work_type: string | null
  goal: string | null
  proposed_destination: string | null
  scope: string | null
  submitted_at: string | null
  decision: string | null
  decision_source: string | null
  decision_reason: string | null
  decided_at: string | null
  primary_task_id: string | null
  primary_work_order_id: string | null
  result_ref: string | null
  routed_to: string | null
  executed_by: string | null
  reviewed_by: string | null
  available_actions: string[]
}

export interface IncomingListResponse {
  items: IncomingItem[]
  next_cursor: string | null
  limited: boolean
}

export type DecisionOutcome =
  | { ok: true; item: IncomingItem | null }
  | { ok: false; stale: true; item: IncomingItem | null }

type JsonRecord = Record<string, unknown>

function asRecord(value: unknown): JsonRecord | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as JsonRecord) : null
}

function pickText(source: JsonRecord, keys: string[]): string | null {
  for (const key of keys) {
    const value = source[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
    if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  }
  return null
}

function pickIdentity(source: JsonRecord, keys: string[]): string | null {
  for (const key of keys) {
    const value = source[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
    const nested = asRecord(value)
    if (nested) {
      const label = pickText(nested, ['display_name', 'label', 'name', 'instance_name', 'id'])
      if (label) return label
    }
  }
  return null
}

function scopePart(part: unknown): string {
  const record = asRecord(part)
  if (record) {
    // Authorized resource refs are typed objects ({kind, id}); a raw
    // String() would render every scope as "[object Object]".
    const kind = record.kind
    const id = record.id
    if (typeof kind === 'string' && typeof id === 'string') return `${kind} ${id}`
    return JSON.stringify(record)
  }
  return String(part)
}

function scopeText(value: unknown): string | null {
  if (value == null) return null
  if (typeof value === 'string') return value.trim() || null
  if (Array.isArray(value)) return value.map(scopePart).join(', ').slice(0, 500) || null
  const record = asRecord(value)
  if (!record) return null
  const parts = Object.entries(record)
    .filter(([, nested]) => nested != null)
    .map(([key, nested]) =>
      Array.isArray(nested)
        ? `${key}: ${nested.join(', ')}`
        : `${key}: ${typeof nested === 'object' ? JSON.stringify(nested) : String(nested)}`,
    )
  return parts.join(' · ').slice(0, 500) || null
}

function actionList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((entry): entry is string => typeof entry === 'string')
}

export function normalizeIncoming(value: unknown): IncomingItem | null {
  const record = asRecord(value)
  if (!record) return null
  const id = pickText(record, ['id', 'request_id', 'incoming_id'])
  if (!id) return null
  const rawKind = pickText(record, ['requester_kind', 'requester_type', 'requested_by_kind', 'source_kind'])
  const kind = rawKind === 'human' || rawKind === 'external_agent' ? rawKind : null
  const rawVersion = record.version ?? record.expected_version
  return {
    id,
    version: typeof rawVersion === 'number' ? rawVersion : 0,
    status: pickText(record, ['status', 'state']) ?? 'Unknown',
    requested_by: pickIdentity(record, ['requested_by', 'requester', 'requester_name', 'submitted_by']),
    requester_kind: kind,
    source: pickText(record, ['source', 'source_channel', 'origin']),
    connector_id: pickIdentity(record, ['connector_id', 'connector_instance', 'connection_id', 'connection_name']),
    work_type: pickText(record, ['work_type', 'task_class', 'requested_task_class']),
    goal: pickText(record, ['goal', 'title']),
    proposed_destination: pickIdentity(record, ['proposed_destination', 'destination', 'target_workflow']),
    scope: scopeText(record.scope ?? record.resource_refs),
    submitted_at: pickText(record, ['submitted_at', 'submitted_time', 'created_at', 'received_at']),
    decision: pickText(record, ['decision', 'review_decision']),
    decision_source: pickText(record, ['decision_source', 'decided_by', 'decision_origin']),
    decision_reason: pickText(record, ['decision_reason', 'reason']),
    decided_at: pickText(record, ['decided_at', 'reviewed_at']),
    primary_task_id: pickIdentity(record, ['primary_task_id', 'task_id', 'linked_task_id']),
    primary_work_order_id: pickIdentity(record, ['primary_work_order_id', 'work_order_id', 'forge_job_id']),
    result_ref: pickIdentity(record, ['result_ref', 'linked_result_id']),
    routed_to: pickIdentity(record, ['routed_to', 'routed_to_agent', 'routing_target']),
    executed_by: pickIdentity(record, ['executed_by', 'actual_agent', 'executor']),
    reviewed_by: pickIdentity(record, ['reviewed_by', 'reviewer']),
    available_actions: actionList(record.available_actions),
  }
}

function fromPayload(payload: unknown): IncomingItem | null {
  const record = asRecord(payload)
  if (!record) return null
  return normalizeIncoming(record.item ?? record.request ?? record.incoming ?? record)
}

export function fetchIncoming(
  csrf: string | null,
  filters: { workspace?: string; status?: string; kind?: string; connection?: string } = {},
): Promise<IncomingListResponse> {
  const params = new URLSearchParams()
  if (filters.workspace) params.set('workspace', filters.workspace)
  if (filters.status) params.set('status', filters.status)
  if (filters.kind) params.set('kind', filters.kind)
  if (filters.connection) params.set('connection', filters.connection)
  params.set('limit', '100')
  const query = params.toString()
  return pilotRequest<unknown>(`/api/pilot/incoming${query ? `?${query}` : ''}`, { csrf }).then((payload) => {
    const record = asRecord(payload)
    const rawItems = Array.isArray(payload)
      ? payload
      : (record?.items ?? record?.requests ?? record?.incoming ?? [])
    const list = Array.isArray(rawItems) ? rawItems : []
    return {
      items: list.map(normalizeIncoming).filter((item): item is IncomingItem => item !== null),
      next_cursor: record ? pickText(record, ['next_cursor']) : null,
      limited: Boolean(record?.limited),
    }
  })
}

export async function decideIncoming(
  csrf: string | null,
  id: string,
  body: { version: number; decision: IncomingDecision; reason?: string },
): Promise<DecisionOutcome> {
  const payload = { version: body.version, decision: body.decision, ...(body.reason ? { reason: body.reason } : {}) }
  try {
    const response = await pilotRequest<unknown>(`/api/pilot/incoming/${encodeURIComponent(id)}/decision`, {
      method: 'POST',
      body: payload,
      csrf,
    })
    return { ok: true, item: fromPayload(response) }
  } catch (error) {
    if (error instanceof PilotError && error.status === 409) {
      let refreshed: unknown = null
      try {
        refreshed = JSON.parse(error.body) as unknown
      } catch {
        refreshed = null
      }
      return { ok: false, stale: true, item: fromPayload(refreshed) }
    }
    throw error
  }
}

export function decisionSummary(item: IncomingItem): string {
  if (!item.decision) return 'Pending decision'
  const source = item.decision_source?.toLowerCase() ?? ''
  if (/auto|policy|budget/.test(source)) {
    return `${item.decision} · policy auto-accept within configured budget`
  }
  if (/human|reviewer|operator|owner/.test(source)) return `${item.decision} · human decision`
  return item.decision_source ? `${item.decision} · ${item.decision_source}` : `${item.decision} · source not reported`
}

export function primaryDestination(item: IncomingItem): { kind: 'task' | 'forge'; id: string } | null {
  if (item.primary_work_order_id) return { kind: 'forge', id: item.primary_work_order_id }
  if (item.primary_task_id) return { kind: 'task', id: item.primary_task_id }
  if (!item.result_ref) return null
  return {
    kind: item.work_type === 'software_build' ? 'forge' : 'task',
    id: item.result_ref,
  }
}
