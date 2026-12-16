/*
  Shared Mission Control primitives.

  One canonical implementation of the small building blocks every page needs,
  styled with the `.mc-*` classes from index.css. Pages must not redefine
  their own tone maps, label/value rows, empty states or status dots — import
  from here so the console stays visually and semantically consistent. Tone
  maps live in components/tones.ts; the toast store in components/toast.ts.
*/

import { useEffect, useRef, type HTMLAttributes, type KeyboardEvent as ReactKeyboardEvent, type ReactNode, type RefObject } from 'react'
import { AlertTriangle, CheckCircle2, Info, X } from 'lucide-react'
import { BADGE_TONES, DOT_TONES, stateTone, type Tone } from './tones'
import { useToastStore } from './toast'

export type { Tone }

/* ------------------------------------------------------------------ */
/* Badges and dots                                                     */
/* ------------------------------------------------------------------ */

export function Badge({
  children,
  tone = 'muted',
  className,
}: {
  children: ReactNode
  tone?: Tone
  className?: string
}) {
  return (
    <span className={`mc-badge ${BADGE_TONES[tone]}${className ? ` ${className}` : ''}`}>
      {children}
    </span>
  )
}

/**
 * Status dot with an accessible name. Colour alone never carries the
 * meaning — pass the state text via `label` (visually hidden) or render
 * the state as text next to the dot.
 */
export function StatusDot({ tone, label }: { tone: Tone; label: string }) {
  return (
    <span className="inline-flex items-center">
      <span className={`mc-status-dot ${DOT_TONES[tone]}`} aria-hidden="true" />
      <span className="sr-only">{label}</span>
    </span>
  )
}

/** Badge for any known domain state (pilot, task, agent, skill, audit…). */
export function StateBadge({ state }: { state: string }) {
  return <Badge tone={stateTone(state)}>{state}</Badge>
}

/* ------------------------------------------------------------------ */
/* Feedback states                                                     */
/* ------------------------------------------------------------------ */

export function LoadingBlock({ label = 'Loading…' }: { label?: string }) {
  return (
    <div role="status" className="px-5 py-10 text-center text-sm text-text-3">
      {label}
    </div>
  )
}

export function EmptyState({
  title,
  detail,
  action,
}: {
  title: string
  detail: string
  action?: ReactNode
}) {
  return (
    <div className="px-5 py-10 text-center">
      <div className="text-sm text-text-2">{title}</div>
      <div className="mt-1 text-xs text-text-3">{detail}</div>
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  )
}

/**
 * Error panel with optional retry. Renders a sanitized message — callers
 * pass already-safe strings (ApiError/PilotError messages never echo raw
 * exception text).
 */
export function ErrorBlock({
  title = 'Unavailable',
  detail,
  onRetry,
}: {
  title?: string
  detail: string
  onRetry?: () => void
}) {
  return (
    <div className="mc-notice mc-notice-warning" role="alert">
      <AlertTriangle size={14} className="mt-0.5 flex-none" aria-hidden="true" />
      <div className="min-w-0 flex-1">
        <div className="text-xs font-medium">{title}</div>
        <div className="mt-0.5 text-xs opacity-90">{detail}</div>
      </div>
      {onRetry ? (
        <button type="button" className="mc-btn ml-2 flex-none" onClick={onRetry}>
          Retry
        </button>
      ) : null}
    </div>
  )
}

