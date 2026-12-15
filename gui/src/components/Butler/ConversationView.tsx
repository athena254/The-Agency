/* Shared transcript + composer surface used by the popout and Threads page. */

import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import {
  availabilityReason,
  isUnavailable,
  type ConversationMessage,
  type ConversationThread,
} from '../../api/conversation'
import { useCsrf } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { draftKey, useButler } from '../../stores/butler'
import { useAgentDirectory, useMessagePages, useScope } from './queries'
import { participantsOf, visibleKind } from './labels'
import { Transcript } from './Transcript'
import { Composer } from './Composer'
import { ThreadVisibility } from './ThreadVisibility'
import { Badge } from '../ui'

export function ConversationView({
  thread,
  prefix,
  compact = false,
}: {
  thread: ConversationThread
  prefix: 'butler' | 'thread'
  compact?: boolean
}) {
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const scope = useScope()
  const setDraft = useButler((s) => s.setDraft)
  const submissions = useButler((s) => s.submissions)
  const [ownSendToken, setOwnSendToken] = useState(0)
  const anchor = useRef<{ height: number; top: number } | null>(null)
  const hasPending = Object.values(submissions).some((s) => s.threadId === thread.id)
  const messagesQuery = useMessagePages(csrf, token, thread.id, hasPending)
  const agentsQuery = useAgentDirectory(csrf, token)

  const agents = agentsQuery.data?.agents ?? []
  const participants = participantsOf(thread, agents)
  const rows = (messagesQuery.data?.pages ?? []).flatMap((page) => page.messages ?? [])
  const nextCursor = messagesQuery.data?.pages.at(-1)?.next_cursor ?? null

  const scroller = useCallback(
    () =>
      document.querySelector(
        `[data-testid="${prefix}-transcript"] [role="log"]`,
      ) as HTMLElement | null,
    [prefix],
  )

  const loadOlder = async () => {
    const element = scroller()
    anchor.current = element ? { height: element.scrollHeight, top: element.scrollTop } : null
    await messagesQuery.fetchNextPage()
  }

  useEffect(() => {
    if (!anchor.current) return
    const element = scroller()
    if (element) element.scrollTop = anchor.current.top + (element.scrollHeight - anchor.current.height)
    anchor.current = null
  }, [rows.length, scroller])

  const onReply = (message: ConversationMessage) => {
    const sender = agents.find(
      (agent) => agent.id === message.author_id && agent.canMessage,
    )
    setDraft(draftKey(scope.session, scope.workspace, thread.id), {
      replyTo: message.id,
      replyPreview: message.content,
      recipientId: sender?.id ?? undefined,
      recipientName: sender?.name ?? undefined,
    })
  }

  return (
    <section
      className={`flex min-h-0 flex-1 flex-col ${compact ? '' : 'mc-panel'}`}
      aria-label={`Conversation ${thread.title}`}
    >
      <div className="flex flex-wrap items-baseline gap-2 border-b border-line px-3 py-2">
        <h2 className="mc-card-title min-w-0 flex-1 truncate">{thread.title}</h2>
        <Badge>{visibleKind(thread)}</Badge>
        {participants.length ? (
          <span className="mc-caption truncate">{participants.map((p) => p.name).join(', ')}</span>
        ) : null}
      </div>

      <ThreadVisibility thread={thread} />

      {!token ? (
        <div className="p-4" role="status">
          <p className="text-sm text-text-1">Sign in to open this thread</p>
          <p className="mc-caption mt-1">Messages are owner-scoped and are not shown while signed out.</p>
        </div>
      ) : messagesQuery.error ? (
        <div className="m-3" role="alert">
          <div className="mc-notice mc-notice-warning">
            <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium">Messages unavailable</div>
              <div className="mt-0.5 text-xs opacity-90">
                {isUnavailable(messagesQuery.error)
                  ? 'This server does not expose thread messages.'
                  : availabilityReason(messagesQuery.error)}
              </div>
            </div>
            <button type="button" className="mc-btn flex-none" onClick={() => void messagesQuery.refetch()}>
              Retry
            </button>
          </div>
        </div>
      ) : (
        <>
          {messagesQuery.isPending ? (
            <div role="status" className="px-3 py-8 text-center text-sm text-text-3">
              Loading messages…
            </div>
          ) : (
            <>
              <Transcript
                key={`${prefix}-${thread.id}`}
                messages={rows}
                agents={agents}
                participants={participants}
                threadId={thread.id}
                nextCursor={nextCursor}
                loadingOlder={messagesQuery.isFetchingNextPage}
                onLoadOlder={() => void loadOlder()}
                onReply={onReply}
                ownSendToken={ownSendToken}
                testId={`${prefix}-transcript`}
              />
              <Composer
                thread={thread}
                participants={participants}
                agents={agents}
                testId={`${prefix}-composer`}
                onSent={() => setOwnSendToken((value) => value + 1)}
              />
            </>
          )}
        </>
      )}
    </section>
  )
}
