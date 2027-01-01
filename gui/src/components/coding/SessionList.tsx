/*
  Coding session list (R08, left column).

  The only authorized list the coding workspace can read today is the owner's
  thread list: a coding request is admitted into a thread (thread_id is part of
  the coding request), so threads are the session containers this page can
  name. There is no coding-session list endpoint yet; this list never claims a
  run exists that the server has not reported.

  Every state is explicit: loading, unavailable with retry, successful empty,
  filtered empty and loaded. The count is the loaded window, never a total,
  and the client fetch time is labelled separately from source timestamps.
*/

import { useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { MessageSquareText, RefreshCw, Search } from 'lucide-react'
import type { ThreadView } from '../../api/pilot'
import { formatClock, formatWhen } from '../../lib/coding'
import { StateBadge } from '../ui'

export function SessionList({
  threads,
  loading,
  error,
  updatedAt,
  refreshing,
  selectedId,
  onSelect,
  onRefresh,
}: {
  threads: ThreadView[]
  loading: boolean
  error: string | null
  updatedAt: number | null
  refreshing: boolean
  selectedId: string | null
  onSelect: (id: string) => void
  onRefresh: () => void
}) {
  const [filter, setFilter] = useState('')
  const titleId = useId()
  const query = filter.trim().toLowerCase()
  const shown = query
    ? threads.filter(
        (thread) =>
          thread.title.toLowerCase().includes(query) || thread.id.toLowerCase().includes(query),
      )
    : threads

  return (
    <section
      aria-labelledby={titleId}
      data-testid="coding-sessions"
      className="mc-panel flex min-h-0 flex-col overflow-hidden"
    >
      <div className="flex items-center gap-2 border-b border-line px-3 py-2">
        <h3 id={titleId} className="mc-card-title mr-auto">
          Sessions
        </h3>
        <button
          type="button"
          className="mc-icon-btn"
          aria-label="Refresh coding sessions"
          onClick={onRefresh}
          disabled={refreshing}
        >
          <RefreshCw size={13} className={refreshing ? 'animate-spin' : ''} aria-hidden="true" />
        </button>
      </div>

      <div className="border-b border-line px-3 py-2">
        <p className="mc-caption">
          Owner threads · this workspace · {threads.length} loaded · loaded at{' '}
          {formatClock(updatedAt)}
        </p>
        <label htmlFor="coding-session-filter" className="sr-only">
          Filter sessions
        </label>
        <div className="relative mt-2">
          <Search
            size={13}
            aria-hidden="true"
            className="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 text-text-3"
          />
          <input
            id="coding-session-filter"
            className="mc-input pl-7"
            placeholder="Filter by title or ID"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            autoComplete="off"
          />
        </div>
      </div>

      <div role="group" aria-label="Session results" tabIndex={0} className="min-h-0 flex-1 overflow-y-auto p-2">
        {loading ? (
          <p role="status" className="mc-caption px-2 py-6 text-center">
            Loading sessions…
          </p>
        ) : error && threads.length === 0 ? (
          <div role="alert" className="px-2 py-4 text-xs text-text-2">
            <p className="font-medium text-text-1">Sessions unavailable</p>
            <p className="mt-1 break-words">{error}</p>
            <button type="button" className="mc-btn mt-2" onClick={onRefresh}>
              Retry
            </button>
          </div>
        ) : threads.length === 0 ? (
          <div className="px-2 py-6 text-center">
            <MessageSquareText size={20} aria-hidden="true" className="mx-auto text-text-3" />
            <p className="mt-2 text-xs text-text-2">No threads yet</p>
            <p className="mt-1 text-xs text-text-3">
              A coding request needs a thread. Create one in Threads first.
            </p>
            <Link to="/threads" className="mc-btn mt-3">
              Open Threads
            </Link>
          </div>
        ) : shown.length === 0 ? (
          <p role="status" className="mc-caption px-2 py-6 text-center">
            No session matches “{filter.trim()}”.
          </p>
        ) : (
          <ul className="space-y-1">
            {shown.map((thread) => {
              const selected = thread.id === selectedId
              return (
                <li key={thread.id}>
                  <button
                    type="button"
                    data-testid="coding-session"
                    data-thread-id={thread.id}
                    aria-current={selected ? 'true' : undefined}
                    className={`mc-nav-item w-full items-start text-left ${selected ? 'active' : ''}`}
                    onClick={() => onSelect(thread.id)}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block break-words text-xs text-text-1">
                        {thread.title}
                      </span>
                      <span className="mt-1 flex flex-wrap items-center gap-2">
                        <StateBadge state={thread.state} />
                        <span className="mc-caption">
                          updated {formatWhen(thread.updated_at)}
                        </span>
                      </span>
                    </span>
                  </button>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      {error && threads.length > 0 ? (
        <p role="status" className="border-t border-line px-3 py-2 text-xs text-amber">
          Could not refresh sessions: {error}. Showing the last authorized list.
        </p>
      ) : null}

      <div className="border-t border-line px-3 py-2">
        <Link to="/threads" className="mc-link text-xs">
          Open Threads
        </Link>
      </div>
    </section>
  )
}
