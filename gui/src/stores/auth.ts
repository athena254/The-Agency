import { create } from 'zustand'

export class PilotError extends Error {
  status: number
  body: string

  constructor(status: number, body: string) {
    super(`${status}: ${body.slice(0, 200)}`)
    this.name = 'PilotError'
    this.status = status
    this.body = body
  }
}

/**
 * A response that belonged to an authority state which no longer exists.
 * Callers must treat it like a cancellation: never render its data, notice or
 * error under the new scope.
 */
export class ScopeChangedError extends Error {
  constructor() {
    super('The session scope changed before this response arrived; the response was discarded.')
    this.name = 'AbortError'
  }
}

interface AuthState {
  /** Owner bearer token for the /api/pilot surface. Kept in memory only. */
  ownerToken: string | null
  /**
    Signed X-Agency-Grant header value for grant-gated /v1 reads (e.g. the
    governance proposals listing). Minted by the owner OUTSIDE the browser
    with `agency consensus-sign-grant`; pasted in and kept in memory only.
    No key material ever reaches the GUI.
  */
  govGrant: string | null
  /** Last owner-auth failure notice. Never contains the token itself. */
  authNotice: string | null
  /**
   * Single verified state for the owner token (MC-P1a). True only after a
   * successful capabilities fetch with the current token; token presence
   * alone is never "verified" or "connected".
   */
  tokenVerified: boolean
  /** Non-secret session identifier used to scope caches and drafts. */
  sessionId: string
  /** Non-secret server principal identifier for "Mine" classification. */
  principalId: string | null
  /** Non-secret authenticated human ID when a workspace session reports one. */
  humanId: string | null
  /** Currently selected workspace; null is the local single-owner scope. */
  workspaceId: string | null
  setOwnerToken: (token: string | null) => void
  setTokenVerified: (verified: boolean) => void
  setGovGrant: (grant: string | null) => void
  setAuthNotice: (notice: string | null) => void
  setPrincipalId: (id: string | null) => void
  setHumanId: (id: string | null) => void
  setWorkspaceId: (id: string | null) => void
  /**
   * Deliberate "Lock all": clear every in-memory authority (owner token,
   * governance grant, human workspace identity) and start a new cache
   * generation. The caller is responsible for closing the server-side
   * human session and reporting a failure to do so.
   */
  lockAll: () => void
}

function newSessionId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `session-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

/** Fresh private-cache generation; the old session's keys are never read again. */
function rotatedSession() {
  return { sessionId: newSessionId(), principalId: null }
}

export const useAuth = create<AuthState>((set) => ({
  ownerToken: null,
  tokenVerified: false,
  govGrant: null,
  authNotice: null,
  sessionId: newSessionId(),
  principalId: null,
  humanId: null,
  workspaceId: null,
  setOwnerToken: (token) =>
    set((state) =>
      token === state.ownerToken
        ? state
        : {
            ownerToken: token,
            // A new (or cleared) token starts unverified until a
            // capabilities fetch succeeds with it.
            tokenVerified: false,
            // The grant is a separate authority minted for a specific owner;
            // it never survives an owner-token change.
            govGrant: null,
            // The human workspace session rides its own cookie and is a
            // separate authority: an owner-token change rotates the private
            // cache scope but does not pretend to sign the human out.
            ...rotatedSession(),
          },
    ),
  setTokenVerified: (verified) => set((state) => (state.tokenVerified === verified ? state : { tokenVerified: verified })),
  setGovGrant: (grant) => set({ govGrant: grant }),
  setAuthNotice: (notice) => set({ authNotice: notice }),
  setPrincipalId: (principalId) => set({ principalId }),
  setHumanId: (humanId) =>
    set((state) => {
      if (state.humanId === humanId) return state
      // A different human is a different private scope: rotate the session
      // and drop the previous workspace selection with it.
      return { humanId, workspaceId: null, ...rotatedSession() }
    }),
  setWorkspaceId: (workspaceId) => set({ workspaceId }),
  lockAll: () =>
    set({
      ownerToken: null,
      tokenVerified: false,
      govGrant: null,
      authNotice: null,
      humanId: null,
      workspaceId: null,
      ...rotatedSession(),
    }),
}))

/**
  Pilot requests carry the owner bearer plus the CSRF token from /api/session.
  The token is held in memory and never persisted to disk or logs.

  A response that arrives after the owner identity generation changed (lock,
  clear, a newer unlock) is discarded with ScopeChangedError instead of being
  handed to the caller, so a late read or write can never revive old content.
*/
export async function pilotRequest<T>(
  path: string,
  options: { method?: string; body?: unknown; csrf?: string | null; signal?: AbortSignal } = {},
): Promise<T> {
  const { ownerToken, sessionId } = useAuth.getState()
  if (!ownerToken) throw new Error('No owner token configured. Add it in Settings.')
  const headers: Record<string, string> = {
    Accept: 'application/json',
    Authorization: `Bearer ${ownerToken}`,
  }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  if (options.method && options.method !== 'GET') {
    if (!options.csrf) throw new Error('CSRF token missing.')
    headers['X-Prototype-CSRF'] = options.csrf
  }
  const res = await fetch(path, {
    method: options.method ?? 'GET',
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    signal: options.signal,
  })
  const text = await res.text()
  if (useAuth.getState().sessionId !== sessionId) throw new ScopeChangedError()
  if (!res.ok) throw new PilotError(res.status, text)
  return (text ? JSON.parse(text) : undefined) as T
}
