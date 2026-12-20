/*
  Shared settle-polling for owner-pilot tasks.

  Tasks.tsx and Coding.tsx previously carried copy-pasted setTimeout loops.
  This hook polls GET /api/pilot/tasks/:id until the admission state reaches
  a terminal value, then fetches the task's specific "settle" payload
  (verification receipt, coding receipt) and hands both back.

  The state is keyed by task ID: a late response for a previously selected
  task is discarded instead of painting under the new one. Polling is bounded
  by attempts and a capped backoff, never re-runs work, and can be refreshed
  explicitly after a timeout or a failed settle read.
*/

import { useEffect, useRef, useState } from 'react'
import {
  fetchTask,
  isPilotAuthFailure,
  pilotErrorMessage,
  type OwnerTaskView,
} from './pilot'
import { SETTLED_STATES } from '../lib/taskReceipt'

interface SettleState<T> {
  taskId: string | null
  view: OwnerTaskView | null
  settled: T | null
  error: string | null
}

const EMPTY_STATE: SettleState<never> = { taskId: null, view: null, settled: null, error: null }

export function useTaskSettle<T>(opts: {
  csrf: string | null
  taskId: string | null
  /** Skip the read without unmounting (for example while the owner is locked). */
  enabled?: boolean
  /** First poll cadence in ms (default 2s); doubles per attempt up to maxIntervalMs. */
  intervalMs?: number
  /** Backoff cap in ms (default 8s). */
  maxIntervalMs?: number
  /** Attempts before declaring a timeout (default 30). */
  maxAttempts?: number
  /** Terminal-state payload fetcher (receipts). */
  settle?: (taskId: string) => Promise<T>
  /** Auth failures bubble here so the page can clear the dead token. */
  onAuthFailure?: (message: string) => void
  /** Called once when this task reaches a terminal state. */
  onSettled?: (view: OwnerTaskView) => void
}) {
  const {
    csrf,
    taskId,
    enabled = true,
    intervalMs = 2000,
    maxIntervalMs = 8000,
    maxAttempts = 30,
    settle,
    onAuthFailure,
    onSettled,
  } = opts
  const [state, setState] = useState<SettleState<T>>(() => ({ ...EMPTY_STATE }))
  const [refreshCount, setRefreshCount] = useState(0)
  const refreshed = useRef(false)
  const onSettledRef = useRef(onSettled)
  useEffect(() => {
    onSettledRef.current = onSettled
  }, [onSettled])
  const current = state.taskId === taskId ? state : EMPTY_STATE

  useEffect(() => {
    if (!taskId || !enabled) return
    let cancelled = false
    let timer: number | undefined
    let attempts = 0

    const tick = async () => {
      attempts += 1
      try {
        const next = await fetchTask(csrf, taskId)
        if (cancelled) return
        setState((prev) => ({
          taskId,
          view: next,
          settled: prev.taskId === taskId ? prev.settled : null,
          error: null,
        }))
        if (SETTLED_STATES.has(next.state.toUpperCase())) {
          onSettledRef.current?.(next)
          if (settle) {
            try {
              const result = await settle(next.task_id)
              if (!cancelled) {
                setState((prev) => (prev.taskId === taskId ? { ...prev, settled: result } : prev))
              }
            } catch (err) {
              if (cancelled) return
              if (isPilotAuthFailure(err)) onAuthFailure?.(pilotErrorMessage(err))
              setState((prev) =>
                prev.taskId === taskId
                  ? { ...prev, error: `The stored check could not be read: ${pilotErrorMessage(err)}` }
                  : prev,
              )
            }
          }
          return
        }
      } catch (err) {
        if (cancelled) return
        if (isPilotAuthFailure(err)) onAuthFailure?.(pilotErrorMessage(err))
        setState((prev) => ({
          taskId,
          view: prev.taskId === taskId ? prev.view : null,
          settled: null,
          error: pilotErrorMessage(err),
        }))
        return
      }
      if (attempts >= maxAttempts) {
        if (!cancelled) {
          setState((prev) => ({
            taskId,
            view: prev.taskId === taskId ? prev.view : null,
            settled: prev.taskId === taskId ? prev.settled : null,
            error:
              'Bounded status polling reached its deadline. The task is not assumed complete or failed; refresh to reconcile.',
          }))
        }
        return
      }
      const delay = Math.min(intervalMs * 2 ** Math.min(attempts - 1, 6), maxIntervalMs)
      timer = window.setTimeout(tick, delay)
    }

    const startDelay = refreshed.current ? 0 : 1000
    refreshed.current = false
    timer = window.setTimeout(tick, startDelay)
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [
    csrf,
    taskId,
    enabled,
    intervalMs,
    maxIntervalMs,
    maxAttempts,
    settle,
    onAuthFailure,
    refreshCount,
  ])

  /** Reconcile explicitly: re-reads this task now, resetting the attempt bound. */
  const refresh = () => {
    refreshed.current = true
    setRefreshCount((count) => count + 1)
  }

  return { view: current.view, settled: current.settled, error: current.error, refresh }
}
