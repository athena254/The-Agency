/*
  Shared settle-polling for owner-pilot tasks.

  Tasks.tsx and Coding.tsx previously carried copy-pasted setTimeout loops.
  This hook polls GET /api/pilot/tasks/:id until the admission state reaches
  a terminal value, then fetches the task's specific "settle" payload
  (verification receipt, coding receipt) and hands both back.
*/

import { useEffect, useState } from 'react'
import {
  fetchTask,
  isPilotAuthFailure,
  pilotErrorMessage,
  type OwnerTaskView,
} from './pilot'

const TERMINAL = new Set(['COMPLETED', 'FAILED', 'DENIED', 'CANCELLED', 'UNCERTAIN'])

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
  /** Poll cadence in ms (default 2s). */
  intervalMs?: number
  /** Attempts before declaring a timeout (default 30). */
  maxAttempts?: number
  /** Terminal-state payload fetcher (receipts). */
  settle?: (taskId: string) => Promise<T>
  /** Auth failures bubble here so the page can clear the dead token. */
  onAuthFailure?: (message: string) => void
}) {
  const { csrf, taskId, intervalMs = 2000, maxAttempts = 30, settle, onAuthFailure } = opts
  const [state, setState] = useState<SettleState<T>>(() => ({ ...EMPTY_STATE }))
  const current = state.taskId === taskId ? state : EMPTY_STATE

  useEffect(() => {
    if (!taskId) return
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
        if (TERMINAL.has(next.state)) {
          if (settle) {
            const result = await settle(next.task_id)
            if (!cancelled) {
              setState((prev) => (prev.taskId === taskId ? { ...prev, settled: result } : prev))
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
            error: 'Timed out waiting for the task to settle.',
          }))
        }
        return
      }
      timer = window.setTimeout(tick, intervalMs)
    }

    timer = window.setTimeout(tick, 1000)
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [csrf, taskId, intervalMs, maxAttempts, settle, onAuthFailure])

  return { view: current.view, settled: current.settled, error: current.error }
}
