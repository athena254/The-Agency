/* Recipient-aware composer: stable IDs, IME-safe Enter, recoverable sends. */

import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useQueries, useQueryClient, type Query } from '@tanstack/react-query'
import { AlertTriangle, CornerUpLeft, Send } from 'lucide-react'
import {
  availabilityReason,
  channelLabel,
  newRequestId,
  relayChannelMessage,
  submitTurn,
  type ConversationThread,
} from '../../api/conversation'
import {
  fetchTask,
  isPilotAuthFailure,
  pilotErrorMessage,
  useCsrf,
  type OwnerTaskView,
} from '../../api/pilot'
import { PilotError, useAuth } from '../../stores/auth'
import { draftKey, useButler, type PendingSubmission } from '../../stores/butler'
import { scopeKey, useScope, useWorkspaceContext } from './queries'
import { audienceLabel, humanizedTurnError, visibilityLabel, visibleKind } from './labels'
import { StartCollaboration } from './StartCollaboration'

const SETTLED_TASK_STATES = new Set(['COMPLETED', 'FAILED', 'DENIED', 'CANCELLED', 'UNCERTAIN'])

interface Recipient {
  id: string
  name: string
}

export function Composer({
  thread,
  participants,
  agents,
  testId,
  onSent,
}: {
  thread: ConversationThread
  participants: Recipient[]
  agents: { id: string; name: string; activity: string }[]
  testId: string
  onSent: () => void
}) {
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const csrf = useCsrf()
  const queryClient = useQueryClient()
  const scope = useScope()
  const draftId = draftKey(scope.session, scope.workspace, thread.id)

  const draft = useButler((s) => s.drafts[draftId])
  const submissions = useButler((s) => s.submissions)
  const setDraft = useButler((s) => s.setDraft)
  const clearDraft = useButler((s) => s.clearDraft)
  const recordSubmission = useButler((s) => s.recordSubmission)
  const patchSubmission = useButler((s) => s.patchSubmission)
  const removeSubmission = useButler((s) => s.removeSubmission)
  const setAnnouncement = useButler((s) => s.setAnnouncement)

  const kind = visibleKind(thread)
  const privacy = visibilityLabel(thread)
  const workspaceContext = useWorkspaceContext()
  const audience = audienceLabel(thread, workspaceContext.data)
  // Verified channel-bound threads relay through the channel binding, which
  // accepts exactly {request_id, message}; recipient/reply stay pilot-only.
  const channelBound = Boolean(
    thread.shared_thread_id && thread.verified_binding === 'verified',
  )
  const options: Recipient[] =
    kind === 'Direct'
      ? participants.length
        ? participants
        : []
      : [{ id: 'butler', name: 'Butler' }, ...participants]
  const recipient = options.find((option) => option.id === draft?.recipientId) ?? options[0]
  const text = draft?.text ?? ''
  const composing = useRef(false)
  const [busy, setBusy] = useState(false)
  const [mentionDismissed, setMentionDismissed] = useState(false)
  const [mentionIndex, setMentionIndex] = useState(0)

  const match = text.match(/(^|\s)@([\w.-]*)$/)
  const mentionQuery = match?.[2] ?? null
  const mentionOptions =
    mentionQuery !== null && !mentionDismissed
      ? options.filter((option) => option.name.toLowerCase().includes(mentionQuery.toLowerCase())).slice(0, 6)
      : []
  const mentionOpen = mentionOptions.length > 0

  const pending = Object.values(submissions).filter(
    (submission) => submission.threadId === thread.id,
  )

  const settledTasks = useQueries({
    queries: pending.flatMap((submission) => {
      const taskId = submission.taskId
      if (submission.state !== 'queued' || !taskId) return []
      return [{
        queryKey: scopeKey(scope, 'pilot-task', taskId),
        queryFn: ({ signal }: { signal: AbortSignal }) => fetchTask(csrf, taskId, signal),
        enabled: Boolean(token && csrf),
        // A terminal task never changes again: stop the 2s poll immediately,
        // even if the submission has not been removed yet.
        refetchInterval: (query: Query<OwnerTaskView, Error, OwnerTaskView, readonly unknown[]>) => {
          const state = query.state.data?.state
          return state && SETTLED_TASK_STATES.has(state) ? false : 2_000
        },
        refetchIntervalInBackground: false,
      }]
    }),
    combine: (results) => results.flatMap(({ data }) =>
      data && SETTLED_TASK_STATES.has(data.state) ? [data] : [],
    ),
  })

  useEffect(() => {
    for (const task of settledTasks) {
      const submission = useButler.getState().submissions[task.request_id]
      if (task.thread_id !== thread.id || submission?.taskId !== task.task_id) continue
      removeSubmission(task.request_id)
      setAnnouncement(`Task ${task.state.toLowerCase()}.`)
      void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'messages', thread.id) })
      void queryClient.invalidateQueries({
        queryKey: scopeKey(scope, 'channel-messages', thread.shared_thread_id ?? null),
      })
      void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-tasks') })
    }
  }, [queryClient, removeSubmission, scope, setAnnouncement, settledTasks, thread.id, thread.shared_thread_id])

  const nameOf = (id: string | undefined) =>
    options.find((option) => option.id === id)?.name ?? 'recipient'

  const send = async (
    override?: Partial<Pick<PendingSubmission, 'body' | 'requestId' | 'targetAgentId' | 'replyToMessageId'>>,
  ) => {
    const body = (override?.body ?? text).trim()
    const target = override?.targetAgentId ?? recipient?.id
    if (!body || !target || !token || !csrf || busy) return
    const requestId = override?.requestId ?? newRequestId()
    const replyTo = override?.replyToMessageId ?? draft?.replyTo ?? undefined
    recordSubmission({
      requestId,
      threadId: thread.id,
      body,
      targetAgentId: target === 'butler' ? undefined : target,
      replyToMessageId: replyTo ?? undefined,
      state: 'sending',
    })
    setBusy(true)
    try {
      const result = channelBound
        ? (
            await relayChannelMessage(csrf, thread.shared_thread_id as string, {
              request_id: requestId,
              message: body,
            })
          ).request
        : await submitTurn(csrf, {
            request_id: requestId,
            thread_id: thread.id,
            message: body,
            target_agent_id: target === 'butler' ? undefined : target,
            reply_to_message_id: replyTo,
          })
      patchSubmission(requestId, {
        state: 'queued',
        taskId: result.task_id,
        serverState: result.state,
        error: undefined,
        conflict: false,
      })
      clearDraft(draftId)
      setAnnouncement(
        channelBound
          ? 'Message relayed through the verified channel binding.'
          : `Message sent to ${nameOf(target)}.`,
      )
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'messages', thread.id) })
      await queryClient.invalidateQueries({
        queryKey: scopeKey(scope, 'channel-messages', thread.shared_thread_id ?? null),
      })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-tasks') })
      // The run strip no longer polls while idle, so a run started by this
      // send must be surfaced by invalidation.
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'runs', thread.id) })
      onSent()
    } catch (err) {
      if (isPilotAuthFailure(err)) {
        setAuthNotice(pilotErrorMessage(err))
        setOwnerToken(null)
      }
      if (err instanceof PilotError && err.status === 409) {
        // Concurrent turn still being processed: nothing was admitted, so the
        // draft is deliberately NOT cleared — the panel offers Retry with the
        // same text (same request ID, exactly as the ambiguous retry does).
        const text = humanizedTurnError('conflict')
        patchSubmission(requestId, { state: 'ambiguous', conflict: true, error: text })
        setAnnouncement(text)
      } else {
        patchSubmission(requestId, {
          state: 'ambiguous',
          conflict: false,
          error: availabilityReason(err),
        })
        setAnnouncement('Submission needs checking.')
      }
    } finally {
      setBusy(false)
    }
  }

  const selectMention = (option: Recipient) => {
    const nextText = text.replace(/(^|\s)@([\w.-]*)$/, (_full, prefix: string) => `${prefix}@${option.name} `)
    setDraft(draftId, { text: nextText, recipientId: option.id, recipientName: option.name })
    setMentionDismissed(true)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || composing.current || event.keyCode === 229) return
    if (mentionOpen) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setMentionIndex((index) => (index + 1) % mentionOptions.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setMentionIndex((index) => (index - 1 + mentionOptions.length) % mentionOptions.length)
        return
      }
      if (event.key === 'Enter') {
        event.preventDefault()
        selectMention(mentionOptions[mentionIndex])
        return
      }
      if (event.key === 'Escape') {
        // Dismiss only the mention list: the Butler window listens for
        // Escape on document, so the event must not leave this handler.
        event.preventDefault()
        event.stopPropagation()
        setMentionDismissed(true)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void send()
    }
  }

  const replyTarget = draft?.replyTo
    ? agents.find((agent) => agent.id === draft.replyTo)?.name ?? nameOf(draft.replyTo)
    : null
  const actionLabel = channelBound
    ? 'Relay message'
    : replyTarget
      ? `Reply to ${replyTarget}`
      : `Send to ${recipient?.name ?? 'recipient'}`

  return (
    <div className="border-t border-line bg-ink-2 px-3 py-2" data-testid={`${testId}-panel`}>
      {pending.map((submission) => (
        <div key={submission.requestId} className="mc-panel mb-2 px-2 py-1.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="mc-label">
              {submission.state === 'sending'
                ? 'Sending'
                : submission.state === 'queued'
                  ? `Queued${submission.serverState ? ` · ${submission.serverState}` : ''}`
                  : 'Checking submission'}
            </span>
            {submission.state === 'ambiguous' ? (
              <button
                type="button"
                className="mc-link"
                onClick={() =>
                  void send({
                    requestId: submission.requestId,
                    body: submission.body,
                    targetAgentId: submission.targetAgentId,
                    replyToMessageId: submission.replyToMessageId,
                  })
                }
              >
                {submission.conflict ? 'Retry' : 'Retry exactly'}
              </button>
            ) : null}
          </div>
          {submission.error ? (
            <div className="mc-caption mt-1 flex items-start gap-1 text-amber" role="alert">
              <AlertTriangle size={12} className="mt-0.5 flex-none" aria-hidden="true" />
              <span>{submission.error}</span>
            </div>
          ) : null}
        </div>
      ))}

      {replyTarget ? (
        <div className="mc-caption mb-1 flex items-center gap-2" role="status">
          <CornerUpLeft size={12} aria-hidden="true" /> Replying to {replyTarget}
          <button
            type="button"
            className="mc-link"
            onClick={() => setDraft(draftId, { replyTo: null, replyPreview: null })}
          >
            Clear
          </button>
        </div>
      ) : null}

      {channelBound ? (
        <p className="mc-caption mb-2" role="status">
          Verified channel thread — sending relays this message to the bound channel thread.
        </p>
      ) : null}
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <label className="mc-label" htmlFor={`to-${testId}`}>
          To
        </label>
        <select
          id={`to-${testId}`}
          className="mc-select w-auto min-w-28 flex-1"
          value={recipient?.id ?? ''}
          onChange={(event) => {
            const next = options.find((option) => option.id === event.target.value)
            setDraft(draftId, { recipientId: next?.id ?? null, recipientName: next?.name ?? null })
          }}
          disabled={!options.length}
        >
          {!options.length ? <option value="">No target available</option> : null}
          {options.map((option) => (
            <option key={option.id} value={option.id}>
              {option.name}
            </option>
          ))}
        </select>
      </div>

      {/* Recipient, privacy and destination are restated next to the textarea:
          a send must never be a surprise about who receives it or where. */}
      <p className="mc-caption mb-2 flex flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="composer-destination">
        <span>
          To <span className="font-medium text-text-1">{recipient?.name ?? 'no recipient'}</span>
        </span>
        <span aria-hidden="true">·</span>
        <span>
          {privacy === 'Unknown' ? 'Privacy not reported' : `${privacy} thread`}
        </span>
        {channelBound ? (
          <>
            <span aria-hidden="true">·</span>
            <span className="text-amber">
              Relays to the verified {channelLabel(thread.source_channel)} binding · audience: {audience}
            </span>
          </>
        ) : null}
      </p>

      <div className="relative">
        <label className="sr-only" htmlFor={`message-${testId}`}>
          Message
        </label>
        <textarea
          id={`message-${testId}`}
          data-testid={testId}
          className="mc-textarea min-h-16 w-full pr-2"
          rows={2}
          value={text}
          placeholder={
            channelBound
              ? 'Message via verified channel…'
              : recipient
                ? `Message ${recipient.name}…`
                : 'Set a recipient first'
          }
          aria-autocomplete="list"
          aria-controls={mentionOpen ? `mentions-${testId}` : undefined}
          aria-activedescendant={
            mentionOpen ? `mentions-${testId}-${mentionIndex}` : undefined
          }
          onChange={(event) => {
            setDraft(draftId, { text: event.target.value })
            setMentionDismissed(false)
            setMentionIndex(0)
          }}
          onCompositionStart={() => {
            composing.current = true
          }}
          onCompositionEnd={() => {
            composing.current = false
          }}
          onKeyDown={onKeyDown}
        />
        {mentionOpen ? (
          <ul
            id={`mentions-${testId}`}
            role="listbox"
            aria-label="Mention a recipient"
            className="mc-panel-raised absolute bottom-full left-0 z-20 mb-1 max-h-40 w-full overflow-y-auto"
          >
            {mentionOptions.map((option, index) => (
              <li
                key={option.id}
                id={`mentions-${testId}-${index}`}
                role="option"
                aria-selected={index === mentionIndex}
                className={`cursor-pointer px-2 py-1 text-xs ${index === mentionIndex ? 'bg-signal-dim text-text-1' : 'text-text-2'}`}
                onMouseDown={(event) => {
                  event.preventDefault()
                  selectMention(option)
                }}
              >
                {option.name}
              </li>
            ))}
          </ul>
        ) : null}
      </div>

      <div className="mt-2 flex items-center gap-2">
        <span className="mc-caption flex-1">Enter to send · Shift+Enter for a new line</span>
        <button
          type="button"
          data-testid="butler-send"
          className="mc-btn mc-btn-primary flex-none"
          onClick={() => void send()}
          disabled={!bodyReady(text, recipient?.id, token, csrf, busy)}
          aria-busy={busy}
        >
          <Send size={13} aria-hidden="true" /> {actionLabel}
        </button>
      </div>

      {kind === 'Group' && participants.length >= 2 ? (
        <StartCollaboration threadId={thread.id} participants={participants} />
      ) : null}

      {!token ? (
        <p className="mc-caption mt-2" role="status">
          Sign in to send messages.
        </p>
      ) : null}
      {kind === 'Direct' && !options.length ? (
        <p className="mc-caption mt-2" role="status">
          The direct target is not present in this thread&apos;s metadata.
        </p>
      ) : null}
    </div>
  )
}

function bodyReady(
  text: string,
  recipientId: string | undefined,
  token: string | null,
  csrf: string | null,
  busy: boolean,
): boolean {
  return Boolean(text.trim() && recipientId && token && csrf && !busy)
}
