/* Shared transcript + composer surface used by the popout and Threads page. */

import { useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import {
  availabilityReason,
  isChannelBound,
  isUnavailable,
  isVerifiedChannelThread,
  type ConversationMessage,
  type ConversationThread,
} from '../../api/conversation'
import { useCsrf } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { draftKey, useButler } from '../../stores/butler'
import {
  useAgentDirectory,
  useChannelDirectory,
  useChannelMessages,
  useMessagePages,
  useScope,
} from './queries'
import { participantsOf, visibleKind } from './labels'
import { Transcript } from './Transcript'
import { Composer } from './Composer'
import { ThreadVisibility } from './ThreadVisibility'
import { ThreadActionsMenu } from './ThreadActionsMenu'
import { Badge } from '../ui'
import { ChannelNotice } from './ChannelNotice'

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
  const hasPending = Object.values(submissions).some((s) => s.threadId === thread.id)
  const messagesQuery = useMessagePages(csrf, token, thread.id, hasPending)
  const agentsQuery = useAgentDirectory(csrf, token)
  // Hosts rebuild the selected thread from pilot pages only, which drops
  // channel binding fields; enrich from the shared verified directory.
  const channelDirectory = useChannelDirectory(csrf, token)
  const channelRow = (channelDirectory.data?.threads ?? []).find(
    (row) => row.thread_id === thread.id,
  )
  const effectiveThread: ConversationThread = channelRow
    ? {
        ...thread,
        title: thread.title.startsWith('Conversation ') ? channelRow.title : thread.title,
        shared_thread_id: channelRow.shared_thread_id,
        verified_binding: channelRow.verified_binding,
        source_channel: thread.source_channel ?? channelRow.source_channel,
        channels: channelRow.channels,
        visibility: thread.visibility ?? channelRow.visibility ?? null,
        participant_names: thread.participant_names ?? channelRow.participant_names ?? [],
        workspace_id: thread.workspace_id ?? channelRow.workspace_id ?? null,
      }
    : thread
  const channelBound = isChannelBound(effectiveThread)
  const channelVerified = isVerifiedChannelThread(effectiveThread)
  const channelMessagesQuery = useChannelMessages(
    csrf,
    token,
    channelVerified ? effectiveThread : null,
    hasPending,
  )

  const agents = agentsQuery.data?.agents ?? []
  const participants = participantsOf(effectiveThread, agents)
  // Pages arrive newest-first; render oldest page first so the transcript is
  // chronological and older pages prepend above the newest window.
  const pages = messagesQuery.data?.pages ?? []
  const rows = [...pages].reverse().flatMap((page) => page.messages ?? [])
  const olderCursor = pages.at(-1)?.older_cursor ?? null

  const loadOlder = () => {
    if (!messagesQuery.isFetchingNextPage) void messagesQuery.fetchNextPage()
  }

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
        <h2 className="mc-card-title min-w-0 flex-1 truncate">{effectiveThread.title}</h2>
        <Badge>{visibleKind(effectiveThread)}</Badge>
        {participants.length ? (
          <span className="mc-caption truncate">{participants.map((p) => p.name).join(', ')}</span>
        ) : null}
        <ThreadActionsMenu thread={effectiveThread} />
      </div>

      <ThreadVisibility thread={effectiveThread} />

      {channelBound ? (
        <div className="px-3 pt-2">
          <ChannelNotice
            // The conversation keeps its own origin line; full channel state
            // lives in the thread directory diagnostics and Settings.
            channels={[]}
            reason={channelVerified ? null : 'revoked_or_unverified_channel_binding'}
            thread={effectiveThread}
          />
        </div>
      ) : null}

      {!token ? (
        <div className="p-4" role="status">
          <p className="text-sm text-text-1">Sign in to open this thread</p>
          <p className="mc-caption mt-1">Messages are owner-scoped and are not shown while signed out.</p>
        </div>
      ) : channelBound && !channelVerified ? (
        <div className="m-3" role="status" data-testid="channel-no-transcript">
          <div className="mc-notice mc-notice-warning">
            <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium">No transcript for this channel thread</div>
              <div className="mt-0.5 text-xs opacity-90">
                This thread&apos;s channel binding is revoked or unverified, so its messages are
                not shown and it cannot be sent to.
              </div>
            </div>
          </div>
        </div>
      ) : channelVerified && channelMessagesQuery.error && isUnavailable(channelMessagesQuery.error) ? (
        <div className="m-3" role="status" data-testid="channel-no-transcript">
          <div className="mc-notice mc-notice-warning">
            <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-medium">No transcript for this channel thread</div>
              <div className="mt-0.5 text-xs opacity-90">
                The verified channel binding is no longer live on the server, so its messages are
                not shown.
              </div>
            </div>
            <button type="button" className="mc-btn flex-none" onClick={() => void channelMessagesQuery.refetch()}>
              Retry
            </button>
          </div>
        </div>
      ) : channelVerified ? (
        channelMessagesQuery.isPending ? (
          <div role="status" className="px-3 py-8 text-center text-sm text-text-3">
            Loading channel messages…
          </div>
        ) : channelMessagesQuery.error ? (
          <div className="m-3" role="alert">
            <div className="mc-notice mc-notice-warning">
              <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="text-xs font-medium">Channel messages unavailable</div>
                <div className="mt-0.5 text-xs opacity-90">{availabilityReason(channelMessagesQuery.error)}</div>
              </div>
              <button type="button" className="mc-btn flex-none" onClick={() => void channelMessagesQuery.refetch()}>
                Retry
              </button>
            </div>
          </div>
        ) : (
          <>
            <Transcript
              key={`${prefix}-${effectiveThread.id}-channel`}
              messages={channelMessagesQuery.data?.messages ?? []}
              agents={agents}
              participants={participants}
              threadId={effectiveThread.id}
              hasOlder={false}
              loadingOlder={false}
              onLoadOlder={() => undefined}
              onReply={onReply}
              ownSendToken={ownSendToken}
              testId={`${prefix}-transcript`}
            />
            <Composer
              key={`${prefix}-${effectiveThread.id}-channel`}
              thread={effectiveThread}
              participants={participants}
              agents={agents}
              testId={`${prefix}-composer`}
              onSent={() => setOwnSendToken((value) => value + 1)}
            />
          </>
        )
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
                hasOlder={Boolean(olderCursor)}
                loadingOlder={messagesQuery.isFetchingNextPage}
                onLoadOlder={loadOlder}
                onReply={onReply}
                ownSendToken={ownSendToken}
                testId={`${prefix}-transcript`}
              />
              <Composer
                key={`${prefix}-${thread.id}`}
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
