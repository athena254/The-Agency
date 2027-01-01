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
  Calculator,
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
import { BuildPage } from '../routes/Build'
import { CalculatorPage } from '../routes/Calculator'
import { CalendarPage } from '../routes/Calendar'
import { DashboardPage } from '../routes/Dashboard'
import { EvidencePage } from '../routes/Evidence'
import { CodingPage } from '../routes/Coding'
import { ForgePage } from '../routes/Forge'
import { IdePage } from '../routes/Ide'
import { InventoriesPage } from '../routes/Inventories'
import { LatticePage } from '../routes/Lattice'
import { MemoriesPage } from '../routes/Memories'
import { ObservabilityPage } from '../routes/Observability'
import { SettingsPage } from '../routes/Settings'
import { SkillsPage } from '../routes/Skills'
import { TasksPage } from '../routes/Tasks'
import { BoardPage } from '../routes/Board'
import { ThreadsPage } from '../routes/Threads'

export type SurfaceGroup = 'work' | 'build' | 'system'

/**
 * A record a surface can open from its URL (the legacy deep-link contract).
 * `kind` is the record's type across surfaces; `key` is the query parameter.
 */
export type SelectionKind =
  | 'task'
  | 'incoming-request'
  | 'thread'
  | 'forge-job'
  | 'agent'
  | 'evidence'
  | 'calendar-date'
  | 'memory-record'
  | 'proposal'

