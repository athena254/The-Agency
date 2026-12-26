/* Chronological, inert transcript shared by the compact window and Threads page. */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQueries, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { AlertTriangle, ArrowDown, CornerUpLeft } from 'lucide-react'
import {
  availabilityReason,
  type AgentCandidate,
  type ConversationMessage,
} from '../../api/conversation'
import { fetchTask, fetchVerification, useCsrf, type VerificationView } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { formatDateTime } from '../../lib/format'
import { Badge, EmptyState, Notice } from '../ui'
import { RunDetailPanel } from '../RunDetailPanel'
import {
  authorOf,
  calculatorReceiptFor,
  executorLabel,
  handoffLabel,
  turnFailureText,
} from './labels'
import { CalculationCard } from './CalculationCard'
import { activeRun, cancelRun, scopeKey, useRuns, useScope } from './queries'

/**
 * A turn's task outcome may ride on the message row (additive wire fields)
 * or, today, only on the task view fetched by `task_id`. Both are read
 * defensively; a structural extension keeps the caller's type unchanged.
 */
interface TurnMessage extends ConversationMessage {
  task_state?: string | null
  state?: string | null
  response?: string | null
  error_code?: string | null
}

/** One small identity mark per author; the accessible name is the label text. */
const MARK_TONES: Record<string, string> = {
  owner: 'border-signal/40 bg-signal-dim text-signal-strong',
  butler: 'border-purple/40 bg-purple/10 text-purple',
  agent: 'border-green/40 bg-green/10 text-green',
  system: 'border-line bg-ink-2 text-text-3',
}

function inlineTaskState(message: ConversationMessage): string | null {
  const turn = message as TurnMessage
  return turn.task_state ?? turn.state ?? null
}

function RunStrip({
  threadId,
  poll,
  agents,
  participants,
}: {
  threadId: string
  poll: boolean
  agents: AgentCandidate[]
  participants: { id: string; name: string }[]
}) {
  const csrf = useCsrf()
  const token = useAuth((s) => s.ownerToken)
  const scope = useScope()
  const queryClient = useQueryClient()
  const runs = useRuns(csrf, token, threadId, poll)
  const [acknowledged, setAcknowledged] = useState<string | null>(null)
  const [stopError, setStopError] = useState<string | null>(null)
  const [showRun, setShowRun] = useState(false)
  const run = runs.data?.runs.find(activeRun) ?? runs.data?.runs.at(-1) ?? null
  const stop = useMutation({
    mutationFn: () => cancelRun(csrf, threadId, run!.id, crypto.randomUUID()),
    onSuccess: async () => {
      setAcknowledged(run!.id)
      setStopError(null)
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'runs', threadId) })
    },
    onError: (error) => setStopError(availabilityReason(error)),
  })
  if (!run) return null
  const state = String(run.state ?? 'unknown').toLowerCase()
  const stopRequested = acknowledged === run.id || run.stop_requested === true
  const working = activeRun(run) && !stopRequested
  // Who the server says is working now, never the requested recipient.
  const currentAgent = run.current_agent_id
    ? (agents.find((agent) => agent.id === run.current_agent_id)?.name ??
      participants.find((p) => p.id === run.current_agent_id)?.name ??
      run.current_agent_id)
    : null
  return (
    <div className="mx-3 mt-2 rounded-control border border-line bg-ink-1 px-2 py-1.5" data-testid="run-strip">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="mc-meta">Run {run.id}</span>
        <span className="mc-caption">{state}</span>
        {working ? <Badge tone="amber">Working</Badge> : null}
        {stopRequested ? <Badge tone="muted">Stopping</Badge> : null}
        {working && currentAgent ? <span className="mc-caption">by {currentAgent}</span> : null}
        {typeof run.completed_turns === 'number' ? (
          <span className="mc-caption">turns {run.completed_turns}</span>
        ) : null}
        <button
          type="button"
          className="mc-link mc-text-xs"
          onClick={() => setShowRun(true)}
          title="Open run detail in this console"
        >
          View run
        </button>
        {activeRun(run) && !run.stop_requested && token && csrf ? (
          <button
            type="button"
            className="mc-btn ml-auto"
            disabled={stop.isPending}
            aria-busy={stop.isPending}
            onClick={() => stop.mutate()}
          >
            Stop run
          </button>
        ) : null}
      </div>
      {stopRequested ? (
        <p className="mc-caption mt-1" role="status">Stop requested · server state: {state}</p>
      ) : null}
      {stopError ? (
        <p className="mc-caption mt-1 text-amber" role="alert">Stop could not be confirmed: {stopError}</p>
      ) : null}
      {showRun ? (
        <RunDetailPanel
          threadId={threadId}
          runId={run.id}
          csrf={csrf}
          onClose={() => setShowRun(false)}
        />
      ) : null}
    </div>
  )
}

