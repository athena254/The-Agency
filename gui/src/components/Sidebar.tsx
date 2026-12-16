import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Crosshair, Lock, Menu, X, type LucideIcon } from 'lucide-react'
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
function NavGroups({ onNavigate }: { onNavigate?: () => void }) {
  const ownerToken = useAuth((state) => state.ownerToken)
  return (
    <>
      {SURFACE_GROUPS.map((group) => (
        <div key={group.id} className="mb-4">
          <div className="mc-meta px-2 pb-1.5">{group.label}</div>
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
                        : undefined
                    }
                    className={({ isActive }) =>
                      `mc-nav-item w-full${isActive ? ' active' : ''}`
                    }
                  >
                    <item.icon size={15} className="flex-none" aria-hidden="true" />
                    <span className="flex-1 text-left">
                      {item.label}
                      {item.locked ? (
                        <span className="sr-only">
                          {' '}
                          (locked{item.gate ? `: ${item.gate}` : ''})
                        </span>
                      ) : null}
                    </span>
                    {item.locked ? (
                      <span className="inline-flex items-center gap-1 text-amber">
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

function SidebarContent({
  onNavigate,
  onClose,
}: {
  onNavigate?: () => void
  onClose?: () => void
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
      <div className="flex items-center gap-3 border-b border-line px-4 py-4">
        <div className="flex h-8 w-8 flex-none items-center justify-center rounded-panel border border-signal/40 bg-signal-dim">
          <Crosshair size={16} className="text-signal-strong" aria-hidden="true" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="truncate mc-text-base font-semibold tracking-tight text-text-1">
            Mission Control
          </div>
          <div className="mc-meta">Agency Console</div>
        </div>
        {onClose ? (
          <button
            type="button"
            className="mc-icon-btn lg:hidden"
            onClick={onClose}
            aria-label="Close navigation"
          >
            <X size={15} aria-hidden="true" />
          </button>
        ) : null}
      </div>

      <nav aria-label="Primary" className="flex-1 overflow-y-auto px-2 py-3">
        <NavGroups onNavigate={onNavigate} />
      </nav>

      <div className="border-t border-line px-4 py-3">
        <div className="mc-meta">Runtime</div>
        <div className="mt-1 flex items-center gap-2 text-xs text-text-2">
          <span className={`mc-status-dot flex-none ${runtime.tone}`} aria-hidden="true" />
          <span className="sr-only">{runtime.label}</span>
          Local prototype
        </div>
        <div className="mc-value mt-0.5 mc-text-2xs text-text-3">{runtime.text}</div>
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
      <aside className="hidden w-60 flex-none flex-col border-r border-line bg-ink-1 lg:flex">
        <SidebarContent />
      </aside>
      {open ? (
        <>
          <div className="mc-overlay lg:hidden" onClick={() => { onCloseRef.current() }} aria-hidden="true" />
          <aside
            ref={drawerRef}
            id="mc-sidebar"
            role="dialog"
            aria-modal="true"
            className="fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r border-line bg-ink-1 shadow-xl lg:hidden"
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
        className="mc-icon-btn lg:hidden"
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
