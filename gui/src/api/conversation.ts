/*
  Conversation surface API.

  Thin typed calls over the owner-pilot transport. Optional conversation
  fields follow the proposed additive wire contract in docs/ui-spec.md §6;
  until the server exposes them they stay absent and the UI reports an honest
  availability state instead of inventing data.
*/

import { PilotError, pilotRequest } from '../stores/auth'
import { api, type AgentDescriptor } from './client'
import { fetchObserveAgents, type AgentView } from './observe'
import type { OwnerTaskView } from './pilot'

export type ThreadKind = 'butler' | 'direct' | 'group' | string
export type ThreadVisibility = 'private' | 'workspace' | 'members' | string

export interface WorkspaceMember {
  id: string
  name: string
  role?: string
}

export interface WorkspaceSummary {
  id: string
  name: string
  role?: string
  available_actions: string[]
}

export interface WorkspaceDirectory {
  workspaces: WorkspaceSummary[]
  principalId: string | null
}

export interface WorkspaceContext {
  id: string
  name: string | null
  humanId: string | null
  role: string | null
  available_actions: string[]
  members: WorkspaceMember[]
  memberSummary: string | null
  connectors: { id: string | null; name: string; status: string }[]
}

export interface HumanSession {
  id: string
  human_id: string
  created_at?: string
  expires_at?: string
}

export interface WorkspaceShare {
  id: string
  resource: { kind: string; id: string }
  visibility: string
  shared_with: string[]
  reason: string
  shared_by: string
  created_at?: string
}

export interface WorkspaceResource {
  id: string
  workspace_id: string
  kind: string
  title: string
  visibility: string
  owner_human_id: string
  shared_with: string[]
  links?: { kind: string; id: string }[]
  available_actions?: string[]
  payload?: Record<string, unknown>
  created_at?: string
  updated_at?: string
}

export interface ConversationThread {
  id: string
  title: string
  parent_thread_id?: string | null
  state?: string
  created_at?: string
  updated_at?: string
  /** Additive conversation metadata (may be absent on legacy servers). */
  kind?: ThreadKind
  participant_agent_ids?: string[]
  participant_names?: string[] | Record<string, string>
  source_channel?: string | null
  latest_activity_at?: string | null
  workspace_id?: string | null
  workspace_name?: string | null
  archived?: boolean
  /** Additive visibility metadata; absent fields are never invented. */
  visibility?: ThreadVisibility | null
  owner_principal_id?: string | null
  owner_human_id?: string | null
  is_owner?: boolean
  shared_with_principal_ids?: string[]
  shared_with?: string[]
  shared_with_me?: boolean
  available_actions?: string[]
  /** Server-verified cross-channel identity; absent means not reported. */
  shared_thread_id?: string | null
  verified_binding?: string | null
  channels?: string[]
}

export interface ChannelState {
  channel: string
  available: boolean
  verified: boolean
  reason: string
  /** Server plain-English copy; absent on servers that do not report it. */
  message?: string
  fix?: string
}

export interface ChannelThread {
  id: string
  thread_id: string
  shared_thread_id: string
  source_channel: string
  channels: string[]
  title: string
  visibility?: string | null
  verified_binding: string
  workspace_id?: string | null
  participant_names?: string[]
  latest_activity_at?: string | null
}

export interface ChannelDirectory {
  threads: ChannelThread[]
  count: number
  next_cursor?: string | null
  channels: Record<string, ChannelState> | ChannelState[]
  available: boolean
  reason?: string | null
  message?: string | null
  fix?: string | null
}

export interface ConversationMessage {
  id: string
  thread_id?: string
  role: string
  content: string
  created_at?: string
  author_kind?: 'owner' | 'butler' | 'agent' | 'system' | string
  author_id?: string
  author_display_name?: string
  target_agent_ids?: string[]
  reply_to_message_id?: string
  task_id?: string
  run_id?: string
  /** Set by servers that publish structured handoff/system events. */
  kind?: string
  handoff?: {
    from?: string
    to?: string
    from_agent_id?: string
    to_agent_id?: string
    run_id?: string
  }
}

export interface ThreadPage {
  threads: ConversationThread[]
  next_cursor?: string | null
  available?: boolean
  reason?: string | null
}

export interface MessagePage {
  messages: ConversationMessage[]
  next_cursor?: string | null
  /** Additive tail-mode field: cursor for the page before this window. */
  older_cursor?: string | null
  available?: boolean
  reason?: string | null
}

