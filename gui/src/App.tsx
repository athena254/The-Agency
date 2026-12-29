import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { BrowserRouter, Link, Route, Routes, useLocation } from 'react-router-dom'
import { fetchCapabilities, useCsrf } from './api/pilot'
import { RouteErrorBoundary } from './components/ErrorBoundary'
import { Notice, ToastRegion } from './components/ui'
import { rememberMcRoute } from './lib/lastRoute'
import { SURFACES, surfaceForPath } from './lib/surfaces'
import { BuildPage } from './routes/Build'
import { CodingPage } from './routes/Coding'
import { useAuth } from './stores/auth'
import { Sidebar, Topbar } from './components/Sidebar'
import { ButlerHost } from './components/Butler/ButlerHost'
import { SelectionInspector } from './components/workspace/Inspector'
import { WorkspaceShell, workspaceShellEnabled } from './components/workspace/WorkspaceShell'
import { scopeKey, useScope, useScopeGuard } from './components/Butler/queries'

/*
  One registry (lib/surfaces.ts) drives both the router and the sidebar, so a
  page can never be reachable but missing from navigation (or vice versa).
  The workspace shell is a layout over the same routes: exactly one main
  landmark, one primary navigation and one Butler composer in either mode.
*/

export default function App() {
  return (
    <BrowserRouter basename="/mission-control">
      <AppShell />
    </BrowserRouter>
  )
}

function AppShell() {
  const [navOpen, setNavOpen] = useState(false)
  const openNav = () => setNavOpen(true)
  const closeNav = () => setNavOpen(false)
  useScopeGuard()
  // MC-P1a single verified source: the token counts as verified only after
  // a successful capabilities fetch (shared query key, deduped with pages).
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const setTokenVerified = useAuth((s) => s.setTokenVerified)
  const csrf = useCsrf()
  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  useEffect(() => {
    if (capabilities.data && token) setTokenVerified(true)
    else if (capabilities.isError) setTokenVerified(false)
  }, [capabilities.data, capabilities.isError, token, setTokenVerified])
  const location = useLocation()
  // Path only (never the bearer): Settings restores this route after unlock.
  useEffect(() => {
    rememberMcRoute(`${location.pathname}${location.search}`)
  }, [location.pathname, location.search])
  // Route change (not search-only, not initial mount): name the new page in
  // the tab title and move focus to <main> so keyboard/screen-reader users
  // land at the top of the new page instead of a stale trigger.
  const firstPathname = useRef(location.pathname)
  useEffect(() => {
    if (firstPathname.current === location.pathname) return
    firstPathname.current = location.pathname
    const surface = surfaceForPath(location.pathname)
    document.title = surface ? `${surface.label} — Mission Control` : 'Mission Control'
    document.getElementById('main-content')?.focus({ preventScroll: true })
  }, [location.pathname])

  const shell = workspaceShellEnabled(location.search)
  const surface = surfaceForPath(location.pathname)

  const header = (
    <Topbar
      title={surface?.label ?? 'Mission Control'}
      subtitle={surface?.description}
      onOpenNav={openNav}
      navOpen={navOpen}
    />
  )

  return (
    <div className="mc-app flex h-dvh overflow-hidden">
      <a href="#main-content" className="mc-skip-link">
        Skip to content
      </a>
      {/*
        Machine-readable copy of the registry for the navigation-parity test:
        hidden, inert, and generated from the same list the router and sidebar
        render from.
      */}
      <ul data-testid="surface-registry" hidden>
        {SURFACES.map((surface) => (
          <li
            key={surface.id}
            data-surface-path={surface.path}
            data-surface-label={surface.label}
          />
        ))}
      </ul>
      <ToastRegion />
      {/* One controlled shell, above routes and outside route error boundaries. */}
      <ButlerHost />
      {shell ? (
        <WorkspaceShell
          header={header}
          navigation={<Sidebar open={navOpen} onClose={closeNav} />}
          inspector={<SelectionInspector docked />}
        >
          <MainArea />
        </WorkspaceShell>
      ) : (
        <>
          <Sidebar open={navOpen} onClose={closeNav} />
          <div className="flex min-w-0 flex-1 flex-col">
            {header}
            <MainArea />
          </div>
          <SelectionInspector />
        </>
      )}
    </div>
  )
}

/** The one main landmark: the active route's page plus the session notice. */
function MainArea() {
  const token = useAuth((s) => s.ownerToken)
  const location = useLocation()
  return (
    <main
      id="main-content"
      tabIndex={-1}
      className="min-h-0 flex-1 overflow-y-auto p-4 sm:p-6"
    >
      {!token && location.pathname !== '/settings' ? (
        <div className="mb-4">
          <Notice tone="info">
            Session locked — the owner token is memory-only and is dropped on reload.{' '}
            <Link className="mc-link" to="/settings">
              Unlock in Settings
            </Link>{' '}
            to continue. Human workspace sign-in is separate and also lives in Settings.
          </Notice>
        </div>
      ) : null}
      <Routes>
        {SURFACES.map((surface) => {
          const Page = surface.component
          return (
            <Route
              key={surface.path}
              path={surface.path}
              element={
                <RouteErrorBoundary page={surface.label}>
                  <Page />
                </RouteErrorBoundary>
              }
            />
          )
        })}
        <Route
          path="/forge"
          element={
            <RouteErrorBoundary page="Build">
              <BuildPage initialTab="forge" />
            </RouteErrorBoundary>
          }
        />
        <Route
          path="/ide"
          element={
            <RouteErrorBoundary page="Build">
              <BuildPage initialTab="ide" />
            </RouteErrorBoundary>
          }
        />
        <Route
          path="/coding"
          element={
            <RouteErrorBoundary page="Coding">
              <CodingPage />
            </RouteErrorBoundary>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </main>
  )
}

function NotFound() {
  return (
    <div className="mc-panel mx-auto mt-10 max-w-md px-6 py-10 text-center" role="status">
      <div className="mc-value text-3xl text-text-3">404</div>
      <p className="mc-body mt-3">
        This console has no page at that address. Use the navigation to get back.
      </p>
      <Link to="/" className="mc-btn mc-btn-primary mt-5">
        Back to Dashboard
      </Link>
    </div>
  )
}
