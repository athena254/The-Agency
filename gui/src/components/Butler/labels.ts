/* Labels shared by the directory, transcript and composer. */

import type {
  AgentCandidate,
  ConversationMessage,
  ConversationThread,
  WorkspaceContext,
} from '../../api/conversation'
import type { CalculatorReceipt, VerificationView } from '../../api/pilot'
import { formatDateTime } from '../../lib/format'
import { agentName } from './queries'

export type VisibleKind = 'Butler' | 'Direct' | 'Group' | 'Unknown'

export function visibleKind(thread: ConversationThread | null | undefined): VisibleKind {
  if (!thread) return 'Unknown'
  if (thread.kind === 'direct') return 'Direct'
  if (thread.kind === 'group') return 'Group'
  if (thread.kind === 'butler') return 'Butler'
  if ((thread.participant_agent_ids?.length ?? 0) >= 2) return 'Group'
  if ((thread.participant_agent_ids?.length ?? 0) === 1) return 'Direct'
  return 'Butler'
}

export function participantsOf(
  thread: ConversationThread | null | undefined,
  agents: AgentCandidate[],
): { id: string; name: string }[] {
  const ids = thread?.participant_agent_ids ?? []
  return ids.map((id) => {
    const provided =
      Array.isArray(thread?.participant_names)
        ? thread.participant_names[ids.indexOf(id)]
        : thread?.participant_names?.[id]
    return { id, name: provided || agentName(agents, id) || id }
  })
}

export function activityOf(thread: ConversationThread): string {
  return formatDateTime(thread.latest_activity_at ?? thread.updated_at ?? null, true)
}

export type VisibilityFilter = 'All accessible' | 'Mine' | 'Shared with me'
export const VISIBILITY_FILTERS: VisibilityFilter[] = ['All accessible', 'Mine', 'Shared with me']

export function visibilityLabel(thread: ConversationThread | null | undefined): string {
  const value = thread?.visibility?.toLowerCase()
  if (value === 'private') return 'Private'
  if (value === 'workspace') return 'Workspace'
  if (value === 'members' || value === 'shared' || value === 'shared_with_members') return 'Shared'
  return 'Unknown'
}

export function sharedIds(thread: ConversationThread): string[] {
  return thread.shared_with_principal_ids ?? thread.shared_with ?? []
}

export function hasVisibilityMetadata(thread: ConversationThread): boolean {
  return Boolean(
    thread.visibility ||
      thread.is_owner !== undefined ||
      thread.owner_principal_id ||
      thread.owner_human_id ||
      thread.shared_with_me !== undefined ||
      sharedIds(thread).length > 0,
  )
}

export function isMine(thread: ConversationThread, principalId: string | null): boolean {
  if (thread.is_owner === true) return true
  return Boolean(
    principalId &&
      (thread.owner_principal_id === principalId || thread.owner_human_id === principalId),
  )
}

export function sharedWithMe(thread: ConversationThread, principalId: string | null): boolean {
  if (thread.shared_with_me === true) return true
  return Boolean(principalId && sharedIds(thread).includes(principalId))
}

export function matchesVisibility(
  thread: ConversationThread,
  filter: VisibilityFilter,
  principalId: string | null,
): boolean {
  if (filter === 'All accessible') return true
  return filter === 'Mine' ? isMine(thread, principalId) : sharedWithMe(thread, principalId)
}

export function viewerDescription(
  thread: ConversationThread,
  context: WorkspaceContext | null | undefined,
): string {
  const label = visibilityLabel(thread)
  if (label === 'Private') return 'Only you can see this thread.'
  if (label === 'Workspace') {
    return `Members of ${context?.name ?? 'this workspace'} with access can see this thread.`
  }
  if (label === 'Shared') {
    const ids = sharedIds(thread)
    const names = ids.map(
      (id) => context?.members.find((member) => member.id === id)?.name ?? id,
    )
    return names.length
      ? `Only ${names.join(', ')} can see this thread.`
      : 'Named members can see this thread; the server did not return their names.'
  }
  return 'The server did not report who can see this thread.'
}

/** Compact audience phrase for a send/relay destination line. */
export function audienceLabel(
  thread: ConversationThread,
  context: WorkspaceContext | null | undefined,
): string {
  const label = visibilityLabel(thread)
  if (label === 'Private') return 'only you'
  if (label === 'Workspace') {
    return `authorized members of ${context?.name ?? 'the selected workspace'}`
  }
  if (label === 'Shared') {
    const names = sharedIds(thread).map(
      (id) => context?.members.find((member) => member.id === id)?.name ?? id,
    )
    return names.length
      ? names.join(', ')
      : 'named members (the server did not return their names)'
  }
  return 'unknown (the server did not report who can see this thread)'
}

export interface AuthorInfo {
  label: string
  kind: 'owner' | 'butler' | 'agent' | 'system'
}