export interface CreateConversationInput {
  request_id: string
  title: string
  kind: ThreadKind
  participant_agent_ids?: string[]
  parent_thread_id?: string
  visibility?: ThreadVisibility
  shared_with_principal_ids?: string[]
  workspace_id?: string
}

export interface SetVisibilityInput {
  request_id: string
  visibility: ThreadVisibility
  shared_with_principal_ids?: string[]
  workspace_id?: string
  reason?: string
}

export interface CreateConversationResult {
  request: { request_id: string; state: string; replayed: boolean; resource_id: string | null }
  thread: ConversationThread
}

export interface SubmitTurnInput {
  request_id: string
  thread_id: string
  message: string
  target_agent_id?: string
  reply_to_message_id?: string
}

export interface RunSummary {
  id: string
  thread_id: string
  state: string
  participant_agent_ids: string[]
  current_agent_id?: string | null
  completed_turns?: number
  stop_requested?: boolean
  stop_reason?: string | null
  created_at?: string
  updated_at?: string
}

export interface RunEventView {
  id?: string
  sequence?: number
  created_at?: string
  kind?: string
  agent_id?: string | null
  target_agent_id?: string | null
  message_id?: string | null
  task_id?: string | null
  evidence_id?: string | null
  safe_summary?: string | null
}

export interface RunDetailResponse {
  run: RunSummary
  events: RunEventView[]
  next_after: number
}

