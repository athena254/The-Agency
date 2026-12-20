/* Recipient-aware composer: one input path, IME-safe Enter, recoverable sends, typed calculation. */

import { useRef, useState, type KeyboardEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Calculator, CornerUpLeft, MessageSquare, Send } from 'lucide-react'
import {
  availabilityReason,
  channelLabel,
  newRequestId,
  relayChannelMessage,
  submitTurn,
  type ConversationThread,
} from '../../api/conversation'
import {
  fetchCapabilities,
  isPilotAuthFailure,
  pilotErrorMessage,
  submitCalculatorTask,
  useCsrf,
  type OwnerTaskView,
  type PilotCapabilitiesView,
} from '../../api/pilot'
import { PilotError, useAuth } from '../../stores/auth'
import { draftKey, useButler, type PendingSubmission } from '../../stores/butler'
import { scopeKey, useScope, useWorkspaceContext } from './queries'
import { audienceLabel, humanizedTurnError, visibilityLabel, visibleKind } from './labels'
import { StartCollaboration } from './StartCollaboration'
import { validateCalculatorExpression } from '../../lib/calculator'
import { TaskReceipt } from '../workspace/TaskReceipt'

interface Recipient {
  id: string
  name: string
}

interface ReceiptSeed {
  requestId: string
  taskId: string
  threadId: string
  kind: 'turn' | 'calculation'
  recipientId?: string
  recipientName?: string
}

