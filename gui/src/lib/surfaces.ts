/*
  Typed registry of Mission Control UI surfaces.

  One list drives the router (App.tsx), the desktop and mobile navigation
  (components/Sidebar.tsx) and the navigation-parity test. Every surface
  carries its stable id, label, route path, sidebar group, icon, page
  description and availability, so a destination can never exist in one
  place only.
*/

import type { ComponentType } from 'react'
import type { LucideIcon } from 'lucide-react'
import {
  Activity,
  Bot,
  Brain,
  CalendarDays,
  Code,
  FolderKanban,
  Gauge,
  Layers,
  MessageSquareText,
  MessagesSquare,
  ScrollText,
  Settings,
  Shield,
  Sparkles,
} from 'lucide-react'
import { AgentsPage } from '../routes/Agents'
import { CalendarPage } from '../routes/Calendar'
import { CodingPage } from '../routes/Coding'
import { DashboardPage } from '../routes/Dashboard'
import { EvidencePage } from '../routes/Evidence'
import { ForgePage } from '../routes/Forge'
import { IdePage } from '../routes/Ide'
import { InventoriesPage } from '../routes/Inventories'
import { LatticePage } from '../routes/Lattice'
import { MemoriesPage } from '../routes/Memories'
import { ObservabilityPage } from '../routes/Observability'
import { SettingsPage } from '../routes/Settings'
import { SkillsPage } from '../routes/Skills'
import { TasksPage } from '../routes/Tasks'
import { ThreadsPage } from '../routes/Threads'

export type SurfaceGroup = 'work' | 'build' | 'system'

/**
 * Whether a surface can be used as-is, needs authority the session may
 * provide, or is unavailable in this build. Availability is a capability
 * statement, not the current lock state: the sidebar resolves the current
 * state against the session with `surfaceLock`.
 */
export type SurfaceAvailability =
  | { state: 'available' }
  | { state: 'requires_authority'; gate: string; reason: string }
  | { state: 'unavailable'; gate: string; reason: string }

export interface UiSurface {
  /** Stable identifier, independent of the route path. */
  id: string
  /** Navigation and page title. */
  label: string
  /** Route path under the /mission-control basename. */
  path: string
  /** Sidebar group this surface belongs to. */
  group: SurfaceGroup
  /** Navigation icon. */
  icon: LucideIcon
  /** One-line page description (the shell subtitle). */
  description: string
  /** Capability availability of the surface's primary function. */
  availability: SurfaceAvailability
  /** Page component mounted by the router at `path`. */
  component: ComponentType
}

const OWNER_TOKEN_REQUIRED: SurfaceAvailability = {
  state: 'requires_authority',
  gate: 'owner token',
  reason: 'Owner token required for Pilot data',
}

