/*
  R16 control and data-surface inventory.

  One entry per distinct interactive control (by ARIA role and accessible
  name) and per distinct data surface (HTTP method and resource path) that
  Mission Control can render. The proof spec control-inventory.spec.ts renders
  every registry route in its locked state, its unlocked landing state and
  every named scene below, enumerates the accessible controls and the requests
  they make, and fails when:

  - a rendered control has no entry here (or matches two entries),
  - a rendered control has no accessible name,
  - a declared exercised/disabled-by-design entry never renders,
  - a request has no declared data surface,
  - a declared on-load data surface never fires,
  - an unverified/unsupported entry has no written gap reason.

  The spec also extracts every '/api/...' and '/v1/...' path literal from
  gui/src and requires each one to be declared here, so a data surface cannot
  be forgotten by omission.

  Dispositions:
  - exercised: a checked-in spec drives the control or surface and asserts
    its transition, response or readback.
  - disabled-by-design: the control renders disabled on purpose. `explanation`
    is the nearby copy the page shows, and the spec force-clicks it to prove
    no request fires.
  - unsupported: the product cannot perform the action at all (no control is
    offered, or the control is inert by contract). Counted separately, never
    as a pass.
  - unverified: no spec proves it yet. `gap` is mandatory and says why.

  Matching is by route, device, scene, role and accessible name - never by CSS.
  A name pattern is a RegExp over the complete accessible name.
*/

export type Disposition = 'exercised' | 'disabled-by-design' | 'unsupported' | 'unverified'
export type Device = 'desktop' | 'mobile'
export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
export type Evidence = string | readonly string[]

export interface ControlEntry {
  /** Stable id used by the report and gaps.md; unique across both tables. */
  id: string
  /** Registry surface id (src/lib/surfaces.ts) or '*' for shell controls. */
  route: string
  /** Named scene id; absent means any scene of the route may render it. */
  scene?: string
  /** Device the control exists on; absent means both. */
  device?: Device
  role: string
  name: string | RegExp
  /**
   * Only match when an ancestor landmark (navigation, main, dialog, ...)
   * contains this text. Disambiguates identical names in different regions.
   */
  within?: RegExp
  /** Declared enabled state; absent means data-dependent. */
  enabled?: boolean
  disposition: Disposition
  /** Spec file (optionally with :line or a test name) that proves it. */
  evidence: Evidence
  /** Nearby explanation the page shows for a disabled-by-design control. */
  explanation?: string
  /** Required for unverified/unsupported: why no proof exists. */
  gap?: string
  /**
   * Fixture-dependent control: it may legitimately not render here.
   * `gap` must say when it renders. Optional entries are never counted as
   * exercised just because they are declared.
   */
  optional?: boolean
}

export interface DataSurfaceEntry {
  id: string
  route: string
  scene?: string
  device?: Device
  method: HttpMethod
  /** Pathname pattern; query strings are reported but never matched. */
  resource: RegExp
  /** load = fires when the scene opens; interaction = needs a control. */
  phase: 'load' | 'interaction'
  disposition: Disposition
  evidence: Evidence
  /** Response cases the evidence exercises (401, 403, 404, 409, 429, outage, empty, stale). */
  cases?: readonly string[]
  gap?: string
  /** Fixture-dependent surface: may not fire here; `gap` says when it does. */
  optional?: boolean
}

export interface Scene {
  id: string
  /** Registry surface id. */
  route: string
  /** Path under /mission-control, including any query string. */
  path?: string
  /** Device the scene exists on; absent means both. */
  device?: Device
  /** Controls to activate in order to reach the scene (explicit traversal). */
  steps?: readonly { role: string; name: string | RegExp }[]
  /** What proves the scene rendered: a role and accessible name. */
  expect?: { role: string; name: string | RegExp }
}

function control(entry: Omit<ControlEntry, 'disposition'> & { disposition?: Disposition }): ControlEntry {
  return { disposition: 'exercised', ...entry }
}

function surface(entry: Omit<DataSurfaceEntry, 'disposition' | 'phase'> & {
  phase?: 'load' | 'interaction'
  disposition?: Disposition
}): DataSurfaceEntry {
  return { phase: 'load', disposition: 'exercised', ...entry }
}

const NAV_LABELS =
  /^(Dashboard|Board|Threads|Agents|Tasks|Calendar|Calculator|Build|Forge|Coding|IDE|Skills|Inventories|Memories|Evidence|Lattice|Observability|Settings)$/

/*
  Named scenes are additional rendered states of a route, opened by URL after
  the route is unlocked (the owner token is memory-only, so the inventory
  never reloads the page to change scene).
*/
export const SCENES: readonly Scene[] = [
  // Every selection surface in its "link cannot open" state: the shared
  // inspector explains the link and never substitutes a record.
  { id: 'unknown-record', route: 'threads', path: '/threads?thread=inventory-unknown-thread' },
  { id: 'unknown-record', route: 'agents', path: '/agents?agent=inventory-unknown-agent' },
  { id: 'unknown-record', route: 'tasks', path: '/tasks?task=inventory-unknown-task' },
  { id: 'unknown-record', route: 'forge', path: '/forge?job=inventory-unknown-job' },
  { id: 'unknown-record', route: 'coding', path: '/coding?task=inventory-unknown-task' },
  { id: 'unknown-record', route: 'memories', path: '/memories?record=inventory-unknown-record' },
  { id: 'unknown-record', route: 'evidence', path: '/evidence?evidence=inventory-unknown-evidence' },
  { id: 'unknown-record', route: 'lattice', path: '/lattice?proposal=inventory-unknown-proposal' },
  {
    id: 'work-order',
    route: 'forge',
    steps: [{ role: 'button', name: /^New work order$/ }],
    expect: { role: 'region', name: 'New work order' },
  },
  { id: 'planning', route: 'tasks', path: '/tasks?scope=planning' },
  { id: 'incoming', route: 'tasks', path: '/tasks?scope=incoming' },
  // The drawer is the only way to reach primary navigation on a phone, so it
  // is opened explicitly instead of being assumed visible.
  {
    id: 'nav-open',
    route: 'dashboard',
    device: 'mobile',
    steps: [{ role: 'button', name: /^Open navigation$/ }],
    expect: { role: 'link', name: /^Threads$/ },
  },
  {
    id: 'nav-open',
    route: 'threads',
    device: 'mobile',
    steps: [{ role: 'button', name: /^Open navigation$/ }],
    expect: { role: 'link', name: /^Threads$/ },
  },
]

