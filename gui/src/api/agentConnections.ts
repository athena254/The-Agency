import { pilotRequest } from '../stores/auth'

export interface AgentConnection {
  id: string
  version: number
  instance_name: string
  connector_type: string
  allowed_workspace: string
  allowed_task_classes: string[]
  usage_limits: string
  last_accepted_activity: string | null
  credential_status: string
  available_actions: string[]
}

export interface ConnectionCreate {
  display_name: string
  connector_type: string
  workspace_id: string
  allowed_work_types: string[]
}

export interface WorkspaceContext {
  workspace_id: string
  role: string | null
  available_actions: string[]
  members: { name: string; role: string }[]
  member_summary: string | null
  connectors: { name: string; status: string }[]
}

export interface MintedCredential {
  connection: AgentConnection | null
  secret: string | null
}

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

function stringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((entry): entry is string => typeof entry === 'string')
  if (typeof value === 'string' && value.trim()) return value.split(',').map((entry) => entry.trim()).filter(Boolean)
  return []
}

function limitsText(value: unknown): string {
  if (value == null) return 'Not reported'
  if (typeof value === 'string' || typeof value === 'number') return String(value)
  const record = asRecord(value)
  if (!record) return 'Not reported'
  const parts = Object.entries(record)
    .filter(([, nested]) => nested != null)
    .map(([key, nested]) => `${key}: ${typeof nested === 'object' ? JSON.stringify(nested) : String(nested)}`)
  return parts.join(' · ').slice(0, 300) || 'Not reported'
}

export function normalizeConnection(value: unknown): AgentConnection | null {
  const record = asRecord(value)
  if (!record) return null
  const id = pickText(record, ['id', 'connection_id', 'instance_id'])
  if (!id) return null
  const classes = record.allowed_task_classes ?? record.task_classes ?? record.allowed_work_types
  const version = record.version
  const usage =
    record.usage_limits ??
    record.limits ??
    (record.request_limit === undefined
      ? undefined
      : { requests: record.request_limit, cancel_allowed: record.can_cancel })
  return {
    id,
    version: typeof version === 'number' ? version : 0,
    instance_name: pickText(record, ['instance_name', 'display_name', 'name']) ?? id,
    connector_type: pickText(record, ['connector_type', 'type', 'adapter']) ?? 'Not reported',
    allowed_workspace: pickText(record, ['allowed_workspace', 'workspace_id', 'workspace']) ?? 'Not reported',
    allowed_task_classes: stringList(classes),
    usage_limits: limitsText(usage),
    last_accepted_activity: pickText(record, ['last_accepted_activity', 'last_accepted_at', 'last_activity_at']),
    credential_status: pickText(record, ['credential_status', 'status', 'state']) ?? 'Not reported',
    available_actions: stringList(record.available_actions),
  }
}

function extractSecret(payload: unknown): string | null {
  const record = asRecord(payload)
  if (!record) return null
  for (const key of ['secret', 'machine_secret', 'client_secret', 'api_key', 'token', 'credential']) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return value
    const nested = asRecord(value)
    if (nested) {
      const inner = pickText(nested, ['secret', 'token', 'value', 'api_key'])
      if (inner) return inner
    }
  }
  return null
}

function mintedFromPayload(payload: unknown): MintedCredential {
  const record = asRecord(payload)
  const source = record?.connection ?? record?.agent_connection ?? payload
  return { connection: normalizeConnection(source), secret: extractSecret(payload) }
}

export function fetchAgentConnections(csrf: string | null): Promise<AgentConnection[]> {
  return pilotRequest<unknown>('/api/pilot/agent-connections', { csrf }).then(
    (payload) => {
      const record = asRecord(payload)
      const raw = Array.isArray(payload)
        ? payload
        : (record?.items ?? record?.connections ?? record?.agent_connections ?? [])
      const list = Array.isArray(raw) ? raw : []
      return list
        .map(normalizeConnection)
        .filter((connection): connection is AgentConnection => connection !== null)
    },
  )
}

