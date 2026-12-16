/* Single global Butler shell: launcher + compact dialog/modal sheet. */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { MessageSquareText } from 'lucide-react'
import { useCsrf } from '../../api/pilot'
import { useAuth } from '../../stores/auth'
import { useButler } from '../../stores/butler'
import type { ConversationThread } from '../../api/conversation'
import { ButlerHeader } from './ButlerHeader'
import { ConversationView } from './ConversationView'
import { ThreadDirectory, type ThreadFilter } from './ThreadDirectory'
import { useThreadPages } from './queries'

export function ButlerHost() {
  const open = useButler((s) => s.open)
  const view = useButler((s) => s.view)
  const selectedThreadId = useButler((s) => s.selectedThreadId)
  const toggle = useButler((s) => s.toggle)
  const minimize = useButler((s) => s.minimize)
  const selectThread = useButler((s) => s.selectThread)
  const showDirectory = useButler((s) => s.showDirectory)
  const clearAll = useButler((s) => s.clearAll)
  const announcement = useButler((s) => s.announcement)
  const setAnnouncement = useButler((s) => s.setAnnouncement)

  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const navigate = useNavigate()
  const location = useLocation()
  const launcher = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)

  const desktop = useMediaQuery('(min-width: 1024px) and (min-height: 660px)')
  const fullScreen = useMediaQuery('(max-width: 600px)')
  const sheet = !desktop
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<ThreadFilter>('All')

  const previousToken = useRef(token)
  useEffect(() => {
    if (previousToken.current !== token) {
      clearAll()
      previousToken.current = token
    }
  }, [token, clearAll])

  // Announce composer confirmations, then clear so an identical message can
  // be announced again later. The live region below stays mounted always.
  useEffect(() => {
    if (!announcement) return
    const timer = window.setTimeout(() => setAnnouncement(''), 4_000)
    return () => window.clearTimeout(timer)
  }, [announcement, setAnnouncement])

  // Directory read + 15s poll only while the window is open; the Threads page
  // mounts its own directory observer when it needs the same query.
  const threads = useThreadPages(csrf, token, open)
  const all = (threads.data?.pages ?? []).flatMap((page) => page.threads ?? [])
  const thread: ConversationThread | null =
    view === 'thread' && selectedThreadId
      ? (all.find((item) => item.id === selectedThreadId) ?? {
          id: selectedThreadId,
          title: `Conversation ${selectedThreadId}`,
        })
      : null

  // The full Threads page is the expanded surface: never two composers.
  const onThreadsPage = location.pathname === '/threads'
  useEffect(() => {
    if (onThreadsPage && open) minimize()
  }, [onThreadsPage, open, minimize])

  const handleMinimize = useCallback(() => {
    minimize()
    launcher.current?.focus()
  }, [minimize])

  const handleOpenFull = () => {
    const id = selectedThreadId
    if (id) selectThread(id)
    minimize()
    navigate(`/threads${id ? `?thread=${encodeURIComponent(id)}` : ''}`)
  }

  const handleLauncher = () => {
    if (onThreadsPage) {
      if (open) minimize()
      window.setTimeout(() => {
        const composer =
          document.querySelector<HTMLTextAreaElement>('[data-testid="thread-composer"]') ??
          document.querySelector<HTMLTextAreaElement>('[data-testid="butler-composer"]')
        composer?.focus({ preventScroll: true })
      }, 0)
      return
    }
    if (open) handleMinimize()
    else toggle()
  }

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (sheet || panel.current?.contains(document.activeElement as Node)) {
        event.preventDefault()
        handleMinimize()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open, sheet, handleMinimize])

  // Modal sheet: focus enters, Tab stays inside, close returns to launcher.
  useEffect(() => {
    if (!open || !sheet) return
    const node = panel.current
    if (!node) return
    const focusables = () =>
      [...node.querySelectorAll<HTMLElement>(
        'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )].filter((element) => element.getClientRects().length > 0)
    focusables()[0]?.focus()
    const trap = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') return
      const list = focusables()
      if (!list.length) return
      const first = list[0]
      const last = list[list.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      } else if (!node.contains(document.activeElement as Node)) {
        event.preventDefault()
        first.focus()
      }
    }
    node.addEventListener('keydown', trap)
    return () => node.removeEventListener('keydown', trap)
  }, [open, sheet])

  // Desktop dialog is non-modal: dock (minimize) only when keyboard focus
  // actually lands underneath the window; the rest of the page stays usable.
  useEffect(() => {
    if (!open || sheet) return
    const onFocusIn = (event: FocusEvent) => {
      const target = event.target as HTMLElement
      // A modal dialog (e.g. the new-conversation portal) owns focus while it
      // is open; minimizing here would unmount the directory hosting it.
      if (target.closest?.('[aria-modal="true"]')) return
      if (panel.current?.contains(target) || launcher.current?.contains(target)) return
      const focused = target.getBoundingClientRect?.()
      const windowRect = panel.current?.getBoundingClientRect()
      if (!focused || !windowRect) return
      const occluded =
        focused.right > windowRect.left &&
        focused.left < windowRect.right &&
        focused.bottom > windowRect.top &&
        focused.top < windowRect.bottom
      if (occluded) minimize()
    }
    document.addEventListener('focusin', onFocusIn)
    return () => document.removeEventListener('focusin', onFocusIn)
  }, [open, sheet, minimize])

  const select = useCallback(
    (id: string) => selectThread(id),
    [selectThread],
  )

  const body = thread ? (
    <ConversationView thread={thread} prefix="butler" compact />
  ) : (
    <ThreadDirectory
      compact
      testId="butler-directory"
      search={search}
      filter={filter}
      onSearch={setSearch}
      onFilter={setFilter}
      onSelect={select}
      selectedId={selectedThreadId}
    />
  )

  const header = (
    <ButlerHeader
      thread={thread}
      inThread={Boolean(thread)}
      sheet={sheet}
      hasError={threads.isError}
      onBack={showDirectory}
      onOpenFull={handleOpenFull}
      onMinimize={handleMinimize}
    />
  )

  return (
    <>
      <div aria-live="polite" className="sr-only" data-testid="butler-announcement">
        {announcement}
      </div>
      <button
        ref={launcher}
        type="button"
        data-testid="butler-launcher"
        aria-controls="butler-window"
        aria-expanded={open}
        onClick={handleLauncher}
        className="mc-btn mc-btn-primary fixed z-[var(--mc-z-sticky)] h-12 min-h-12 rounded-full px-4 shadow-[var(--mc-shadow-overlay)]"
        style={{
          bottom: 'calc(16px + env(safe-area-inset-bottom))',
          right: 'calc(16px + env(safe-area-inset-right))',
        }}
      >
        <MessageSquareText size={16} aria-hidden="true" /> Butler
      </button>

      {open ? (
        sheet ? (
          <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-end justify-center">
            <div className="mc-overlay" onClick={handleMinimize} aria-hidden="true" />
            <div
              id="butler-window"
              ref={panel}
              role="dialog"
              aria-modal="true"
              aria-label="Butler"
              data-testid="butler-window"
              className={`mc-panel-raised relative z-50 flex flex-col ${fullScreen ? 'h-[100dvh] w-full' : 'h-[min(680px,calc(100dvh-120px))] w-full max-w-lg rounded-t-[var(--radius-panel)]'}`}
              style={{ paddingBottom: 'env(safe-area-inset-bottom)' }}
            >
              {header}
              {body}
            </div>
          </div>
        ) : (
          <div
            id="butler-window"
            ref={panel}
            role="dialog"
            aria-modal="false"
            aria-label="Butler"
            data-testid="butler-window"
            className="mc-panel-raised fixed z-[var(--mc-z-sticky)] flex flex-col overflow-hidden shadow-[var(--mc-shadow-overlay)]"
            style={{
              width: 440,
              height: 'min(680px, calc(100dvh - 120px))',
              bottom: 'calc(72px + env(safe-area-inset-bottom))',
              right: 'calc(16px + env(safe-area-inset-right))',
            }}
          >
            {header}
            {body}
          </div>
        )
      ) : (
        <span id="butler-window" hidden />
      )}
    </>
  )
}

function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(
    () => typeof window !== 'undefined' && window.matchMedia(query).matches,
  )
  useEffect(() => {
    const media = window.matchMedia(query)
    const update = () => setMatches(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [query])
  return matches
}