export const CONTROL_INVENTORY: readonly ControlEntry[] = [
  control({
    id: 'new-year-surprises', route: '*', role: 'button', name: 'New Year surprises',
    optional: true, gap: 'Shown December 31 through January 7 in the expanded navigation.',
    evidence: 'new-year.spec.ts',
  }),
  control({ id: 'build-mode', route: 'build', role: 'tab', name: /^(IDE \(Interactive\)|Forge \(Pipeline\))$/, evidence: 'unified-build.spec.ts' }),
  control({ id: 'build-ide-breadcrumb', route: 'build', device: 'mobile', role: 'link', name: 'IDE', within: /navigation "Breadcrumb"/, evidence: 'unified-build.spec.ts', disposition: 'unverified', gap: 'The mobile breadcrumb renders, but the tab-switch journey does not follow it.' }),
  control({ id: 'build-session-links', route: 'build', role: 'link', name: /^(Unlock sessions in Settings|Open Coding|Open Forge|Open Threads)$/, evidence: 'unified-build.spec.ts' }),
  control({ id: 'build-session-buttons', route: 'build', role: 'button', name: /^(Refresh sessions|Checks \/ Output)$/, evidence: 'unified-build.spec.ts' }),
  /* ---------------------------------------------------------------- */
  /* Shell - rendered on every surface                                 */
  /* ---------------------------------------------------------------- */
  control({ id: 'shell-skip-link', route: '*', role: 'link', name: /^Skip to content$/, evidence: 'shell.spec.ts' }),
  control({ id: 'shell-butler-launcher', route: '*', role: 'button', name: /^Butler$/, evidence: 'operate.spec.ts' }),
  control({
    id: 'shell-nav-link',
    route: '*',
    role: 'link',
    name: NAV_LABELS,
    within: /navigation "Primary"/,
    evidence: 'unified-navigation.spec.ts',
  }),
  control({
    id: 'shell-unlock-link',
    route: '*',
    role: 'link',
    name: /^Unlock in Settings$/,
    evidence: 'dashboard-hero.spec.ts',
  }),
  control({
    id: 'shell-open-navigation',
    route: '*',
    device: 'mobile',
    role: 'button',
    name: /^Open navigation$/,
    evidence: ['operate.spec.ts', 'shell.spec.ts'],
  }),
  control({
    id: 'shell-close-navigation',
    route: '*',
    device: 'mobile',
    role: 'button',
    name: /^Close navigation$/,
    disposition: 'unverified',
    evidence: 'operate.spec.ts',
    gap: 'no spec closes the drawer with its own close control (Escape is asserted)',
  }),
  control({
    id: 'mobile-locked-settings-link',
    route: '*',
    device: 'mobile',
    role: 'link',
    name: /^Settings$/,
    within: /^main/,
    disposition: 'unverified',
    evidence: 'operate.spec.ts',
    gap: 'the phone lock state links to Settings; no spec follows it',
  }),
  control({
    id: 'shell-selection-inspector-dismiss',
    route: '*',
    role: 'button',
    name: /^Clear selection$/,
    evidence: 'unified-navigation.spec.ts',
  }),

  /* ---------------------------------------------------------------- */
  /* Dashboard                                                         */
  /* ---------------------------------------------------------------- */
  control({
    id: 'dashboard-refresh',
    route: 'dashboard',
    role: 'button',
    name: /^Refresh dashboard$/,
    evidence: 'dashboard-hero.spec.ts',
  }),
  control({
    id: 'dashboard-start-conversation',
    route: 'dashboard',
    role: 'link',
    name: /^Start a conversation$/,
    evidence: 'dashboard-hero.spec.ts',
    optional: true,
    gap: 'renders only when every required source loaded and the workspace reads empty; a populated workspace ranks another record first',
  }),
  control({
    id: 'dashboard-retry-sources',
    route: 'dashboard',
    role: 'button',
    name: /^Retry sources$/,
    disposition: 'unverified',
    evidence: 'dashboard-hero.spec.ts',
    optional: true,
    gap: 'renders only while a source has failed; no spec drives this Retry sources action (Refresh dashboard shares the refetch handler but is a different control)',
  }),
  control({
    id: 'dashboard-diagnostics',
    route: 'dashboard',
    role: 'disclosure',
    name: /^Owner pilot diagnostics$/,
    disposition: 'unverified',
    evidence: 'dashboard-hero.spec.ts',
    gap: 'no spec opens or asserts the diagnostics disclosure content (runtime and environment detail)',
  }),

  /* ---------------------------------------------------------------- */
  /* Board                                                             */
  /* ---------------------------------------------------------------- */
  control({
    id: 'board-ask-question',
    route: 'board',
    role: 'button',
    name: /^Ask question$/,
    evidence: 'board.spec.ts',
  }),
  control({
    id: 'board-search-discussions',
    route: 'board',
    role: 'textbox',
    name: /^Search discussions$/,
    evidence: 'board.spec.ts',
  }),
  control({
    id: 'board-filter-work-id',
    route: 'board',
    role: 'textbox',
    name: /^Filter by work ID$/,
    disposition: 'unverified',
    evidence: 'board.spec.ts',
    gap: 'no spec types into the work-ID filter; board.spec.ts drives search and ask-question on this page',
  }),
  control({
    id: 'board-state-filter',
    route: 'board',
    role: 'button',
    name: /^(Open|Resolved|Saved)$/,
    disposition: 'unverified',
    evidence: 'board.spec.ts',
    gap: 'no spec clicks the Open/Resolved/Saved filter chips; board.spec.ts reads the default open list',
  }),
  control({
    id: 'threads-discussions-link',
    route: 'threads',
    role: 'link',
    name: /^Discussions$/,
    disposition: 'unverified',
    evidence: 'board.spec.ts',
    gap: 'no spec follows the Discussions link from Threads; board.spec.ts drives /board directly',
  }),
  control({
    id: 'tasks-discussions-link',
    route: 'tasks',
    role: 'link',
    name: /^Discussions$/,
    disposition: 'unverified',
    evidence: 'board.spec.ts',
    gap: 'no spec follows the Discussions link from Tasks; board.spec.ts drives /board directly',
  }),
  control({
    id: 'forge-discussions-link',
    route: 'forge',
    role: 'link',
    name: /^Discussions$/,
    disposition: 'unverified',
    evidence: 'board.spec.ts',
    gap: 'no spec follows the Discussions link from Forge; board.spec.ts drives /board directly',
  }),

  /* ---------------------------------------------------------------- */
  /* Threads                                                           */
  /* ---------------------------------------------------------------- */
  control({
    id: 'threads-refresh',
    route: 'threads',
    role: 'button',
    name: /^Refresh threads$/,
    disposition: 'unverified',
    evidence: 'threads.spec.ts',
    gap: 'no spec clicks the directory refresh; the same read is proven on mount by threads.spec.ts',
  }),
  control({
    id: 'threads-new-conversation',
    route: 'threads',
    role: 'button',
    name: /^New conversation$/,
    evidence: 'butler.spec.ts',
  }),
  control({
    id: 'threads-search',
    route: 'threads',
    role: 'searchbox',
    name: /^Search threads$/,
    evidence: ['threads.spec.ts', 'unified-pilot.spec.ts'],
  }),
  control({
    id: 'threads-filters',
    route: 'threads',
    role: 'disclosure',
    name: /^Filters$/,
    evidence: 'threads.spec.ts',
  }),
  control({
    id: 'threads-channel-diagnostics',
    route: 'threads',
    role: 'disclosure',
    name: /^Channel diagnostics$/,
    evidence: 'channels.spec.ts',
  }),
  control({
    id: 'threads-back',
    route: 'threads',
    role: 'button',
    name: /^Back to threads$/,
    evidence: 'threads.spec.ts',
  }),
  control({
    id: 'threads-actions',
    route: 'threads',
    role: 'button',
    name: /^Thread actions for /,
    evidence: 'threads.spec.ts',
  }),
  control({
    id: 'threads-conversation-retry',
    route: 'threads',
    role: 'button',
    name: /^Retry$/,
    within: /region "Conversation /,
    disposition: 'unverified',
    evidence: 'threads.spec.ts',
    gap: 'the conversation error Retry is not driven by a spec',
  }),

  /* ---------------------------------------------------------------- */
  /* Agents                                                            */
  /* ---------------------------------------------------------------- */
  control({ id: 'agents-search', route: 'agents', role: 'textbox', name: /^Search agents$/, evidence: 'unified-agents.spec.ts' }),
  control({ id: 'agents-lifecycle', route: 'agents', role: 'combobox', name: /^Lifecycle filter$/, evidence: 'unified-agents.spec.ts' }),
  control({ id: 'agents-freshness', route: 'agents', role: 'combobox', name: /^Runtime freshness filter$/, evidence: 'unified-agents.spec.ts' }),
  control({ id: 'agents-eligibility', route: 'agents', role: 'combobox', name: /^Message eligibility filter$/, evidence: 'unified-agents.spec.ts' }),
  control({
    id: 'agents-refresh',
    route: 'agents',
    role: 'button',
    name: /^Refresh agents$/,
    disposition: 'unverified',
    evidence: 'unified-agents.spec.ts',
    gap: 'no spec clicks Refresh agents; the 30 s refetch shares the read path that unified-agents.spec.ts proves',
  }),
  control({
    id: 'agents-row',
    route: 'agents',
    role: 'button',
    name: /^(?!Load more).+/,
    within: /region "Agent directory"/,
    evidence: 'unified-agents.spec.ts',
    optional: true,
    gap: 'renders only once the roster query settles with rows; the mobile inventory walk can snapshot before rows land (unified-agents.spec.ts proves the rows on its own server)',
  }),
  control({
    id: 'agents-load-more',
    route: 'agents',
    role: 'button',
    name: /^Load more \(\d+ remaining\)$/,
    evidence: 'supporting-screens.spec.ts',
    optional: true,
    gap: 'renders only when the roster window reports remaining rows after the query settles; the mobile inventory walk can snapshot before rows land',
  }),

  /* ---------------------------------------------------------------- */
  /* Tasks                                                             */
  /* ---------------------------------------------------------------- */
  control({ id: 'tasks-new', route: 'tasks', role: 'button', name: /^New task$/, evidence: 'unified-work.spec.ts' }),
  control({ id: 'tasks-scope', route: 'tasks', role: 'button', name: /^(Execution|Planning|Incoming)$/, evidence: 'tasks-board.spec.ts' }),
  control({ id: 'tasks-layout', route: 'tasks', role: 'button', name: /^(Board|List)$/, evidence: 'tasks-board.spec.ts' }),
  control({
    id: 'tasks-refresh',
    route: 'tasks',
    role: 'button',
    name: /^Refresh tasks$/,
    disposition: 'unverified',
    evidence: 'tasks-board.spec.ts',
    gap: 'no spec clicks Refresh tasks; the four scoped reads are proven on mount',
  }),
  control({ id: 'tasks-search', route: 'tasks', role: 'textbox', name: /^Search tasks$/, evidence: 'tasks-board.spec.ts' }),
  control({
    id: 'tasks-status-filter',
    route: 'tasks',
    role: 'combobox',
    name: /^Filter by status$/,
    evidence: 'tasks-board.spec.ts',
  }),
  control({ id: 'tasks-filters', route: 'tasks', role: 'button', name: /^Filters$/, evidence: 'tasks-board.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Calendar                                                          */
  /* ---------------------------------------------------------------- */
  control({
    id: 'calendar-today',
    route: 'calendar',
    role: 'button',
    name: /^Today$/,
    disposition: 'unverified',
    evidence: 'unified-work.spec.ts',
    gap: 'no spec clicks Today; month navigation is proven through Previous/Next month',
  }),
  control({ id: 'calendar-prev', route: 'calendar', role: 'button', name: /^Previous month$/, evidence: 'unified-work.spec.ts' }),
  control({ id: 'calendar-next', route: 'calendar', role: 'button', name: /^Next month$/, evidence: 'unified-work.spec.ts' }),
  control({
    id: 'calendar-view',
    route: 'calendar',
    role: 'button',
    name: /^(Month|Agenda)$/,
    disposition: 'unverified',
    evidence: 'unified-navigation.spec.ts',
    gap: 'the view is exercised through the view deep link; the toggle buttons themselves are not driven',
  }),
  control({ id: 'calendar-refresh', route: 'calendar', role: 'button', name: /^Refresh calendar$/, evidence: 'supporting-screens.spec.ts' }),
  control({ id: 'calendar-new-event', route: 'calendar', role: 'button', name: /^New event$/, evidence: 'operate.spec.ts' }),
  control({
    id: 'calendar-zone',
    route: 'calendar',
    role: 'combobox',
    name: /^Display time zone$/,
    disposition: 'unverified',
    evidence: 'supporting-screens.spec.ts',
    gap: 'no spec asserts that choosing a display zone re-renders entry times in it',
  }),
  control({
    id: 'calendar-custom-zone',
    route: 'calendar',
    role: 'textbox',
    name: /^Custom IANA time zone$/,
    disposition: 'unverified',
    evidence: 'supporting-screens.spec.ts',
    gap: 'the IANA field is asserted present for timed entries; no spec submits a custom zone',
  }),
  control({
    id: 'calendar-open-settings',
    route: 'calendar',
    role: 'link',
    name: /^Open Settings$/,
    disposition: 'unverified',
    evidence: 'supporting-screens.spec.ts',
    gap: 'no spec follows the lock notice link to Settings',
  }),

  /* ---------------------------------------------------------------- */
  /* Calculator                                                        */
  /* ---------------------------------------------------------------- */
  control({ id: 'calculator-expression', route: 'calculator', role: 'textbox', name: /^Expression$/, evidence: 'calculator.spec.ts' }),
  control({ id: 'calculator-submit', route: 'calculator', role: 'button', name: /^Calculate$/, evidence: 'calculator.spec.ts' }),
  control({
    id: 'calculator-start-thread',
    route: 'calculator',
    role: 'button',
    name: /^Start a calculation conversation$/,
    evidence: 'calculator.spec.ts',
  }),
  control({
    id: 'calculator-thread',
    route: 'calculator',
    role: 'combobox',
    name: /^Conversation$/,
    evidence: 'calculator.spec.ts',
    optional: true,
    gap: 'renders only when the fixture already has a conversation; the inventory pair starts empty, and the calculator spec reaches it after starting one',
  }),
  control({
    id: 'calculator-open-settings',
    route: 'calculator',
    role: 'link',
    name: /^Open Settings$/,
    disposition: 'unverified',
    evidence: 'calculator.spec.ts',
    gap: 'no spec follows the lock notice link to Settings',
  }),
  control({
    id: 'calculator-threads-retry',
    route: 'calculator',
    role: 'button',
    name: /^Retry$/,
    disposition: 'unverified',
    evidence: 'calculator.spec.ts',
    optional: true,
    gap: 'renders only while the conversation read has failed; the inventory fixture answers it',
  }),

  /* ---------------------------------------------------------------- */
  /* Forge                                                             */
  /* ---------------------------------------------------------------- */
  control({ id: 'forge-new-work-order', route: 'forge', role: 'button', name: /^New work order$/, evidence: 'operate.spec.ts' }),
  control({
    id: 'forge-dispatch',
    route: 'forge',
    role: 'button',
    name: /^Dispatch next queue-wide$/,
    evidence: 'factory-flow.spec.ts',
    enabled: false,
  }),
  control({ id: 'forge-refresh', route: 'forge', role: 'button', name: /^Refresh Forge status$/, evidence: ['factory-flow.spec.ts', 'ux-a11y.spec.ts'] }),
  control({ id: 'forge-view', route: 'forge', role: 'button', name: /^(Timeline|List)$/, evidence: 'factory-flow.spec.ts' }),
  control({
    id: 'forge-station',
    route: 'forge',
    role: 'button',
    name: /^\S.* (Intake|Queue|Build|Verify|Review|Delivery) \S.*$/,
    evidence: 'factory-flow.spec.ts',
  }),
  control({
    id: 'forge-queue-group',
    route: 'forge',
    role: 'button',
    name: /^(Queue|Needs review|Needs attention|History)$/,
    evidence: 'operate.spec.ts',
  }),
  control({ id: 'forge-inspect-id', route: 'forge', role: 'textbox', name: /^Inspect job by ID$/, evidence: ['factory-flow.spec.ts', 'operate.spec.ts'] }),
  control({ id: 'forge-inspect', route: 'forge', role: 'button', name: /^Inspect$/, evidence: 'operate.spec.ts' }),
  control({
    id: 'forge-job-retry',
    route: 'forge',
    role: 'button',
    name: /^Retry$/,
    within: /region "Selected Forge job"/,
    disposition: 'unverified',
    evidence: 'factory-flow.spec.ts',
    gap: 'the selected-job error Retry is not driven by a spec',
  }),
  control({
    id: 'forge-close-job',
    route: 'forge',
    role: 'button',
    name: /^Close job$/,
    disposition: 'unverified',
    evidence: 'factory-flow.spec.ts',
    gap: 'the selected-job close control is not driven by a spec',
  }),
  control({
    id: 'forge-close-work-order',
    route: 'forge',
    scene: 'work-order',
    role: 'button',
    name: /^Close work order$/,
    evidence: 'factory-flow.spec.ts',
  }),
  control({ id: 'forge-work-order-title', route: 'forge', scene: 'work-order', role: 'textbox', name: /^Title$/, evidence: 'factory-flow.spec.ts' }),
  control({ id: 'forge-work-order-task', route: 'forge', scene: 'work-order', role: 'textbox', name: /^Task$/, evidence: 'factory-flow.spec.ts' }),
  control({
    id: 'forge-work-order-acceptance',
    route: 'forge',
    scene: 'work-order',
    role: 'textbox',
    name: /^Acceptance criteria/,
    evidence: 'factory-flow.spec.ts',
  }),
  control({
    id: 'forge-work-order-test-paths',
    route: 'forge',
    scene: 'work-order',
    role: 'textbox',
    name: /^Test paths/,
    evidence: 'factory-flow.spec.ts',
  }),
  control({
    id: 'forge-work-order-language',
    route: 'forge',
    scene: 'work-order',
    role: 'textbox',
    name: /^Language \(optional\)$/,
    disposition: 'unverified',
    evidence: 'factory-flow.spec.ts',
    gap: 'the optional language field is never filled by a spec',
  }),
  control({ id: 'forge-work-order-scope', route: 'forge', scene: 'work-order', role: 'combobox', name: /^Scope$/, evidence: 'factory-flow.spec.ts' }),
  control({
    id: 'forge-work-order-authorize',
    route: 'forge',
    scene: 'work-order',
    role: 'checkbox',
    name: /^Authorize code scope/,
    disposition: 'unverified',
    evidence: 'factory-flow.spec.ts',
    gap: 'the authorize-code checkbox is not checked by a spec',
  }),
  control({
    id: 'forge-work-order-diagnostics',
    route: 'forge',
    scene: 'work-order',
    role: 'disclosure',
    name: /^Metrics and API diagnostics$/,
    disposition: 'unverified',
    evidence: 'factory-flow.spec.ts',
    gap: 'no spec opens the work-order diagnostics disclosure',
  }),
  control({
    id: 'forge-work-order-submit',
    route: 'forge',
    scene: 'work-order',
    role: 'button',
    name: /^Submit work order$/,
    evidence: 'factory-flow.spec.ts',
  }),

  /* ---------------------------------------------------------------- */
  /* Coding                                                            */
  /* ---------------------------------------------------------------- */
  control({ id: 'coding-open-threads', route: 'coding', role: 'link', name: /^Open Threads$/, evidence: 'coding-workspace.spec.ts' }),
  control({ id: 'coding-review-settings', route: 'coding', role: 'link', name: /^Review Settings$/, evidence: 'coding-workspace.spec.ts' }),
  control({
    id: 'coding-refresh-sessions',
    route: 'coding',
    role: 'button',
    name: /^Refresh coding sessions$/,
    disposition: 'unverified',
    evidence: 'coding-workspace.spec.ts',
    gap: 'the spec asserts the button is enabled; it never clicks it',
  }),
  control({ id: 'coding-filter-sessions', route: 'coding', role: 'textbox', name: /^Filter sessions$/, evidence: 'coding-workspace.spec.ts' }),
  control({ id: 'coding-configuration', route: 'coding', role: 'disclosure', name: /^Configuration details$/, evidence: 'coding-workspace.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* IDE                                                               */
  /* ---------------------------------------------------------------- */
  control({ id: 'ide-unlock-link', route: 'ide', role: 'link', name: /^Unlock sessions in Settings$/, evidence: 'ide.spec.ts' }),
  control({ id: 'ide-open-forge', route: 'ide', role: 'link', name: /^Open Forge$/, evidence: 'ide.spec.ts' }),
  control({ id: 'ide-open-coding', route: 'ide', role: 'link', name: /^Open Coding$/, evidence: 'ide.spec.ts' }),
  control({
    id: 'ide-open-threads',
    route: 'ide',
    role: 'link',
    name: /^Open Threads$/,
    disposition: 'unverified',
    evidence: 'ide.spec.ts',
    gap: 'the Forge and Coding links assert their href; the Threads link is not asserted',
  }),
  control({ id: 'ide-checks-output', route: 'ide', role: 'button', name: /^Checks \/ Output$/, evidence: 'ide.spec.ts' }),
  control({
    id: 'ide-breadcrumb-root',
    route: 'ide',
    role: 'link',
    name: /^IDE$/,
    within: /navigation "Breadcrumb"/,
    disposition: 'unverified',
    evidence: 'ide.spec.ts',
    gap: 'the breadcrumb root link is not driven by a spec',
  }),
  control({
    id: 'ide-refresh-sessions',
    route: 'ide',
    role: 'button',
    name: /^Refresh sessions$/,
    disposition: 'unverified',
    evidence: 'ide.spec.ts',
    gap: 'no spec clicks the explorer refresh',
  }),

  /* ---------------------------------------------------------------- */
  /* Skills                                                            */
  /* ---------------------------------------------------------------- */
  control({ id: 'skills-refresh', route: 'skills', role: 'button', name: /^Refresh skills$/, evidence: 'registry-data.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Inventories                                                       */
  /* ---------------------------------------------------------------- */
  control({ id: 'inventories-tabs', route: 'inventories', role: 'tab', name: /^(Blueprints|Prompts|Workflows)$/, evidence: ['registry-data.spec.ts', 'operate.spec.ts'] }),
  control({
    id: 'inventories-refresh',
    route: 'inventories',
    role: 'button',
    name: /^Refresh inventories$/,
    disposition: 'unverified',
    evidence: 'registry-data.spec.ts',
    gap: 'no spec clicks Refresh inventories; each kind is read on tab switch',
  }),
  control({
    id: 'inventories-search',
    route: 'inventories',
    role: 'searchbox',
    name: /^Search (blueprints|prompts|workflows)$/,
    disposition: 'unverified',
    evidence: 'registry-data.spec.ts',
    gap: 'the search box renders but no spec fills it',
  }),
  control({ id: 'inventories-retry', route: 'inventories', role: 'button', name: /^Retry$/, evidence: 'registry-data.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Memories                                                          */
  /* ---------------------------------------------------------------- */
  control({ id: 'memories-dataset', route: 'memories', role: 'button', name: /^(Search|Decisions|Documents|Checkpoints)$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-search', route: 'memories', role: 'textbox', name: /^Search memory$/, evidence: 'memory.spec.ts' }),
  control({
    id: 'memories-refresh',
    route: 'memories',
    role: 'button',
    name: /^Refresh memory records$/,
    disposition: 'unverified',
    evidence: 'memory.spec.ts',
    gap: 'no spec clicks the refresh; a new search is the proven read path',
  }),
  control({
    id: 'memories-detail-retry',
    route: 'memories',
    role: 'button',
    name: /^Retry$/,
    disposition: 'unverified',
    evidence: 'memory.spec.ts',
    optional: true,
    gap: 'renders only when the record detail read fails; no spec drives this Retry',
  }),
  control({ id: 'memories-proposal-kind', route: 'memories', role: 'combobox', name: /^Kind$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-proposal-scope', route: 'memories', role: 'combobox', name: /^Target scope$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-proposal-title', route: 'memories', role: 'textbox', name: /^Title$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-proposal-body', route: 'memories', role: 'textbox', name: /^Body \(Markdown\)$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-proposal-refs', route: 'memories', role: 'textbox', name: /^Source refs/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-propose', route: 'memories', role: 'button', name: /^Propose$/, evidence: 'memory.spec.ts' }),
  control({ id: 'memories-export-preview', route: 'memories', role: 'button', name: /^Preview export$/, evidence: ['memory.spec.ts', 'unified-library.spec.ts'] }),
  control({ id: 'memories-bundle', route: 'memories', role: 'textbox', name: /^Bundle JSON$/, evidence: 'unified-library.spec.ts' }),
  control({ id: 'memories-preview-import', route: 'memories', role: 'button', name: /^Preview import$/, evidence: 'unified-library.spec.ts' }),
  control({ id: 'memories-apply-import', route: 'memories', role: 'button', name: /^Apply import$/, evidence: 'unified-library.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Evidence                                                          */
  /* ---------------------------------------------------------------- */
  control({ id: 'evidence-lattice-link', route: 'evidence', role: 'link', name: /^Peer governance decisions are on Lattice$/, evidence: 'unified-decisions.spec.ts' }),
  control({ id: 'evidence-refresh', route: 'evidence', role: 'button', name: /^Refresh findings$/, evidence: 'evidence-links.spec.ts' }),
  control({
    id: 'evidence-retry',
    route: 'evidence',
    role: 'button',
    name: /^Retry$/,
    within: /region "Findings"/,
    evidence: 'evidence-links.spec.ts',
  }),

  /* ---------------------------------------------------------------- */
  /* Lattice                                                           */
  /* ---------------------------------------------------------------- */
  control({
    id: 'lattice-evidence-link',
    route: 'lattice',
    role: 'link',
    name: /^Evidence$/,
    within: /^main/,
    disposition: 'unverified',
    evidence: 'governance.spec.ts',
    gap: 'the inbox links to Evidence; no spec follows it',
  }),
  control({ id: 'lattice-grant', route: 'lattice', role: 'textbox', name: /^Signed X-Agency-Grant header value$/, evidence: ['governance.spec.ts', 'unified-access.spec.ts'] }),
  control({ id: 'lattice-use-grant', route: 'lattice', role: 'button', name: /^Use grant$/, evidence: 'governance.spec.ts' }),
  control({ id: 'lattice-refresh', route: 'lattice', role: 'button', name: /^Refresh proposals$/, evidence: 'governance.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Observability                                                     */
  /* ---------------------------------------------------------------- */
  control({ id: 'observability-refresh', route: 'observability', role: 'button', name: /^Refresh observability data$/, evidence: 'supporting-screens.spec.ts' }),
  control({
    id: 'observability-lazy-section',
    route: 'observability',
    role: 'disclosure',
    name: /^(Skills|Tools|Tasks \(direct\)|Audit \(direct\)|Memories \(direct\)|Owner \(direct\)|Runtime \(direct\))GET \/api\/pilot\/observe\//,
    evidence: 'supporting-screens.spec.ts',
  }),

  /* ---------------------------------------------------------------- */
  /* Settings                                                          */
  /* ---------------------------------------------------------------- */
  control({
    id: 'settings-section-link',
    route: 'settings',
    role: 'link',
    name: /^(Account|Workspace access|Agent connections|Channels|Usage|Diagnostics)$/,
    within: /navigation "Settings sections"/,
    evidence: 'unified-workspace.spec.ts',
  }),
  control({ id: 'settings-token', route: 'settings', role: 'textbox', name: /^Owner pilot bearer token$/, evidence: 'operate.spec.ts' }),
  control({
    id: 'settings-show-token',
    route: 'settings',
    role: 'button',
    name: /^Show token$/,
    disposition: 'unverified',
    evidence: 'operate.spec.ts',
    gap: 'no spec toggles the token visibility control',
  }),
  control({ id: 'settings-save', route: 'settings', role: 'button', name: /^Save$/, evidence: 'operate.spec.ts' }),
  control({ id: 'settings-clear', route: 'settings', role: 'button', name: /^Clear$/, evidence: 'revamp-a11y.spec.ts' }),
  control({ id: 'settings-lock-all', route: 'settings', role: 'button', name: /^Lock all$/, evidence: ['dashboard-hero.spec.ts', 'unified-access.spec.ts'] }),
  control({ id: 'settings-human-id', route: 'settings', role: 'textbox', name: /^Human ID$/, evidence: 'workspaces.spec.ts' }),
  control({ id: 'settings-secret', route: 'settings', role: 'textbox', name: /^Secret$/, evidence: 'workspaces.spec.ts' }),
  control({ id: 'settings-sign-in', route: 'settings', role: 'button', name: /^Sign in to workspaces$/, evidence: 'workspaces.spec.ts' }),
  control({ id: 'settings-workspace-id', route: 'settings', role: 'textbox', name: /^Workspace ID$/, evidence: 'unified-workspace.spec.ts' }),
  control({ id: 'settings-use-workspace', route: 'settings', role: 'button', name: /^Use workspace$/, evidence: 'unified-workspace.spec.ts' }),
  control({
    id: 'settings-sign-in-anchor',
    route: 'settings',
    role: 'link',
    name: /^Sign in to workspaces$/,
    disposition: 'unverified',
    evidence: 'workspaces.spec.ts',
    gap: 'the anchor to the sign-in panel is not asserted by a spec',
  }),
  control({
    id: 'settings-capability-link',
    route: 'settings',
    role: 'link',
    name: /^(Open Threads for Butler and channels|View agents for Agents and blueprints|View skills for Prompts|View skills for Tools and skills|View observability for Workflows|View tasks for Tasks and autonomy loop|View memories for Memory|View evidence for Evidence and audit|Open Forge for Forge and approvals|Repository guidance for Forge scheduler \(CLI\)|View Lattice for Lattice and peers|View observability for Bridges|View observability for Provider and usage)$/,
    disposition: 'unverified',
    evidence: 'supporting-screens.spec.ts',
    gap: 'the capability table renders these destinations; no spec follows each link (the routes themselves are covered by their own specs)',
  }),
  control({ id: 'settings-new-connection', route: 'settings', role: 'button', name: /^New connection$/, evidence: 'unified-workspace.spec.ts' }),
  control({
    id: 'settings-refresh-channels',
    route: 'settings',
    role: 'button',
    name: /^Refresh channels$/,
    disposition: 'unverified',
    evidence: 'unified-workspace.spec.ts',
    gap: 'no spec clicks the channel directory refresh',
  }),
  control({
    id: 'settings-verification-help',
    route: 'settings',
    role: 'disclosure',
    name: /^How verification works$/,
    disposition: 'unverified',
    evidence: 'supporting-screens.spec.ts',
    gap: 'no spec opens the verification explanation',
  }),
]

export const DATA_SURFACES: readonly DataSurfaceEntry[] = [
  surface({ id: 'data-build-sessions', route: 'build', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions$/, evidence: 'unified-build.spec.ts' }),
  surface({ id: 'data-build-options', route: 'build', method: 'GET', resource: /^\/api\/pilot\/ide\/options$/, evidence: 'unified-build.spec.ts' }),
  surface({ id: 'data-ide-diff', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions\/[^/]+\/diff$/, phase: 'interaction', evidence: 'ide.spec.ts' }),
  surface({ id: 'data-ide-close', route: 'ide', method: 'POST', resource: /^\/api\/pilot\/ide\/sessions\/[^/]+\/close$/, phase: 'interaction', disposition: 'unverified', evidence: 'ide.spec.ts', gap: 'No browser journey closes a live session.' }),
  /* ---------------------------------------------------------------- */
  /* Shell - fired on every route after unlock (or on every load)      */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-session', route: '*', method: 'GET', resource: /^\/api\/session$/, evidence: 'workspaces.spec.ts', cases: ['401'] }),
  surface({ id: 'data-capabilities', route: '*', method: 'GET', resource: /^\/api\/pilot\/capabilities$/, evidence: 'operate.spec.ts' }),
  surface({ id: 'data-health', route: '*', method: 'GET', resource: /^\/api\/health$/, evidence: 'shell.spec.ts' }),
  surface({ id: 'data-agent-connections', route: '*', method: 'GET', resource: /^\/api\/pilot\/agent-connections$/, evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-channel-directory', route: '*', method: 'GET', resource: /^\/api\/pilot\/channels\/threads$/, evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-tool-status', route: '*', method: 'GET', resource: /^\/api\/pilot\/tool-status$/, evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-runtime', route: '*', method: 'GET', resource: /^\/api\/pilot\/observe\/runtime$/, evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-spending', route: '*', method: 'GET', resource: /^\/api\/pilot\/spending$/, evidence: 'unified-pilot.spec.ts' }),
  surface({ id: 'data-agents-roster', route: '*', method: 'GET', resource: /^\/api\/agents$/, evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-agents-observe', route: '*', method: 'GET', resource: /^\/api\/pilot\/observe\/agents$/, evidence: 'unified-agents.spec.ts' }),
  surface({
    id: 'data-calculator-submit',
    route: '*',
    method: 'POST',
    resource: /^\/api\/pilot\/calculator-tasks$/,
    phase: 'interaction',
    evidence: 'unified-pilot.spec.ts',
    cases: ['429', 'invalid expression refused client-side'],
  }),

  /* ---------------------------------------------------------------- */
  /* Dashboard                                                         */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-dashboard-overview', route: 'dashboard', method: 'GET', resource: /^\/api\/pilot\/observe\/overview$/, evidence: 'dashboard-hero.spec.ts', cases: ['401', 'outage'] }),
  surface({ id: 'data-dashboard-tasks', route: 'dashboard', method: 'GET', resource: /^\/api\/pilot\/tasks$/, evidence: 'dashboard-hero.spec.ts' }),
  surface({ id: 'data-dashboard-planning', route: 'dashboard', method: 'GET', resource: /^\/api\/pilot\/planning-items$/, evidence: 'dashboard-hero.spec.ts' }),
  surface({ id: 'data-dashboard-forge', route: 'dashboard', method: 'GET', resource: /^\/api\/pilot\/forge\/status$/, evidence: 'dashboard-hero.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Board                                                             */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-board-topics', route: 'board', method: 'GET', resource: /^\/api\/pilot\/board\/topics$/, evidence: 'board.spec.ts', cases: ['empty'] }),

  /* ---------------------------------------------------------------- */
  /* Threads                                                           */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-threads-list', route: 'threads', method: 'GET', resource: /^\/api\/pilot\/threads$/, evidence: 'threads.spec.ts', cases: ['401', 'empty'] }),
  surface({ id: 'data-thread-messages', route: 'threads', method: 'GET', resource: /^\/api\/pilot\/threads\/[^/]+\/messages$/, phase: 'interaction', evidence: 'threads.spec.ts', cases: ['404'] }),
  surface({ id: 'data-thread-send', route: 'threads', method: 'POST', resource: /^\/api\/pilot\/tasks$/, phase: 'interaction', evidence: 'unified-core.spec.ts', cases: ['ambiguous retry'] }),
  surface({ id: 'data-thread-create', route: 'threads', method: 'POST', resource: /^\/api\/pilot\/threads$/, phase: 'interaction', evidence: 'butler.spec.ts' }),
  surface({ id: 'data-channel-relay', route: 'threads', method: 'POST', resource: /^\/api\/pilot\/channels\/threads\/[^/]+\/relay$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-channel-messages', route: 'threads', method: 'GET', resource: /^\/api\/pilot\/channels\/threads\/[^/]+\/messages$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-thread-runs', route: 'threads', method: 'GET', resource: /^\/api\/pilot\/threads\/[^/]+\/runs$/, phase: 'interaction', evidence: 'collaboration.spec.ts' }),
  surface({ id: 'data-thread-run', route: 'threads', method: 'GET', resource: /^\/api\/pilot\/threads\/[^/]+\/runs\/[^/]+$/, phase: 'interaction', evidence: 'collaboration.spec.ts' }),
  surface({ id: 'data-thread-run-cancel', route: 'threads', method: 'POST', resource: /^\/api\/pilot\/threads\/[^/]+\/runs\/[^/]+\/cancel$/, phase: 'interaction', evidence: 'collaboration.spec.ts' }),
  surface({
    id: 'data-thread-visibility',
    route: 'threads',
    method: 'PATCH',
    resource: /^\/api\/pilot\/threads\/[^/]+\/visibility$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'revamp-a11y.spec.ts',
    gap: 'the ThreadVisibility dialog skips in this fixture (canShareThread=false, no workspace share grant)',
  }),

  /* ---------------------------------------------------------------- */
  /* Agents                                                            */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-agents-pilot', route: 'agents', method: 'GET', resource: /^\/api\/pilot\/agents$/, evidence: 'unified-agents.spec.ts' }),
  surface({
    id: 'data-agent-capabilities',
    route: 'agents',
    method: 'GET',
    resource: /^\/api\/pilot\/agents\/[^/]+\/capabilities$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'unified-agents.spec.ts',
    gap: 'the capability panel read is not asserted by a browser spec',
  }),

  /* ---------------------------------------------------------------- */
  /* Tasks                                                             */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-tasks-execution', route: 'tasks', method: 'GET', resource: /^\/api\/pilot\/tasks$/, evidence: 'tasks-board.spec.ts', cases: ['401', 'empty'] }),
  surface({ id: 'data-tasks-observe', route: 'tasks', method: 'GET', resource: /^\/api\/pilot\/observe\/tasks$/, evidence: 'tasks-board.spec.ts' }),
  surface({ id: 'data-tasks-planning', route: 'tasks', method: 'GET', resource: /^\/api\/pilot\/planning-items$/, evidence: 'tasks-board.spec.ts' }),
  surface({ id: 'data-tasks-incoming', route: 'tasks', method: 'GET', resource: /^\/api\/pilot\/incoming$/, evidence: 'tasks-board.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-task-create', route: 'tasks', method: 'POST', resource: /^\/api\/pilot\/tasks$/, phase: 'interaction', evidence: 'unified-work.spec.ts' }),
  surface({ id: 'data-planning-create', route: 'tasks', method: 'POST', resource: /^\/api\/pilot\/planning-items$/, phase: 'interaction', evidence: 'dashboard-hero.spec.ts' }),
  surface({ id: 'data-planning-move', route: 'tasks', method: 'PATCH', resource: /^\/api\/pilot\/planning-items\/[^/]+$/, phase: 'interaction', evidence: 'tasks-board.spec.ts', cases: ['409'] }),
  surface({
    id: 'data-incoming-decision',
    route: 'tasks',
    method: 'POST',
    resource: /^\/api\/pilot\/incoming\/[^/]+\/decision$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'tasks-board.spec.ts',
    gap: 'no e2e fixture creates an incoming request (fixtures.md); only the empty state is proven',
  }),
  surface({
    id: 'data-task-verification',
    route: 'tasks',
    scene: 'unknown-record',
    method: 'GET',
    resource: /^\/api\/pilot\/tasks\/[^/]+\/verification$/,
    evidence: 'unified-pilot.spec.ts',
  }),

  /* ---------------------------------------------------------------- */
  /* Calendar                                                          */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-calendar-window', route: 'calendar', method: 'GET', resource: /^\/api\/pilot\/calendar$/, evidence: 'unified-work.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-calendar-create', route: 'calendar', method: 'POST', resource: /^\/api\/pilot\/calendar\/events$/, phase: 'interaction', evidence: 'operate.spec.ts' }),
  surface({ id: 'data-calendar-update', route: 'calendar', method: 'PATCH', resource: /^\/api\/pilot\/calendar\/events\/[^/]+$/, phase: 'interaction', evidence: 'operate.spec.ts' }),
  surface({ id: 'data-calendar-delete', route: 'calendar', method: 'DELETE', resource: /^\/api\/pilot\/calendar\/events\/[^/]+$/, phase: 'interaction', evidence: 'operate.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Calculator                                                        */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-calculator-threads', route: 'calculator', method: 'GET', resource: /^\/api\/pilot\/threads$/, evidence: 'calculator.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-calculator-thread-create', route: 'calculator', method: 'POST', resource: /^\/api\/pilot\/threads$/, phase: 'interaction', evidence: 'calculator.spec.ts' }),
  surface({ id: 'data-calculator-task', route: 'calculator', method: 'GET', resource: /^\/api\/pilot\/tasks\/[^/]+$/, phase: 'interaction', evidence: 'calculator.spec.ts' }),
  surface({ id: 'data-calculator-verification', route: 'calculator', method: 'GET', resource: /^\/api\/pilot\/tasks\/[^/]+\/verification$/, phase: 'interaction', evidence: 'calculator.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Forge                                                             */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-forge-status', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/status$/, evidence: 'factory-flow.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-forge-dispatch-state', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/dispatch$/, evidence: 'factory-flow.spec.ts' }),
  surface({ id: 'data-forge-metrics', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/metrics$/, evidence: 'factory-flow.spec.ts' }),
  surface({ id: 'data-forge-jobs', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs$/, evidence: 'factory-flow.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-forge-job', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs\/[^/]+$/, phase: 'interaction', evidence: 'factory-flow.spec.ts', cases: ['404'] }),
  surface({ id: 'data-forge-attempt', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs\/[^/]+\/attempts\/[^/]+$/, phase: 'interaction', evidence: 'factory-flow.spec.ts' }),
  surface({ id: 'data-forge-approval', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs\/[^/]+\/approval$/, phase: 'interaction', evidence: 'unified-build.spec.ts', cases: ['unavailable'] }),
  surface({ id: 'data-forge-delivery', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs\/[^/]+\/delivery$/, phase: 'interaction', evidence: 'unified-build.spec.ts', cases: ['unavailable'] }),
  surface({ id: 'data-forge-repository-map', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/jobs\/[^/]+\/attempts\/[^/]+\/repository-map$/, phase: 'interaction', evidence: 'factory-flow.spec.ts' }),
  surface({ id: 'data-forge-evidence', route: 'forge', method: 'GET', resource: /^\/api\/pilot\/forge\/evidence\/[^/]+$/, phase: 'interaction', evidence: 'evidence-links.spec.ts', cases: ['404', 'wrong job'] }),
  surface({ id: 'data-forge-dispatch', route: 'forge', method: 'POST', resource: /^\/api\/pilot\/forge\/dispatch$/, phase: 'interaction', evidence: 'factory-flow.spec.ts' }),
  surface({ id: 'data-forge-work-order', route: 'forge', method: 'POST', resource: /^\/api\/pilot\/forge\/jobs$/, phase: 'interaction', evidence: 'operate.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Coding                                                            */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-coding-status', route: 'coding', method: 'GET', resource: /^\/api\/pilot\/coding-status$/, evidence: 'coding-workspace.spec.ts' }),
  surface({ id: 'data-coding-threads', route: 'coding', method: 'GET', resource: /^\/api\/pilot\/threads$/, evidence: 'coding-workspace.spec.ts' }),
  surface({ id: 'data-coding-task', route: 'coding', method: 'GET', resource: /^\/api\/pilot\/tasks\/[^/]+$/, phase: 'interaction', evidence: 'coding-workspace.spec.ts', cases: ['401', '403', '404'] }),
  surface({
    id: 'data-coding-submit',
    route: 'coding',
    method: 'POST',
    resource: /^\/api\/pilot\/coding-tasks$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'coding-workspace.spec.ts',
    gap: 'the e2e app configures no coding executor, so submit is not reachable (recorded by coding-workspace.spec.ts)',
  }),
  surface({
    id: 'data-coding-receipt',
    route: 'coding',
    method: 'GET',
    resource: /^\/api\/pilot\/coding-tasks\/[^/]+$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'coding-workspace.spec.ts',
    gap: 'no coding receipt can exist without a configured executor',
  }),

  /* ---------------------------------------------------------------- */
  /* IDE                                                               */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-ide-sessions', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions$/, evidence: 'ide.spec.ts', cases: ['locked'] }),
  surface({ id: 'data-ide-options', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/options$/, evidence: 'ide.spec.ts' }),
  surface({ id: 'data-ide-session', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions\/[^/]+$/, phase: 'interaction', evidence: 'ide.spec.ts' }),
  surface({ id: 'data-ide-changes', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions\/[^/]+\/changes$/, phase: 'interaction', evidence: 'ide.spec.ts' }),
  surface({ id: 'data-ide-events', route: 'ide', method: 'GET', resource: /^\/api\/pilot\/ide\/sessions\/[^/]+\/events$/, phase: 'interaction', evidence: 'ide.spec.ts' }),
  surface({
    id: 'data-ide-root',
    route: 'ide',
    method: 'GET',
    resource: /^\/api\/pilot\/ide$/,
    phase: 'interaction',
    disposition: 'unverified',
    evidence: 'ide.spec.ts',
    gap: 'the bare IDE endpoint is not asserted by a browser spec',
  }),

  /* ---------------------------------------------------------------- */
  /* Skills and inventories                                            */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-skills', route: 'skills', method: 'GET', resource: /^\/api\/pilot\/observe\/skills$/, evidence: 'registry-data.spec.ts', cases: ['401', 'empty'] }),
  surface({ id: 'data-blueprints', route: 'inventories', method: 'GET', resource: /^\/api\/pilot\/inventories\/blueprints$/, evidence: 'registry-data.spec.ts', cases: ['unavailable'] }),
  surface({ id: 'data-prompts', route: 'inventories', method: 'GET', resource: /^\/api\/pilot\/inventories\/prompts$/, evidence: 'registry-data.spec.ts' }),
  surface({ id: 'data-workflows', route: 'inventories', method: 'GET', resource: /^\/api\/pilot\/inventories\/workflows$/, evidence: 'registry-data.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Memories                                                          */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-memory-health', route: 'memories', method: 'GET', resource: /^\/api\/pilot\/memory\/health$/, evidence: 'memory.spec.ts' }),
  surface({ id: 'data-memory-search', route: 'memories', method: 'POST', resource: /^\/api\/pilot\/memory\/search$/, phase: 'interaction', evidence: 'memory.spec.ts', cases: ['401', 'empty', 'degraded'] }),
  surface({ id: 'data-memory-record', route: 'memories', method: 'GET', resource: /^\/api\/pilot\/memory\/records\/[^/]+$/, phase: 'interaction', evidence: 'memory.spec.ts', cases: ['404', '409'] }),
  surface({ id: 'data-memory-proposal', route: 'memories', method: 'POST', resource: /^\/api\/pilot\/memory\/proposals$/, phase: 'interaction', evidence: 'memory.spec.ts' }),
  surface({ id: 'data-memory-export', route: 'memories', method: 'POST', resource: /^\/api\/pilot\/memory\/exports$/, phase: 'interaction', evidence: 'memory.spec.ts' }),
  surface({ id: 'data-memory-import-preview', route: 'memories', method: 'POST', resource: /^\/api\/pilot\/memory\/imports\/preview$/, phase: 'interaction', evidence: 'unified-library.spec.ts', cases: ['revision conflict', 'not visible'] }),
  surface({ id: 'data-memory-import-apply', route: 'memories', method: 'POST', resource: /^\/api\/pilot\/memory\/imports\/apply$/, phase: 'interaction', evidence: 'unified-library.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Evidence                                                          */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-evidence-findings', route: 'evidence', method: 'GET', resource: /^\/api\/pilot\/observe\/evidence$/, evidence: 'evidence-links.spec.ts', cases: ['401', 'empty', 'unavailable', 'limited window'] }),

  /* ---------------------------------------------------------------- */
  /* Lattice                                                           */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-lattice-proposals', route: 'lattice', method: 'GET', resource: /^\/v1\/governance\/proposals$/, phase: 'interaction', evidence: 'governance.spec.ts', cases: ['no grant', 'expired grant', 'denied', 'proxy down', 'upstream error', 'empty'] }),
  surface({ id: 'data-lattice-ballot', route: 'lattice', method: 'POST', resource: /^\/v1\/governance\/ballot$/, phase: 'interaction', evidence: 'governance.spec.ts', cases: ['400', 'duplicate'] }),

  /* ---------------------------------------------------------------- */
  /* Observability                                                     */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-observability-overview', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/overview$/, evidence: 'supporting-screens.spec.ts', cases: ['empty'] }),
  surface({ id: 'data-observability-skills', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/skills$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-observability-tools', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/tools$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-observability-tasks', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/tasks$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-observability-audit', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/audit$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-observability-memories', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/memories$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),
  surface({ id: 'data-observability-owner', route: 'observability', method: 'GET', resource: /^\/api\/pilot\/observe\/owner$/, phase: 'interaction', evidence: 'supporting-screens.spec.ts' }),

  /* ---------------------------------------------------------------- */
  /* Settings                                                          */
  /* ---------------------------------------------------------------- */
  surface({ id: 'data-workspaces-list', route: 'settings', method: 'GET', resource: /^\/api\/workspaces$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-workspace-context', route: 'settings', method: 'GET', resource: /^\/api\/workspaces\/[^/]+\/context$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-workspace-members', route: 'settings', method: 'GET', resource: /^\/api\/workspaces\/[^/]+\/members$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-workspace-shares', route: 'settings', method: 'GET', resource: /^\/api\/workspaces\/[^/]+\/shares$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-workspace-resources', route: 'settings', method: 'GET', resource: /^\/api\/workspaces\/[^/]+\/resources$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-workspace-resource', route: 'settings', method: 'GET', resource: /^\/api\/workspaces\/[^/]+\/resources\/[^/]+\/[^/]+$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-member-remove', route: 'settings', method: 'DELETE', resource: /^\/api\/workspaces\/[^/]+\/members$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts', cases: ['403', '409 owner'] }),
  surface({ id: 'data-share-create', route: 'settings', method: 'POST', resource: /^\/api\/workspaces\/[^/]+\/shares$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-workspace-sign-in', route: 'settings', method: 'POST', resource: /^\/api\/workspaces\/session$/, phase: 'interaction', evidence: 'workspaces.spec.ts', cases: ['wrong secret'] }),
  surface({ id: 'data-workspace-sign-out', route: 'settings', method: 'DELETE', resource: /^\/api\/workspaces\/session$/, phase: 'interaction', evidence: 'workspaces.spec.ts' }),
  surface({ id: 'data-connection-create', route: 'settings', method: 'POST', resource: /^\/api\/pilot\/agent-connections$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
  surface({ id: 'data-connection-update', route: 'settings', method: 'PATCH', resource: /^\/api\/pilot\/agent-connections\/[^/]+$/, phase: 'interaction', disposition: 'unverified', evidence: 'unified-workspace.spec.ts', gap: 'rotate/pause are refused for a revoked credential; no spec drives a successful update' }),
  surface({ id: 'data-connection-revoke', route: 'settings', method: 'DELETE', resource: /^\/api\/pilot\/agent-connections\/[^/]+$/, phase: 'interaction', evidence: 'unified-workspace.spec.ts' }),
]
