/* Shared React Query hooks for every Butler surface (panel + full page). */

import { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  fetchAgentCandidates,
  fetchChannelMessages,
  fetchChannelThreads,
  fetchMessagePage,
  fetchThreadPage,
  fetchWorkspaceContext,
  fetchWorkspaceDirectory,
  isVerifiedChannelThread,
  workspaceErrorReason,
  type AgentCandidate,
  type ConversationThread,
  type RunSummary,
} from '../../api/conversation'
import { pilotRequest, useAuth } from '../../stores/auth'
import { useButler } from '../../stores/butler'

/**
 * Non-secret cache scope. The session ID is regenerated whenever the owner
 * token changes or sign-out happens, so the bearer is never part of a key.
 */
export interface Scope {
  session: string
  workspace: string
  workspaceId: string | null
}

export function useScope(): Scope {
  const session = useAuth((s) => s.sessionId)
  const workspaceId = useAuth((s) => s.workspaceId)
  return useMemo(
    () => ({ session, workspace: workspaceId ?? 'personal', workspaceId }),
    [session, workspaceId],
  )
}

export function scopeKey(scope: Scope, resource: string, id?: string | null) {
  const prefix = ['mc', scope.session, scope.workspace, resource]
  return id ? [...prefix, id] : prefix
}

/** Cancel and evict the old scope's reads; drop its selection and drafts. */
export function useScopeGuard() {
  const scope = useScope()
  const queryClient = useQueryClient()
  const previous = useRef<Scope | null>(null)

  // Layout effect: the old selection, draft and cached results are dropped
  // before the browser paints the new scope, never one frame after it.
  useLayoutEffect(() => {
    const old = previous.current
    if (old && (old.session !== scope.session || old.workspace !== scope.workspace)) {
      // A new session (lock, clear, different human) evicts everything it
      // loaded; a workspace switch evicts only the workspace left behind so
      // the newly selected workspace's in-flight reads survive.
      const stalePrefix =
        old.session !== scope.session
          ? ['mc', old.session]
          : ['mc', old.session, old.workspace]
      void queryClient.cancelQueries({ queryKey: stalePrefix })
      queryClient.removeQueries({ queryKey: stalePrefix })
      useButler.getState().clearAll()
    }
    previous.current = scope
  }, [scope, queryClient])
}

