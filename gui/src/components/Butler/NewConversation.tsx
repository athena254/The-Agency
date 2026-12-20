/* New conversation panel: Butler (default), one direct agent, or a bounded group. */

import { useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Plus } from 'lucide-react'
import {
  availabilityReason,
  canShareThread,
  createConversation,
  newRequestId,
  submitTurn,
  type AgentCandidate,
  workspaceErrorReason,
} from '../../api/conversation'
import { useCsrf } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { draftKey, useButler } from '../../stores/butler'
import { scopeKey, useAgentDirectory, useScope, useWorkspaceContext } from './queries'

type Kind = 'butler' | 'direct' | 'group'

/** One-line excerpt for a thread title: no control characters, bounded. */
function safeThreadTitle(message: string): string {
  const clean = [...message]
    .map((char) => {
      const code = char.charCodeAt(0)
      return code < 32 || code === 127 ? ' ' : char
    })
    .join('')
    .replace(/\s+/g, ' ')
    .trim()
  if (!clean) return ''
  return clean.length > 80 ? `${clean.slice(0, 77)}…` : clean
}

export function NewConversation({
  compact,
  onCreated,
  onCancel,
  onBusyChange,
}: {
  compact: boolean
  onCreated: (threadId: string) => void
  onCancel: () => void
  onBusyChange?: (busy: boolean) => void
}) {
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const directTarget = useButler((s) => s.directTarget)
  const agentsQuery = useAgentDirectory(csrf, token)
  const contextQuery = useWorkspaceContext()
  const scope = useScope()
  const queryClient = useQueryClient()
  const requestId = useRef(newRequestId())
  // Separate stable IDs per intent: the thread and its first message are two
  // writes. A retry of the message never creates a second thread.
  const taskRequestId = useRef(newRequestId())
  const taskIntent = useRef('')
  const createdThreadId = useRef<string | null>(null)
  const canShare = canShareThread(contextQuery.data)

  const [visibility, setVisibility] = useState<'private' | 'workspace' | 'members'>('private')
  const [memberIds, setMemberIds] = useState<string[]>([])
  const [kind, setKind] = useState<Kind>(directTarget ? 'direct' : 'butler')
  const [title, setTitle] = useState(
    directTarget?.agentName ? `Conversation with ${directTarget.agentName}` : '',
  )
  const [firstMessage, setFirstMessage] = useState('')
  const [directId, setDirectId] = useState(directTarget?.agentId ?? '')
  const [groupIds, setGroupIds] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [replayed, setReplayed] = useState(false)
  // The thread exists but its first message was not admitted: one safe action.
  const [partial, setPartial] = useState<{ threadId: string; message: string } | null>(null)

  const agents = agentsQuery.data?.agents ?? []
  const eligible = agents.filter((agent) => agent.canMessage)
  const chosen = kind === 'direct' ? eligible.filter((a) => a.id === directId) : eligible.filter((a) => groupIds.includes(a.id))
  const visibilityReady =
    visibility === 'private' ||
    (canShare &&
      Boolean(scope.workspaceId) &&
      (visibility === 'workspace' || (visibility === 'members' && memberIds.length > 0)))
  const ready =
    Boolean(token && csrf) &&
    !busy &&
    visibilityReady &&
    (kind === 'butler' || (kind === 'direct' ? Boolean(directId) : groupIds.length >= 2 && groupIds.length <= 4)) &&
    (kind !== 'group' || Boolean(title.trim()))

  const create = async () => {
    if (!ready) return
    setBusy(true)
    onBusyChange?.(true)
    setError(null)
    setReplayed(false)
    const message = firstMessage.trim()
    const name =
      title.trim() ||
      (kind === 'butler'
        ? safeThreadTitle(message) || 'Butler conversation'
        : kind === 'direct'
          ? `Conversation with ${chosen[0]?.name ?? 'agent'}`
          : 'Butler conversation')
    try {
      let threadId = createdThreadId.current
      if (!threadId) {
        const result = await createConversation(csrf, {
          request_id: requestId.current,
          title: name,
          kind,
          participant_agent_ids: kind === 'butler' ? undefined : chosen.map((agent) => agent.id),
          visibility,
          shared_with_principal_ids: visibility === 'members' ? memberIds : undefined,
          workspace_id: visibility === 'private' ? undefined : (scope.workspaceId ?? undefined),
        })
        setReplayed(result.request.replayed)
        createdThreadId.current = result.thread.id
        threadId = result.thread.id
        await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'threads') })
      }
      if (kind === 'butler' && message) {
        // A changed message is a new intent; an unchanged one keeps its ID so
        // a retry can never create a second durable task.
        if (taskIntent.current !== message) {
          taskIntent.current = message
          taskRequestId.current = newRequestId()
        }
        try {
          await submitTurn(csrf, {
            request_id: taskRequestId.current,
            thread_id: threadId,
            message,
          })
        } catch (err) {
          setPartial({ threadId, message })
          setError(
            `The conversation was created, but its first message was not admitted: ${availabilityReason(err)}`,
          )
          return
        }
      }
      onCreated(threadId)
    } catch (err) {
      setError(
        `${kind === 'butler' ? 'Could not create the conversation' : 'Conversation with participants is unavailable'}: ${availabilityReason(err)}`,
      )
    } finally {
      setBusy(false)
      onBusyChange?.(false)
    }
  }

  const openPartial = () => {
    if (!partial) return
    // Keep the message as a draft and open the thread that already exists:
    // the one safe recovery, with no automatic second submission.
    useButler
      .getState()
      .setDraft(draftKey(scope.session, scope.workspace, partial.threadId), { text: partial.message })
    onCreated(partial.threadId)
  }

  const toggleGroup = (agent: AgentCandidate) => {
    setGroupIds((current) =>
      current.includes(agent.id)
        ? current.filter((id) => id !== agent.id)
        : current.length < 4
          ? [...current, agent.id]
          : current,
    )
  }

  return (
    <div className="space-y-3 p-4">
      <div className="flex items-center gap-2">
        <h3
          id={compact ? 'butler-new-conversation-title' : 'page-new-conversation-title'}
          className="mc-card-title flex-1"
          tabIndex={-1}
          data-autofocus
        >
          New conversation
        </h3>
        <button type="button" className="mc-btn" onClick={onCancel} disabled={busy}>
          Cancel
        </button>
      </div>

      <div className="flex flex-wrap gap-1" role="group" aria-label="Conversation kind">
        {(['butler', 'direct', 'group'] as Kind[]).map((value) => (
          <button
            key={value}
            type="button"
            className={`mc-btn ${kind === value ? 'mc-btn-primary' : ''}`}
            aria-pressed={kind === value}
            onClick={() => setKind(value)}
          >
            {value === 'butler' ? 'Butler' : value === 'direct' ? 'Direct agent' : 'Group'}
          </button>
        ))}
      </div>

      <fieldset data-testid="thread-visibility-options">
        <legend className="mc-label mb-1">Visibility</legend>
        {([
          ['private', 'Private — only you'],
          ['workspace', 'Workspace — authorized members'],
          ['members', 'Named members'],
        ] as const).map(([value, label]) => (
          <label key={value} className="mt-1 flex items-center gap-2 text-xs text-text-2">
            <input
              type="radio"
              name={compact ? 'butler-visibility' : 'page-visibility'}
              checked={visibility === value}
              disabled={value !== 'private' && !canShare}
              onChange={() => setVisibility(value)}
            />
            {label}
          </label>
        ))}
        {!canShare ? (
          <p className="mc-caption mt-1">
            {contextQuery.isError
              ? `Workspace context unavailable: ${workspaceErrorReason(contextQuery.error)}`
              : scope.workspaceId
                ? 'Your workspace role cannot share threads.'
                : 'No shared workspace is selected; new threads stay private.'}
          </p>
        ) : null}
      </fieldset>

      {visibility === 'members' ? (
        <fieldset>
          <legend className="mc-label mb-1">Share with named members</legend>
          {(contextQuery.data?.members ?? []).length ? (
            contextQuery.data?.members.map((member) => (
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
                {member.role ? <span className="mc-caption">· {member.role}</span> : null}
              </label>
            ))
          ) : (
            <p className="mc-caption">No named members are reported by this server.</p>
          )}
        </fieldset>
      ) : null}

      {kind === 'direct' ? (
        <div>
          <label className="mc-label mb-1 block" htmlFor={compact ? 'butler-direct-agent' : 'page-direct-agent'}>
            Agent
          </label>
          <select
            id={compact ? 'butler-direct-agent' : 'page-direct-agent'}
            className="mc-select"
            value={directId}
            onChange={(event) => setDirectId(event.target.value)}
          >
            <option value="">Choose an eligible agent</option>
            {eligible.map((agent) => (
              <option key={agent.id} value={agent.id}>
                {agent.name} · {agent.activity}
              </option>
            ))}
          </select>
          {directTarget && !eligible.some((a) => a.id === directTarget.agentId) ? (
            <p className="mc-caption mt-1">
              {eligible.length === 0
                ? 'No eligible agents are reported by this server.'
                : (agents.find((a) => a.id === directTarget.agentId)?.reason ??
                  'This agent cannot receive direct messages.')}
            </p>
          ) : null}
        </div>
      ) : null}

      {kind === 'group' ? (
        <fieldset>
          <legend className="mc-label mb-1">Participants (2–4 distinct agents)</legend>
          <div className="max-h-32 space-y-1 overflow-y-auto">
            {eligible.length === 0 ? (
              <p className="mc-caption">No eligible agents are reported by this server.</p>
            ) : (
              eligible.map((agent) => (
                <label key={agent.id} className="flex items-center gap-2 text-xs text-text-2">
                  <input
                    type="checkbox"
                    checked={groupIds.includes(agent.id)}
                    onChange={() => toggleGroup(agent)}
                  />
                  {agent.name}
                  <span className="mc-caption">· {agent.activity}</span>
                </label>
              ))
            )}
          </div>
        </fieldset>
      ) : null}

      {kind !== 'butler' ? (
        <div>
          <label className="mc-label mb-1 block" htmlFor={compact ? 'butler-new-title' : 'page-new-title'}>
            Title {kind === 'group' ? '(required)' : '(optional)'}
          </label>
          <input
            id={compact ? 'butler-new-title' : 'page-new-title'}
            className="mc-input"
            value={title}
            placeholder={kind === 'group' ? 'What is this group working on?' : 'Conversation title'}
            onChange={(event) => setTitle(event.target.value)}
          />
        </div>
      ) : (
        <div>
          <label className="mc-label mb-1 block" htmlFor={compact ? 'butler-first-message' : 'page-first-message'}>
            First message (optional)
          </label>
          <textarea
            id={compact ? 'butler-first-message' : 'page-first-message'}
            data-testid="new-conversation-first-message"
            className="mc-textarea"
            rows={2}
            maxLength={8000}
            value={firstMessage}
            placeholder="Ask Butler something; the conversation is titled from it"
            onChange={(event) => {
              setFirstMessage(event.target.value)
              setPartial(null)
            }}
          />
          <p className="mc-caption mt-1">
            The conversation is created first, then this message is sent as a separate task.
            If only the message fails, the conversation is kept.
          </p>
        </div>
      )}

      <div className="border border-line px-3 py-2 text-xs text-text-2">
        <div className="mc-label mb-1">Before creating</div>
        <div>Participants: {chosen.length ? chosen.map((a) => a.name).join(', ') : 'Butler'}</div>
        <div>
          Who can see:{' '}
          {visibility === 'private'
            ? 'only you'
            : visibility === 'workspace'
              ? 'authorized members of the selected workspace'
              : (contextQuery.data?.members ?? [])
                  .filter((member) => memberIds.includes(member.id))
                  .map((member) => member.name)
                  .join(', ') || 'choose at least one named member'}
        </div>
        <div>
          Context they can see: this thread&apos;s shared transcript and its authorized scope.
          Private threads, credentials and unrelated memory stay outside.
        </div>
        {!agentsQuery.data?.available && kind !== 'butler' ? (
          <div className="mc-caption mt-1">
            Agent eligibility: {agentsQuery.data?.reason ?? 'Owner-scoped eligibility is unavailable.'}
          </div>
        ) : null}
      </div>

      {error ? (
        <div className="mc-notice mc-notice-warning" role="alert">
          <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
          <span>{error}</span>
          {partial ? (
            <button type="button" className="mc-btn ml-auto flex-none" onClick={openPartial}>
              Open conversation
            </button>
          ) : null}
        </div>
      ) : null}
      {replayed ? (
        <p className="mc-caption" role="status">
          Replayed: this request ID already produced the conversation.
        </p>
      ) : null}

      <button
        type="button"
        className="mc-btn mc-btn-primary w-full justify-center"
        onClick={() => void create()}
        disabled={!ready}
        aria-busy={busy}
      >
        <Plus size={13} aria-hidden="true" />
        {busy ? 'Creating…' : 'Create conversation'}
      </button>
    </div>
  )
}
