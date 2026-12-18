/*
  Mission Control API client.

  The Agency serves two surfaces from the same origin:
    /api/*     — prototype/owner-pilot surface (port 8001)
    /v1/*      — main API surface (port 8000); business routes are closed
                 behind peer authorization until P2 lands, so the UI treats
                 them as "locked" and shows honest empty/locked states.

  The in-memory owner bearer (see stores/auth.ts) is attached to /api reads
  when set: in pilot-configured mode the prototype app requires it even for
  /api/health and /api/agents, and a wrong bearer on a non-pilot surface is
  simply ignored. The token never leaves this module's callers' headers.
*/

import { ScopeChangedError, useAuth } from '../stores/auth'

export class ApiError extends Error {
  status: number
  body: string

  constructor(status: number, body: string) {
    super(`API ${status}: ${body.slice(0, 200)}`)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

/** True when the server rejected the read for a missing or invalid owner token. */
export function isAuthRequired(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}

/** Non-secret UI scope, matching the Butler `['mc', session, workspace, ...]` keys. */
export function currentCacheScope(): string {
  const { sessionId, workspaceId } = useAuth.getState()
  return `${sessionId}|${workspaceId ?? 'personal'}`
}

function authHeaders(): Record<string, string> {
  const { ownerToken } = useAuth.getState()
  return ownerToken ? { Authorization: `Bearer ${ownerToken}` } : {}
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  // A response is only valid for the scope it was started in. Locking or
  // switching scope while it is in flight discards it instead of returning
  // old-scope data to the caller.
  const scope = currentCacheScope()
  // Spread init first: its headers must merge with (never replace) the owner
  // bearer, otherwise a POST would go out unauthenticated.
  const res = await fetch(path, {
    ...init,
    headers: { Accept: 'application/json', ...authHeaders(), ...(init?.headers ?? {}) },
  })
  const text = await res.text()
  if (currentCacheScope() !== scope) throw new ScopeChangedError()
  if (!res.ok) throw new ApiError(res.status, text)
  if (!text) return undefined as T
  try {
    return JSON.parse(text) as T
  } catch {
    return text as unknown as T
  }
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) =>
    request<T>(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    }),
}

/* ------------------------------- types ---------------------------------- */

export interface HealthResponse {
  status: 'ok' | 'degraded' | string
  version?: string
  components?: Record<string, boolean>
  butler?: string
  agents?: number
}

export interface AgentDescriptor {
  id: string
  name: string
  domain: string
  status?: string
}

export interface ChatResponse {
  response: string
  assessment?: {
    execution_status: string
    independently_verified: boolean
    verification: string
    risk_status: string
    [key: string]: unknown
  }
}

export interface PilotCapabilities {
  enabled: boolean
  [key: string]: unknown
}

export interface ThreadRow {
  id: string
  title: string
  [key: string]: unknown
}

export interface TaskView {
  task_id: string
  state: string
  title?: string
  [key: string]: unknown
}

export interface SessionResponse {
  csrf_token: string
}
