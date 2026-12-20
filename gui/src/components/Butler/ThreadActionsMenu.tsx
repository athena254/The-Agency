/*
  Keyboard-accessible ⋯ menu for one thread.

  Named for the thread it acts on. Only actions the client can actually carry
  out are offered: copying the deep link and the thread ID. Destructive
  actions (archive, delete) stay absent until the server exposes them with a
  confirmation contract. Arrow keys move between items, Escape closes and
  returns focus to the trigger, and the outcome is announced in a status line.
*/

import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { MoreHorizontal } from 'lucide-react'
import type { ConversationThread } from '../../api/conversation'

export function ThreadActionsMenu({ thread }: { thread: ConversationThread }) {
  const [open, setOpen] = useState(false)
  const [status, setStatus] = useState('')
  const trigger = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLDivElement>(null)

  const close = (returnFocus: boolean) => {
    setOpen(false)
    if (returnFocus) trigger.current?.focus()
  }

  // A click outside the menu or its trigger dismisses it without stealing
  // focus from wherever the pointer user went next.
  useEffect(() => {
    if (!open) return
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node
      if (menu.current?.contains(target) || trigger.current?.contains(target)) return
      setOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    return () => document.removeEventListener('mousedown', onPointerDown)
  }, [open])

  // Opening moves focus into the menu so a keyboard user lands on the first
  // supported action.
  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus()
  }, [open])

  const copy = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setStatus(`${label} copied.`)
    } catch {
      setStatus(`Copy unavailable. ${label}: ${text}`)
    }
    close(true)
  }

  const threadLink = () => {
    const params = new URLSearchParams(window.location.search)
    params.set('thread', thread.id)
    return `${window.location.origin}${window.location.pathname}?${params.toString()}`
  }

  const onMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const items = [
      ...(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []),
    ]
    const index = items.indexOf(document.activeElement as HTMLElement)
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      close(true)
    } else if (event.key === 'ArrowDown') {
      event.preventDefault()
      items[(index + 1) % items.length]?.focus()
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      items[(index - 1 + items.length) % items.length]?.focus()
    } else if (event.key === 'Home') {
      event.preventDefault()
      items[0]?.focus()
    } else if (event.key === 'End') {
      event.preventDefault()
      items[items.length - 1]?.focus()
    } else if (event.key === 'Tab') {
      setOpen(false)
    }
  }

  return (
    <div className="flex flex-none items-center gap-2">
      <div className="relative">
        <button
          ref={trigger}
          type="button"
          className="mc-icon-btn"
          data-testid="thread-actions"
          aria-label={`Thread actions for ${thread.title}`}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
          onKeyDown={(event) => {
            if (event.key === 'ArrowDown') {
              event.preventDefault()
              setOpen(true)
            }
          }}
        >
          <MoreHorizontal size={14} aria-hidden="true" />
        </button>
        {open ? (
          <div
            ref={menu}
            role="menu"
            aria-label={`Actions for ${thread.title}`}
            data-testid="thread-actions-menu"
            className="mc-panel-raised absolute right-0 top-full z-30 mt-1 min-w-44 p-1"
            onKeyDown={onMenuKeyDown}
          >
            <button
              type="button"
              role="menuitem"
              className="mc-btn w-full justify-start"
              onClick={() => void copy(threadLink(), 'Link')}
            >
              Copy link
            </button>
            <button
              type="button"
              role="menuitem"
              className="mc-btn w-full justify-start"
              onClick={() => void copy(thread.id, 'Thread ID')}
            >
              Copy thread ID
            </button>
          </div>
        ) : null}
      </div>
      <p
        role="status"
        aria-live="polite"
        data-testid="thread-action-status"
        className={`mc-caption max-w-64 truncate ${status ? '' : 'sr-only'}`}
        title={status}
      >
        {status}
      </p>
    </div>
  )
}