/** GET /threads/{id}/runs/{run_id}?after= — incremental run event window. */
export function fetchRunDetail(
  csrf: string | null,
  threadId: string,
  runId: string,
  after = 0,
  signal?: AbortSignal,
): Promise<RunDetailResponse> {
  return pilotRequest<RunDetailResponse>(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs/${encodeURIComponent(runId)}?after=${Math.max(0, Math.floor(after))}`,
    { csrf, signal },
  )
}

export interface AgentCandidate {
  id: string
  name: string
  domain: string
  lifecycle: 'Registered' | 'Revoked' | 'Unknown'
  activity:
    | 'Working'
    | 'Available'
    | 'Idle'
    | 'Draining'
    | 'Offline'
    | 'Error'
    | 'Inactive'
    | 'Unknown'
  canMessage: boolean
  reason?: string
  trustLevel?: string
  lastHeartbeat?: string | null
}

/** A capability the server does not expose yet must be reported, never faked. */
export function isUnavailable(err: unknown): boolean {
  return err instanceof PilotError && [404, 405, 501].includes(err.status)
}

export function availabilityReason(err: unknown): string {
  if (err instanceof PilotError) {
    if (err.status === 401 || err.status === 403) return 'Owner authorization was rejected.'
    if (isUnavailable(err)) return 'This endpoint is not exposed by the connected server.'
    if (err.status === 409) return 'The record changed before the update. Reload and try again.'
    if (err.status === 429) return 'The server throttled this request. Wait and retry.'
    if (err.status === 422) return 'The connected server does not accept this conversation field yet.'
    if (err.status >= 500) return `The connected server reported ${err.status}.`
  }
  return err instanceof Error ? err.message : String(err)
}

export function fetchThreadPage(
  csrf: string | null,
  cursor?: string | null,
  workspaceId?: string | null,
  signal?: AbortSignal,
): Promise<ThreadPage> {
  const params = new URLSearchParams()
  if (cursor) params.set('cursor', cursor)
  if (workspaceId) params.set('workspace_id', workspaceId)
  const encoded = params.toString()
  const query = encoded ? `?${encoded}` : ''
  return pilotRequest<ThreadPage>(`/api/pilot/threads${query}`, { csrf, signal })
}

export function fetchChannelThreads(
  csrf: string | null,
  workspaceId?: string | null,
  cursor?: string | null,
  signal?: AbortSignal,
): Promise<ChannelDirectory> {
  const params = new URLSearchParams()
  if (cursor) params.set('cursor', cursor)
  if (workspaceId) params.set('workspace_id', workspaceId)
  const encoded = params.toString()
  const query = encoded ? `?${encoded}` : ''
  return pilotRequest<ChannelDirectory>(`/api/pilot/channels/threads${query}`, { csrf, signal })
}

const CHANNEL_NAMES: Record<string, string> = {
  browser: 'Browser',
  telegram: 'Telegram (private)',
  tui: 'TUI',
  slack: 'Slack',
  discord: 'Discord',
  whatsapp: 'WhatsApp',
}

/**
 * Channel profiles this workspace may expose. Browser and Telegram are the
 * verified channels of the channel-binding contract; TUI, Slack, Discord and
 * WhatsApp stay listed as not exposed until their channel contracts are
 * implemented and verified.
 */
export const PENDING_CHANNEL_PROFILES = ['tui', 'slack', 'discord', 'whatsapp'] as const

export function channelLabel(channel: string | null | undefined): string {
  if (!channel) return 'Unknown channel'
  return CHANNEL_NAMES[channel] ?? channel
}

export function channelStates(directory: ChannelDirectory | null | undefined): ChannelState[] {
  const raw = directory?.channels
  if (!raw) return []
  const rows = Array.isArray(raw) ? raw : Object.values(raw)
  return rows
    .filter(
      (row): row is ChannelState =>
        Boolean(row) &&
        typeof row.channel === 'string' &&
        typeof row.available === 'boolean' &&
        typeof row.verified === 'boolean' &&
        typeof row.reason === 'string',
    )
    .map((row) => ({
      channel: row.channel,
      available: row.available,
      verified: row.verified,
      reason: row.reason,
      ...(typeof row.message === 'string' && row.message ? { message: row.message } : {}),
      ...(typeof row.fix === 'string' && row.fix ? { fix: row.fix } : {}),
    }))
}

export interface ChannelMessagePage {
  thread_id: string
  shared_thread_id: string
  source_channel: string
  verified_binding: string
  visibility?: string | null
  workspace_id?: string | null
  participant_names?: string[]
  messages: ConversationMessage[]
  next_cursor?: string | null
}

export interface ChannelRelayResult {
  request: OwnerTaskView
  thread_id: string
  shared_thread_id: string
  source_channel: string
  verified_binding: string
  visibility?: string | null
}

/** Verified channel threads only; a revoked binding 404s by design. */
export function fetchChannelMessages(
  csrf: string | null,
  sharedThreadId: string,
  signal?: AbortSignal,
): Promise<ChannelMessagePage> {
  return pilotRequest<ChannelMessagePage>(
    `/api/pilot/channels/threads/${encodeURIComponent(sharedThreadId)}/messages`,
    { csrf, signal },
  )
}

/** Relay payload is exactly {request_id, message} — the binding picks the thread. */
export function relayChannelMessage(
  csrf: string | null,
  sharedThreadId: string,
  input: { request_id: string; message: string },
): Promise<ChannelRelayResult> {
  return pilotRequest<ChannelRelayResult>(
    `/api/pilot/channels/threads/${encodeURIComponent(sharedThreadId)}/relay`,
    { method: 'POST', body: { request_id: input.request_id, message: input.message }, csrf },
  )
}

export function isChannelBound(thread: ConversationThread | null | undefined): boolean {
  return Boolean(thread?.shared_thread_id)
}

export function isVerifiedChannelThread(thread: ConversationThread | null | undefined): boolean {
  return Boolean(thread?.shared_thread_id && thread.verified_binding === 'verified')
}

/**
 * GET /threads/{id}/messages?tail=1[&older_cursor=…] — newest window first,
 * then pages backward. Each page is chronological; `older_cursor` addresses
 * the page before it and is null once the thread's beginning is reached.
 */
export function fetchMessagePage(
  csrf: string | null,
  threadId: string,
  olderCursor?: string | null,
  signal?: AbortSignal,
): Promise<MessagePage> {
  const params = new URLSearchParams({ tail: '1' })
  if (olderCursor) params.set('older_cursor', olderCursor)
  return pilotRequest<MessagePage>(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/messages?${params.toString()}`,
    { csrf, signal },
  )
}

export function createConversation(
  csrf: string | null,
  input: CreateConversationInput,
): Promise<CreateConversationResult> {
  const body: Record<string, unknown> = {
    request_id: input.request_id,
    title: input.title,
  }
  if (input.parent_thread_id) body.parent_thread_id = input.parent_thread_id
  // Legacy servers accept only the original three fields. Butler threads need
  // no extra metadata, so they work against both old and extended handlers.
  if (input.kind !== 'butler') {
    body.kind = input.kind
    body.participant_agent_ids = input.participant_agent_ids ?? []
  }
  if (input.visibility && input.visibility !== 'private') {
    body.visibility = input.visibility
    if (input.workspace_id) body.workspace_id = input.workspace_id
    if (input.shared_with_principal_ids?.length) {
      body.shared_with_principal_ids = input.shared_with_principal_ids
    }
  }
  return pilotRequest<CreateConversationResult>('/api/pilot/threads', {
    method: 'POST',
    body,
    csrf,
  })
}

