/*
  Butler shell state.

  React Query owns server state; this store owns only window state, the active
  selection and recoverable drafts/submissions. One state shape drives both
  the compact window and the full Threads page.
*/

import { create } from 'zustand'

export interface ButlerDraft {
  text: string
  /** 'butler' for the coordinator, otherwise a stable agent ID. */
  recipientId: string | null
  recipientName?: string | null
  replyTo: string | null
  replyPreview?: string | null
}

export interface PendingSubmission {
  requestId: string
  threadId: string
  body: string
  state: 'sending' | 'queued' | 'ambiguous'
  /** What was sent: an ordinary turn or the bounded integer calculation. */
  kind?: 'turn' | 'calculation'
  /** The admitted expression for a calculation (body holds the same text). */
  expression?: string
  targetAgentId?: string
  replyToMessageId?: string
  taskId?: string
  serverState?: string
  error?: string
  /** Submission was rejected with HTTP 409; the draft text is preserved. */
  conflict?: boolean
}

export interface DirectTarget {
  agentId: string
  agentName?: string
}

interface ButlerState {
  open: boolean
  view: 'directory' | 'thread'
  selectedThreadId: string | null
  drafts: Record<string, ButlerDraft>
  submissions: Record<string, PendingSubmission>
  directTarget: DirectTarget | null
  newConversationOpen: boolean
  announcement: string
  openButler: () => void
  minimize: () => void
  close: () => void
  toggle: () => void
  selectThread: (threadId: string) => void
  /** URL-driven selection on the full page: no popout side effect. */
  setActiveThread: (threadId: string | null) => void
  showDirectory: () => void
  setDraft: (threadId: string, patch: Partial<ButlerDraft>) => void
  clearDraft: (threadId: string) => void
  setDirectTarget: (target: DirectTarget | null) => void
  setNewConversationOpen: (open: boolean) => void
  recordSubmission: (submission: PendingSubmission) => void
  patchSubmission: (requestId: string, patch: Partial<PendingSubmission>) => void
  removeSubmission: (requestId: string) => void
  setAnnouncement: (text: string) => void
  clearAll: () => void
  /** Called by the Agents page: open Butler with a direct agent preselected. */
  startDirectMessage: (agentId: string, agentName?: string) => void
}

const EMPTY_DRAFT: ButlerDraft = {
  text: '',
  recipientId: null,
  recipientName: null,
  replyTo: null,
  replyPreview: null,
}

/** Drafts are keyed by non-secret session, workspace and thread only. */
export function draftKey(principal: string, workspace: string, threadId: string): string {
  return `${principal}\u0000${workspace}\u0000${threadId}`
}

export const useButler = create<ButlerState>((set) => ({
  open: false,
  view: 'directory',
  selectedThreadId: null,
  drafts: {},
  submissions: {},
  directTarget: null,
  newConversationOpen: false,
  announcement: '',
  openButler: () => set({ open: true }),
  minimize: () => set({ open: false }),
  close: () => set({ open: false }),
  toggle: () => set((state) => ({ open: !state.open })),
  selectThread: (threadId) =>
    set({ selectedThreadId: threadId, view: 'thread', directTarget: null, open: true }),
  setActiveThread: (threadId) =>
    set({ selectedThreadId: threadId, view: threadId ? 'thread' : 'directory' }),
  showDirectory: () => set({ view: 'directory', selectedThreadId: null }),
  setDraft: (threadId, patch) =>
    set((state) => ({
      drafts: {
        ...state.drafts,
        [threadId]: { ...(state.drafts[threadId] ?? EMPTY_DRAFT), ...patch },
      },
    })),
  clearDraft: (threadId) =>
    set((state) => {
      const drafts = { ...state.drafts }
      delete drafts[threadId]
      return { drafts }
    }),
  setDirectTarget: (directTarget) => set({ directTarget }),
  setNewConversationOpen: (newConversationOpen) => set({ newConversationOpen }),
  recordSubmission: (submission) =>
    set((state) => ({ submissions: { ...state.submissions, [submission.requestId]: submission } })),
  patchSubmission: (requestId, patch) =>
    set((state) => {
      const current = state.submissions[requestId]
      if (!current) return state
      return { submissions: { ...state.submissions, [requestId]: { ...current, ...patch } } }
    }),
  removeSubmission: (requestId) =>
    set((state) => {
      const submissions = { ...state.submissions }
      delete submissions[requestId]
      return { submissions }
    }),
  setAnnouncement: (announcement) => set({ announcement }),
  clearAll: () =>
    set({
      selectedThreadId: null,
      view: 'directory',
      drafts: {},
      submissions: {},
      directTarget: null,
      newConversationOpen: false,
    }),
  startDirectMessage: (agentId, agentName) =>
    set({
      open: true,
      view: 'directory',
      selectedThreadId: null,
      directTarget: { agentId, agentName },
      newConversationOpen: true,
    }),
}))
