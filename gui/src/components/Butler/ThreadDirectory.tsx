/* Searchable owner-thread directory shared by the compact window and Threads page. */

import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { AlertTriangle, Plus, RefreshCw } from 'lucide-react'
import { isPilotAuthFailure, pilotErrorMessage, useCsrf } from '../../api/pilot'
import {
  channelLabel,
  channelStates,
  fetchChannelThreads,
  isUnavailable,
  availabilityReason,
  type ChannelThread,
  type ConversationThread,
} from '../../api/conversation'
import { Badge, EmptyState, LoadingBlock, useModalDialog } from '../ui'
import { useAuth } from '../../stores/auth'
import { useButler } from '../../stores/butler'
import { ChannelNotice } from './ChannelNotice'
import { scopeKey, useAgentDirectory, useScope, useThreadPages } from './queries'
import {
  activityOf,
  hasVisibilityMetadata,
  matchesVisibility,
  participantsOf,
  VISIBILITY_FILTERS,
  visibilityLabel,
  visibleKind,
  type VisibilityFilter,
} from './labels'
import { NewConversation } from './NewConversation'

export type ThreadFilter = 'All' | 'Butler' | 'Direct' | 'Groups' | 'Archived'
const FILTERS: ThreadFilter[] = ['All', 'Butler', 'Direct', 'Groups']