export function setThreadVisibility(
  csrf: string | null,
  threadId: string,
  input: SetVisibilityInput,
): Promise<unknown> {
  if (input.workspace_id) {
    return workspaceRequest<unknown>(`/api/workspaces/${encodeURIComponent(input.workspace_id)}/shares`, {
      method: 'POST',
      body: {
        resource: { kind: 'thread', id: threadId },
        visibility: input.visibility,
        shared_with: input.shared_with_principal_ids ?? [],
        reason: input.reason?.trim() || 'Visibility changed in Mission Control',
      },
    })
  }
  const body: Record<string, unknown> = {
    request_id: input.request_id,
    visibility: input.visibility,
  }
  if (input.shared_with_principal_ids?.length) {
    body.shared_with_principal_ids = input.shared_with_principal_ids
  }
  return pilotRequest<unknown>(`/api/pilot/threads/${encodeURIComponent(threadId)}/visibility`, {
    method: 'PATCH',
    body,
    csrf,
  })
}

export function submitTurn(csrf: string | null, input: SubmitTurnInput): Promise<OwnerTaskView> {
  const body: Record<string, unknown> = {
    request_id: input.request_id,
    thread_id: input.thread_id,
    message: input.message,
  }
  if (input.target_agent_id) body.target_agent_id = input.target_agent_id
  if (input.reply_to_message_id) body.reply_to_message_id = input.reply_to_message_id
  return pilotRequest<OwnerTaskView>('/api/pilot/tasks', { method: 'POST', body, csrf })
}

