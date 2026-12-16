/* Bounded multi-agent run request for group threads (server-backed only). */

import { useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Users } from 'lucide-react'
import {
  availabilityReason,
  newRequestId,
  startCollaborationRun,
  type RunSummary,
} from '../../api/conversation'
import { useCsrf } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { useModalDialog } from '../ui'
import { scopeKey, useScope } from './queries'

export function StartCollaboration({
  threadId,
  participants,
}: {
  threadId: string
  participants: { id: string; name: string }[]
}) {
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const scope = useScope()
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [goal, setGoal] = useState('')
  const [ids, setIds] = useState<string[]>(participants.map((p) => p.id))
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<RunSummary | null>(null)
  const [error, setError] = useState<string | null>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const goalInput = useRef<HTMLInputElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  // Shared modal discipline: seed focus on the goal field, trap Tab, inert
  // the background, Escape cancels, focus returns to the trigger.
  useModalDialog(dialogRef, {
    active: open,
    initialFocusRef: goalInput,
    onEscape: () => setOpen(false),
  })

  const start = async () => {
    if (!goal.trim() || ids.length < 2 || busy) return
    setBusy(true)
    setError(null)
    try {
      const run = await startCollaborationRun(csrf, threadId, {
        request_id: newRequestId(),
        goal: goal.trim(),
        initial_agent_ids: ids,
      })
      setResult(run)
      void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'runs', threadId) })
      setOpen(false)
    } catch (err) {
      setError(`Collaboration runs are unavailable: ${availabilityReason(err)}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="border-t border-line px-3 py-2">
      <button
        ref={trigger}
        type="button"
        className="mc-btn w-full justify-center"
        onClick={() => setOpen(true)}
        aria-expanded={open}
      >
        <Users size={13} aria-hidden="true" /> Start collaboration
      </button>
      {result ? (
        <p className="mc-caption mt-1" role="status">
          Run {result.id} · {result.state}. Participant turns are recorded in the server run.
        </p>
      ) : null}

      {open ? (
        <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
          <div className="mc-overlay" onClick={() => !busy && setOpen(false)} aria-hidden="true" />
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="start-collaboration-title"
            className="mc-panel-raised relative z-50 w-full max-w-md space-y-3 p-4 shadow-[var(--mc-shadow-overlay)]"
          >
            <h3 id="start-collaboration-title" className="mc-card-title">Start collaboration</h3>
            <div>
              <label className="mc-label mb-1 block" htmlFor={`collab-goal-${threadId}`}>
                Goal
              </label>
              <input
                ref={goalInput}
                id={`collab-goal-${threadId}`}
                className="mc-input"
                value={goal}
                placeholder="What should the agents accomplish?"
                onChange={(event) => setGoal(event.target.value)}
              />
            </div>
            <fieldset>
              <legend className="mc-label">Ordered initial participants</legend>
              {participants.map((participant) => (
                <label key={participant.id} className="mt-1 flex items-center gap-2 text-xs text-text-2">
                  <input
                    type="checkbox"
                    checked={ids.includes(participant.id)}
                    onChange={() =>
                      setIds((current) =>
                        current.includes(participant.id)
                          ? current.filter((id) => id !== participant.id)
                          : [...current, participant.id],
                      )
                    }
                  />
                  {participant.name}
                </label>
              ))}
              <p className="mc-caption mt-1">
                No duplicate participants: the server refuses repeated directed handoffs.
              </p>
            </fieldset>
            {error ? (
              <div className="mc-notice mc-notice-warning" role="alert">
                <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
                <span>{error}</span>
              </div>
            ) : null}
            <div className="flex justify-end gap-2">
              <button type="button" className="mc-btn" onClick={() => setOpen(false)} disabled={busy}>
                Cancel
              </button>
              <button
                type="button"
                className="mc-btn mc-btn-primary"
                onClick={() => void start()}
                disabled={!token || !csrf || ids.length < 2 || !goal.trim() || busy}
              >
                Confirm and start run
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}