/** Pilot parity: a not-ready server disables submission with the reason. */
function readinessProblem(caps: PilotCapabilitiesView | undefined): string | null {
  if (!caps) return null
  if (!caps.enabled) return 'The pilot is not enabled on this server.'
  if (!caps.ready) return 'The pilot reports that it is not ready; task submission is disabled.'
  if (!caps.provider_ready) return 'The provider is not ready; task submission is disabled.'
  if (caps.uncertainty_blocked) {
    return 'An unresolved uncertain execution blocks new tasks; reconcile it before sending.'
  }
  return null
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
  // Synchronous send lock: two Enter events in one render cannot both pass.
  const inFlight = useRef(false)
  const [busy, setBusy] = useState(false)
  const [mentionDismissed, setMentionDismissed] = useState(false)
  const [mentionIndex, setMentionIndex] = useState(0)
  const [mode, setMode] = useState<'message' | 'calculation'>('message')
  const [expression, setExpression] = useState('')
  const [calcError, setCalcError] = useState<string | null>(null)
  const pendingCalculation = useRef<{
    threadId: string
    expression: string
    requestId: string
  } | null>(null)
  // Recover an admitted task whose receipt unmounted with a previous visit:
  // the submission store is the only durable memory, so the newest task for
  // this thread becomes the receipt again and polling resumes. The composer is
  // keyed by thread (ConversationView), so this initializer is per thread.
  const [receipt, setReceipt] = useState<ReceiptSeed | null>(() => {
    const queued = Object.values(useButler.getState().submissions).find(
      (submission) => submission.threadId === thread.id && submission.taskId,
    )
    if (!queued?.taskId) return null
    const calculation = queued.kind === 'calculation'
    const recipientId = calculation ? 'butler' : (queued.targetAgentId ?? 'butler')
    return {
      requestId: queued.requestId,
      taskId: queued.taskId,
      threadId: thread.id,
      kind: calculation ? 'calculation' : 'turn',
      recipientId,
      recipientName: calculation ? 'Butler' : recipientId,
    }
  })

  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  const blockedReason = readinessProblem(capabilities.data)

  const match = text.match(/(^|\s)@([\w.-]*)$/)
  const mentionQuery = mode === 'message' ? (match?.[2] ?? null) : null
  const mentionOptions =
    mentionQuery !== null && !mentionDismissed
      ? options.filter((option) => option.name.toLowerCase().includes(mentionQuery.toLowerCase())).slice(0, 6)
      : []
  const mentionOpen = mentionOptions.length > 0

  const pending = Object.values(submissions).filter(
    (submission) => submission.threadId === thread.id,
  )

  const nameOf = (id: string | undefined) =>
    options.find((option) => option.id === id)?.name ?? 'recipient'

  const invalidateThreadReads = async () => {
    await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'messages', thread.id) })
    await queryClient.invalidateQueries({
      queryKey: scopeKey(scope, 'channel-messages', thread.shared_thread_id ?? null),
    })
    await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-tasks') })
    // The run strip no longer polls while idle, so a run started by this
    // send must be surfaced by invalidation.
    await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'runs', thread.id) })
  }

  const handleSendError = (err: unknown, requestId: string) => {
    if (isPilotAuthFailure(err)) {
      setAuthNotice(pilotErrorMessage(err))
      setOwnerToken(null)
    }
    if (err instanceof PilotError && err.status === 409) {
      // Concurrent turn still being processed: nothing was admitted, so the
      // draft is deliberately NOT cleared — the panel offers Retry with the
      // same text (same request ID, exactly as the ambiguous retry does).
      const message = humanizedTurnError('conflict')
      patchSubmission(requestId, { state: 'ambiguous', conflict: true, error: message })
      setAnnouncement(message)
    } else {
      patchSubmission(requestId, {
        state: 'ambiguous',
        conflict: false,
        error: availabilityReason(err),
      })
      setAnnouncement('Submission needs checking.')
    }
  }

  const send = async (
    override?: Partial<Pick<PendingSubmission, 'body' | 'requestId' | 'targetAgentId' | 'replyToMessageId'>>,
  ) => {
    const body = (override?.body ?? text).trim()
    const target = override?.targetAgentId ?? recipient?.id
    if (!body || !target || !token || !csrf) return
    if (inFlight.current || blockedReason) return
    const requestId = override?.requestId ?? newRequestId()
    const replyTo = override?.replyToMessageId ?? draft?.replyTo ?? undefined
    recordSubmission({
      requestId,
      threadId: thread.id,
      body,
      kind: 'turn',
      targetAgentId: target === 'butler' ? undefined : target,
      replyToMessageId: replyTo ?? undefined,
      state: 'sending',
    })
    inFlight.current = true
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
      setReceipt({
        requestId,
        taskId: result.task_id,
        threadId: thread.id,
        kind: 'turn',
        recipientId: target,
        recipientName: nameOf(target),
      })
      clearDraft(draftId)
      setAnnouncement(
        channelBound
          ? 'Message relayed through the verified channel binding.'
          : `Message sent to ${nameOf(target)}.`,
      )
      await invalidateThreadReads()
      onSent()
    } catch (err) {
      handleSendError(err, requestId)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  const sendCalculation = async (override?: { requestId?: string; expression?: string }) => {
    const raw = (override?.expression ?? expression).trim()
    if (!raw || !token || !csrf || inFlight.current) return
    if (blockedReason) {
      setCalcError(blockedReason)
      return
    }
    const check = validateCalculatorExpression(raw)
    if (!check.ok) {
      setCalcError(check.reason)
      return
    }
    const requestId =
      override?.requestId ??
      (pendingCalculation.current?.threadId === thread.id &&
      pendingCalculation.current.expression === raw
        ? pendingCalculation.current.requestId
        : newRequestId())
    pendingCalculation.current = { threadId: thread.id, expression: raw, requestId }
    recordSubmission({
      requestId,
      threadId: thread.id,
      body: raw,
      kind: 'calculation',
      expression: raw,
      state: 'sending',
    })
    inFlight.current = true
    setBusy(true)
    setCalcError(null)
    try {
      const result = await submitCalculatorTask(csrf, {
        request_id: requestId,
        thread_id: thread.id,
        expression: raw,
      })
      patchSubmission(requestId, {
        state: 'queued',
        taskId: result.task_id,
        serverState: result.state,
        error: undefined,
        conflict: false,
      })
      pendingCalculation.current = null
      setReceipt({
        requestId,
        taskId: result.task_id,
        threadId: thread.id,
        kind: 'calculation',
        recipientId: 'butler',
        recipientName: 'Butler',
      })
      setAnnouncement(`Calculation task admitted with state ${result.state}.`)
      if (expression.trim() === raw) setExpression('')
      await invalidateThreadReads()
      onSent()
    } catch (err) {
      handleSendError(err, requestId)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  const retry = (submission: PendingSubmission) => {
    if (submission.kind === 'calculation') {
      void sendCalculation({
        requestId: submission.requestId,
        expression: submission.expression ?? submission.body,
      })
      return
    }
    void send({
      requestId: submission.requestId,
      body: submission.body,
      targetAgentId: submission.targetAgentId,
      replyToMessageId: submission.replyToMessageId,
    })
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

  const onExpressionKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || composing.current || event.keyCode === 229) return
    if (event.key === 'Enter') {
      event.preventDefault()
      void sendCalculation()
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

  const onReceiptSettled = (task: OwnerTaskView) => {
    // Idempotent: a refresh re-reports the same terminal task.
    const submission = useButler.getState().submissions[task.request_id]
    if (!submission) return
    removeSubmission(task.request_id)
    setAnnouncement(`Task ${task.state.toLowerCase()}.`)
    void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'messages', thread.id) })
    void queryClient.invalidateQueries({
      queryKey: scopeKey(scope, 'channel-messages', thread.shared_thread_id ?? null),
    })
    void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-tasks') })
  }

  return (
    <div className="border-t border-line bg-ink-2 px-3 py-2" data-testid={`${testId}-panel`}>
      {pending
        .filter((submission) => !(submission.taskId && receipt?.requestId === submission.requestId))
        .map((submission) => (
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
                <button type="button" className="mc-link" onClick={() => retry(submission)}>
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

      {receipt ? (
        <TaskReceipt
          key={receipt.taskId}
          csrf={csrf}
          taskId={receipt.taskId}
          requestId={receipt.requestId}
          threadId={thread.id}
          threadTitle={thread.title}
          recipient={
            receipt.recipientId
              ? { id: receipt.recipientId, name: receipt.recipientName ?? receipt.recipientId }
              : null
          }
          onAuthFailure={(message) => {
            setAuthNotice(message)
            setOwnerToken(null)
          }}
          onSettled={onReceiptSettled}
        />
      ) : null}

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
        <div className="flex items-center gap-1" role="group" aria-label="Composer mode">
          <button
            type="button"
            className={`mc-btn ${mode === 'message' ? 'mc-btn-primary' : ''}`}
            aria-pressed={mode === 'message'}
            data-testid="composer-mode-message"
            onClick={() => setMode('message')}
          >
            <MessageSquare size={12} aria-hidden="true" /> Message
          </button>
          <button
            type="button"
            className={`mc-btn ${mode === 'calculation' ? 'mc-btn-primary' : ''}`}
            aria-pressed={mode === 'calculation'}
            data-testid="composer-mode-calculation"
            onClick={() => setMode('calculation')}
          >
            <Calculator size={12} aria-hidden="true" /> Calculation
          </button>
        </div>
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
          disabled={!options.length || mode === 'calculation'}
        >
          {!options.length ? <option value="">No target available</option> : null}
          {options.map((option) => (
            <option key={option.id} value={option.id}>
              {option.name}
            </option>
          ))}
        </select>
      </div>

      {/* Recipient, privacy and destination are restated next to the input:
          a send must never be a surprise about who receives it or where. */}
      <p className="mc-caption mb-2 flex flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="composer-destination">
        <span>
          To <span className="font-medium text-text-1">{mode === 'calculation' ? 'Butler' : (recipient?.name ?? 'no recipient')}</span>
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

      {blockedReason ? (
        <p className="mc-caption mb-2 text-amber" role="status" data-testid="composer-blocked">
          {blockedReason}
        </p>
      ) : null}

      <div className="relative">
        {mode === 'message' ? (
          <>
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
          </>
        ) : (
          <>
            <label className="sr-only" htmlFor={`expression-${testId}`}>
              Integer calculation expression
            </label>
            <input
              id={`expression-${testId}`}
              data-testid={`${testId}-expression`}
              className="mc-input w-full"
              value={expression}
              maxLength={120}
              autoComplete="off"
              spellCheck={false}
              autoCapitalize="none"
              placeholder="e.g. (2 + 3) * 4"
              aria-describedby={`expression-hint-${testId}`}
              aria-invalid={calcError ? true : undefined}
              onChange={(event) => {
                setExpression(event.target.value)
                setCalcError(null)
              }}
              onCompositionStart={() => {
                composing.current = true
              }}
              onCompositionEnd={() => {
                composing.current = false
              }}
              onKeyDown={onExpressionKeyDown}
            />
            <p id={`expression-hint-${testId}`} className="mc-caption mt-1">
              Bounded integer arithmetic only: digits, spaces or tabs, +, -, *, and parentheses.
              At most 120 characters, 64 tokens, 12 nesting levels and magnitude 10^15. The
              server validates the expression and checks the answer; this form never evaluates it.
            </p>
            {calcError ? (
              <p className="mc-caption mt-1 text-amber" role="alert" data-testid="calculation-error">
                {calcError}
              </p>
            ) : null}
          </>
        )}
      </div>

      <div className="mt-2 flex items-center gap-2">
        <span className="mc-caption flex-1">
          {mode === 'message' ? 'Enter to send · Shift+Enter for a new line' : 'Enter to submit · the server checks the answer'}
        </span>
        {mode === 'message' ? (
          <button
            type="button"
            data-testid="butler-send"
            className="mc-btn mc-btn-primary flex-none"
            onClick={() => void send()}
            disabled={!bodyReady(text, recipient?.id, token, csrf, busy) || Boolean(blockedReason)}
            aria-busy={busy}
          >
            <Send size={13} aria-hidden="true" /> {actionLabel}
          </button>
        ) : (
          <button
            type="button"
            data-testid="butler-send"
            className="mc-btn mc-btn-primary flex-none"
            onClick={() => void sendCalculation()}
            disabled={!expression.trim() || !token || !csrf || busy || Boolean(blockedReason)}
            aria-busy={busy}
          >
            <Calculator size={13} aria-hidden="true" /> Submit calculation
          </button>
        )}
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