export function Transcript({
  messages,
  agents,
  participants,
  threadId,
  hasOlder,
  loadingOlder,
  onLoadOlder,
  onReply,
  ownSendToken,
  testId,
}: {
  messages: ConversationMessage[]
  agents: AgentCandidate[]
  participants: { id: string; name: string }[]
  threadId: string
  hasOlder: boolean
  loadingOlder: boolean
  onLoadOlder: () => void
  onReply: (message: ConversationMessage) => void
  ownSendToken: number
  testId: string
}) {
  const scroller = useRef<HTMLDivElement>(null)
  const nearBottom = useRef(true)
  const previousSendToken = useRef(ownSendToken)
  const [newCount, setNewCount] = useState(0)

  // Canonical IDs are the dedupe key; server rows are the only content source.
  // Pages are concatenated oldest-first, so first-seen order is the
  // authoritative chronological transcript order.
  // Both rows of a turn share one created_at, and message IDs are random UUIDs:
  // re-sorting by timestamp then ID can put the answer before the question.
  const rows = useMemo(() => {
    const unique = new Map<string, ConversationMessage>()
    for (const message of messages) {
      if (!unique.has(message.id)) unique.set(message.id, message)
    }
    return [...unique.values()]
  }, [messages])
  const firstRowId = rows[0]?.id ?? null
  const seen = useRef(rows.length)
  const first = useRef(true)
  // Anchor captured when the reader asks for older messages: after the page
  // prepends, the scroll offset moves by the height added above the anchor.
  // The anchor row is tracked by ID because total scrollHeight also changes
  // below the list (footers), which would shift the reading position.
  const restore = useRef<{
    first: string | null
    rowTop: number | null
    height: number
    top: number
  } | null>(null)

  // DENIED/FAILED state, response text and error_code live on the task view,
  // not the message row. Fetch each distinct non-owner turn's task once
  // (same query key the composer uses) unless the row already carries it.
  const csrf = useCsrf()
  const token = useAuth((s) => s.ownerToken)
  const scope = useScope()
  const taskIds = useMemo(
    () => [
      ...new Set(
        rows
          .filter(
            (message) =>
              message.task_id &&
              !inlineTaskState(message) &&
              authorOf(message, agents, participants).kind !== 'owner',
          )
          .map((message) => message.task_id as string),
      ),
    ],
    [rows, agents, participants],
  )
  const taskResults = useQueries({
    queries: taskIds.map((taskId) => ({
      queryKey: scopeKey(scope, 'pilot-task', taskId),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchTask(csrf, taskId, signal),
      enabled: Boolean(token && csrf),
    })),
  })
  const taskById = useMemo(() => {
    const byId = new Map<string, Awaited<ReturnType<typeof fetchTask>>>()
    taskIds.forEach((taskId, index) => {
      const data = taskResults[index]?.data
      if (data) byId.set(taskId, data)
    })
    return byId
  }, [taskIds, taskResults])

  // A calculator task stores its internal prompt as the owner message. The
  // linked task's typed verification receipt is the only card source; the
  // message text is never parsed to decide what the card says. The canonical
  // marker only decides whether a lookup is worth making - otherwise every
  // owner task (non-calculator included) would fetch a verification that can
  // legitimately 404 and pollute the console.
  const ownerTaskIds = useMemo(
    () => [
      ...new Set(
        rows
          .filter(
            (message) =>
              message.task_id &&
              message.content.startsWith('[agency:calculator.v1]') &&
              authorOf(message, agents, participants).kind === 'owner',
          )
          .map((message) => message.task_id as string),
      ),
    ],
    [rows, agents, participants],
  )
  const verificationResults = useQueries({
    queries: ownerTaskIds.map((taskId) => ({
      queryKey: scopeKey(scope, 'pilot-verification', taskId),
      queryFn: () => fetchVerification(csrf, taskId),
      enabled: Boolean(token && csrf),
    })),
  })
  const verificationByTask = useMemo(() => {
    const byTask = new Map<string, VerificationView>()
    ownerTaskIds.forEach((taskId, index) => {
      const data = verificationResults[index]?.data
      if (data) byTask.set(taskId, data)
    })
    return byTask
  }, [ownerTaskIds, verificationResults])

  /** Content offset of one message row inside the scroller, or null. */
  const rowTop = (element: HTMLDivElement, id: string | null): number | null => {
    if (!id) return null
    const row = [...element.querySelectorAll<HTMLElement>('[data-message-id]')].find(
      (item) => item.dataset.messageId === id,
    )
    if (!row) return null
    return row.getBoundingClientRect().top - element.getBoundingClientRect().top + element.scrollTop
  }

  useEffect(() => {
    const element = scroller.current
    if (!element) return
    const pending = restore.current
    if (pending) {
      restore.current = null
      if (firstRowId !== pending.first) {
        const next = rowTop(element, pending.first)
        element.scrollTop =
          next !== null && pending.rowTop !== null
            ? pending.top + (next - pending.rowTop)
            : pending.top + (element.scrollHeight - pending.height)
        seen.current = rows.length
        return
      }
    }
    const added = Math.max(0, rows.length - seen.current)
    seen.current = rows.length
    const ownSend = ownSendToken !== previousSendToken.current
    previousSendToken.current = ownSendToken
    if (first.current || ownSend || nearBottom.current) {
      element.scrollTop = element.scrollHeight
      setNewCount(0)
    } else if (added > 0) {
      setNewCount((count) => count + added)
    }
    first.current = false
  }, [rows.length, firstRowId, ownSendToken])

  const requestOlder = () => {
    const element = scroller.current
    if (element) {
      restore.current = {
        first: firstRowId,
        rowTop: rowTop(element, firstRowId),
        height: element.scrollHeight,
        top: element.scrollTop,
      }
    }
    onLoadOlder()
  }

  const jumpToLatest = () => {
    const element = scroller.current
    if (!element) return
    element.scrollTop = element.scrollHeight
    nearBottom.current = true
    setNewCount(0)
  }

  return (
    <div className="relative flex min-h-32 flex-1 flex-col" data-testid={testId}>
      <RunStrip
        threadId={threadId}
        poll={participants.length >= 2}
        agents={agents}
        participants={participants}
      />
      {hasOlder ? (
        <div className="border-b border-line px-3 py-2 text-center">
          <button
            type="button"
            className="mc-btn"
            onClick={requestOlder}
            disabled={loadingOlder}
          >
            {loadingOlder ? 'Loading…' : 'Load older messages'}
          </button>
          <p className="mc-caption mt-1">Showing the newest loaded messages.</p>
        </div>
      ) : null}
      <div className="relative min-h-0 flex-1">
        {newCount > 0 ? (
          <button
            type="button"
            className="mc-btn mc-btn-primary absolute bottom-2 left-1/2 z-10 -translate-x-1/2 shadow-[var(--mc-shadow-overlay)]"
            onClick={jumpToLatest}
          >
            <ArrowDown size={13} aria-hidden="true" /> Jump to latest ({newCount} new)
          </button>
        ) : null}
        <div
          ref={scroller}
          className="h-full overflow-y-auto px-3 py-3"
          role="log"
          aria-label="Conversation transcript"
          tabIndex={0}
          onScroll={(event) => {
            const element = event.currentTarget
            nearBottom.current =
              element.scrollHeight - element.scrollTop - element.clientHeight < 80
          }}
        >
          {rows.length === 0 ? (
            <EmptyState
              title="No messages yet"
              detail="Send the first message below. Messages come from the owner's durable thread."
            />
          ) : (
            <ol className="space-y-4">
              {rows.map((message) => {
                const author = authorOf(message, agents, participants)
                const handoff = handoffLabel(message, agents, participants)
                const reply = message.reply_to_message_id
                  ? rows.find((item) => item.id === message.reply_to_message_id)
                  : null
                const targetNames = (message.target_agent_ids ?? [])
                  .map((id) => agents.find((agent) => agent.id === id)?.name ?? participants.find((p) => p.id === id)?.name ?? id)
                  .join(', ')
                const turn = message as TurnMessage
                const fetchedTask = message.task_id ? taskById.get(message.task_id) : undefined
                const turnState = (inlineTaskState(message) ?? fetchedTask?.state ?? '').toUpperCase()
                const failedTurn =
                  author.kind !== 'owner' && (turnState === 'DENIED' || turnState === 'FAILED')
                const failureText = failedTurn
                  ? turnFailureText({
                      response: turn.response ?? fetchedTask?.response,
                      error_code: turn.error_code ?? fetchedTask?.error_code,
                    })
                  : null
                const failureCode = turn.error_code ?? fetchedTask?.error_code ?? null
                const verification = message.task_id
                  ? verificationByTask.get(message.task_id)
                  : undefined
                const receipt =
                  author.kind === 'owner'
                    ? calculatorReceiptFor(verification, message.task_id)
                    : null
                return (
                  <li key={message.id} data-message-id={message.id}>
                    <article className="rounded-control border border-line bg-ink-1 px-3 py-2" aria-label={`Message from ${author.label}`}>
                      <div className="flex flex-wrap items-baseline gap-2">
                        <span
                          aria-hidden="true"
                          data-testid="author-mark"
                          className={`flex h-5 w-5 flex-none items-center justify-center self-center rounded-full border text-[10px] font-semibold ${MARK_TONES[author.kind] ?? MARK_TONES.system}`}
                        >
                          {author.label.slice(0, 1).toUpperCase()}
                        </span>
                        <span className="text-xs font-semibold text-text-1">{author.label}</span>
                        <span
                          className="mc-value mc-text-2xs text-text-3"
                          title={message.created_at}
                        >
                          {formatDateTime(message.created_at ?? null, true)}
                        </span>
                        <button
                          type="button"
                          className="mc-link ml-auto mc-text-xs"
                          onClick={() => onReply(message)}
                        >
                          <CornerUpLeft size={11} className="inline" aria-hidden="true" /> Reply
                        </button>
                      </div>
                      {reply ? (
                        <p className="mc-caption mt-1 truncate">
                          Replying to {authorOf(reply, agents, participants).label}:{' '}
                          {reply.content.slice(0, 120)}
                        </p>
                      ) : null}
                      {targetNames ? (
                        <p className="mc-caption mt-1">To: {targetNames}</p>
                      ) : null}
                      {author.kind === 'agent' || author.kind === 'butler' ? (
                        <p className="mc-caption mt-1">
                          Handled by: {executorLabel(message, agents, participants)}
                        </p>
                      ) : null}
                      {receipt ? (
                        <CalculationCard
                          receipt={receipt}
                          executionState={verification?.execution_state ?? ''}
                          rawContent={message.content}
                        />
                      ) : (
                        <p className="mt-1 whitespace-pre-wrap break-words text-sm text-text-1">
                          {message.content}
                        </p>
                      )}
                      {failureText ? (
                        <div
                          className="mt-2"
                          data-testid="turn-failure-notice"
                          title={failureCode ? `Error code: ${failureCode}` : undefined}
                        >
                          <Notice tone="danger">
                            <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
                            <span>{failureText}</span>
                          </Notice>
                        </div>
                      ) : null}
                      {handoff ? (
                        <div className="mc-panel mt-2 flex flex-wrap items-center gap-2 px-2 py-1.5">
                          <span className="mc-meta">{handoff}</span>
                          {message.task_id ? (
                            <Link
                              className="mc-link mc-text-xs"
                              to={`/tasks?task=${encodeURIComponent(message.task_id)}`}
                            >
                              View run
                            </Link>
                          ) : null}
                        </div>
                      ) : null}
                    </article>
                  </li>
                )
              })}
            </ol>
          )}
          {rows.length > 0 && !hasOlder ? (
            <p className="mc-caption mt-4 text-center">Full loaded transcript</p>
          ) : null}
        </div>
      </div>
    </div>
  )
}
