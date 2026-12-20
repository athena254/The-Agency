/*
  Pure rules for one task receipt.

  The receipt is the workspace's answer to Pilot's "Task status" and
  "Calculation check" panels: it names the exact request and task, reports the
  server state honestly (queued, running, uncertain, terminal) and shows the
  independent check only when it binds to this task and its exact response
  bytes. Nothing here invents progress, success or an agent.

  The input shapes are structural: the real OwnerTaskView and VerificationView
  satisfy them, and this module stays importable by the E2E project without
  pulling the browser API layer into it.
*/

export type ReceiptTone =
  | 'neutral'
  | 'signal'
  | 'muted'
  | 'green'
  | 'amber'
  | 'red'
  | 'purple'

export interface TaskLike {
  task_id: string
  request_id: string
  thread_id: string
  state: string
  uncertain: boolean
  cancel_requested: boolean
}

export interface VerificationLike {
  task_id: string
  request_id: string
  thread_id: string
  execution_state: string
  reason: string
  receipt?: {
    status: string
    output_sha256: string
    expected: string
    observed: string | null
    method: string
  } | null
}

export type ReceiptPhase =
  | 'queued'
  | 'running'
  | 'uncertain'
  | 'completed'
  | 'failed'
  | 'denied'
  | 'cancelled'
  | 'unknown'

export interface ReceiptState {
  phase: ReceiptPhase
  label: string
  tone: ReceiptTone
  /** True once the server state is terminal (no more polling). */
  settled: boolean
  detail: string
  /** A cancellation was requested but the server has not settled it. */
  cancelRequested: boolean
}

const ACTIVE_STATES = new Set(['ADMITTED', 'QUEUED', 'RUNNING'])
export const SETTLED_STATES = new Set([
  'COMPLETED',
  'FAILED',
  'DENIED',
  'CANCELLED',
  'UNCERTAIN',
])

export function isActiveTask(task: TaskLike | null | undefined): boolean {
  return Boolean(task && ACTIVE_STATES.has(task.state.toUpperCase()))
}

/**
 * Honest phase of one task. `uncertain` wins over `COMPLETED`: a completed
 * task flagged uncertain is contradictory, so its result must stay withheld.
 * `cancel_requested` never renames the state - the server is still running
 * it until it settles.
 */
export function receiptState(task: TaskLike | null | undefined): ReceiptState {
  if (!task) {
    return {
      phase: 'unknown',
      label: 'No task',
      tone: 'muted',
      settled: false,
      detail: 'Nothing has been submitted in this conversation yet.',
      cancelRequested: false,
    }
  }
  const state = task.state.toUpperCase()
  const cancelRequested = task.cancel_requested
  const base = { cancelRequested }
  if (task.uncertain || state === 'UNCERTAIN') {
    return {
      ...base,
      phase: 'uncertain',
      label: task.uncertain && state !== 'UNCERTAIN' ? `${state} · uncertain` : 'Uncertain',
      tone: 'amber',
      settled: true,
      detail:
        'The outcome is uncertain: part of the task may have executed. Nothing is retried automatically; reconcile with the server before another attempt.',
    }
  }
  switch (state) {
    case 'ADMITTED':
    case 'QUEUED':
      return {
        ...base,
        phase: 'queued',
        label: 'Queued',
        tone: 'signal',
        settled: false,
        detail: cancelRequested
          ? 'Cancellation requested; waiting for the server to settle the task.'
          : 'Accepted by the server and waiting to run. Admission is not a result.',
      }
    case 'RUNNING':
      return {
        ...base,
        phase: 'running',
        label: 'Running',
        tone: 'signal',
        settled: false,
        detail: cancelRequested
          ? 'Cancellation requested; the server is still reporting this task as running.'
          : 'The server reports this task as running. Status polling is read-only and bounded.',
      }
    case 'COMPLETED':
      return {
        ...base,
        phase: 'completed',
        label: 'Completed',
        tone: 'green',
        settled: true,
        detail:
          'Execution finished. A completed task is not an independently verified answer; the check below is a separate signal.',
      }
    case 'FAILED':
      return {
        ...base,
        phase: 'failed',
        label: 'Failed',
        tone: 'red',
        settled: true,
        detail:
          'Execution failed. No successful result body is shown and it is not retried automatically.',
      }
    case 'DENIED':
      return {
        ...base,
        phase: 'denied',
        label: 'Denied',
        tone: 'red',
        settled: true,
        detail: 'The server denied this task. No execution result exists.',
      }
    case 'CANCELLED':
      return {
        ...base,
        phase: 'cancelled',
        label: 'Cancelled',
        tone: 'muted',
        settled: true,
        detail: 'The server confirmed cancellation. No successful result body is shown.',
      }
    default:
      return {
        ...base,
        phase: 'unknown',
        label: state || 'Unknown',
        tone: 'muted',
        settled: false,
        detail: 'This server state is not recognised; no success or failure is inferred.',
      }
  }
}

/**
 * Whether a stored check may be shown for this task.
 *
 * A verification read can arrive after the owner moved to another task or
 * after the task advanced. It must match the task, request, thread and the
 * exact execution state it was requested for, or it is discarded.
 */
export function verificationMatchesTask(
  verification: VerificationLike | null | undefined,
  task: TaskLike | null | undefined,
): boolean {
  if (!verification || !task) return false
  return (
    verification.task_id === task.task_id &&
    verification.request_id === task.request_id &&
    verification.thread_id === task.thread_id &&
    verification.execution_state === task.state
  )
}

export interface Verdict {
  label: string
  tone: ReceiptTone
  detail: string
}

/** The checker verdict, or the honest reason no check exists. */
export function verdictOf(
  verification: VerificationLike | null | undefined,
): Verdict | null {
  if (!verification) return null
  if (verification.reason === 'not_requested') {
    return {
      label: 'Not requested',
      tone: 'muted',
      detail: 'This task is not an explicit integer-calculation verification request.',
    }
  }
  if (verification.reason === 'not_completed') {
    return {
      label: 'Not complete',
      tone: 'muted',
      detail: 'The task has no stored check until execution completes.',
    }
  }
  if (verification.reason === 'legacy_result') {
    return {
      label: 'Legacy result',
      tone: 'muted',
      detail:
        'No stored calculation check exists for this completed task; it was not re-run or fabricated.',
    }
  }
  const receipt = verification.receipt
  if (!receipt) {
    return {
      label: 'Unavailable',
      tone: 'amber',
      detail: 'The server reported a check reason without a bound receipt.',
    }
  }
  if (receipt.status === 'passed') {
    return {
      label: 'Passed',
      tone: 'green',
      detail:
        'The exact saved final answer equals an independent bounded integer recomputation of the admitted expression.',
    }
  }
  if (receipt.status === 'failed') {
    return {
      label: 'Failed',
      tone: 'red',
      detail:
        'The exact saved final answer differs from the independent bounded integer recomputation. No pass is claimed.',
    }
  }
  return {
    label: 'Unable to verify',
    tone: 'amber',
    detail: 'The saved final answer was not a single bounded integer. No pass is claimed.',
  }
}

/** True only when the receipt's digest is the digest of the exact saved bytes. */
export function responseBindingMatches(
  receiptOutputSha256: string | null | undefined,
  responseSha256: string | null | undefined,
): boolean {
  return Boolean(
    receiptOutputSha256 && responseSha256 && receiptOutputSha256 === responseSha256,
  )
}