/*
  Order is the navigation order: groups in SURFACE_GROUPS order, then the
  order below inside each group. Paths are unchanged from the pre-registry
  route table.
*/
export const SURFACES: readonly UiSurface[] = [
  {
    id: 'dashboard',
    label: 'Dashboard',
    path: '/',
    group: 'work',
    icon: Gauge,
    description: 'System overview',
    availability: { state: 'available' },
    component: DashboardPage,
  },
  {
    id: 'threads',
    label: 'Threads',
    path: '/threads',
    group: 'work',
    icon: MessageSquareText,
    description: 'Owner pilot conversations',
    availability: { state: 'available' },
    component: ThreadsPage,
  },
  {
    id: 'agents',
    label: 'Agents',
    path: '/agents',
    group: 'work',
    icon: Bot,
    description: 'Identities and status',
    availability: { state: 'available' },
    component: AgentsPage,
  },
  {
    id: 'tasks',
    label: 'Tasks',
    path: '/tasks',
    group: 'work',
    icon: FolderKanban,
    description: 'Owner pilot tasks',
    availability: OWNER_TOKEN_REQUIRED,
    component: TasksPage,
  },
  {
    id: 'calendar',
    label: 'Calendar',
    path: '/calendar',
    group: 'work',
    icon: CalendarDays,
    description: 'Deadlines and planned work',
    availability: { state: 'available' },
    component: CalendarPage,
  },
  {
    id: 'forge',
    label: 'Forge',
    path: '/forge',
    group: 'build',
    icon: Shield,
    description: 'Governed coding agent',
    availability: { state: 'available' },
    component: ForgePage,
  },
  {
    id: 'coding',
    label: 'Coding',
    path: '/coding',
    group: 'build',
    icon: Code,
    description: 'Bounded factory coding task',
    availability: OWNER_TOKEN_REQUIRED,
    component: CodingPage,
  },
  {
    id: 'ide',
    label: 'IDE',
    path: '/ide',
    group: 'build',
    icon: MessagesSquare,
    description: 'Chat and execution',
    availability: { state: 'available' },
    component: IdePage,
  },
  {
    id: 'skills',
    label: 'Skills',
    path: '/skills',
    group: 'system',
    icon: Sparkles,
    description: 'Capability registry · read-only',
    availability: OWNER_TOKEN_REQUIRED,
    component: SkillsPage,
  },
  {
    id: 'inventories',
    label: 'Inventories',
    path: '/inventories',
    group: 'system',
    icon: Layers,
    description: 'Blueprints, prompts and workflows · read-only',
    availability: OWNER_TOKEN_REQUIRED,
    component: InventoriesPage,
  },
  {
    id: 'memories',
    label: 'Memories',
    path: '/memories',
    group: 'system',
    icon: Brain,
    description: 'Workspace-scoped recall, proposals and Markdown files',
    availability: OWNER_TOKEN_REQUIRED,
    component: MemoriesPage,
  },
  {
    id: 'evidence',
    label: 'Evidence',
    path: '/evidence',
    group: 'system',
    icon: ScrollText,
    description: 'Findings and risk · read-only',
    availability: OWNER_TOKEN_REQUIRED,
    component: EvidencePage,
  },
  {
    id: 'lattice',
    label: 'Lattice',
    path: '/lattice',
    group: 'system',
    icon: Layers,
    description: 'Governance and consensus',
    // Proposal reads are grant-gated, but the grant lives in page state, so
    // navigation cannot know the current state. Uncertain stays available.
    availability: { state: 'available' },
    component: LatticePage,
  },
  {
    id: 'observability',
    label: 'Observability',
    path: '/observability',
    group: 'system',
    icon: Activity,
    description: 'Read-only local runtime state',
    availability: OWNER_TOKEN_REQUIRED,
    component: ObservabilityPage,
  },
  {
    id: 'settings',
    label: 'Settings',
    path: '/settings',
    group: 'system',
    icon: Settings,
    description: 'Runtime configuration',
    availability: { state: 'available' },
    component: SettingsPage,
  },
]

/** Sidebar groups in display order, with their human labels. */
export const SURFACE_GROUPS: readonly { id: SurfaceGroup; label: string }[] = [
  { id: 'work', label: 'Work' },
  { id: 'build', label: 'Build' },
  { id: 'system', label: 'System' },
]

/** Registry order within one sidebar group. */
export function surfacesForGroup(group: SurfaceGroup): UiSurface[] {
  return SURFACES.filter((surface) => surface.group === group)
}

/** The surface routed at `path` (exact match under the basename). */
export function surfaceForPath(path: string): UiSurface | undefined {
  return SURFACES.find((surface) => surface.path === path)
}

/** Session facts that decide whether an availability requirement is met. */
export interface SurfaceAuthority {
  ownerToken: boolean
}

/**
 * Resolve a surface's availability against the current session into the
 * navigation lock state. A `requires_authority` surface is locked only while
 * the authority it names is absent; `unavailable` is always locked.
 */
export function surfaceLock(
  surface: UiSurface,
  authority: SurfaceAuthority,
): { locked: boolean; gate?: string; reason?: string } {
  const availability = surface.availability
  if (availability.state === 'available') return { locked: false }
  if (availability.state === 'requires_authority' && authority.ownerToken) {
    return { locked: false }
  }
  return { locked: true, gate: availability.gate, reason: availability.reason }
}
