/* Full-page conversation surface. Same directory, transcript and composer as Butler. */

import { useEffect } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ArrowLeft, MessageSquareText } from 'lucide-react'
import type { ConversationThread } from '../api/conversation'
import { useCsrf } from '../api/pilot'
import { useAuth } from '../stores/auth'
import { useButler } from '../stores/butler'
import { ConversationView } from '../components/Butler/ConversationView'
import { connectionOf } from '../components/Butler/labels'
import { ThreadDirectory, type ThreadFilter } from '../components/Butler/ThreadDirectory'
import { useThreadPages } from '../components/Butler/queries'
import { Notice } from '../components/ui'

const FILTERS: ThreadFilter[] = ['All', 'Butler', 'Direct', 'Groups', 'Archived']

export function ThreadsPage() {
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const [params, setParams] = useSearchParams()
  const selectedThreadId = useButler((s) => s.selectedThreadId)
  const setActiveThread = useButler((s) => s.setActiveThread)
  const threads = useThreadPages(csrf, token)

  const threadId = params.get('thread')
  const search = params.get('q') ?? ''
  const requestedFilter = params.get('filter') as ThreadFilter | null
  const filter = requestedFilter && FILTERS.includes(requestedFilter) ? requestedFilter : 'All'
  const connection = connectionOf(token, threads.isError)

  useEffect(() => {
    if (threadId !== selectedThreadId) setActiveThread(threadId)
  }, [threadId, selectedThreadId, setActiveThread])

  const update = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next)
  }

  const all = (threads.data?.pages ?? []).flatMap((page) => page.threads ?? [])
  // A ?thread= link is intent only. Open the exact ID (the server authorizes
  // it) but never invent a conversation identity: an unlisted thread keeps a
  // title derived from its ID and an explicit explanation.
  const listed = threadId ? all.find((item) => item.id === threadId) : undefined
  const thread: ConversationThread | null = threadId
    ? (listed ?? { id: threadId, title: `Thread ${threadId}` })
    : null
  const unlisted = Boolean(threadId) && !listed && !threads.isPending && !threads.isError

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h2 className="mc-section-title">Owner threads</h2>
          <Link className="mc-link" to={threadId?"/board?thread="+encodeURIComponent(threadId):"/board"}>Discussions</Link>
          <p className={`mc-caption mt-0.5 ${thread ? 'max-md:hidden' : ''}`}>
            Search, filter and continue the conversations Butler and your agents share.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`mc-status-dot ${
              connection.state === 'connected'
                ? 'bg-green'
                : connection.state === 'sign-in'
                  ? 'bg-amber'
                  : 'bg-red'
            }`}
            aria-hidden="true"
          />
          <span className="mc-caption">{connection.label}</span>
        </div>
      </div>

      <div className="grid min-h-0 flex-1 gap-3 md:grid-cols-[320px_minmax(0,1fr)]">
        <div className={`min-w-0 min-h-0 flex-col ${thread ? 'hidden md:flex' : 'flex'}`}>
          <ThreadDirectory
            testId="thread-directory"
            search={search}
            filter={filter}
            onSearch={(value) => update({ q: value })}
            onFilter={(value) => update({ filter: value === 'All' ? null : value })}
            onSelect={(id) => update({ thread: id })}
            selectedId={threadId}
          />
        </div>

        {thread ? (
          // pb-16 clears the fixed Butler launcher pill (48px tall, 16px from
          // the viewport bottom) so it can never intercept the composer's Send.
          // The reading column is centered and capped at a 68–76 character
          // measure; the directory keeps its 280–320 px width beside it.
          <div
            data-testid="thread-conversation"
            className="mx-auto flex min-h-0 min-w-0 w-full max-w-[72ch] flex-col gap-2 pb-16"
          >
            <button
              type="button"
              className="mc-btn self-start md:hidden"
              onClick={() => update({ thread: null })}
            >
              <ArrowLeft size={13} aria-hidden="true" /> Back to threads
            </button>
            {unlisted ? (
              <Notice tone="info">
                <span className="min-w-0">
                  Thread <span className="mc-value">{threadId}</span> is not in your loaded
                  directory. It is opened by ID; the server decides whether you can read it.
                </span>
                <button
                  type="button"
                  className="mc-btn ml-2"
                  onClick={() => update({ thread: null })}
                >
                  Back to threads
                </button>
              </Notice>
            ) : null}
            <ConversationView thread={thread} prefix="thread" />
          </div>
        ) : (
          <div className="mc-panel hidden flex-col items-center justify-center gap-3 p-6 text-center md:flex">
            <MessageSquareText size={24} className="text-text-3" aria-hidden="true" />
            <p className="text-sm text-text-1">Select a thread to read its messages</p>
            <p className="mc-caption max-w-sm">
              Search, filter or start a conversation from the directory. The selected
              conversation opens here with one composer.
            </p>
          </div>
        )}
      </div>
    </div>
  )
}
