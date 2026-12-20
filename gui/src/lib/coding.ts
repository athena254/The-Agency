/*
  Coding workspace presentation logic (R08).

  Pure functions only: a task view becomes one honest phase, a receipt keeps
  its real facts, values are abbreviated for display with the full value kept
  for assistive tech, and observed events stay bounded. Keeping this out of
  the route means every label is decided in one place and the JSX stays a
  layout. Nothing here invents progress: a phase is always the last state the
  server actually reported.
*/

export const TERMINAL_TASK_STATES = new Set([
  'COMPLETED',
  'FAILED',
  'DENIED',
  'CANCELLED',
  'UNCERTAIN',
])

export function isTerminal(state: string | null | undefined): boolean {
  return Boolean(state && TERMINAL_TASK_STATES.has(state.toUpperCase()))
}

export type TaskPhaseKind =
  | 'none'
  | 'queued'
  | 'running'
  | 'uncertain'
  | 'completed'
  | 'failed'
  | 'denied'
  | 'cancelled'

export interface TaskPhase {
  kind: TaskPhaseKind
  label: string
  detail: string
}

/** The last reported admission state, never a percentage or an estimate. */
export function taskPhase(
  view: { state: string; uncertain: boolean } | null | undefined,
): TaskPhase {
  if (!view) {
    return {
      kind: 'none',
      label: 'No task selected',
      detail: 'Open a task link or submit a request to watch it here.',
    }
  }
  const state = view.state.toUpperCase()
  if (view.uncertain || state === 'UNCERTAIN') {
    return {
      kind: 'uncertain',
      label: 'Outcome uncertain',
      detail:
        'The server could not confirm the result. Check the outcome before retrying; a retry must reuse the same request ID.',
    }
  }
  switch (state) {
    case 'ADMITTED':
    case 'QUEUED':
      return {
        kind: 'queued',
        label: 'Accepted',
        detail: 'The server admitted the request and has not started it yet.',
      }
    case 'RUNNING':
      return {
        kind: 'running',
        label: 'Working',
        detail: 'The worker reported it is running. No progress estimate is reported.',
      }
    case 'COMPLETED':
      return {
        kind: 'completed',
        label: 'Completed',
        detail: 'The server reported a terminal completed state.',
      }
    case 'FAILED':
      return { kind: 'failed', label: 'Failed', detail: 'The server reported a terminal failed state.' }
    case 'DENIED':
      return { kind: 'denied', label: 'Denied', detail: 'The server denied this request.' }
    case 'CANCELLED':
      return { kind: 'cancelled', label: 'Cancelled', detail: 'The request was cancelled.' }
    default:
      return isTerminal(state)
        ? { kind: 'failed', label: state, detail: 'The server reported a terminal state.' }
        : {
            kind: 'running',
            label: `In flight · ${state}`,
            detail: 'The server reported a non-terminal state.',
          }
  }
}

/** First `head` characters plus an ellipsis; null-safe for absent values. */
export function shortValue(value: string | null | undefined, head = 10): string | null {
  if (!value) return null
  return value.length > head ? `${value.slice(0, head)}…` : value
}

const WHEN = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
})

/** A server or client timestamp, or an explicit "not reported" marker. */
export function formatWhen(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return 'time not reported'
  const date = typeof value === 'number' ? new Date(value) : new Date(value)
  if (Number.isNaN(date.getTime())) return 'time not reported'
  return WHEN.format(date)
}

/** Clock time for "loaded at" labels (client fetch time, never a source time). */
export function formatClock(value: number | null | undefined): string {
  if (!value) return 'not loaded'
  return new Date(value).toLocaleTimeString()
}
