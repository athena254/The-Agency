import { useEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  Bot,
  Brain,
  CalendarDays,
  Code,
  Crosshair,
  FolderKanban,
  Gauge,
  Layers,
  Lock,
  Menu,
  MessageSquareText,
  MessagesSquare,
  ScrollText,
  Settings,
  Shield,
  Sparkles,
  X,
  type LucideIcon,
} from 'lucide-react'
import { NavLink } from 'react-router-dom'
import { api, isAuthRequired, type HealthResponse } from '../api/client'
import { useAuth } from '../stores/auth'
import { WorkspaceSelector } from './Butler/WorkspaceSelector'
import { scopeKey, useScope } from './Butler/queries'

export interface NavItem {
  to: string
  label: string
  icon: LucideIcon
  locked?: boolean
  gate?: string
}

const NAV_GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: 'Work',
    items: [
      { to: '/', label: 'Dashboard', icon: Gauge },
      { to: '/threads', label: 'Threads', icon: MessageSquareText },
      { to: '/agents', label: 'Agents', icon: Bot },
      { to: '/tasks', label: 'Tasks', icon: FolderKanban },
      // The Calendar route lands in a separate slice; the link is valid now.
      { to: '/calendar', label: 'Calendar', icon: CalendarDays },
    ],
  },
  {
    label: 'Build',
    items: [
      { to: '/forge', label: 'Forge', icon: Shield },
      { to: '/coding', label: 'Coding', icon: Code },
      { to: '/ide', label: 'IDE', icon: MessagesSquare },
    ],
  },
  {
    label: 'System',
    items: [
      { to: '/skills', label: 'Skills', icon: Sparkles },
      { to: '/inventories', label: 'Inventories', icon: Layers },
      { to: '/memories', label: 'Memories', icon: Brain },
      { to: '/evidence', label: 'Evidence', icon: ScrollText },
      { to: '/lattice', label: 'Lattice', icon: Layers },
      { to: '/observability', label: 'Observability', icon: Activity },
      { to: '/settings', label: 'Settings', icon: Settings },
    ],
  },
]

function NavGroups({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <>
      {NAV_GROUPS.map((group) => (
        <div key={group.label} className="mb-4">
          <div className="mc-label px-2 pb-1.5">{group.label}</div>
          <ul className="space-y-0.5">
            {group.items.map((item) => (
              <li key={item.to}>
                <NavLink
                  to={item.to}
                  end={item.to === '/'}
                  onClick={onNavigate}
                  aria-disabled={item.locked || undefined}
                  title={item.locked ? `Locked — readiness gate ${item.gate}` : undefined}
                  className={({ isActive }) =>
                    `mc-nav-item w-full${isActive ? ' active' : ''}`
                  }
                >
                  <item.icon size={15} className="flex-none" aria-hidden="true" />
                  <span className="flex-1 text-left">
                    {item.label}
                    {item.locked ? <span className="sr-only"> (locked)</span> : null}
                  </span>
                  {item.locked ? (
                    <span className="inline-flex items-center gap-1 text-amber">
                      <Lock size={10} aria-hidden="true" />
                      <span className="mc-label text-amber">{item.gate ?? 'Locked'}</span>
                    </span>
                  ) : null}
                </NavLink>
              </li>
            ))}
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
          <div className="truncate text-[13px] font-semibold tracking-tight text-text-1">
            Mission Control
          </div>
          <div className="mc-label">Agency Console</div>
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

      <div className="border-t border-line px-4 py-3" aria-live="polite">
        <div className="mc-label">Runtime</div>
        <div className="mt-1 flex items-center gap-2 text-xs text-text-2">
          <span className={`mc-status-dot flex-none ${runtime.tone}`} aria-hidden="true" />
          <span className="sr-only">{runtime.label}</span>
          Local prototype
        </div>
        <div className="mc-value mt-0.5 text-[10.5px] text-text-3">{runtime.text}</div>
      </div>
    </>
  )
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  const drawerRef = useRef<HTMLElement>(null)
  const onCloseRef = useRef(onClose)

  useEffect(() => {
    onCloseRef.current = onClose
  }, [onClose])

  useEffect(() => {
    if (!open) return
    // Focus management follows the ConfirmDialog pattern: capture the
    // trigger, move focus into the drawer, trap Tab, inert the background,
    // and restore focus to the trigger on cleanup (Escape or navigation).
    const trigger = document.activeElement as HTMLElement | null
    const drawer = drawerRef.current
    drawer
      ?.querySelector<HTMLElement>(FOCUSABLE_SELECTOR)
      ?.focus()
    const inerted: HTMLElement[] = []
    if (drawer) {
      for (const sibling of drawer.parentElement?.children ?? []) {
        if (sibling === drawer || !(sibling instanceof HTMLElement)) continue
        // The scrim stays clickable so pointer users can dismiss the drawer.
        if (sibling.classList.contains('mc-overlay')) continue
        sibling.inert = true
        inerted.push(sibling)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onCloseRef.current()
        return
      }
      if (event.key !== 'Tab' || !drawer) return
      const focusable = [...drawer.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)].filter(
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
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      for (const node of inerted) node.inert = false
      trigger?.focus()
    }
  }, [open])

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
        <h1 className="truncate text-[15px] font-semibold tracking-tight text-text-1">
          {title}
        </h1>
        {subtitle ? <div className="mc-label mt-0.5 truncate">{subtitle}</div> : null}
      </div>
      <div className="flex flex-none items-center gap-2">
        <WorkspaceSelector />
        <span
          className={`mc-status-dot ${tokenVerified ? 'bg-green' : 'bg-amber'}`}
          aria-hidden="true"
        />
        <span className="mc-label hidden sm:inline">
          {tokenVerified
            ? 'Owner token · verified'
            : token
              ? 'Owner token · unverified'
              : 'No owner token'}
        </span>
      </div>
    </header>
  )
}
