/*
  Owner-only IDE service client (``/api/pilot/ide``).

  Read-only in this phase: discovery, sessions, the bounded event window and
  changed-file inspection. Turns, stops and terminal traffic are separate
  write contracts and stay out of this surface. Every call carries the owner
  bearer through pilotRequest; workspace_id keeps records scoped to the
  selected workspace.
*/

import { PilotError, pilotRequest } from '../stores/auth'

export interface IdeRepositoryOption {
  id: string
  available: boolean
}

export interface IdeProfileOption {
  id: string
  executor: string
  adapter: string
  adapter_version: string
  supports_resume: boolean
}

export interface IdeOptions {
  repositories: IdeRepositoryOption[]
  profiles: IdeProfileOption[]
  actions: string[]
  reason: string | null
}

export interface IdeSession {
  id: string
  workspace_id: string
  repository_id: string
  base_ref: string
  base_commit: string
  /** Server-side worktree path. Never rendered: it is not publishable. */
  worktree_ref: string
  profile_id: string
  executor: string
  connection: string
  interaction: string
  evidence: string
  profile_revision: number
  adapter: string
  adapter_version: string
  provider_session_id: string
  generation: number
  created_at: string
  updated_at: string
}

export interface IdeSessionList {
  sessions: IdeSession[]
  count: number
}

export interface IdeEvent {
  seq: number
  generation: number
  kind: string
  payload: Record<string, unknown>
  created_at: string
}

export interface IdeEventPage {
  events: IdeEvent[]
  next_after: number
  truncated: boolean
  /** Present only when the server pruned the requested window. */
  session?: IdeSession
}

export interface IdeChanges {
  session_id: string
  generation: number
  files: string[]
}

export interface IdeDiff {
  session_id: string
  generation: number
  path: string
  diff: string
  truncated: boolean
}

export interface IdeTurn {
  id: string
  session_id: string
  generation: number
  state: string
  outcome: string
  terminal_reason: string
  created_at: string
  settled_at: string
}

export interface IdeProblem {
  state: 'unmounted' | 'unauthorized' | 'unavailable' | 'error'
  message: string
}

function workspaceQuery(workspaceId: string | null): string {
  return `workspace_id=${encodeURIComponent(workspaceId ?? 'default')}`
}

export function fetchIdeOptions(signal?: AbortSignal): Promise<IdeOptions> {
  return pilotRequest<IdeOptions>('/api/pilot/ide/options', { signal })
}

export function fetchIdeSessions(
  workspaceId: string | null,
  signal?: AbortSignal,
): Promise<IdeSessionList> {
  return pilotRequest<IdeSessionList>(`/api/pilot/ide/sessions?${workspaceQuery(workspaceId)}`, {
    signal,
  })
}

export function fetchIdeSession(
  workspaceId: string | null,
  sessionId: string,
  signal?: AbortSignal,
): Promise<IdeSession> {
  return pilotRequest<IdeSession>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}?${workspaceQuery(workspaceId)}`,
    { signal },
  )
}

export function fetchIdeEvents(
  workspaceId: string | null,
  sessionId: string,
  after = 0,
  limit = 200,
  signal?: AbortSignal,
): Promise<IdeEventPage> {
  const boundedAfter = Math.max(0, Math.floor(after))
  const boundedLimit = Math.min(500, Math.max(1, Math.floor(limit)))
  return pilotRequest<IdeEventPage>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/events?${workspaceQuery(workspaceId)}&after=${boundedAfter}&limit=${boundedLimit}`,
    { signal },
  )
}

export function fetchIdeChanges(
  workspaceId: string | null,
  sessionId: string,
  signal?: AbortSignal,
): Promise<IdeChanges> {
  return pilotRequest<IdeChanges>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/changes?${workspaceQuery(workspaceId)}`,
    { signal },
  )
}

export function fetchIdeDiff(
  workspaceId: string | null,
  sessionId: string,
  path = '',
  signal?: AbortSignal,
): Promise<IdeDiff> {
  const pathQuery = path ? `&path=${encodeURIComponent(path)}` : ''
  return pilotRequest<IdeDiff>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/diff?${workspaceQuery(workspaceId)}${pathQuery}`,
    { signal },
  )
}

function nextRequestId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

export function createIdeSession(
  workspaceId: string | null,
  repositoryId: string,
  profileId: string,
): Promise<{ session: IdeSession }> {
  return pilotRequest<{ session: IdeSession }>('/api/pilot/ide/sessions', {
    method: 'POST',
    body: JSON.stringify({
      request_id: nextRequestId('ide-create'),
      repository_id: repositoryId,
      profile_id: profileId,
      workspace_id: workspaceId ?? 'default',
    }),
  })
}

export function submitIdeTurn(
  workspaceId: string | null,
  sessionId: string,
  prompt: string,
): Promise<{ turn: IdeTurn }> {
  return pilotRequest<{ turn: IdeTurn }>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/turns?${workspaceQuery(workspaceId)}`,
    {
      method: 'POST',
      body: JSON.stringify({
        request_id: nextRequestId('ide-turn'),
        prompt,
      }),
    },
  )
}

export function stopIdeSession(
  workspaceId: string | null,
  sessionId: string,
): Promise<{ session: IdeSession }> {
  return pilotRequest<{ session: IdeSession }>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/stop?${workspaceQuery(workspaceId)}`,
    {
      method: 'POST',
      body: JSON.stringify({
        request_id: nextRequestId('ide-stop'),
      }),
    },
  )
}

export function closeIdeSession(
  workspaceId: string | null,
  sessionId: string,
): Promise<{ session: IdeSession }> {
  return pilotRequest<{ session: IdeSession }>(
    `/api/pilot/ide/sessions/${encodeURIComponent(sessionId)}/close?${workspaceQuery(workspaceId)}`,
    {
      method: 'POST',
      body: JSON.stringify({
        request_id: nextRequestId('ide-close'),
      }),
    },
  )
}

/**
 * Plain-language state of an IDE failure. A missing route is a deployment
 * fact (the service is not mounted beside this console), never "no sessions".
 */
export function ideProblem(err: unknown): IdeProblem {
  if (err instanceof PilotError) {
    if (err.status === 404 || err.status === 405 || err.status === 501) {
      return {
        state: 'unmounted',
        message: 'The IDE service is not mounted on this server.',
      }
    }
    if (err.status === 401 || err.status === 403) {
      return {
        state: 'unauthorized',
        message: 'Owner authorization was rejected for the IDE service.',
      }
    }
    if (err.status === 503) {
      return {
        state: 'unavailable',
        message: 'The IDE service is unavailable on this server.',
      }
    }
    if (err.status >= 500) {
      return { state: 'error', message: `The IDE service reported ${err.status}.` }
    }
    return { state: 'error', message: `The IDE request failed (${err.status}).` }
  }
  return { state: 'error', message: err instanceof Error ? err.message : String(err) }
}
