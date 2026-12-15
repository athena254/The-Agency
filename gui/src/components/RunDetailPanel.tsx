/*
  In-app collaboration run detail: GET /api/pilot/threads/{id}/runs/{run_id}?after=
  returns `{run, events, next_after}`. Events are appended incrementally via
  `next_after` and polling continues only while the run is queued/running
  (the same settle shape as useTaskSettle, without its attempt cap because a
  run panel is explicitly opened and closed by the user).
*/

import { useEffect, useRef, useState } from 'react'
import {
  fetchRunDetail,
  type RunEventView,
  type RunSummary,
} from '../api/conversation'
import { formatDateTime } from '../lib/format'
import { Badge, EmptyState, ErrorBlock, LoadingBlock, Row } from './ui'

function isActiveRun(state: string | undefined): boolean {
  const value = String(state ?? '').toLowerCase()
  return value === 'queued' || value === 'running'
}

export function RunDetailPanel({
  threadId,
  runId,
  csrf,
  onClose,
}: {
  threadId: string
  runId: string
  csrf: string | null
  onClose: () => void
}) {
  const closeRef = useRef<HTMLButtonElement>(null)
  const onCloseRef = useRef(onClose)
  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])
  const [run, setRun] = useState<RunSummary | null>(null)
  const [events, setEvents] = useState<RunEventView[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const trigger = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      trigger?.focus()
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let timer: number | undefined
    let after = 0
    const seen = new Set<string>()

    const tick = async () => {
      try {
        const detail = await fetchRunDetail(csrf, threadId, runId, after)
        if (cancelled) return
        after = typeof detail.next_after === 'number' ? detail.next_after : after
        setRun(detail.run)
        setError(null)
        setLoading(false)
        const incoming = Array.isArray(detail.events) ? detail.events : []
        if (incoming.length) {
          setEvents((previous) => {
            const merged = [...previous]
            for (const event of incoming) {
              const key = event.id ?? (typeof event.sequence === 'number' ? `seq:${event.sequence}` : null)
              if (key && seen.has(key)) continue
              if (key) seen.add(key)
              merged.push(event)
            }
            return merged.sort(
              (a, b) => (a.sequence ?? 0) - (b.sequence ?? 0),
            )
          })
        }
        if (isActiveRun(detail.run?.state)) {
          timer = window.setTimeout(tick, 2_000)
        }
      } catch (caught) {
        if (cancelled) return
        setLoading(false)
        setError(caught instanceof Error ? caught.message : String(caught))
      }
    }

    void tick()
    return () => {
      cancelled = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [csrf, threadId, runId])

  const active = isActiveRun(run?.state)

  return (
    <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
      <div className="mc-overlay" onClick={() => onCloseRef.current()} aria-hidden="true" />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="mc-run-detail-title"
        data-testid="run-detail"
        className="mc-panel-raised relative z-50 max-h-[85dvh] w-full max-w-2xl overflow-y-auto p-5 shadow-[var(--mc-shadow-overlay)]"
      >
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h3 id="mc-run-detail-title" className="mc-card-title">
              Run detail
            </h3>
            <p className="mc-caption mt-1 break-all">
              {threadId} / {runId}
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            className="mc-btn min-h-11"
            onClick={() => onCloseRef.current()}
          >
            Close run detail
          </button>
        </div>

        {loading && !run ? (
          <LoadingBlock label="Loading run…" />
        ) : error && !run ? (
          <div className="mt-3">
            <ErrorBlock title="Run detail unavailable" detail={error} />
          </div>
        ) : run ? (
          <>
            <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
              <Row label="State" value={run.state} />
              <Row label="Participants" value={(run.participant_agent_ids ?? []).join(', ') || '—'} />
              <Row
                label="Current agent"
                value={run.current_agent_id ?? 'Not reported'}
              />
              <Row
                label="Completed turns"
                value={typeof run.completed_turns === 'number' ? String(run.completed_turns) : 'Not reported'}
              />
              <Row label="Stop requested" value={run.stop_requested ? 'yes' : 'no'} />
              <Row label="Updated" value={formatDateTime(run.updated_at ?? null, true)} />
            </dl>
            {active ? <p className="mc-caption mt-2" role="status">Run is {String(run.state).toLowerCase()} — polling for new events…</p> : null}
            {error ? (
              <div className="mt-3">
                <ErrorBlock title="Run update failed" detail={error} />
              </div>
            ) : null}
            <div className="mt-4 border-t border-line pt-3">
              <div className="mc-label mb-2">Events ({events.length})</div>
              {events.length === 0 ? (
                <EmptyState
                  title="No events yet"
                  detail="Events appear here as the run progresses."
                />
              ) : (
                <ol className="divide-y divide-line">
                  {events.map((event, index) => (
                    <li key={event.id ?? event.sequence ?? index} className="py-2.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="mc-value text-[11px] text-text-3">
                          #{event.sequence ?? index + 1}
                        </span>
                        {event.kind ? <Badge tone="muted">{event.kind}</Badge> : null}
                        <span className="mc-value text-[11px] text-text-3">
                          {formatDateTime(event.created_at ?? null, true)}
                        </span>
                      </div>
                      {event.safe_summary ? (
                        <p className="mt-1 whitespace-pre-wrap break-words text-xs text-text-1">
                          {event.safe_summary}
                        </p>
                      ) : null}
                      <p className="mc-caption mt-1 flex flex-wrap gap-x-3 gap-y-0.5">
                        {event.agent_id ? <span>agent: {event.agent_id}</span> : null}
                        {event.target_agent_id ? <span>target: {event.target_agent_id}</span> : null}
                        {event.message_id ? <span>message: {event.message_id}</span> : null}
                        {event.task_id ? <span>task: {event.task_id}</span> : null}
                        {event.evidence_id ? <span>evidence: {event.evidence_id}</span> : null}
                      </p>
                    </li>
                  ))}
                </ol>
              )}
            </div>
          </>
        ) : null}
      </div>
    </div>
  )
}
