/*
  Calculator: the standalone surface for the bounded integer calculator task.

  It sends the same owner-pilot operation the Butler composer's Calculation
  mode sends (POST /api/pilot/calculator-tasks) and hands the admitted task to
  the shared TaskReceipt for settle/verification. The client only pre-checks
  the expression grammar (lib/calculator.ts); the server validates it with the
  authoritative parser and computes the expected answer. Nothing here
  evaluates an expression or invents a result.
*/

import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Calculator as CalculatorIcon, RefreshCw } from 'lucide-react'
import {
  fetchCapabilities,
  fetchThreads,
  isPilotAuthFailure,
  pilotErrorMessage,
  pilotReadinessProblem,
  submitCalculatorTask,
  useCsrf,
} from '../api/pilot'
import { createConversation, newRequestId } from '../api/conversation'
import { validateCalculatorExpression } from '../lib/calculator'
import { useAuth } from '../stores/auth'
import { scopeKey, useScope } from '../components/Butler/queries'
import { TaskReceipt } from '../components/workspace/TaskReceipt'
import { EmptyState, ErrorBlock, Notice, PageHeader } from '../components/ui'

interface ReceiptSeed {
  requestId: string
  taskId: string
  threadId: string
  threadTitle: string
}

export function CalculatorPage() {
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const csrf = useCsrf()
  const scope = useScope()
  const queryClient = useQueryClient()

  const [expression, setExpression] = useState('')
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null)
  const [receipt, setReceipt] = useState<ReceiptSeed | null>(null)
  const [clientError, setClientError] = useState<string | null>(null)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [createError, setCreateError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [creating, setCreating] = useState(false)
  // The last unconfirmed submission: retrying the exact same expression in
  // the same conversation reuses its request ID, so an ambiguous failure can
  // never admit a second task. A changed expression starts a new request.
  const pending = useRef<{ expression: string; threadId: string; requestId: string } | null>(null)

  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  const threads = useQuery({
    queryKey: scopeKey(scope, 'pilot-threads'),
    queryFn: () => fetchThreads(csrf),
    enabled: Boolean(token && csrf),
  })

  const readiness = pilotReadinessProblem(capabilities.data)
  const threadList = threads.data?.threads ?? []
  const thread = threadList.find((row) => row.id === selectedThreadId) ?? threadList[0] ?? null

  const handleAuthFailure = (err: unknown) => {
    if (!isPilotAuthFailure(err)) return
    setAuthNotice(pilotErrorMessage(err))
    setOwnerToken(null)
  }

  const startThread = async () => {
    if (!csrf || creating) return
    setCreating(true)
    setCreateError(null)
    try {
      const result = await createConversation(csrf, {
        request_id: newRequestId(),
        title: 'Calculations',
        kind: 'butler',
      })
      setSelectedThreadId(result.thread.id)
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-threads') })
    } catch (err) {
      handleAuthFailure(err)
      setCreateError(pilotErrorMessage(err))
    } finally {
      setCreating(false)
    }
  }

  const submit = async () => {
    const raw = expression.trim()
    if (!raw || busy) return
    if (!thread) {
      setClientError('Start a conversation before calculating.')
      return
    }
    if (readiness) {
      setClientError(readiness)
      return
    }
    const check = validateCalculatorExpression(raw)
    if (!check.ok) {
      setClientError(check.reason)
      return
    }
    const requestId =
      pending.current &&
      pending.current.expression === raw &&
      pending.current.threadId === thread.id
        ? pending.current.requestId
        : newRequestId()
    pending.current = { expression: raw, threadId: thread.id, requestId }
    setBusy(true)
    setClientError(null)
    setSubmitError(null)
    try {
      const result = await submitCalculatorTask(csrf, {
        request_id: requestId,
        thread_id: thread.id,
        expression: raw,
      })
      pending.current = null
      setReceipt({
        requestId,
        taskId: result.task_id,
        threadId: thread.id,
        threadTitle: thread.title,
      })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-tasks') })
    } catch (err) {
      handleAuthFailure(err)
      setSubmitError(pilotErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Calculator"
        detail="Bounded integer arithmetic through the owner pilot. The server validates the expression and computes the answer; this page never evaluates it."
      />

      {!token ? (
        <Notice tone="info">
          Add an owner token in Settings to admit calculation tasks.{' '}
          <Link className="mc-link" to="/settings">
            Open Settings
          </Link>
        </Notice>
      ) : null}

      <section className="mc-panel p-4" aria-label="Calculate an expression">
        {token && threads.isPending ? <p className="mc-caption">Loading conversations…</p> : null}
        {token && threads.isError ? (
          <ErrorBlock
            title="Conversations unavailable"
            detail={pilotErrorMessage(threads.error)}
            onRetry={() => void threads.refetch()}
          />
        ) : null}
        {createError ? <ErrorBlock title="Conversation not started" detail={createError} /> : null}

        {threads.data && threadList.length === 0 ? (
          <EmptyState
            title="No conversation yet"
            detail="A calculation is admitted into one of your conversations. Start one here, then send the expression."
            action={
              <button
                type="button"
                className="mc-btn mc-btn-primary"
                onClick={() => void startThread()}
                disabled={!token || !csrf || creating}
              >
                {creating ? 'Starting…' : 'Start a calculation conversation'}
              </button>
            }
          />
        ) : null}

        {threadList.length > 0 ? (
          <div className="mb-3">
            <label htmlFor="calculator-thread" className="mc-label mb-1 block">
              Conversation
            </label>
            <select
              id="calculator-thread"
              className="mc-input w-full"
              value={thread?.id ?? ''}
              disabled={!token}
              onChange={(event) => setSelectedThreadId(event.target.value)}
            >
              {threadList.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.title} · {row.id}
                </option>
              ))}
            </select>
          </div>
        ) : null}

        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-0 flex-1">
            <label htmlFor="calculator-expression" className="mc-label mb-1 block">
              Expression
            </label>
            <input
              id="calculator-expression"
              className="mc-input w-full"
              placeholder="e.g. (12 + 3) * 4"
              value={expression}
              disabled={!token || busy}
              onChange={(event) => {
                setExpression(event.target.value)
                setClientError(null)
              }}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  void submit()
                }
              }}
            />
          </div>
          <button
            type="button"
            className="mc-btn mc-btn-primary"
            onClick={() => void submit()}
            disabled={!token || !csrf || !thread || busy || Boolean(readiness)}
          >
            <CalculatorIcon size={13} aria-hidden="true" /> {busy ? 'Calculating…' : 'Calculate'}
          </button>
        </div>

        <p className="mc-caption mt-2">
          Digits, spaces, +, -, * and parentheses only; at most 120 characters, 64 tokens, 12
          nesting levels and 10^15 magnitude. Admission is not a result.
        </p>
        {readiness ? (
          <p className="mc-caption mt-1 text-amber" role="status">
            {readiness}
          </p>
        ) : null}
        {clientError ? (
          <p className="mc-caption mt-1 text-amber" role="alert">
            {clientError}
          </p>
        ) : null}
        {submitError ? <div className="mt-2"><ErrorBlock title="Calculation not admitted" detail={submitError} /></div> : null}
      </section>

      {receipt ? (
        <TaskReceipt
          csrf={csrf}
          taskId={receipt.taskId}
          requestId={receipt.requestId}
          threadId={receipt.threadId}
          threadTitle={receipt.threadTitle}
          recipient={{ id: 'butler', name: 'Butler' }}
          onAuthFailure={(message) => {
            setAuthNotice(message)
            setOwnerToken(null)
          }}
          onDismiss={() => setReceipt(null)}
          testId="calculator-receipt"
        />
      ) : null}

      <p className="mc-caption flex items-center gap-1">
        <RefreshCw size={11} aria-hidden="true" /> A receipt names the exact request and task and
        polls the server with bounded backoff; it never assumes completion.
      </p>
    </div>
  )
}
