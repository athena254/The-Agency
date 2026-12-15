/* Who can see a thread, and an explicit confirm step before changing it. */

import { useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ShieldCheck } from 'lucide-react'
import {
  availabilityReason,
  canShareThread,
  newRequestId,
  setThreadVisibility,
  workspaceErrorReason,
  type ConversationThread,
} from '../../api/conversation'
import { isPilotAuthFailure, pilotErrorMessage, useCsrf } from '../../api/pilot'
import { PilotError, useAuth } from '../../stores/auth'
import { useButler } from '../../stores/butler'
import { scopeKey, useScope, useWorkspaceContext } from './queries'
import { useModalDialog } from '../ui'
import { sharedIds, viewerDescription, visibilityLabel } from './labels'

type Target = 'private' | 'workspace' | 'members'

function targetOf(value: string | null | undefined): Target {
  if (value === 'workspace') return 'workspace'
  if (value === 'members' || value === 'shared') return 'members'
  return 'private'
}

export function ThreadVisibility({ thread }: { thread: ConversationThread }) {
  const csrf = useCsrf()
  const scope = useScope()
  const contextQuery = useWorkspaceContext()
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const setAnnouncement = useButler((s) => s.setAnnouncement)
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [target, setTarget] = useState<Target>('private')
  const [memberIds, setMemberIds] = useState<string[]>([])
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestId = useRef(newRequestId())
  const firstChoice = useRef<HTMLInputElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  const canShare = canShareThread(contextQuery.data)
  const current = visibilityLabel(thread)
  const context = contextQuery.data
  const sharedNames = sharedIds(thread).map(
    (id) => context?.members.find((member) => member.id === id)?.name ?? id,
  )

  // Shared modal discipline: seed focus on the first visibility choice,
  // trap Tab, inert the background, Escape (capture phase, so the outer
  // Butler sheet does not also close) cancels unless busy, and focus
  // returns to the Change visibility trigger on close.
  useModalDialog(dialogRef, {
    active: open,
    initialFocusRef: firstChoice,
    onEscape: () => {
      if (busy) return
      setOpen(false)
    },
  })

  const openDialog = () => {
    setTarget(targetOf(thread.visibility))
    setMemberIds(sharedIds(thread))
    setReason('')
    setError(null)
    requestId.current = newRequestId()
    setOpen(true)
  }

  const apply = async () => {
    if (!canShare || busy || target === targetOf(thread.visibility)) return
    if (target === 'members' && memberIds.length === 0) return
    if (!reason.trim()) return
    setBusy(true)
    setError(null)
    try {
      await setThreadVisibility(csrf, thread.id, {
        request_id: requestId.current,
        visibility: target,
        shared_with_principal_ids: target === 'members' ? memberIds : undefined,
        workspace_id: scope.workspaceId ?? undefined,
        reason: reason.trim(),
      })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'threads') })
      setAnnouncement(`Thread visibility changed to ${target}.`)
      setOpen(false)
      trigger.current?.focus()
    } catch (err) {
      if (!scope.workspaceId && isPilotAuthFailure(err)) {
        setAuthNotice(pilotErrorMessage(err))
        setOwnerToken(null)
      }
      if (err instanceof PilotError && err.status === 409) {
        void queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'threads') })
      }
      setError(
        scope.workspaceId ? workspaceErrorReason(err) : availabilityReason(err),
      )
    } finally {
      setBusy(false)
    }
  }

  const effect =
    target === 'private'
      ? 'Only you will be able to open this thread.'
      : target === 'workspace'
        ? `Authorized members of ${context?.name ?? 'the selected workspace'} will be able to open this thread.`
        : `Only ${memberIds.map((id) => context?.members.find((m) => m.id === id)?.name ?? id).join(', ')} will be able to open this thread.`

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-line bg-ink-2 px-3 py-1.5" data-testid="thread-visibility-control">
      <span className="mc-label">Visibility</span>
      <span className="mc-badge">{current}</span>
      <span className="mc-caption min-w-0 flex-1 truncate" title={sharedNames.join(', ')}>
        {viewerDescription(thread, context)}
      </span>
      {canShare ? (
        <button ref={trigger} type="button" className="mc-btn flex-none" onClick={openDialog}>
          Change visibility
        </button>
      ) : (
        <span className="mc-caption flex-none">
          {contextQuery.isError
            ? `Changes unavailable: ${workspaceErrorReason(contextQuery.error)}`
            : 'Visibility changes require workspace authorization.'}
        </span>
      )}

      {open ? (
        <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
          <div className="mc-overlay" onClick={() => !busy && setOpen(false)} aria-hidden="true" />
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="thread-visibility-title"
            aria-describedby="thread-visibility-effect"
            data-testid="thread-visibility-dialog"
            className="mc-panel-raised relative z-50 w-full max-w-md space-y-3 p-4 shadow-[var(--mc-shadow-overlay)]"
          >
            <h3 id="thread-visibility-title" className="mc-card-title">
              Change thread visibility
            </h3>
            <p className="mc-body" id="thread-visibility-effect">Who can see: {viewerDescription(thread, context)}.</p>
            <fieldset>
              <legend className="mc-label">New visibility</legend>
              {([
                ['private', 'Private — only you'],
                ['workspace', 'Workspace — authorized members'],
                ['members', 'Named members'],
              ] as const).map(([value, label], index) => (
                <label key={value} className="mt-1 flex items-center gap-2 text-xs text-text-2">
                  <input
                    ref={index === 0 ? firstChoice : undefined}
                    type="radio"
                    name={`visibility-${thread.id}`}
                    checked={target === value}
                    onChange={() => setTarget(value)}
                  />
                  {label}
                </label>
              ))}
            </fieldset>
            {target === 'members' ? (
              <fieldset>
                <legend className="mc-label">Named members</legend>
                {(context?.members ?? []).length ? (
                  context?.members.map((member) => (
                    <label key={member.id} className="mt-1 flex items-center gap-2 text-xs text-text-2">
                      <input
                        type="checkbox"
                        checked={memberIds.includes(member.id)}
                        onChange={() =>
                          setMemberIds((current) =>
                            current.includes(member.id)
                              ? current.filter((id) => id !== member.id)
                              : [...current, member.id],
                          )
                        }
                      />
                      {member.name}
                    </label>
                  ))
                ) : (
                  <p className="mc-caption">No named members are reported by this server.</p>
                )}
              </fieldset>
            ) : null}
            <div>
              <label className="mc-label mb-1 block" htmlFor={`visibility-reason-${thread.id}`}>
                Reason for this change
              </label>
              <input
                id={`visibility-reason-${thread.id}`}
                className="mc-input"
                value={reason}
                maxLength={500}
                placeholder="Why this visibility change is needed"
                onChange={(event) => setReason(event.target.value)}
              />
            </div>
            <div className="mc-panel flex items-start gap-2 px-3 py-2 text-xs text-text-2">
              <ShieldCheck size={14} className="mt-0.5 flex-none text-signal-strong" aria-hidden="true" />
              <div>
                <div>{effect}</div>
                <div className="mc-caption mt-1">
                  Agent membership grants access to approved run context only; private memory and
                  artifacts stay private. Existing messages do not move.
                </div>
              </div>
            </div>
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
                onClick={() => void apply()}
                disabled={
                  busy ||
                  !reason.trim() ||
                  target === targetOf(thread.visibility) ||
                  (target === 'members' && memberIds.length === 0)
                }
                aria-busy={busy}
              >
                {busy ? 'Changing…' : 'Change visibility'}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  )
}