export function startCollaborationRun(
  csrf: string | null,
  threadId: string,
  input: { request_id: string; goal: string; initial_agent_ids: string[] },
): Promise<RunSummary> {
  return pilotRequest<RunSummary>(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs`,
    { method: 'POST', body: input, csrf },
  )
}

export interface AgentDirectoryResult {
  agents: AgentCandidate[]
  available: boolean
  reason: string | null
}

/**
 * Merge the public identity roster with owner-scoped runtime/eligibility data.
 * Missing eligibility metadata defaults to unavailable, as required by §6.
 */
export async function fetchAgentCandidates(
  csrf: string | null,
  canReadOwnerState: boolean,
): Promise<AgentDirectoryResult> {
  const roster = await api
    .get<{ agents: AgentDescriptor[] }>('/api/agents')
    .catch(() => ({ agents: [] as AgentDescriptor[] }))
  const observed = canReadOwnerState && csrf ? await fetchObserveAgents(csrf).catch(() => null) : null
  const byId = new Map<string, AgentView & { can_message?: boolean; message_unavailable_reason?: string }>(
    (observed?.agents ?? []).map((agent) => [agent.id, agent]),
  )

  const agents = roster.agents.map((agent) => {
    const view = byId.get(agent.id)
    const lifecycle: AgentCandidate['lifecycle'] = view
      ? view.revoked
        ? 'Revoked'
        : 'Registered'
      : 'Unknown'
    const activity: AgentCandidate['activity'] = !view?.runtime_status
      ? 'Unknown'
      : view.runtime_status === 'busy'
        ? 'Working'
        : view.runtime_status === 'idle'
          ? view.available
            ? 'Available'
            : 'Idle'
          : view.runtime_status === 'draining'
            ? 'Draining'
            : view.runtime_status === 'offline'
              ? 'Offline'
              : view.runtime_status === 'error'
                ? 'Error'
                : view.runtime_status === 'inactive'
                  ? 'Inactive'
                  : 'Unknown'
    const canMessage = view?.can_message === true && lifecycle !== 'Revoked'
    const reason = canMessage
      ? undefined
      : view?.message_unavailable_reason ??
        (lifecycle === 'Revoked'
          ? 'This agent identity is revoked.'
          : 'Direct chat is not enabled for this agent by the server.')
    return {
      id: agent.id,
      name: agent.name,
      domain: agent.domain,
      lifecycle,
      activity,
      canMessage,
      reason,
      trustLevel: view?.trust_level,
      lastHeartbeat: view?.last_heartbeat ?? null,
    }
  })

  return {
    agents,
    available: observed?.available ?? false,
    reason: observed?.available
      ? null
      : (observed?.reason ?? 'Owner-scoped agent eligibility is not available.'),
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function pickString(value: unknown, keys: string[]): string | null {
  const record = asRecord(value)
  if (!record) return typeof value === 'string' && value.trim() ? value.trim() : null
  for (const key of keys) {
    const found = record[key]
    if (typeof found === 'string' && found.trim()) return found.trim()
  }
  return null
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .map((entry) => {
      if (typeof entry === 'string') return entry
      return pickString(entry, ['action', 'id', 'name'])
    })
    .filter((entry): entry is string => Boolean(entry))
}

/**
 * Human workspaces use their own HttpOnly-cookie session. The owner bearer is
 * deliberately not sent here, and malformed or absent rows never become
 * fabricated workspaces.
 */
export async function workspaceRequest<T>(
  path: string,
  options: { method?: string; body?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, {
    method: options.method ?? 'GET',
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    credentials: 'same-origin',
    signal: options.signal,
  })
  const text = await res.text()
  if (!res.ok) throw new PilotError(res.status, text)
  return (text ? JSON.parse(text) : undefined) as T
}

/** True when the human workspace cookie session is missing or expired. */
export function isWorkspaceAuthFailure(err: unknown): boolean {
  return err instanceof PilotError && err.status === 401
}

export function workspaceErrorReason(err: unknown): string {
  if (err instanceof PilotError) {
    if (err.status === 401) return 'No human workspace session is active. Sign in to workspaces in Settings.'
    if (err.status === 403) return 'This session cannot access workspaces.'
    if (err.status === 404) return 'This workspace is not exposed to the current session.'
    if (err.status === 422) return 'The server rejected this workspace request.'
  }
  return availabilityReason(err)
}

export async function fetchWorkspaceDirectory(signal?: AbortSignal): Promise<WorkspaceDirectory> {
  const raw = await workspaceRequest<unknown>('/api/workspaces', { signal })
  const record = asRecord(raw)
  const rows = Array.isArray(raw)
    ? raw
    : (record?.workspaces ?? asRecord(record?.data)?.workspaces ?? [])
  const workspaces = (Array.isArray(rows) ? rows : [])
    .map((row): WorkspaceSummary | null => {
      const item = asRecord(row)
      const id = pickString(item, ['id', 'workspace_id'])
      if (!id) return null
      return {
        id,
        name: pickString(item, ['name', 'display_name', 'title']) ?? id,
        role: pickString(item, ['role', 'role_name']) ?? undefined,
        available_actions: stringList(item?.available_actions),
      }
    })
    .filter((workspace): workspace is WorkspaceSummary => workspace !== null)
  return { workspaces, principalId: null }
}

function parseMembers(value: unknown): WorkspaceMember[] {
  return (Array.isArray(value) ? value : [])
    .map((row): WorkspaceMember | null => {
      const item = asRecord(row)
      const id = pickString(item, [
        'id',
        'human_id',
        'principal_id',
        'principalId',
        'member_id',
        'user_id',
      ])
      if (!id) return null
      return {
        id,
        name: pickString(item, ['name', 'display_name', 'label']) ?? id,
        role: pickString(item, ['role', 'role_name']) ?? undefined,
      }
    })
    .filter((member): member is WorkspaceMember => member !== null)
}

export async function fetchWorkspaceContext(
  workspaceId: string,
  signal?: AbortSignal,
): Promise<WorkspaceContext> {
  const raw = await workspaceRequest<unknown>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/context`,
    { signal },
  )
  const record = asRecord(raw) ?? {}
  const workspace = asRecord(record.workspace) ?? record
  let members = parseMembers(record.members)
  if (members.length === 0 && !Array.isArray(record.members)) {
    // Servers that expose members as a separate authorized read still supply
    // names for the share picker; an unavailable read leaves the list empty.
    try {
      const listed = await workspaceRequest<{ members?: unknown[] }>(
        `/api/workspaces/${encodeURIComponent(workspaceId)}/members`,
        { signal },
      )
      members = parseMembers(listed.members)
    } catch {
      members = []
    }
  }
  const summary = asRecord(record.member_summary)
  const byRole = asRecord(summary?.by_role)
  const memberSummary = summary
    ? [
        `Total: ${pickString(summary, ['total']) ?? 'not reported'}`,
        ...Object.entries(byRole ?? {}).map(([role, count]) => `${role}: ${String(count)}`),
      ].join(' · ')
    : null
  const connectors = (Array.isArray(record.connectors) ? record.connectors : [])
    .map((entry) => {
      const connector = asRecord(entry)
      return {
        id: pickString(connector, ['id', 'connector_id']),
        name: pickString(connector, ['name', 'instance_name']) ?? pickString(connector, ['id']) ?? 'Unknown connector',
        status: pickString(connector, ['status', 'state']) ?? 'Not reported',
      }
    })
    .filter((connector) => connector.id || connector.name !== 'Unknown connector')
  return {
    id: pickString(workspace, ['id', 'workspace_id']) ?? workspaceId,
    name: pickString(workspace, ['name', 'display_name', 'title']),
    humanId: pickString(record, ['human_id', 'principal_id']) ?? pickString(workspace, ['human_id']),
    role: pickString(record, ['role', 'role_name']) ?? pickString(workspace, ['role']),
    available_actions: stringList(record.available_actions ?? workspace.available_actions),
    members,
    memberSummary,
    connectors,
  }
}