export function createAgentConnection(
  csrf: string | null,
  input: ConnectionCreate,
): Promise<MintedCredential> {
  const body = {
    request_id: crypto.randomUUID(),
    display_name: input.display_name,
    connector_type: input.connector_type,
    workspace_id: input.workspace_id,
    allowed_work_types: input.allowed_work_types,
  }
  return pilotRequest<unknown>('/api/pilot/agent-connections', { method: 'POST', body, csrf }).then(
    mintedFromPayload,
  )
}

export function rotateAgentConnection(
  csrf: string | null,
  target: { id: string; version: number },
): Promise<MintedCredential> {
  return pilotRequest<unknown>(`/api/pilot/agent-connections/${encodeURIComponent(target.id)}`, {
    method: 'PATCH',
    body: { version: target.version, rotate: true },
    csrf,
  }).then(mintedFromPayload)
}

export function updateAgentConnection(
  csrf: string | null,
  id: string,
  patch: { version: number; status: 'active' | 'paused' },
): Promise<AgentConnection | null> {
  return pilotRequest<unknown>(`/api/pilot/agent-connections/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    body: patch,
    csrf,
  }).then((payload) => {
    const record = asRecord(payload)
    return normalizeConnection(record?.connection ?? record?.agent_connection ?? payload)
  })
}

export function revokeAgentConnection(csrf: string | null, id: string): Promise<void> {
  return pilotRequest<void>(`/api/pilot/agent-connections/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    csrf,
  })
}

export function fetchWorkspaceContext(csrf: string | null, workspaceId: string): Promise<WorkspaceContext> {
  return pilotRequest<unknown>(`/api/workspaces/${encodeURIComponent(workspaceId)}/context`, { csrf }).then(
    (payload) => {
      const record = asRecord(payload) ?? {}
      const source = asRecord(record.context) ?? record
      const rawMembers = source.members ?? source.member_summary
      const rawConnectors = source.connectors ?? source.connector_summary
      const members = (Array.isArray(rawMembers) ? rawMembers : [])
        .map((entry) => {
          const member = asRecord(entry) ?? {}
          return {
            name: pickText(member, ['name', 'display_name', 'email', 'principal', 'id']) ?? 'Unknown member',
            role: pickText(member, ['role', 'membership_role']) ?? 'Role not reported',
          }
        })
      const connectors = (Array.isArray(rawConnectors) ? rawConnectors : [])
        .map((entry) => {
          const connector = asRecord(entry) ?? {}
          return {
            name: pickText(connector, ['name', 'instance_name', 'id']) ?? 'Unknown connection',
            status: pickText(connector, ['status', 'credential_status', 'state']) ?? 'Not reported',
          }
        })
      const summary = asRecord(source.member_summary)
      const byRole = asRecord(summary?.by_role)
      const memberSummary = summary
        ? [
            `Total: ${pickText(summary, ['total']) ?? 'not reported'}`,
            ...Object.entries(byRole ?? {}).map(([role, count]) => `${role}: ${String(count)}`),
          ].join(' · ')
        : null
      return {
        workspace_id:
          pickText(source, ['selected_workspace_id', 'workspace_id']) ??
          pickText(asRecord(source.workspace) ?? {}, ['id']) ??
          workspaceId,
        role: pickText(source, ['role', 'membership_role']),
        available_actions: stringList(source.available_actions),
        members,
        member_summary: memberSummary,
        connectors,
      }
    },
  )
}

export function hasConnectionAction(context: WorkspaceContext | null | undefined, action: string): boolean {
  const actions = context?.available_actions ?? []
  const matching = [
    '*',
    'connectors.manage',
    'manage_agent_connections',
    'manage_connections',
    action,
  ].map((value) => value.toLowerCase())
  return actions.some((entry) => matching.includes(entry.toLowerCase()))
}
