/* Compact window header: back, title/connection, full page, minimize/close. */

import { ArrowLeft, ExternalLink, Minus, X } from 'lucide-react'
import type { ConversationThread } from '../../api/conversation'
import { useAuth } from '../../stores/auth'
import { connectionOf } from './labels'
import { useWorkspaceLabel } from './queries'

export function ButlerHeader({
  thread,
  inThread,
  sheet,
  hasError,
  onBack,
  onOpenFull,
  onMinimize,
}: {
  thread: ConversationThread | null
  inThread: boolean
  sheet: boolean
  hasError: boolean
  onBack: () => void
  onOpenFull: () => void
  onMinimize: () => void
}) {
  const token = useAuth((s) => s.ownerToken)
  const connection = connectionOf(token, hasError)
  const workspace = useWorkspaceLabel()

  return (
    <header
      data-testid="butler-header"
      className="flex flex-none items-center gap-2 border-b border-line bg-ink-1 px-3 py-2"
    >
      {inThread ? (
        <button type="button" className="mc-btn flex-none" onClick={onBack}>
          <ArrowLeft size={13} aria-hidden="true" /> Threads
        </button>
      ) : null}
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-semibold text-text-1">
          {inThread ? (thread?.title ?? 'Conversation') : 'Butler'}
        </div>
        <div className="mt-0.5 flex items-center gap-1.5">
          <span
            className={`mc-status-dot ${
              connection.state === 'connected'
                ? 'bg-green'
                : connection.state === 'sign-in'
                  ? 'bg-amber'
                  : 'bg-red'
            }`}
            aria-hidden="true"
          />
          <span className="mc-caption truncate">
            {connection.label} · {workspace.label}
          </span>
        </div>
        {!workspace.available && workspace.detail ? (
          <p className="mc-caption truncate text-amber">{workspace.detail}</p>
        ) : null}
      </div>
      <button
        type="button"
        data-testid="butler-open-full"
        className="mc-btn flex-none"
        onClick={onOpenFull}
        aria-label="Open full page"
      >
        <ExternalLink size={13} aria-hidden="true" />
        <span className="hidden sm:inline">Open full page</span>
      </button>
      <button
        type="button"
        data-testid="butler-minimize"
        className="mc-icon-btn flex-none"
        onClick={onMinimize}
        aria-label={sheet ? 'Close Butler' : 'Minimize Butler'}
      >
        {sheet ? <X size={15} aria-hidden="true" /> : <Minus size={15} aria-hidden="true" />}
      </button>
    </header>
  )
}