export function authorOf(
  message: ConversationMessage,
  agents: AgentCandidate[],
  participants: { id: string; name: string }[],
): AuthorInfo {
  const declared = message.author_kind
  if (declared === 'owner' || message.role === 'user') {
    return { label: message.author_display_name || 'Owner', kind: 'owner' }
  }
  if (declared === 'system' || message.role === 'system') return { label: 'System', kind: 'system' }
  if (declared === 'butler') return { label: 'Butler', kind: 'butler' }
  if (declared === 'agent') {
    const name =
      message.author_display_name ||
      agentName(agents, message.author_id) ||
      participants.find((p) => p.id === message.author_id)?.name ||
      'Agent'
    return { label: name, kind: 'agent' }
  }
  // Legacy assistant rows predate sender identity.
  if (message.role === 'assistant') return { label: 'Assistant', kind: 'butler' }
  return { label: message.author_display_name || 'Unknown', kind: 'system' }
}

/**
 * Optional executor fields follow the additive wire contract; legacy rows omit
 * them. A structural extension keeps the caller's type unchanged.
 */
interface ExecutorMessage extends ConversationMessage {
  executor_agent_id?: string | null
  executor_kind?: string | null
}

/**
 * Who actually handled a message, kept distinct from the requested recipient.
 * With no executor metadata the honest fallback is an explicit unknown —
 * never the author or the requested recipient presented as the actual
 * executor (MC-P0).
 */
export function executorLabel(
  message: ExecutorMessage,
  agents: AgentCandidate[],
  participants: { id: string; name: string }[],
): string {
  const id = message.executor_agent_id
  if (id) {
    return agentName(agents, id) || participants.find((p) => p.id === id)?.name || id
  }
  const kind = message.executor_kind?.trim()
  if (kind) return kind.charAt(0).toUpperCase() + kind.slice(1)
  return 'Unknown — no executor reported'
}

export function handoffLabel(
  message: ConversationMessage,
  agents: AgentCandidate[],
  participants: { id: string; name: string }[],
): string | null {
  const handoff = message.handoff
  if (!handoff && message.kind !== 'handoff') return null
  const nameOf = (id: string | undefined, fallback: string | undefined) =>
    agentName(agents, id) || participants.find((p) => p.id === id)?.name || fallback || 'Agent'
  const from = nameOf(handoff?.from_agent_id ?? handoff?.from, 'Agent')
  const to = nameOf(handoff?.to_agent_id ?? handoff?.to, 'Agent')
  return `${from} → ${to} · Handoff`
}

/**
 * Plain-English rendering of a failed turn's raw error code. The code itself
 * is never the primary visible text; it stays available via title/aria only.
 */
export function humanizedTurnError(errorCode: string | null | undefined): string {
  const code = (errorCode ?? '').toLowerCase()
  if (code.includes('quota')) {
    return "The model provider's quota is exhausted — wait for it to reset or switch provider, then send again."
  }
  if (code.includes('deadline') || code.includes('timeout') || code.includes('timed_out')) {
    return 'This took too long and was stopped. Try again.'
  }
  if (code.includes('conflict')) {
    return 'Another message was still being processed. Try again in a moment.'
  }
  return 'This message could not be completed.'
}

/**
 * Visible text for a DENIED/FAILED turn: the task view's plain-English
 * `response` when the backend provides one, else the humanized fallback.
 */
export function turnFailureText(input: {
  response?: string | null
  error_code?: string | null
}): string {
  const response = input.response?.trim()
  return response ? response : humanizedTurnError(input.error_code)
}

function receiptText(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

/**
 * The typed calculator receipt bound to this exact task, or null.
 *
 * Every CalculationCard field comes from the receipt; the message text is
 * never parsed to decide what the card says. A receipt for a different task
 * (a stale task id or a late response) is rejected, as is any receipt that
 * does not carry the calculator fields the card renders.
 */
export function calculatorReceiptFor(
  verification: VerificationView | undefined,
  taskId: string | undefined,
): CalculatorReceipt | null {
  if (!taskId || !verification) return null
  const receipt: Partial<CalculatorReceipt> | null = verification.receipt
  if (
    !receipt ||
    !receiptText(receipt.schema_version) ||
    !receiptText(receipt.method) ||
    !receiptText(receipt.task_id) ||
    receipt.task_id !== taskId ||
    !receiptText(receipt.expression) ||
    !receiptText(receipt.criteria_sha256) ||
    !receiptText(receipt.output_sha256) ||
    !receiptText(receipt.expected) ||
    !(receipt.observed === null || receiptText(receipt.observed)) ||
    !['passed', 'failed', 'unable_to_verify'].includes(receipt.status ?? '')
  ) {
    return null
  }
  return receipt as CalculatorReceipt
}

export type ConnectionState = 'connected' | 'sign-in' | 'unavailable'

export function connectionOf(
  token: string | null,
  hasError: boolean,
): { state: ConnectionState; label: string } {
  if (!token) return { state: 'sign-in', label: 'Sign in required' }
  if (hasError) return { state: 'unavailable', label: 'Connection unavailable' }
  return { state: 'connected', label: 'Connected' }
}
