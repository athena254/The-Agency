/*
  One task receipt for the workspace.

  It names the exact request and task the server reported, states the phase
  honestly (queued / running / uncertain / terminal), keeps usage behind a
  disclosure, and shows the independent calculation check only when it binds
  to this task, its request, its thread and its exact execution state. The
  response binding is recomputed from the exact saved bytes - a receipt whose
  digest does not match is reported as unconfirmed, never as a pass.
*/

import { useCallback, useEffect, useState } from 'react'
import { RefreshCw, ShieldCheck, StopCircle } from 'lucide-react'
import {
  cancelTask,
  fetchVerification,
  pilotErrorMessage,
  type OwnerTaskView,
  type VerificationView,
} from '../../api/pilot'
import { newRequestId } from '../../api/conversation'
import { useTaskSettle } from '../../api/useTaskSettle'
import { formatDateTime } from '../../lib/format'
import {
  receiptState,
  responseBindingMatches,
  verdictOf,
  verificationMatchesTask,
} from '../../lib/taskReceipt'
import { Badge, Notice } from '../ui'

/** UTF-8 SHA-256 of the exact bytes, or null when it cannot be bound safely. */
async function sha256Hex(text: string): Promise<string | null> {
  if (!text) return null
  try {
    const bytes = new TextEncoder().encode(text)
    // TextEncoder replaces lone surrogates; never bind a replacement digest.
    if (new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes) !== text) {
      return null
    }
    if (!globalThis.crypto?.subtle) return null
    const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes)
    return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('')
  } catch {
    return null
  }
}