export function useWorkspaces() {
  const scope = useScope()
  // Human workspaces ride their own HttpOnly-cookie session, never the owner
  // bearer: the directory loads only while a human sign-in is present.
  const humanId = useAuth((s) => s.humanId)
  return useQuery({
    queryKey: ['mc', scope.session, 'all', 'workspaces', humanId],
    queryFn: ({ signal }) => fetchWorkspaceDirectory(signal),
    enabled: Boolean(humanId),
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

export function useWorkspaceContext() {
  const scope = useScope()
  const humanId = useAuth((s) => s.humanId)
  const setHumanId = useAuth((s) => s.setHumanId)
  const query = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-context'), humanId],
    queryFn: ({ signal }) => fetchWorkspaceContext(scope.workspaceId as string, signal),
    enabled: Boolean(scope.workspaceId && humanId),
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
  useEffect(() => {
    const id = query.data?.humanId
    if (id && useAuth.getState().humanId !== id) setHumanId(id)
  }, [query.data?.humanId, setHumanId])
  return query
}

/**
 * Canonical owner-thread key for the conversation surface (shared by both surfaces).
 * `active` gates the directory read and its 15s poll: a host that keeps the hook
 * mounted while its surface is closed (the Butler window) passes false.
 */
export function useThreadPages(csrf: string | null, token: string | null, active = true) {
  const scope = useScope()
  return useInfiniteQuery({
    queryKey: scopeKey(scope, 'threads'),
    queryFn: ({ pageParam, signal }) =>
      fetchThreadPage(csrf, pageParam, scope.workspaceId, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: Boolean(token && csrf && active),
    refetchInterval: active ? 15_000 : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

export function useMessagePages(
  csrf: string | null,
  token: string | null,
  threadId: string | null,
  poll = false,
) {
  const scope = useScope()
  // Newest window first: pages[0] is the tail of the thread and every next
  // page is older, addressed by the server's older_cursor.
  return useInfiniteQuery({
    queryKey: scopeKey(scope, 'messages', threadId),
    queryFn: ({ pageParam, signal }) =>
      fetchMessagePage(csrf, threadId as string, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.older_cursor ?? undefined,
    enabled: Boolean(token && csrf && threadId),
    refetchInterval: poll ? 2_000 : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

/**
 * Verified channel directory, shared (same key) with ThreadDirectory so the
 * conversation view can enrich a pilot-listed thread with its binding.
 */
export function useChannelDirectory(csrf: string | null, token: string | null) {
  const scope = useScope()
  return useQuery({
    queryKey: scopeKey(scope, 'channel-threads'),
    queryFn: ({ signal }) => fetchChannelThreads(csrf, scope.workspaceId, null, signal),
    enabled: Boolean(token && csrf),
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

export function useChannelMessages(
  csrf: string | null,
  token: string | null,
  thread: ConversationThread | null,
  poll = false,
) {
  const scope = useScope()
  return useQuery({
    queryKey: scopeKey(scope, 'channel-messages', thread?.shared_thread_id ?? null),
    queryFn: ({ signal }) =>
      fetchChannelMessages(csrf, thread!.shared_thread_id as string, signal),
    enabled: Boolean(token && csrf && isVerifiedChannelThread(thread)),
    refetchInterval: poll ? 2_000 : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

export function useAgentDirectory(csrf: string | null, token: string | null) {
  const scope = useScope()
  return useQuery({
    queryKey: scopeKey(scope, 'agents'),
    queryFn: () => fetchAgentCandidates(csrf, Boolean(token)),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
    refetchOnWindowFocus: true,
  })
}

export interface RunPage {
  runs: RunSummary[]
  next_cursor?: string | null
}

export function activeRun(run: RunSummary): boolean {
  const state = String(run.state ?? '').toUpperCase()
  return state === 'QUEUED' || state === 'RUNNING'
}

export function cancelRun(
  csrf: string | null,
  threadId: string,
  runId: string,
  requestId: string,
): Promise<RunSummary> {
  return pilotRequest<RunSummary>(
    `/api/pilot/threads/${encodeURIComponent(threadId)}/runs/${encodeURIComponent(runId)}/cancel`,
    { method: 'POST', body: { request_id: requestId }, csrf },
  )
}

export function useRuns(
  csrf: string | null,
  token: string | null,
  threadId: string | null,
  poll = false,
) {
  const scope = useScope()
  return useQuery<RunPage>({
    queryKey: scopeKey(scope, 'runs', threadId),
    queryFn: ({ signal }) =>
      pilotRequest<RunPage>(`/api/pilot/threads/${encodeURIComponent(threadId as string)}/runs`, {
        csrf,
        signal,
      }),
    enabled: Boolean(token && csrf && threadId),
    // Poll only while a run is queued/running; an idle thread is refetched by
    // invalidation (send/stop) or window focus/reconnect, never on a timer.
    refetchInterval: (query) =>
      poll && (query.state.data as RunPage | undefined)?.runs.some(activeRun) ? 2_000 : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
}

export function useWorkspaceLabel() {
  const scope = useScope()
  const workspaces = useWorkspaces()
  if (workspaces.isError) {
    return {
      label: 'Workspace directory unavailable',
      detail: workspaceErrorReason(workspaces.error),
      available: false,
    }
  }
  if (workspaces.data?.workspaces.length === 1) {
    const only = workspaces.data.workspaces[0]
    return { label: `Workspace: ${only.name}`, detail: only.role ?? null, available: true }
  }
  if (!scope.workspaceId || (workspaces.data?.workspaces.length ?? 0) === 0) {
    return { label: 'Single-workspace session', detail: null, available: true }
  }
  const selected = workspaces.data?.workspaces.find((workspace) => workspace.id === scope.workspaceId)
  if (!selected) {
    return {
      label: 'Selected workspace unavailable',
      detail: 'This workspace is no longer accessible.',
      available: false,
    }
  }
  return { label: `Workspace: ${selected.name}`, detail: selected.role ?? null, available: true }
}

export function agentName(agents: AgentCandidate[], id: string | null | undefined): string | null {
  if (!id) return null
  if (id === 'butler') return 'Butler'
  return agents.find((agent) => agent.id === id)?.name ?? null
}
