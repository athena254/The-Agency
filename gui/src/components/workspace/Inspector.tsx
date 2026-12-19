/*
  Shared inspector for the workspace shell.

  One frame for a selected record: an aside that never becomes a second main
  landmark, a heading that takes focus on open, Escape/Close dismissal, and
  focus restoration to whatever was focused before it opened (main content on
  a fresh deep link, where no trigger exists).

  SelectionInspector is the URL-driven user of the frame: it explains a record
  link that cannot open (invalid ID, parameter on the wrong surface, missing
  authority) without fetching or revealing the record. A link that can open is
  left to its page; the inspector never duplicates the page's own detail view.
*/

import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { X } from 'lucide-react'
import { selectionForLocation, withoutRecordParam } from '../../lib/surfaces'
import { useAuth } from '../../stores/auth'
import { Row, useModalDialog } from '../ui'

export function Inspector({
  open,
  title,
  onClose,
  children,
  docked = false,
  testId = 'workspace-inspector',
}: {
  open: boolean
  title: string
  onClose: () => void
  children: ReactNode
  /** Rendered inside the shell's inspector slot (side panel from 1200 px). */
  docked?: boolean
  testId?: string
}) {
  const panelRef = useRef<HTMLElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const titleId = useId()
  const onCloseRef = useRef(onClose)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  // Drawer discipline shared with the Tasks detail: focus lands on the
  // heading, Escape closes, focus returns to the invoking element on cleanup.
  useModalDialog(panelRef, {
    active: open,
    initialFocusRef: headingRef,
    inertBackground: false,
    trapTab: false,
    onEscape: () => {
      if (document.querySelector('[role="dialog"][aria-modal="true"]')) return
      onCloseRef.current()
    },
  })

  // A deep link has no invoking element, so the shared hook has nothing to
  // restore. In that case return focus to the main content instead of <body>.
  const wasOpen = useRef(false)
  useEffect(() => {
    if (wasOpen.current && !open && document.activeElement === document.body) {
      document.getElementById('main-content')?.focus()
    }
    wasOpen.current = open
  }, [open])

  if (!open) return null

  return (
    <aside
      ref={panelRef}
      data-testid={testId}
      aria-labelledby={titleId}
      className={`z-40 flex flex-col overflow-y-auto border-line bg-ink-1 ${
        docked
          ? 'fixed inset-0 border-l p-5 wide:relative wide:inset-auto wide:w-[360px] wide:flex-none wide:p-4'
          : 'fixed inset-y-0 right-0 w-full max-w-[420px] border-l p-5 max-md:inset-0 max-md:max-w-none'
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <h2
          ref={headingRef}
          id={titleId}
          tabIndex={-1}
          className="mc-section-title min-w-0 break-words"
        >
          {title}
        </h2>
        <button type="button" className="mc-icon-btn flex-none" onClick={onClose} aria-label="Close details">
          <X size={14} aria-hidden="true" />
        </button>
      </div>
      <div className="mt-3 min-w-0">{children}</div>
    </aside>
  )
}

/** URL-driven inspector: explains a record link that cannot open. */
export function SelectionInspector({ docked = false }: { docked?: boolean }) {
  const location = useLocation()
  const navigate = useNavigate()
  const token = useAuth((state) => state.ownerToken)
  const { problem } = selectionForLocation(location.pathname, location.search, {
    ownerToken: Boolean(token),
  })

  // Dismissal is local and tied to this history entry: the URL keeps the
  // intent, so unlocking or fixing the link can still open the record, and
  // Back/Forward keep working.
  const [dismissed, setDismissed] = useState<{ location: string; key: string } | null>(null)
  const key = problem ? `${problem.param}:${problem.id}` : null
  const open =
    Boolean(problem) &&
    !(dismissed && dismissed.location === location.key && dismissed.key === key)

  if (!problem || !open) return null

  const owner = problem.owner
  return (
    <Inspector
      open
      docked={docked}
      title="This link cannot open"
      testId="workspace-inspector"
      onClose={() => setDismissed({ location: location.key, key: key ?? '' })}
    >
      <p data-testid="selection-explanation" className="mc-body">
        {problem.explanation}
      </p>
      <dl className="mt-4 space-y-2">
        <Row label="Requested" value={`${problem.param} = ${problem.id || '(empty)'}`} />
        <Row label="Can open on" value={owner ? owner.label : 'No page of this console'} />
      </dl>
      {problem.state === 'needs_authority' ? (
        <button
          type="button"
          className="mc-btn mc-btn-primary mt-4"
          onClick={() => navigate('/settings')}
        >
          Unlock in Settings
        </button>
      ) : owner ? (
        <button
          type="button"
          className="mc-btn mt-4"
          onClick={() =>
            navigate(`${owner.path}${withoutRecordParam(location.search, problem.param)}`)
          }
        >
          Open {owner.label}
        </button>
      ) : null}
    </Inspector>
  )
}