export function ThreadDirectory({
  search,
  filter,
  onSearch,
  onFilter,
  onSelect,
  selectedId,
  testId = 'thread-directory',
  compact = false,
}: {
  search: string
  filter: ThreadFilter
  onSearch: (value: string) => void
  onFilter: (value: ThreadFilter) => void
  onSelect: (id: string) => void
  selectedId: string | null
  testId?: string
  compact?: boolean
}) {
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const principalId = useAuth((s) => s.principalId ?? s.humanId)
  const workspaceId = useAuth((s) => s.workspaceId)
  const csrf = useCsrf()
  const directTarget = useButler((s) => s.directTarget)
  const setDirectTarget = useButler((s) => s.setDirectTarget)
  const setNewConversationOpen = useButler((s) => s.setNewConversationOpen)
  const newConversationOpen = useButler((s) => s.newConversationOpen)
  const butlerOpen = useButler((s) => s.open)
  // Only the instance that initiated opening renders the modal portal. The
  // store flag is global, but both a compact Butler directory and the page
  // directory can be mounted at once — arming locally guarantees one portal.
  const [modalArmed, setModalArmed] = useState(false)
  const [createBusy, setCreateBusy] = useState(false)
  const dialogRef = useRef<HTMLDivElement>(null)
  const openNewConversation = () => {
    setCreateBusy(false)
    setModalArmed(true)
    setNewConversationOpen(true)
  }
  const closeNewConversation = () => {
    if (createBusy) return
    setModalArmed(false)
    setNewConversationOpen(false)
    setDirectTarget(null)
  }
  const handleCreated = (id: string) => {
    setCreateBusy(false)
    setModalArmed(false)
    setNewConversationOpen(false)
    setDirectTarget(null)
    onSelect(id)
    window.requestAnimationFrame(() => {
      document
        .querySelector<HTMLElement>('[data-testid="thread-composer"], [data-testid="butler-composer"]')
        ?.focus({ preventScroll: true })
    })
  }
  useModalDialog(dialogRef, {
    active: modalArmed,
    onEscape: closeNewConversation,
  })

  // External closes (clearAll, another instance, sign-out) disarm this instance.
  useEffect(() => {
    if (!newConversationOpen) {
      setModalArmed(false)
      setCreateBusy(false)
    }
  }, [newConversationOpen])

  // The Threads page no-selection pane only sets the global flag; the page
  // instance claims it while the Butler window is not open. The compact
  // instance never claims this way — it arms via its own handlers or the
  // directTarget effect below.
  useEffect(() => {
    if (!compact && newConversationOpen && !butlerOpen) setModalArmed(true)
  }, [compact, newConversationOpen, butlerOpen])
  const [localVisibility, setLocalVisibility] = useState<VisibilityFilter>('All accessible')
  const [params, setParams] = useSearchParams()
  const requestedVisibility = params.get('visibility') as VisibilityFilter | null
  const visibility = compact
    ? localVisibility
    : requestedVisibility && VISIBILITY_FILTERS.includes(requestedVisibility)
      ? requestedVisibility
      : 'All accessible'

  const setVisibility = (value: VisibilityFilter) => {
    if (compact) {
      setLocalVisibility(value)
      return
    }
    const next = new URLSearchParams(params)
    if (value === 'All accessible') next.delete('visibility')
    else next.set('visibility', value)
    setParams(next)
  }

  const threads = useThreadPages(csrf, token)
  const agents = useAgentDirectory(csrf, token)
  const scope = useScope()
  const channelQuery = useQuery({
    queryKey: scopeKey(scope, 'channel-threads'),
    queryFn: ({ signal }) => fetchChannelThreads(csrf, scope.workspaceId, null, signal),
    enabled: Boolean(token && csrf),
    refetchOnWindowFocus: true,
    refetchOnReconnect: true,
  })
  const channelRows = useMemo(() => channelQuery.data?.threads ?? [], [channelQuery.data])
  const channels = useMemo(() => channelStates(channelQuery.data), [channelQuery.data])

  useEffect(() => {
    if (isPilotAuthFailure(threads.error)) {
      setAuthNotice(pilotErrorMessage(threads.error))
      setOwnerToken(null)
    }
    if (isPilotAuthFailure(channelQuery.error)) {
      setAuthNotice(pilotErrorMessage(channelQuery.error))
      setOwnerToken(null)
    }
  }, [threads.error, channelQuery.error, setAuthNotice, setOwnerToken])

  const all = useMemo(() => {
    const byId = new Map<string, ConversationThread>()
    for (const page of threads.data?.pages ?? []) {
      for (const thread of page.threads ?? []) {
        if (workspaceId && thread.workspace_id && thread.workspace_id !== workspaceId) continue
        byId.set(thread.id, thread)
      }
    }
    const merge = (row: ChannelThread) => {
      if (row.verified_binding !== 'verified') return
      if (workspaceId && row.workspace_id && row.workspace_id !== workspaceId) return
      const existing = byId.get(row.thread_id)
      const channelFields: Partial<ConversationThread> = {
        shared_thread_id: row.shared_thread_id,
        verified_binding: row.verified_binding,
        channels: row.channels,
        source_channel: existing?.source_channel ?? row.source_channel,
        visibility: existing?.visibility ?? row.visibility ?? null,
        participant_names:
          existing?.participant_names ?? row.participant_names ?? [],
        workspace_id: existing?.workspace_id ?? row.workspace_id ?? null,
        latest_activity_at: existing?.latest_activity_at ?? row.latest_activity_at ?? null,
      }
      byId.set(row.thread_id, {
        ...(existing ?? { id: row.thread_id, title: row.title }),
        ...channelFields,
      })
    }
    for (const row of channelRows) merge(row)
    return [...byId.values()].sort((a, b) =>
      (b.latest_activity_at ?? b.updated_at ?? '').localeCompare(
        a.latest_activity_at ?? a.updated_at ?? '',
      ),
    )
  }, [threads.data, workspaceId, channelRows])

  // An agent's Message action opens Butler with a direct conversation already
  // selected when one exists; otherwise the new-conversation form is prepared.
  useEffect(() => {
    if (!directTarget || !threads.data) return
    const match = all.find(
      (thread) =>
        thread.kind === 'direct' &&
        (thread.participant_agent_ids ?? []).includes(directTarget.agentId),
    )
    if (match) {
      onSelect(match.id)
      setDirectTarget(null)
      // No new conversation is needed; clear the flag so no instance claims it.
      setNewConversationOpen(false)
    } else if (!threads.hasNextPage) {
      setNewConversationOpen(true)
      // Exactly one instance arms: the compact directory when Butler is open,
      // otherwise the page directory (the compact one is unmounted then).
      if (compact || !butlerOpen) setModalArmed(true)
    }
  }, [
    directTarget,
    all,
    threads.data,
    threads.hasNextPage,
    onSelect,
    setDirectTarget,
    setNewConversationOpen,
    compact,
    butlerOpen,
  ])

  const hasArchived = all.some(
    (thread) => thread.archived === true || thread.state?.toLowerCase() === 'archived',
  )
  const filters = hasArchived ? [...FILTERS, 'Archived' as ThreadFilter] : FILTERS
  const participantList = agents.data?.agents ?? []
  const query = search.trim().toLowerCase()
  const visibilityKnown = all.some(hasVisibilityMetadata)
  const shown = all.filter((thread) => {
    if (!matchesVisibility(thread, visibility, principalId)) return false
    if (thread.verified_binding && thread.verified_binding !== 'verified') return false
    const kind = visibleKind(thread)
    const matchesFilter =
      filter === 'All'
        ? true
        : filter === 'Groups'
          ? kind === 'Group'
          : filter === 'Archived'
            ? thread.archived === true || thread.state?.toLowerCase() === 'archived'
            : kind === filter
    if (!matchesFilter) return false
    if (!query) return true
    const names = participantsOf(thread, participantList)
      .map((p) => p.name)
      .join(' ')
    return `${thread.title} ${names} ${thread.source_channel ?? ''}`.toLowerCase().includes(query)
  })

  return (
    <section
      className={`flex min-h-0 flex-col ${compact ? '' : 'mc-panel'}`}
      data-testid={testId}
      aria-label="Thread directory"
    >
      <div className="border-b border-line">
        <div className="flex items-center gap-2 px-3 pt-2.5">
          <h2 className="mc-section-title flex-1">Threads</h2>
          <button
            type="button"
            className="mc-icon-btn flex-none"
            onClick={() => void threads.refetch()}
            disabled={threads.isFetching}
            aria-label="Refresh threads"
          >
            <RefreshCw size={13} className={threads.isFetching ? 'animate-spin' : ''} aria-hidden="true" />
          </button>
        </div>
        <div className="px-3 pb-2.5 pt-2">
          <button
            type="button"
            data-testid="thread-new"
            className="mc-btn mc-btn-primary w-full justify-center"
            onClick={openNewConversation}
            aria-haspopup="dialog"
          >
            <Plus size={13} aria-hidden="true" /> New conversation
          </button>
        </div>
      </div>

      {modalArmed
        ? createPortal(
            <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
              <div className="mc-overlay" onClick={closeNewConversation} aria-hidden="true" />
              <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-labelledby={compact ? 'butler-new-conversation-title' : 'page-new-conversation-title'}
                className="mc-panel-raised relative z-50 max-h-[calc(100dvh-2rem)] w-full max-w-lg overflow-y-auto shadow-[var(--mc-shadow-overlay)]"
              >
                <NewConversation
                  compact={compact}
                  onCreated={handleCreated}
                  onCancel={closeNewConversation}
                  onBusyChange={(busy) => setCreateBusy(busy)}
                />
              </div>
            </div>,
            document.body,
          )
        : null}

      {!token ? (
        <div className="p-4" role="status">
          <p className="text-sm text-text-1">Sign in to open your threads</p>
          <p className="mc-caption mt-1">
            Threads are owner-scoped. Add the bearer token in Settings to load them.
          </p>
          <Link to="/settings" className="mc-btn mc-btn-primary mt-3">
            Settings
          </Link>
        </div>
      ) : (
        <>
          <div className="space-y-2 border-b border-line p-3">
            <label className="sr-only" htmlFor={compact ? 'butler-thread-search' : 'page-thread-search'}>
              Search threads
            </label>
            <input
              id={compact ? 'butler-thread-search' : 'page-thread-search'}
              className="mc-input"
              type="search"
              value={search}
              placeholder="Search threads"
              onChange={(event) => onSearch(event.target.value)}
            />
            <details data-testid="thread-filters">
              <summary className="mc-caption cursor-pointer select-none py-1">
                Filters
                {filter !== 'All' || visibility !== 'All accessible' ? ' · active' : ''}
              </summary>
              <div className="mt-1 space-y-2">
                <div className="flex flex-wrap gap-1" role="group" aria-label="Thread filters">
                  {filters.map((value) => (
                    <button
                      key={value}
                      type="button"
                      className={`mc-btn ${filter === value ? 'mc-btn-primary' : ''}`}
                      aria-pressed={filter === value}
                      onClick={() => onFilter(value)}
                    >
                      {value}
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-2" data-testid="thread-visibility">
                  <label
                    htmlFor={compact ? 'butler-thread-visibility' : 'page-thread-visibility'}
                    className="mc-label flex-none"
                  >
                    Visibility
                  </label>
                  <select
                    id={compact ? 'butler-thread-visibility' : 'page-thread-visibility'}
                    className="mc-select min-w-0 flex-1"
                    value={visibility}
                    onChange={(event) => setVisibility(event.target.value as VisibilityFilter)}
                  >
                    {VISIBILITY_FILTERS.map((value) => (
                      <option key={value} value={value}>
                        {value}
                      </option>
                    ))}
                  </select>
                </div>
                {visibility !== 'All accessible' && !visibilityKnown ? (
                  <p className="mc-caption" role="status">
                    Visibility metadata is not exposed by this server. No threads can be classified.
                  </p>
                ) : null}
              </div>
            </details>
            {channels.length || channelQuery.error || channelQuery.data?.reason ? (
              <details data-testid="thread-channel-diagnostics">
                <summary className="mc-caption cursor-pointer select-none py-1">
                  Channel diagnostics
                </summary>
                <div className="min-w-0 [&>div]:mt-0 [&>div]:py-1.5">
                  <ChannelNotice
                    compact
                    channels={channels}
                    reason={channelQuery.error ? availabilityReason(channelQuery.error) : channelQuery.data?.reason}
                  />
                </div>
              </details>
            ) : null}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {threads.isPending ? (
              <LoadingBlock label="Loading threads…" />
            ) : threads.error ? (
              <div className="m-3" role="alert">
                <div className="mc-notice mc-notice-warning">
                  <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-medium">Thread directory unavailable</div>
                    <div className="mt-0.5 text-xs opacity-90">
                      {isUnavailable(threads.error)
                        ? 'This server does not expose the thread directory.'
                        : availabilityReason(threads.error)}
                    </div>
                  </div>
                  <button type="button" className="mc-btn flex-none" onClick={() => void threads.refetch()}>
                    Retry
                  </button>
                </div>
              </div>
            ) : shown.length === 0 ? (
              <EmptyState
                title={all.length === 0 ? 'No threads yet' : 'No matching threads'}
                detail={
                  all.length === 0
                    ? 'Start a conversation with Butler, an agent, or a group.'
                    : visibility !== 'All accessible' && !visibilityKnown
                      ? 'The server did not report thread ownership or sharing metadata.'
                      : 'Adjust the search or filter to see more threads.'
                }
              />
            ) : (
              <ul className="divide-y divide-line">
                {shown.map((thread) => {
                  const participants = participantsOf(thread, participantList)
                  const parent = thread.parent_thread_id
                    ? all.find((item) => item.id === thread.parent_thread_id)
                    : null
                  return (
                    <li key={thread.id}>
                      <button
                        type="button"
                        aria-current={selectedId === thread.id ? 'true' : undefined}
                        className={`block min-h-11 w-full border-l-2 px-3 py-3 text-left transition-colors ${
                          selectedId === thread.id
                            ? 'border-signal bg-signal-dim'
                            : 'border-transparent hover:bg-ink-1'
                        }`}
                        onClick={() => onSelect(thread.id)}
                      >
                        <div className="flex items-center gap-2">
                          <span className="min-w-0 flex-1 truncate text-sm text-text-1">
                            {thread.title}
                          </span>
                          <Badge className="flex-none">{visibleKind(thread)}</Badge>
                          <Badge className="flex-none">{visibilityLabel(thread)}</Badge>
                        </div>
                        {participants.length ? (
                          <div className="mc-caption mt-1 truncate">
                            {participants.map((p) => p.name).join(', ')}
                          </div>
                        ) : null}
                        <div className="mc-value mt-1 mc-text-2xs text-text-3">
                          {activityOf(thread)}
                          {thread.state ? ` · ${thread.state}` : ''}
                        </div>
                        {thread.source_channel ? (
                          <div className="mc-caption mt-0.5 truncate" data-testid="thread-channel">
                            Channel: {channelLabel(thread.source_channel)} ·{' '}
                            {thread.verified_binding === 'verified'
                              ? 'Verified binding'
                              : 'Unverified binding'}
                          </div>
                        ) : null}
                        {thread.workspace_name || parent ? (
                          <div className="mc-caption mt-0.5 truncate">
                            {thread.workspace_name
                              ? `Workspace: ${thread.workspace_name}`
                              : `Branch of ${parent?.title ?? thread.parent_thread_id}`}
                          </div>
                        ) : null}
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
            {threads.hasNextPage ? (
              <div className="p-3">
                <button
                  type="button"
                  className="mc-btn w-full justify-center"
                  onClick={() => void threads.fetchNextPage()}
                  disabled={threads.isFetchingNextPage}
                >
                  {threads.isFetchingNextPage ? 'Loading…' : `Load more (${all.length} loaded)`}
                </button>
                <p className="mc-caption mt-1 text-center">Showing a bounded loaded window.</p>
              </div>
            ) : null}
          </div>
        </>
      )}
    </section>
  )
}
