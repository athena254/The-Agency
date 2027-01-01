import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Lock, Menu, Sparkles, X, type LucideIcon } from 'lucide-react'
import { NavLink } from 'react-router-dom'
import { api, isAuthRequired, type HealthResponse } from '../api/client'
import { SURFACE_GROUPS, surfaceLock, surfacesForGroup, type UiSurface } from '../lib/surfaces'
import { useAuth } from '../stores/auth'
import { useModalDialog } from './ui'
import { WorkspaceSelector } from './Butler/WorkspaceSelector'
import { scopeKey, useScope } from './Butler/queries'

export interface NavItem {
  to: string
  label: string
  icon: LucideIcon
  locked?: boolean
  gate?: string
  reason?: string
}

function toNavItem(surface: UiSurface, ownerToken: boolean): NavItem {
  const { locked, gate, reason } = surfaceLock(surface, { ownerToken })
  return { to: surface.path, label: surface.label, icon: surface.icon, locked, gate, reason }
}

// Navigation is derived from the single surface registry (lib/surfaces.ts);
// the router in App.tsx reads the same list, so the two cannot drift.
//
// `compact` is the 768-1199 px rail: icons stay visible while the text labels
// are sr-only (so every link keeps its accessible name), and the `wide:`
// variants restore the full labels from 1200 px. The mobile drawer always
// renders the full content, so it never loses its labels.
function NavGroups({ onNavigate, compact = false }: { onNavigate?: () => void; compact?: boolean }) {
  const ownerToken = useAuth((state) => state.ownerToken)
  return (
    <>
      {SURFACE_GROUPS.map((group) => (
        <div key={group.id} className="mb-4">
          <div className={`mc-meta px-2 pb-1.5${compact ? ' hidden wide:block' : ''}`}>
            {group.label}
          </div>
          <ul className="space-y-0.5">
            {surfacesForGroup(group.id).map((surface) => {
              const item = toNavItem(surface, Boolean(ownerToken))
              return (
                <li key={surface.id}>
                  <NavLink
                    to={item.to}
                    end={item.to === '/'}
                    onClick={onNavigate}
                    aria-disabled={item.locked || undefined}
                    title={
                      item.locked
                        ? `Locked — ${item.reason ?? item.gate ?? 'unavailable'}`
                        : compact
                          ? item.label
                          : undefined
                    }
                    className={({ isActive }) =>
                      `mc-nav-item w-full${isActive ? ' active' : ''}${
                        compact ? ' justify-center wide:justify-start' : ''
                      }`
                    }
                  >
                    <item.icon size={15} className="flex-none" aria-hidden="true" />
                    <span
                      className={
                        compact ? 'sr-only flex-1 text-left wide:not-sr-only' : 'flex-1 text-left'
                      }
                    >
                      {item.label}
                      {item.locked ? (
                        <span className="sr-only">
                          {' '}
                          (locked{item.gate ? `: ${item.gate}` : ''})
                        </span>
                      ) : null}
                    </span>
                    {item.locked ? (
                      <span
                        className={`items-center gap-1 text-amber ${
                          compact ? 'hidden wide:inline-flex' : 'inline-flex'
                        }`}
                      >
                        <Lock size={10} aria-hidden="true" />
                        <span className="mc-meta text-amber">{item.gate ?? 'Locked'}</span>
                      </span>
                    ) : null}
                  </NavLink>
                </li>
              )
            })}
          </ul>
        </div>
      ))}
    </>
  )
}

const wishes = [
  'Butler saved you the first slice of cake.',
  'Forge made a sparkler. The anvil is still glittering.',
  'Memory kept the good bits. Especially the cake.',
  'Studio designed five pages and hid a star on each.',
  'Mission Control has one resolution. More room for your wild ideas.',
]