export interface SelectionParam {
  key: string
  kind: SelectionKind
  /** Human name of the record type, used in explanations. */
  label: string
  /**
   * Query parameters that qualify this record link (for example Evidence's
   * `job`) without naming another record. They are page state on this
   * surface, never a record link of their own.
   */
  qualifiers?: readonly string[]
}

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
  /**
   * Record selections this surface opens from its URL, in precedence order.
   * Absent means the surface has no record deep link; a record parameter for
   * another surface is never silently treated as one of these.
   */
  selection?: readonly SelectionParam[]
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
    id: 'board',
    label: 'Board',
    path: '/board',
    group: 'work',
    icon: MessageSquareText,
    description: 'Discuss findings and save reviewed answers.',
    availability: { state: 'available' },
    selection: [],
    component: BoardPage,
  },
  {
    id: 'threads',
    label: 'Threads',
    path: '/threads',
    group: 'work',
    icon: MessageSquareText,
    description: 'Owner pilot conversations',
    availability: { state: 'available' },
    selection: [{ key: 'thread', kind: 'thread', label: 'thread' }],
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
    selection: [{ key: 'agent', kind: 'agent', label: 'agent' }],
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
    selection: [
      { key: 'task', kind: 'task', label: 'task' },
      { key: 'request', kind: 'incoming-request', label: 'incoming request' },
    ],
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
    selection: [{ key: 'date', kind: 'calendar-date', label: 'date' }],
    component: CalendarPage,
  },
  {
    id: 'calculator',
    label: 'Calculator',
    path: '/calculator',
    group: 'work',
    icon: Calculator,
    description: 'Bounded integer arithmetic · server-computed',
    availability: OWNER_TOKEN_REQUIRED,
    component: CalculatorPage,
  },
  {
    id: 'build',
    label: 'Build',
    path: '/build',
    group: 'build',
    icon: Shield,
    description: 'Interactive IDE workbench & governed Forge pipeline',
    availability: { state: 'available' },
    selection: [{ key: 'job', kind: 'forge-job', label: 'Forge job' }],
    component: BuildPage,
  },
  {
    id: 'forge',
    label: 'Forge',
    path: '/forge',
    group: 'build',
    icon: Shield,
    description: 'Governed coding agent',
    availability: { state: 'available' },
    selection: [{ key: 'job', kind: 'forge-job', label: 'Forge job' }],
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
    // A coding task is an owner-pilot admission row, so its link uses the
    // same `task` record parameter as Tasks (same kind, same validation).
    selection: [{ key: 'task', kind: 'task', label: 'coding task' }],
    component: CodingPage,
  },
  {
    id: 'ide',
    label: 'IDE',
    path: '/ide',
    group: 'build',
    icon: MessagesSquare,
    description: 'IDE sessions, changed files and bounded output · read-only',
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
    selection: [{ key: 'record', kind: 'memory-record', label: 'memory record' }],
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
    selection: [{ key: 'evidence', kind: 'evidence', label: 'evidence record', qualifiers: ['job'] }],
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
    // The proposal listing is the only record set this surface opens; the
    // page resolves the ID against the authorized read, the inspector only
    // explains a link the registry cannot resolve.
    selection: [{ key: 'proposal', kind: 'proposal', label: 'proposal' }],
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

/* ------------------------------------------------------------------ */
/* Record selection from the URL                                       */
/* ------------------------------------------------------------------ */

/**
 * One validated record selection. The URL expresses intent only: this type
 * exists only after the parameter belongs to the current surface and the ID
 * passed the local shape check. Workspace authority stays in authenticated
 * state, and the page still has to authorize the record itself.
 */
export interface WorkspaceSelection {
  kind: SelectionKind
  id: string
  /** Query parameter the ID arrived under. */
  param: string
  /** Registry id of the surface that opened it. */
  surfaceId: string
}

export type SelectionProblemState = 'invalid_id' | 'unpermitted' | 'needs_authority'

/**
 * Why a requested record cannot open. Explanations never reveal whether a
 * record exists for someone else: they describe only the link and the session.
 */
export interface SelectionProblem {
  state: SelectionProblemState
  /** Query parameter the link used. */
  param: string
  /** Requested ID, already bounded and made printable. */
  id: string
  explanation: string
  /** Surface whose link this is, when the parameter belongs to one. */
  owner?: UiSurface
}

export interface SelectionResolution {
  selection: WorkspaceSelection | null
  problem: SelectionProblem | null
}

const MAX_RECORD_ID = 200

/** Every record parameter any surface understands, keyed by parameter. */
function recordParams(): Map<string, { param: SelectionParam; surface: UiSurface }> {
  const map = new Map<string, { param: SelectionParam; surface: UiSurface }>()
  for (const surface of SURFACES) {
    for (const param of surface.selection ?? []) {
      if (!map.has(param.key)) map.set(param.key, { param, surface })
    }
  }
  return map
}

/** Printable, bounded, single-line form of a requested ID for explanations. */
function printableId(raw: string): string {
  return raw
    .replace(/\p{Cc}/gu, '')
    .slice(0, MAX_RECORD_ID)
}

function validRecordId(raw: string): boolean {
  if (raw.length === 0 || raw.length > MAX_RECORD_ID) return false
  if (raw !== raw.trim()) return false
  return !/\p{Cc}/u.test(raw)
}

/**
 * Resolve a record parameter in the URL against the current surface and
 * session. A parameter the surface permits wins over one it does not (a
 * qualifier such as Evidence's `job` is ordinary page state there). Unknown
 * query parameters are ignored; a known record parameter on the wrong surface
 * is explained, never mapped to another record.
 */
export function selectionForLocation(
  pathname: string,
  search: string,
  authority: SurfaceAuthority,
): SelectionResolution {
  const surface = surfaceForPath(pathname)
  if (!surface) return { selection: null, problem: null }
  const params = new URLSearchParams(search)
  const permitted = surface.selection ?? []
  // Qualifiers (Evidence's job ID) are page state for a permitted link, never
  // a record link of their own on this surface.
  const qualifierKeys = new Set(permitted.flatMap((param) => param.qualifiers ?? []))
  const chosen =
    permitted.find((param) => params.has(param.key))?.key ??
    [...recordParams().keys()].find((key) => params.has(key) && !qualifierKeys.has(key)) ??
    null
  if (!chosen) return { selection: null, problem: null }

  const value = params.get(chosen) ?? ''
  const id = printableId(value)
  const own = permitted.find((param) => param.key === chosen)
  const entry = recordParams().get(chosen)
  if (!own || !entry) {
    // Known elsewhere in the registry, not here: name the home surface.
    return {
      selection: null,
      problem: {
        state: 'unpermitted',
        param: chosen,
        id,
        owner: entry?.surface,
        explanation: entry
          ? `${entry.param.label} links open on ${entry.surface.label}, not ${surface.label}. Nothing was opened.`
          : `${chosen} is not a record link on ${surface.label}. Nothing was opened.`,
      },
    }
  }
  if (!validRecordId(value)) {
    return {
      selection: null,
      problem: {
        state: 'invalid_id',
        param: chosen,
        id,
        owner: surface,
        explanation: `This ${own.label} link does not name a valid record. Nothing was opened.`,
      },
    }
  }
  const lock = surfaceLock(surface, authority)
  if (lock.locked) {
    return {
      selection: null,
      problem: {
        state: 'needs_authority',
        param: chosen,
        id,
        owner: surface,
        explanation: `Opening this ${own.label} needs ${lock.gate ?? 'additional authority'}. Unlock in Settings to continue.`,
      },
    }
  }
  return { selection: { kind: own.kind, id, param: chosen, surfaceId: surface.id }, problem: null }
}

/** The same query string without one record parameter (filters are kept). */
export function withoutRecordParam(search: string, param: string): string {
  const next = new URLSearchParams(search)
  next.delete(param)
  const text = next.toString()
  return text ? `?${text}` : ''
}
