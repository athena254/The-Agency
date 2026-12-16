/*
  Typed registry of Mission Control UI surfaces.

  Mirrors the route table in App.tsx (PAGES) and the navigation groups in
  components/Sidebar.tsx. Data only - no imports, no rendering - so navigation,
  search and tests can share one list instead of re-declaring routes.
*/

export type SurfaceGroup = 'work' | 'build' | 'system'

export interface UiSurface {
  /** Stable identifier, independent of the route path. */
  id: string
  /** Navigation and page title, matching App.tsx. */
  label: string
  /** Route path under the /mission-control basename. */
  path: string
  /** Sidebar group this surface belongs to. */
  group: SurfaceGroup
  /**
   * Placeholder for a live availability explanation: null means no known
   * blocker; a string is why the surface cannot be used in this session.
   */
  availabilityReason: string | null
}

export const SURFACES: readonly UiSurface[] = [
  {
    id: 'dashboard',
    label: 'Dashboard',
    path: '/',
    group: 'work',
    availabilityReason: null,
  },
  {
    id: 'observability',
    label: 'Observability',
    path: '/observability',
    group: 'system',
    availabilityReason: null,
  },
  { id: 'ide', label: 'IDE', path: '/ide', group: 'build', availabilityReason: null },
  { id: 'agents', label: 'Agents', path: '/agents', group: 'work', availabilityReason: null },
  { id: 'tasks', label: 'Tasks', path: '/tasks', group: 'work', availabilityReason: null },
  {
    id: 'calendar',
    label: 'Calendar',
    path: '/calendar',
    group: 'work',
    availabilityReason: null,
  },
  { id: 'coding', label: 'Coding', path: '/coding', group: 'build', availabilityReason: null },
  {
    id: 'threads',
    label: 'Threads',
    path: '/threads',
    group: 'work',
    availabilityReason: null,
  },
  {
    id: 'memories',
    label: 'Memories',
    path: '/memories',
    group: 'system',
    availabilityReason: null,
  },
  {
    id: 'evidence',
    label: 'Evidence',
    path: '/evidence',
    group: 'system',
    availabilityReason: null,
  },
  { id: 'skills', label: 'Skills', path: '/skills', group: 'system', availabilityReason: null },
  {
    id: 'inventories',
    label: 'Inventories',
    path: '/inventories',
    group: 'system',
    availabilityReason: null,
  },
  {
    id: 'lattice',
    label: 'Lattice',
    path: '/lattice',
    group: 'system',
    availabilityReason: null,
  },
  { id: 'forge', label: 'Forge', path: '/forge', group: 'build', availabilityReason: null },
  {
    id: 'settings',
    label: 'Settings',
    path: '/settings',
    group: 'system',
    availabilityReason: null,
  },
]