/**
 * Human workspace session lifecycle (workspaces_api SignIn handler).
 * The secret is sent once to POST /session and never stored on the client;
 * the server session rides in an HttpOnly cookie.
 */
export async function signInHuman(humanId: string, secret: string): Promise<HumanSession> {
  const raw = await workspaceRequest<{ session?: HumanSession }>('/api/workspaces/session', {
    method: 'POST',
    body: { human_id: humanId, secret },
  })
  if (!raw?.session?.human_id) throw new PilotError(502, 'Sign-in response did not report a session.')
  return raw.session
}

export async function signOutHuman(): Promise<void> {
  await workspaceRequest<unknown>('/api/workspaces/session', { method: 'DELETE' })
}

export async function fetchWorkspaceMembers(
  workspaceId: string,
  signal?: AbortSignal,
): Promise<WorkspaceMember[]> {
  const raw = await workspaceRequest<{ members?: unknown[] }>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/members`,
    { signal },
  )
  return parseMembers(raw.members)
}

export function addWorkspaceMember(
  workspaceId: string,
  humanId: string,
  role: string,
): Promise<unknown> {
  return workspaceRequest<unknown>(`/api/workspaces/${encodeURIComponent(workspaceId)}/members`, {
    method: 'POST',
    body: { human_id: humanId, role },
  })
}

export function removeWorkspaceMember(workspaceId: string, humanId: string): Promise<unknown> {
  return workspaceRequest<unknown>(`/api/workspaces/${encodeURIComponent(workspaceId)}/members`, {
    method: 'DELETE',
    body: { human_id: humanId },
  })
}

export async function fetchWorkspaceShares(
  workspaceId: string,
  signal?: AbortSignal,
): Promise<WorkspaceShare[]> {
  const raw = await workspaceRequest<{ shares?: WorkspaceShare[] }>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/shares`,
    { signal },
  )
  return Array.isArray(raw.shares) ? raw.shares : []
}

export async function fetchWorkspaceResources(
  workspaceId: string,
  signal?: AbortSignal,
): Promise<WorkspaceResource[]> {
  const raw = await workspaceRequest<{ resources?: WorkspaceResource[] }>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/resources`,
    { signal },
  )
  return Array.isArray(raw.resources) ? raw.resources : []
}

export function fetchWorkspaceResource(
  workspaceId: string,
  kind: string,
  resourceId: string,
  signal?: AbortSignal,
): Promise<WorkspaceResource> {
  return workspaceRequest<WorkspaceResource>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/resources/${encodeURIComponent(kind)}/${encodeURIComponent(resourceId)}`,
    { signal },
  )
}

/** Honest open affordance: only kinds with a real page + param are linked. */
export function workspaceResourceHref(resource: WorkspaceResource): string | null {
  const pilotId =
    typeof resource.payload?.pilot_id === 'string' && resource.payload.pilot_id
      ? resource.payload.pilot_id
      : null
  if (resource.kind === 'thread' && pilotId) return `/threads?thread=${encodeURIComponent(pilotId)}`
  if (resource.kind === 'task' && pilotId) return `/tasks?task=${encodeURIComponent(pilotId)}`
  if (resource.kind === 'forge_job' && pilotId) return `/forge?job=${encodeURIComponent(pilotId)}`
  if (resource.kind === 'forge_receipt' && pilotId) return `/forge?job=${encodeURIComponent(pilotId)}`
  return null
}

/** Fail closed: a viewer, or a session with no share grant, cannot share. */
export function canShareThread(context: WorkspaceContext | null | undefined): boolean {
  if (!context || context.role?.toLowerCase() === 'viewer') return false
  return context.available_actions.some((action) => {
    const name = action.toLowerCase()
    return name.includes('share') || /(set|change|update)[_:.-]?visibility/.test(name)
  })
}

/** UUID-shaped IDs satisfy the server's request-id pattern. */
export function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `ui-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}