function ConsoleMark() {
  const [index, setIndex] = useState(-1)
  const expanded = index >= 0
  useEffect(() => {
    if (!expanded) return
    // Dismiss the card before the drawer's document-level Escape handler.
    function dismiss(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.stopPropagation()
        setIndex(-1)
      }
    }
    window.addEventListener('keydown', dismiss, true)
    return () => window.removeEventListener('keydown', dismiss, true)
  }, [expanded])
  const logo = <img src={import.meta.env.BASE_URL + 'agency.svg'} width="32" height="32" alt="" />
  const [today] = useState(() => new Date())
  const eve = today.getMonth() === 11 && today.getDate() === 31
  const style = 'flex h-8 w-8 flex-none items-center justify-center rounded-panel border border-signal/40 bg-signal-dim'
  if (!eve && (today.getMonth() !== 0 || today.getDate() > 7)) {
    return <div className="flex-none">{logo}</div>
  }
  return (
    <div className="relative flex-none">
      <button
        type="button"
        className={style}
        aria-label="New Year surprises"
        aria-expanded={expanded}
        onClick={() => setIndex(index === wishes.length - 1 ? -1 : index + 1)}
        onBlur={() => setIndex(-1)}
      >
        {logo}
        <Sparkles size={14} className="absolute -right-1 -top-1 text-amber" aria-hidden="true" />
      </button>
      <div role="status" aria-atomic="true">
        {expanded && (
          <div className="absolute left-0 top-full z-50 mt-2 w-52 rounded-panel border border-signal/40 bg-ink-1 p-3 text-sm text-text-1 shadow-xl">
            <strong className="text-signal-strong">Happy New Year {today.getFullYear() + Number(eve)}!</strong>
            <p className="my-2">{wishes[index]}</p>
            <span className="mc-meta">{index + 1}/{wishes.length} · {index === wishes.length - 1 ? 'Tap star to close' : 'Tap star for more'}</span>
          </div>
        )}
      </div>
    </div>
  )
}

function SidebarContent({
  onNavigate,
  onClose,
  compact = false,
}: {
  onNavigate?: () => void
  onClose?: () => void
  /** Icon rail (768-1199 px); text reappears from the `wide` breakpoint. */
  compact?: boolean
}) {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const health = useQuery({
    // Scope the key so saving an owner token refetches immediately with the
    // bearer instead of keeping the signed-out 401 cached.
    queryKey: scopeKey(scope, 'health'),
    queryFn: () => api.get<HealthResponse>('/api/health'),
    // Locked: do not poll a 401-gated surface; the footer names the lock.
    enabled: Boolean(token),
    refetchInterval: 15_000,
  })
  const runtime = !token
    ? { tone: 'bg-amber', label: 'Session locked — runtime requires an owner token', text: 'session locked' }
    : health.isPending
      ? { tone: 'bg-text-3 animate-pulse', label: 'Checking runtime', text: 'checking…' }
      : health.isError
        ? isAuthRequired(health.error)
          ? { tone: 'bg-amber', label: 'Runtime requires an owner token', text: 'token required' }
          : { tone: 'bg-red', label: 'Runtime unreachable', text: 'unreachable' }
        : health.data?.status === 'ok'
          ? {
              tone: 'bg-green',
              label: 'Runtime healthy',
              text: `v${health.data.version ?? '?'} · ${health.data.agents} agent${health.data.agents === 1 ? '' : 's'}`,
            }
          : { tone: 'bg-amber', label: 'Runtime starting', text: health.data?.status ?? 'degraded' }

  return (
    <>
      <div
        className={`flex items-center gap-3 border-b border-line py-4 ${
          compact ? 'justify-center px-2 wide:justify-start wide:px-4' : 'px-4'
        }`}
      >
        {onClose ? (
          <button
            type="button"
            className="mc-icon-btn order-last"
            onClick={onClose}
            aria-label="Close navigation"
            data-autofocus
          >
            <X size={15} aria-hidden="true" />
          </button>
        ) : null}
        <ConsoleMark />
        <div className={`min-w-0 flex-1${compact ? ' hidden wide:block' : ''}`}>
          <div className="truncate mc-text-base font-semibold tracking-tight text-text-1">
            Mission Control
          </div>
          <div className="mc-meta">Agency Console</div>
        </div>
      </div>

      <nav aria-label="Primary" className="flex-1 overflow-y-auto px-2 py-3">
        <NavGroups onNavigate={onNavigate} compact={compact} />
      </nav>

      <div className="border-t border-line px-4 py-3">
        <div className={`mc-meta${compact ? ' hidden wide:block' : ''}`}>Runtime</div>
        <div
          className={`mt-1 flex items-center gap-2 text-xs text-text-2 ${
            compact ? 'justify-center wide:justify-start' : ''
          }`}
        >
          <span className={`mc-status-dot flex-none ${runtime.tone}`} aria-hidden="true" />
          <span className="sr-only">{runtime.label}</span>
          <span className={compact ? 'hidden wide:inline' : undefined}>Local prototype</span>
        </div>
        <div
          className={`mc-value mt-0.5 mc-text-2xs text-text-3${compact ? ' hidden wide:block' : ''}`}
        >
          {runtime.text}
        </div>
      </div>
    </>
  )
}