export function Notice({
  tone = 'info',
  children,
}: {
  tone?: 'info' | 'warning' | 'danger' | 'success'
  children: ReactNode
}) {
  return (
    <div className={`mc-notice mc-notice-${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      {children}
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Layout pieces                                                       */
/* ------------------------------------------------------------------ */

/** Label/value row — the single definition previously copy-pasted three times. */
export function Row({
  label,
  children,
  value,
  stacked,
}: {
  label: string
  children?: ReactNode
  value?: ReactNode
  stacked?: boolean
}) {
  const content = children ?? value
  if (stacked) {
    return (
      <div className="flex min-w-0 flex-col gap-1">
        <dt className="mc-label">{label}</dt>
        <dd className="mc-value mc-text-xs text-text-1 [overflow-wrap:anywhere]">{content}</dd>
      </div>
    )
  }
  return (
    <div className="flex min-w-0 items-center justify-between gap-3">
      <dt className="mc-label flex-none">{label}</dt>
      <dd className="mc-value mc-text-xs min-w-0 text-text-1 [overflow-wrap:anywhere]">{content}</dd>
    </div>
  )
}

/**
 * Panel with named padding variants — the one place panel padding is
 * decided: `plain` (no padding, headers/dividers inside), `padded` (p-5),
 * `section` (px-5 py-4), `toolbar` (px-4 py-3). Pages must not sprinkle
 * ad-hoc p-5 / px-5 py-4 combinations on `.mc-panel` any more.
 */
export function Panel({
  as: Tag = 'section',
  variant = 'plain',
  className,
  ...rest
}: {
  as?: 'section' | 'div'
  variant?: 'plain' | 'padded' | 'section' | 'toolbar'
  className?: string
} & Omit<HTMLAttributes<HTMLElement>, 'className'>) {
  const padding =
    variant === 'padded' ? 'p-5' : variant === 'section' ? 'px-5 py-4' : variant === 'toolbar' ? 'px-4 py-3' : ''
  return <Tag className={`mc-panel${padding ? ` ${padding}` : ''}${className ? ` ${className}` : ''}`} {...rest} />
}

/** Page header — moved out of Memories.tsx where it was mis-homed. */
export function PageHeader({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="mb-5">
      <h2 className="mc-section-title">{title}</h2>
      <p className="mc-caption mt-1">{detail}</p>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Tabs and toggle groups                                              */
/* ------------------------------------------------------------------ */

export interface TabItem<K extends string> {
  key: K
  label: string
  testId?: string
}

/**
 * Roving-tabindex tablist generalised from Agents detail tabs: ArrowLeft /
 * ArrowRight wrap, Home/End jump, activation is automatic, and each tab is
 * wired to its panel by id / aria-controls. Use ONLY where the tabs switch
 * real labelled panels; dataset/filter switches belong in ToggleGroup.
 * The selected tab wears `.mc-tab[aria-selected]` — never mc-btn-primary.
 */
export function Tabs<K extends string>({
  items,
  value,
  onChange,
  idPrefix,
  ariaLabel,
  controlsId,
  className,
}: {
  items: TabItem<K>[]
  value: K
  onChange: (key: K) => void
  idPrefix: string
  ariaLabel: string
  controlsId?: string
  className?: string
}) {
  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const current = items.findIndex((item) => item.key === value)
    let next = current
    if (event.key === 'ArrowRight') next = (current + 1) % items.length
    else if (event.key === 'ArrowLeft') next = (current - 1 + items.length) % items.length
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = items.length - 1
    else return
    event.preventDefault()
    const target = items[next]
    onChange(target.key)
    window.requestAnimationFrame(() =>
      document.getElementById(`${idPrefix}-tab-${target.key}`)?.focus(),
    )
  }
  return (
    <div
      className={`flex flex-wrap gap-1${className ? ` ${className}` : ''}`}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
    >
      {items.map((item) => (
        <button
          key={item.key}
          id={`${idPrefix}-tab-${item.key}`}
          type="button"
          role="tab"
          aria-selected={value === item.key}
          aria-controls={controlsId}
          tabIndex={value === item.key ? 0 : -1}
          className="mc-tab"
          onClick={() => onChange(item.key)}
        >
          {item.label}
        </button>
      ))}
    </div>
  )
}

/** The labelled panel a Tabs strip controls. */
export function TabPanel({
  id,
  labelledBy,
  children,
  className,
}: {
  id: string
  labelledBy: string
  children: ReactNode
  className?: string
}) {
  return (
    <div
      id={id}
      role="tabpanel"
      aria-labelledby={labelledBy}
      tabIndex={0}
      className={className}
    >
      {children}
    </div>
  )
}

/**
 * Single-select pressed-button group for widgets that only switch the
 * dataset or filter (Forge job groups, Memories categories, scope/layout
 * switches) rather than labelled panels. Selected wears the distinct
 * `.mc-toggle-selected` token style — never mc-btn-primary.
 *
 * Keyboard follows the APG toolbar pattern: one roving tab stop on the
 * selected option, ArrowLeft/ArrowRight move focus and activate (wrapping),
 * Home/End jump to the first/last option. The group is a horizontal row with
 * no orientation concept, so Up/Down are not bound.
 */
export function ToggleGroup<K extends string>({
  items,
  value,
  onChange,
  ariaLabel,
}: {
  items: TabItem<K>[]
  value: K
  onChange: (key: K) => void
  ariaLabel: string
}) {
  const selectedIndex = items.findIndex((item) => item.key === value)
  const tabStop = selectedIndex === -1 ? 0 : selectedIndex
  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const current = Math.max(0, selectedIndex)
    let next = current
    if (event.key === 'ArrowRight') next = (current + 1) % items.length
    else if (event.key === 'ArrowLeft') next = (current - 1 + items.length) % items.length
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = items.length - 1
    else return
    event.preventDefault()
    // Capture the option nodes before the re-render moves the roving tab stop.
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('button')
    onChange(items[next].key)
    window.requestAnimationFrame(() => buttons[next]?.focus())
  }
  return (
    <div className="flex flex-wrap gap-1" role="group" aria-label={ariaLabel} onKeyDown={onKeyDown}>
      {items.map((item, index) => (
        <button
          key={item.key}
          type="button"
          data-testid={item.testId}
          className={`mc-btn${value === item.key ? ' mc-toggle-selected' : ''}`}
          aria-pressed={value === item.key}
          tabIndex={index === tabStop ? 0 : -1}
          onClick={() => onChange(item.key)}
        >
          {item.label}
        </button>
      ))}
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Field errors                                                        */
/* ------------------------------------------------------------------ */

export type FieldErrors = Record<string, string>

function fieldMessage(value: unknown): string | null {
  if (typeof value === 'string' && value.trim()) return value
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    for (const key of ['message', 'msg', 'reason', 'error']) {
      if (typeof record[key] === 'string' && record[key].trim()) return record[key]
    }
  }
  return null
}

/**
 * Extract per-field reasons from a backend failure payload when one is
 * present: a `{field, reason}` pair, a field→message map under
 * field_errors/errors/fields/details, or FastAPI-style
 * `[{loc: [..., field], msg}]` rows. Accepts a PilotError (its JSON body),
 * a parsed object, or a JSON string. Returns {} when the payload carries
 * only a generic message — callers keep the role=alert summary as backup
 * and add local required-field errors themselves.
 */
export function parseFieldErrors(error: unknown): FieldErrors {
  const out: FieldErrors = {}
  let payload: unknown = error
  const body = (error as { body?: unknown })?.body
  if (typeof body === 'string' && body.trim().startsWith('{')) {
    try {
      payload = JSON.parse(body)
    } catch {
      payload = error
    }
  } else if (typeof error === 'string' && error.trim().startsWith('{')) {
    try {
      payload = JSON.parse(error)
    } catch {
      payload = error
    }
  }
  if (!payload || typeof payload !== 'object') return out
  const record = payload as Record<string, unknown>
  const addMap = (value: unknown) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return
    for (const [field, message] of Object.entries(value as Record<string, unknown>)) {
      const text = fieldMessage(message)
      if (text && !(field in out)) out[field] = text
    }
  }
  const addRows = (value: unknown) => {
    if (!Array.isArray(value)) return
    for (const row of value as Record<string, unknown>[]) {
      if (!row || typeof row !== 'object') continue
      const loc = Array.isArray(row.loc) ? row.loc : null
      const field =
        (typeof row.field === 'string' && row.field) ||
        (loc ? String(loc[loc.length - 1]) : null)
      const text = fieldMessage(row)
      if (field && text && !(field in out)) out[field] = text
    }
  }
  for (const key of ['field_errors', 'errors', 'fields', 'details', 'detail', 'validation_errors']) {
    addMap(record[key])
    addRows(record[key])
  }
  if (typeof record.field === 'string') {
    const text = fieldMessage(record)
    if (text) out[record.field] = text
  }
  return out
}

/** aria-invalid + aria-describedby wiring for a field with an error id. */
export function fieldErrorProps(errorId: string, message?: string | null) {
  return message
    ? { 'aria-invalid': true as const, 'aria-describedby': errorId }
    : { 'aria-invalid': undefined, 'aria-describedby': undefined }
}

/** Per-field error text; the form-level role=alert summary stays as backup. */
export function FieldError({ id, message }: { id: string; message?: string | null }) {
  if (!message) return null
  return (
    <p id={id} className="mc-field-error">
      {message}
    </p>
  )
}

/** Move focus to the first invalid field inside a form container. */
export function focusFirstInvalid(container: HTMLElement | null) {
  container?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus()
}

/* ------------------------------------------------------------------ */
/* Shared modal / drawer discipline                                    */
/* ------------------------------------------------------------------ */

export const MODAL_FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * Focus discipline for modal dialogs and full-screen drawers, generalised
 * from the ButlerHost sheet trap and the Sidebar drawer: capture the
 * invoking element, move focus into the surface (explicit initial focus,
 * else `[data-autofocus]`, else first focusable, else the container),
 * optionally inert the background, trap Tab inside, close on Escape
 * (capture phase, so a nested dialog wins over an outer sheet), and
 * restore focus to the invoking element on cleanup.
 *
 * `inertBackground` defaults on for true modals; pass `false` (and
 * `trapTab: false`) for side drawers where the page stays usable.
 * Callers keep `role="dialog"` + `aria-modal` + labelledby/describedby
 * wiring on the container itself — this hook owns behaviour, not markup.
 */
export function useModalDialog(
  containerRef: RefObject<HTMLElement | null>,
  {
    active,
    onEscape,
    initialFocusRef,
    inertBackground = true,
    trapTab = true,
  }: {
    active: boolean
    onEscape?: () => void
    initialFocusRef?: RefObject<HTMLElement | null>
    inertBackground?: boolean
    trapTab?: boolean
  },
) {
  const onEscapeRef = useRef(onEscape)
  useEffect(() => {
    onEscapeRef.current = onEscape
  }, [onEscape])

  useEffect(() => {
    if (!active) return
    const container = containerRef.current
    if (!container) return
    const activeElement = document.activeElement
    const trigger =
      activeElement instanceof HTMLElement && activeElement !== document.body ? activeElement : null

    const focusTarget =
      initialFocusRef?.current ??
      container.querySelector<HTMLElement>('[data-autofocus]') ??
      container.querySelector<HTMLElement>(MODAL_FOCUSABLE_SELECTOR) ??
      container
    focusTarget.focus()

    const inerted: HTMLElement[] = []
    if (inertBackground) {
      // A fixed wrapper (scrim + panel) is the inert boundary; a bare
      // drawer element inerts its own siblings in the shell instead.
      let boundary: HTMLElement = container
      const parent = container.parentElement
      if (parent && window.getComputedStyle(parent).position === 'fixed') boundary = parent
      for (const sibling of boundary.parentElement?.children ?? []) {
        if (sibling === boundary || !(sibling instanceof HTMLElement)) continue
        // The scrim stays clickable so pointer users can dismiss.
        if (sibling.classList.contains('mc-overlay')) continue
        if (sibling.inert) continue
        sibling.inert = true
        inerted.push(sibling)
      }
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        onEscapeRef.current?.()
        return
      }
      if (!trapTab || event.key !== 'Tab') return
      const focusable = [...container.querySelectorAll<HTMLElement>(MODAL_FOCUSABLE_SELECTOR)].filter(
        (node) => node.getClientRects().length > 0,
      )
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      } else if (!container.contains(document.activeElement as Node)) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown, true)
    return () => {
      document.removeEventListener('keydown', onKeyDown, true)
      for (const node of inerted) node.inert = false
      if (trigger?.isConnected) trigger.focus()
    }
    // One activation per open; option refs are read at activation time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active])
}

/* ------------------------------------------------------------------ */
/* Confirm dialog (destructive actions)                                */
/* ------------------------------------------------------------------ */

export function ConfirmDialog({
  open,
  title,
  body,
  confirmLabel = 'Confirm',
  busy = false,
  onConfirm,
  onCancel,
}: {
  open: boolean
  title: string
  body: string
  confirmLabel?: string
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  const confirmRef = useRef<HTMLButtonElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  // The destructive action must never be the initial focus: Cancel is the
  // seeded initial target, with Confirm only as the hook's fallback.
  useModalDialog(dialogRef, {
    active: open,
    initialFocusRef: cancelRef,
    onEscape: () => {
      if (!busy) onCancel()
    },
  })

  if (!open) return null
  return (
    <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
      <div className="mc-overlay" onClick={busy ? undefined : onCancel} aria-hidden="true" />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="mc-confirm-title"
        aria-describedby="mc-confirm-body"
        className="mc-panel-raised relative z-50 w-full max-w-sm p-5 shadow-[var(--mc-shadow-overlay)]"
      >
        <h3 id="mc-confirm-title" className="mc-card-title">
          {title}
        </h3>
        <p id="mc-confirm-body" className="mc-body mt-2">
          {body}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" ref={cancelRef} className="mc-btn" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button
            ref={confirmRef}
            type="button"
            className="mc-btn mc-btn-danger"
            onClick={onConfirm}
            disabled={busy}
          >
            {busy ? 'Working…' : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* Toast region                                                        */
/* ------------------------------------------------------------------ */

const TOAST_ICON = {
  success: CheckCircle2,
  danger: AlertTriangle,
  info: Info,
} as const

/**
 * Mount once in the app shell; renders the live toast queue. Both live
 * regions are ALWAYS mounted (polite for success/info, assertive for
 * danger) so assistive tech registers them before the first toast —
 * a region created together with its first message is often silent.
 */
export function ToastRegion() {
  const toasts = useToastStore((state) => state.toasts)
  const dismiss = useToastStore((state) => state.dismiss)
  const renderToast = (toast: (typeof toasts)[number]) => {
    const Icon = TOAST_ICON[toast.tone]
    return (
      <div
        key={toast.id}
        className={`mc-notice pointer-events-auto ${
          toast.tone === 'success'
            ? 'mc-notice-success'
            : toast.tone === 'danger'
              ? 'mc-notice-danger'
              : 'mc-notice-info'
        } shadow-[var(--mc-shadow-overlay)]`}
      >
        <Icon size={14} className="mt-0.5 flex-none" aria-hidden="true" />
        <span className="min-w-0 flex-1 text-xs">{toast.text}</span>
        <button
          type="button"
          className="mc-icon-btn mc-toast-dismiss flex-none"
          onClick={() => dismiss(toast.id)}
          aria-label="Dismiss notification"
        >
          <X size={12} aria-hidden="true" />
        </button>
      </div>
    )
  }
  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-[var(--mc-z-toast)] flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2">
      <div aria-live="polite" className="flex flex-col gap-2">
        {toasts.filter((toast) => toast.tone !== 'danger').map(renderToast)}
      </div>
      <div aria-live="assertive" className="flex flex-col gap-2">
        {toasts.filter((toast) => toast.tone === 'danger').map(renderToast)}
      </div>
    </div>
  )
}