export function TaskReceipt({
  csrf,
  taskId,
  requestId,
  threadId,
  threadTitle,
  recipient,
  onAuthFailure,
  onSettled,
  onDismiss,
  testId = 'task-receipt',
}: {
  csrf: string | null
  taskId: string
  /** Request ID the composer sent; the server's value is the authority. */
  requestId: string
  threadId: string
  threadTitle?: string | null
  recipient?: { id: string; name: string } | null
  onAuthFailure?: (message: string) => void
  onSettled?: (view: OwnerTaskView) => void
  onDismiss?: () => void
  testId?: string
}) {
  const settleReceipt = useCallback((id: string) => fetchVerification(csrf, id), [csrf])
  const { view, settled, error, refresh } = useTaskSettle<VerificationView>({
    csrf,
    taskId,
    settle: settleReceipt,
    onAuthFailure,
    onSettled,
  })
  const state = receiptState(view)
  const [cancelRequestId] = useState(() => newRequestId())
  const [cancelBusy, setCancelBusy] = useState(false)
  const [cancelNote, setCancelNote] = useState<string | null>(null)

  // The stored check is shown only when it belongs to this task, request,
  // thread and execution state: a late read for a previous task is discarded.
  const verification = verificationMatchesTask(settled, view) ? settled : null
  const discarded = Boolean(settled) && !verification
  const verdict = verdictOf(verification)

  const [digest, setDigest] = useState<{ taskId: string; value: string | null } | null>(null)
  const digestNeeded = Boolean(
    view?.response && verification?.receipt && view.task_id,
  )
  useEffect(() => {
    if (!digestNeeded || !view?.response) return
    let cancelled = false
    const taskIdAtRead = view.task_id
    void sha256Hex(view.response).then((value) => {
      if (!cancelled) setDigest({ taskId: taskIdAtRead, value })
    })
    return () => {
      cancelled = true
    }
  }, [digestNeeded, view, verification])
  const boundDigest =
    digestNeeded && digest && view && digest.taskId === view.task_id ? digest.value : null
  const binding = verification?.receipt
    ? responseBindingMatches(verification.receipt.output_sha256, boundDigest)
      ? 'confirmed'
      : boundDigest === null
        ? 'unavailable'
        : 'mismatch'
    : null

  const cancel = async () => {
    if (!view || cancelBusy) return
    setCancelBusy(true)
    setCancelNote('Cancellation requested; waiting for the server to settle the task…')
    try {
      const result = await cancelTask(csrf, taskId, cancelRequestId)
      setCancelNote(`Server-confirmed task state: ${result.task.state}.`)
      refresh()
    } catch (err) {
      setCancelNote(`Cancellation not confirmed: ${pilotErrorMessage(err)}`)
    } finally {
      setCancelBusy(false)
    }
  }

  const serverRequestId = view?.request_id ?? null
  const mismatch =
    Boolean(serverRequestId && serverRequestId !== requestId) ||
    Boolean(view && view.thread_id !== threadId)

  return (
    <section
      className="mt-2 rounded-control border border-line bg-ink-2 px-3 py-2"
      aria-label="Task receipt"
      data-testid={testId}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="mc-meta">Task receipt</span>
        <Badge tone={state.tone}>{state.label}</Badge>
        {state.cancelRequested ? <Badge tone="amber">Cancellation requested</Badge> : null}
        {onDismiss && state.settled ? (
          <button type="button" className="mc-link ml-auto mc-text-xs" onClick={onDismiss}>
            Dismiss
          </button>
        ) : null}
      </div>

      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs" data-testid="receipt-identity">
        <dt className="mc-caption">Request</dt>
        <dd className="mc-value break-all text-text-2" data-testid="receipt-request">
          {serverRequestId ?? requestId}
          {serverRequestId && serverRequestId !== requestId ? ' (sent as ' + requestId + ')' : ''}
        </dd>
        <dt className="mc-caption">Task</dt>
        <dd className="mc-value break-all text-text-2" data-testid="receipt-task">
          {view?.task_id ?? taskId}
        </dd>
        <dt className="mc-caption">Thread</dt>
        <dd className="mc-value break-all text-text-2" data-testid="receipt-thread">
          {threadTitle ? `${threadTitle} · ` : ''}
          {view?.thread_id ?? threadId}
        </dd>
        <dt className="mc-caption">Sent to</dt>
        <dd className="mc-value text-text-2" data-testid="receipt-recipient">
          {recipient ? `${recipient.name} · ${recipient.id}` : 'Recipient not reported'}
        </dd>
        {view ? (
          <>
            <dt className="mc-caption">Submitted</dt>
            <dd className="mc-value text-text-2">{formatDateTime(view.created_at, true)}</dd>
            <dt className="mc-caption">Updated</dt>
            <dd className="mc-value text-text-2">{formatDateTime(view.updated_at, true)}</dd>
          </>
        ) : null}
      </dl>

      {mismatch ? (
        <div className="mt-2">
          <Notice tone="warning">
            The server task does not match the request or thread it was sent for. Nothing is
            retried; reconcile before acting on it.
          </Notice>
        </div>
      ) : null}

      <p className="mt-1 text-xs text-text-2" role="status" data-testid="receipt-state-detail">
        {state.detail}
      </p>
      {view?.error_code ? (
        <p className="mc-caption mt-1">
          Error code: <span className="mc-value">{view.error_code}</span>
        </p>
      ) : null}
      {view?.replayed ? (
        <p className="mc-caption mt-1">
          Replayed: this request ID already produced this task; no second task was created.
        </p>
      ) : null}

      {view ? (
        <details className="mt-2" data-testid="receipt-usage">
          <summary className="mc-caption cursor-pointer">Usage</summary>
          <p className="mt-1 text-xs text-text-2">
            Model attempts: <span className="mc-value">{view.usage.model_attempts}</span> · Tool
            attempts: <span className="mc-value">{view.usage.tool_attempts}</span>
          </p>
          <p className="mc-caption mt-0.5">
            Attempt counters, not token usage or a bill. Spending is a separate server snapshot.
          </p>
        </details>
      ) : null}

      {view ? (
        <div className="mt-2 border-t border-line pt-2">
          <div className="mc-meta mb-1">Execution result</div>
          {view.state === 'COMPLETED' && !view.uncertain && view.response ? (
            <pre className="whitespace-pre-wrap break-words rounded-control border border-line bg-ink-1 px-2 py-1.5 text-xs text-text-1">
              {view.response}
            </pre>
          ) : (
            <p className="mc-caption">
              {view.state === 'COMPLETED' && view.uncertain
                ? 'The task reported COMPLETED with uncertainty; the result is withheld.'
                : 'No result body is shown for this state.'}
            </p>
          )}
        </div>
      ) : null}

      <div className="mt-2 border-t border-line pt-2" data-testid="receipt-check">
        <div className="mc-meta mb-1 flex items-center gap-1">
          <ShieldCheck size={12} aria-hidden="true" /> Independent check (separate from execution)
        </div>
        {!view ? (
          <p className="mc-caption">Reading the task from the server…</p>
        ) : error ? (
          <div className="space-y-1">
            <p className="mc-caption text-amber">{error}</p>
            <button type="button" className="mc-btn" onClick={refresh}>
              Read again
            </button>
          </div>
        ) : !settled ? (
          <p className="mc-caption">The stored check is read after the task settles.</p>
        ) : discarded ? (
          <p className="mc-caption" data-testid="receipt-check-discarded">
            The stored check read did not bind to this task and was discarded. No verdict is shown.
          </p>
        ) : verification && verdict ? (
          <div className="space-y-1 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={verdict.tone}>{verdict.label}</Badge>
              <span className="mc-caption">{verdict.detail}</span>
            </div>
            <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5">
              <dt className="mc-caption">Execution state</dt>
              <dd className="mc-value text-text-2" data-testid="check-execution">
                {verification.execution_state}
              </dd>
              <dt className="mc-caption">Expected</dt>
              <dd className="mc-value text-text-1" data-testid="check-expected">
                {verification.receipt?.expected ?? 'Not reported'}
              </dd>
              <dt className="mc-caption">Observed</dt>
              <dd className="mc-value text-text-1" data-testid="check-observed">
                {verification.receipt
                  ? (verification.receipt.observed ?? 'No integer answer')
                  : 'Not reported'}
              </dd>
              <dt className="mc-caption">Method</dt>
              <dd className="mc-value text-text-2" data-testid="check-method">
                {verification.receipt?.method ?? 'Not reported'}
              </dd>
              <dt className="mc-caption">Response binding</dt>
              <dd className="mc-value break-all text-text-2" data-testid="check-binding">
                {binding === 'confirmed'
                  ? `Exact saved response bytes match output SHA-256 ${verification.receipt?.output_sha256}.`
                  : binding === 'mismatch'
                    ? 'Not confirmed: the saved response bytes do not match the receipt digest. No pass is claimed.'
                    : 'Not checked: the exact response bytes could not be hashed in this browser.'}
              </dd>
            </dl>
          </div>
        ) : (
          <p className="mc-caption">No stored check was reported.</p>
        )}
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-line pt-2">
        <button type="button" className="mc-btn" onClick={refresh} disabled={!view}>
          <RefreshCw size={12} aria-hidden="true" /> Refresh status
        </button>
        {view && (state.phase === 'queued' || state.phase === 'running') && !state.cancelRequested ? (
          <button
            type="button"
            className="mc-btn mc-btn-danger"
            onClick={() => void cancel()}
            disabled={cancelBusy}
            aria-busy={cancelBusy}
            data-testid="receipt-cancel"
          >
            <StopCircle size={12} aria-hidden="true" /> Request cancellation
          </button>
        ) : null}
      </div>
      {cancelNote ? (
        <p className="mc-caption mt-1" role="status" data-testid="receipt-cancel-note">
          {cancelNote}
        </p>
      ) : null}
      <p className="mc-caption mt-1">
        Cancellation is a request: the authoritative state changes only when the server settles it.
      </p>
    </section>
  )
}