export function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const drawerRef = useRef<HTMLElement>(null)
  const onCloseRef = useRef(onClose)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  // Shared modal discipline: first focusable (Close) takes focus, Tab is
  // trapped, the shell behind the drawer is inert, Escape closes, and
  // focus returns to the Open navigation trigger on cleanup.
  useModalDialog(drawerRef, { active: open, onEscape: () => onCloseRef.current() })

  return (
    <>
      {/*
        768-1199 px: compact icon rail (the unified-U13 shell contract). From
        1200 px the same content expands to the full labelled rail; below
        768 px the drawer is the only navigation.
      */}
      <aside className="hidden w-16 flex-none flex-col border-r border-line bg-ink-1 md:flex wide:w-60">
        <SidebarContent compact />
      </aside>
      {open ? (
        <>
          <div className="mc-overlay md:hidden" onClick={() => { onCloseRef.current() }} aria-hidden="true" />
          <aside
            ref={drawerRef}
            id="mc-sidebar"
            role="dialog"
            aria-modal="true"
            className="fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r border-line bg-ink-1 shadow-xl md:hidden"
            aria-label="Navigation"
          >
            <SidebarContent onNavigate={() => { onCloseRef.current() }} onClose={() => { onCloseRef.current() }} />
          </aside>
        </>
      ) : (
        <span id="mc-sidebar" hidden />
      )}
    </>
  )
}

export function Topbar({
  title,
  subtitle,
  onOpenNav,
  navOpen,
}: {
  title: string
  subtitle?: string
  onOpenNav: () => void
  navOpen: boolean
}) {
  const token = useAuth((state) => state.ownerToken)
  const tokenVerified = useAuth((state) => state.tokenVerified)
  const authLabel = tokenVerified
    ? 'Owner token · verified'
    : token
      ? 'Owner token · unverified'
      : 'No owner token'
  // Below sm the full label does not fit, but the dot alone says nothing to
  // sighted or screen-reader users, so a short text label is always shown.
  const authShort = tokenVerified ? 'verified' : token ? 'unverified' : 'no token'

  return (
    <header className="flex items-center gap-3 border-b border-line bg-ink-1/80 px-4 py-3 backdrop-blur sm:px-6">
      <button
        type="button"
        className="mc-icon-btn md:hidden"
        onClick={onOpenNav}
        aria-label="Open navigation"
        aria-controls="mc-sidebar"
        aria-expanded={navOpen}
      >
        <Menu size={16} aria-hidden="true" />
      </button>
      <div className="min-w-0 flex-1">
        <h1 className="truncate mc-text-15 font-semibold tracking-tight text-text-1">
          {title}
        </h1>
        {subtitle ? <div className="mc-meta mt-0.5 truncate">{subtitle}</div> : null}
      </div>
      <div className="flex flex-none items-center gap-2">
        <WorkspaceSelector />
        <span
          className={`mc-status-dot flex-none ${tokenVerified ? 'bg-green' : 'bg-amber'}`}
          aria-hidden="true"
        />
        <span className="mc-meta hidden sm:inline">{authLabel}</span>
        <span className="mc-meta sm:hidden" title={authLabel}>{authShort}</span>
      </div>
    </header>
  )
}
