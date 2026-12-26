/*
  R16 coverage proof: rendered control and data-surface inventory.

  Every registry route is rendered on both the desktop and mobile projects in:
  - its locked state (no owner token),
  - its unlocked landing state (owner token accepted),
  - every named scene declared in control-inventory.ts.

  For each rendered scene the spec enumerates every accessible interactive
  control (from the ARIA snapshot, plus native <summary> disclosures) and
  every API request the scene makes. Each one must match exactly one declared
  entry. The run fails when:
  - an interactive control has no accessible name,
  - a rendered control matches no entry, or more than one,
  - a control's declared enabled state does not match what rendered,
  - a declared exercised/disabled-by-design entry never renders,
  - an API request matches no declared data surface,
  - a declared on-load data surface never fires,
  - an unverified/unsupported entry has no written gap reason,
  - a disabled-by-design control has no nearby explanation or fires a request.

  A count of loci alone never proves coverage, so every observation is
  matched by role AND accessible name (controls) or method AND resource path
  (data), and the generated report lists each mapping with its disposition,
  evidence and gap. The report documents the same run that gates the suite -
  it is never a substitute for it.
*/

import { expect, test, type Page, type TestInfo } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { gotoMC, expectTokenAccepted } from './helpers.js'
import {
  CONTROL_INVENTORY,
  DATA_SURFACES,
  SCENES,
  type ControlEntry,
  type Device,
  type Disposition,
} from './control-inventory.js'

const HERE = path.dirname(fileURLToPath(import.meta.url))
const OWNER_TOKEN = process.env.AGENCY_OWNER_TOKEN ?? 'e2e-owner-token'
const SETTLE_MS = 1500

/* ------------------------------------------------------------------ */
/* Registry                                                            */
/* ------------------------------------------------------------------ */

interface SurfaceRef {
  id: string
  label: string
  path: string
}

/*
  The registry is read from its source instead of imported: the e2e project
  compiles with nodenext, and surfaces.ts pulls in every route with bundler
  style extensionless imports. The parsed list is cross-checked in the
  structural test against the registry the app itself renders into
  [data-testid="surface-registry"], so a parse drift fails loudly instead of
  silently shrinking the inventory.
*/
function readRegistry(): SurfaceRef[] {
  const source = fs.readFileSync(path.join(HERE, '..', 'src', 'lib', 'surfaces.ts'), 'utf8')
  return [...source.matchAll(/id: '([^']+)',\s*\n\s*label: '([^']+)',\s*\n\s*path: '([^']+)'/g)].map(
    (match) => ({ id: match[1], label: match[2], path: match[3] }),
  )
}

const SURFACES = readRegistry()

/* ------------------------------------------------------------------ */
/* ARIA snapshot parsing                                               */
/* ------------------------------------------------------------------ */

/*
  Roles a person can operate, plus container roles carrying an operator
  attribute ([disabled] group, [expanded] listbox). `option` is deliberately
  absent: options belong to their combobox, which is the control, and a
  <select> renders all of them at once.
*/
const INTERACTIVE_ROLES = new Set([
  'button',
  'link',
  'textbox',
  'searchbox',
  'combobox',
  'checkbox',
  'radio',
  'tab',
  'menuitem',
  'menuitemcheckbox',
  'menuitemradio',
  'switch',
  'slider',
  'spinbutton',
  'treeitem',
  'listbox',
])

export interface ObservedControl {
  role: string
  name: string
  enabled: boolean
  /** Landmark ancestors, outermost first: `navigation "Primary" / main`. */
  ancestors: string[]
}

const LANDMARK_ROLES = new Set([
  'navigation',
  'main',
  'banner',
  'complementary',
  'contentinfo',
  'form',
  'region',
  'dialog',
  'search',
  'menu',
  'menubar',
  'toolbar',
  'tabpanel',
  'table',
])

const OPERATOR_ATTRS = new Set([
  'disabled',
  'expanded',
  'pressed',
  'checked',
  'selected',
  'haspopup',
  'invalid',
])

function operationAttrs(raw: string): Set<string> {
  const attrs = new Set<string>()
  for (const match of raw.matchAll(/\[([a-z-]+)(?:=[^\]]*)?\]/g)) attrs.add(match[1])
  return attrs
}

function hasOperatorAttr(attrs: Set<string>): boolean {
  for (const attr of attrs) if (OPERATOR_ATTRS.has(attr)) return true
  return false
}

/**
 * Parse the YAML aria snapshot into interactive controls.
 *
 * Lines are `- role "name" [attr]...`. Container roles that carry operator
 * attributes count as controls too, because they are what a person operates.
 */
export function parseAriaControls(snapshot: string): ObservedControl[] {
  const controls: ObservedControl[] = []
  const stack: { indent: number; entry: string }[] = []
  for (const line of snapshot.split('\n')) {
    const match = /^(\s*)- ([a-zA-Z]+)(?: "((?:[^"\\]|\\.)*)")?((?:\s+\[[^\]]*\])*)(:?)$/.exec(line)
    if (!match) continue
    const [, spaces, role, rawName, rawAttrs] = match
    const indent = spaces.length
    while (stack.length > 0 && stack[stack.length - 1].indent >= indent) stack.pop()
    const name = (rawName ?? '').replace(/\\(.)/g, '$1')
    const attrs = operationAttrs(rawAttrs ?? '')
    if (LANDMARK_ROLES.has(role)) stack.push({ indent, entry: name ? `${role} "${name}"` : role })
    if (!INTERACTIVE_ROLES.has(role)) {
      // Options belong to their combobox; other roles only count when they
      // carry an operator attribute ([disabled] group, [expanded] listbox).
      if (role === 'option' || !hasOperatorAttr(attrs)) continue
    }
    controls.push({
      role,
      name,
      enabled: !attrs.has('disabled'),
      ancestors: stack.filter((ancestor) => ancestor.indent < indent).map((ancestor) => ancestor.entry),
    })
  }
  return controls
}

/** Native disclosure triangles are interactive but not an ARIA role. */
async function nativeSummaries(page: Page): Promise<ObservedControl[]> {
  return page.locator('summary').evaluateAll((elements) =>
    elements
      .filter((element) => element.getClientRects().length > 0)
      .map((element) => ({
        role: 'disclosure',
        name: (element.textContent ?? '').replace(/\s+/g, ' ').trim(),
        enabled: true,
        ancestors: [] as string[],
      })),
  )
}

/* ------------------------------------------------------------------ */
/* Request observation                                                 */
/* ------------------------------------------------------------------ */

export interface ObservedRequest {
  method: string
  pathname: string
  queryKeys: string[]
  count: number
}

function isApiUrl(url: string): boolean {
  try {
    const parsed = new URL(url)
    return parsed.pathname.startsWith('/api/') || parsed.pathname.startsWith('/v1/')
  } catch {
    return false
  }
}

class RequestLog {
  private readonly raw: { method: string; pathname: string; queryKeys: string[] }[] = []

  constructor(page: Page) {
    page.on('request', (request) => {
      if (!isApiUrl(request.url())) return
      const parsed = new URL(request.url())
      this.raw.push({
        method: request.method(),
        pathname: parsed.pathname,
        queryKeys: [...parsed.searchParams.keys()].sort(),
      })
    })
  }

  mark(): number {
    return this.raw.length
  }

  /** Distinct method+path entries observed since `mark`, in first-seen order. */
  since(mark: number): ObservedRequest[] {
    const entries: ObservedRequest[] = []
    for (const event of this.raw.slice(mark)) {
      const existing = entries.find(
        (entry) => entry.method === event.method && entry.pathname === event.pathname,
      )
      if (existing) {
        existing.count += 1
        for (const key of event.queryKeys) {
          if (!existing.queryKeys.includes(key)) existing.queryKeys.push(key)
        }
        continue
      }
      entries.push({ ...event, queryKeys: [...event.queryKeys], count: 1 })
    }
    return entries
  }
}

/* ------------------------------------------------------------------ */
/* Scene rendering                                                     */
/* ------------------------------------------------------------------ */

export interface ControlRecord {
  route: string
  scene: string
  device: Device
  role: string
  name: string
  suffix: string
  context: string
  enabled: boolean
  entryId: string | null
  disposition: Disposition | null
  problem: string | null
}

export interface RequestRecord {
  route: string
  scene: string
  device: Device
  method: string
  pathname: string
  queryKeys: string[]
  entryId: string | null
  disposition: Disposition | null
  problem: string | null
}

const controlRecords: ControlRecord[] = []
const requestRecords: RequestRecord[] = []
const entryMatches = new Map<string, number>()
const disabledProven = new Set<string>()

function recordEntry(id: string): void {
  entryMatches.set(id, (entryMatches.get(id) ?? 0) + 1)
}

function nameMatches(pattern: string | RegExp, name: string): boolean {
  return typeof pattern === 'string' ? pattern === name : pattern.test(name)
}

function deviceOf(info: TestInfo): Device {
  return /mobile/i.test(info.project.name) ? 'mobile' : 'desktop'
}

async function unlock(page: Page, target: SurfaceRef): Promise<void> {
  await gotoMC(page, '/settings')
  await page.getByLabel('Owner pilot bearer token').fill(OWNER_TOKEN)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expectTokenAccepted(page)
  // The app returns to the remembered route; wait for that navigation so the
  // observation window is deterministic (the mark was taken before Save).
  await expect
    .poll(() => new URL(page.url()).pathname.replace(/^\/mission-control/, '') || '/', {
      timeout: 15_000,
    })
    .toBe(target.path)
  await page.waitForLoadState('networkidle', { timeout: 6_000 }).catch(() => {})
}

/** Client-side navigation: the owner token is memory-only and must survive. */
async function openScene(page: Page, url: string): Promise<void> {
  await page.evaluate((target) => {
    window.history.pushState({}, '', target)
    window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }))
  }, `/mission-control${url}`)
  await expect(page.getByRole('main')).toBeVisible()
  await page.waitForLoadState('networkidle', { timeout: 6_000 }).catch(() => {})
}

interface SceneSpec {
  route: string
  scene: string
  device: Device
}

/** Prove a disabled-by-design control: explanation nearby, no request. */
async function proveDisabled(
  page: Page,
  log: RequestLog,
  entry: ControlEntry,
  role: string,
): Promise<string | null> {
  if (role === 'disclosure') return null
  const ariaRole = role as Parameters<Page['getByRole']>[0]
  const locator = page.getByRole(ariaRole, { name: entry.name }).first()
  if ((await locator.count()) === 0) return 'disabled control could not be located'
  const explained = await locator.evaluate((element, text) => {
    let node: Element | null = element
    for (let depth = 0; depth < 6 && node; depth += 1) {
      if ((node.textContent ?? '').includes(text)) return true
      node = node.parentElement
    }
    return false
  }, entry.explanation ?? '')
  if (!explained) return `nearby explanation "${entry.explanation}" not found`
  const nativelyDisabled = await locator.evaluate(
    (element) => element.matches(':disabled') || element.getAttribute('aria-disabled') === 'true',
  )
  if (!nativelyDisabled) return 'not rendered disabled - click not attempted'
  const before = log.mark()
  await locator.click({ force: true, timeout: 2_000 }).catch(() => {})
  await page.waitForTimeout(300)
  const fired = log.since(before)
  if (fired.length > 0) return `disabled click fired ${fired.map((request) => request.pathname).join(', ')}`
  return null
}

async function observeScene(
  page: Page,
  log: RequestLog,
  spec: SceneSpec,
  mark: number,
  expectVisible?: { role: string; name: string | RegExp },
): Promise<void> {
  const { route, scene, device } = spec
  if (expectVisible) {
    const role = expectVisible.role as Parameters<Page['getByRole']>[0]
    await expect(page.getByRole(role, { name: expectVisible.name }).first()).toBeVisible()
  }
  await page.waitForTimeout(SETTLE_MS)
  const snapshot = await page.locator('body').ariaSnapshot()
  const observed = [...parseAriaControls(snapshot), ...(await nativeSummaries(page))]

  const multiplicity = new Map<string, number>()
  for (const control of observed) {
    const key = `${control.role}\u0000${control.name}`
    multiplicity.set(key, (multiplicity.get(key) ?? 0) + 1)
  }

  const seen = new Set<string>()
  for (const control of observed) {
    const key = `${control.role}\u0000${control.name}`
    if (seen.has(key)) continue
    seen.add(key)
    const repeated = multiplicity.get(key) ?? 1
    const candidates = CONTROL_INVENTORY.filter((entry) => {
      if (entry.route !== '*' && entry.route !== route) return false
      if (entry.scene !== undefined && entry.scene !== scene) return false
      if (entry.device !== undefined && entry.device !== device) return false
      if (entry.role !== control.role) return false
      if (entry.within && !entry.within.test(control.ancestors.join(' / '))) return false
      return nameMatches(entry.name, control.name)
    })
    const entry = candidates.length === 1 ? candidates[0] : null
    const problems: string[] = []
    if (!control.name.trim()) problems.push('control has no accessible name')
    if (candidates.length === 0) problems.push('no inventory entry matches this control')
    if (candidates.length > 1) problems.push(`ambiguous: matches ${candidates.map((e) => e.id).join(', ')}`)
    if (entry) {
      recordEntry(entry.id)
      if (entry.enabled !== undefined && entry.enabled !== control.enabled) {
        problems.push(`declared ${entry.enabled ? 'enabled' : 'disabled'} but rendered ${control.enabled ? 'enabled' : 'disabled'}`)
      }
      if (entry.disposition === 'disabled-by-design' && !control.enabled && !disabledProven.has(entry.id)) {
        disabledProven.add(entry.id)
        const proof = await proveDisabled(page, log, entry, control.role)
        if (proof) problems.push(proof)
      }
    }
    controlRecords.push({
      route,
      scene,
      device,
      role: control.role,
      name: control.name,
      suffix: repeated > 1 ? ` \u00d7${repeated}` : '',
      context: control.ancestors.join(' / '),
      enabled: control.enabled,
      entryId: entry?.id ?? null,
      disposition: entry?.disposition ?? null,
      problem: problems.length > 0 ? problems.join('; ') : null,
    })
  }

  for (const request of log.since(mark)) {
    const candidates = DATA_SURFACES.filter((entry) => {
      if (entry.route !== '*' && entry.route !== route) return false
      if (entry.scene !== undefined && entry.scene !== scene) return false
      if (entry.device !== undefined && entry.device !== device) return false
      if (entry.method !== request.method) return false
      return entry.resource.test(request.pathname)
    })
    const entry = candidates.length === 1 ? candidates[0] : null
    if (entry) recordEntry(entry.id)
    requestRecords.push({
      route,
      scene,
      device,
      method: request.method,
      pathname: request.pathname,
      queryKeys: request.queryKeys,
      entryId: entry?.id ?? null,
      disposition: entry?.disposition ?? null,
      problem:
        candidates.length === 0
          ? 'no data-surface entry matches this request'
          : candidates.length > 1
            ? `ambiguous: matches ${candidates.map((e) => e.id).join(', ')}`
            : null,
    })
  }
}

/* ------------------------------------------------------------------ */
/* Report                                                              */
/* ------------------------------------------------------------------ */

const DISPOSITION_ORDER: readonly Disposition[] = [
  'exercised',
  'disabled-by-design',
  'unsupported',
  'unverified',
]

function countBy<T extends { disposition: Disposition }>(entries: readonly T[]): Map<Disposition, number> {
  const counts = new Map<Disposition, number>()
  for (const disposition of DISPOSITION_ORDER) counts.set(disposition, 0)
  for (const entry of entries) counts.set(entry.disposition, (counts.get(entry.disposition) ?? 0) + 1)
  return counts
}

function escapeCell(value: string): string {
  return value.replace(/\|/g, '\\|').replace(/\n/g, ' ')
}

function entryGap(entryId: string | null): string {
  if (!entryId) return ''
  const entry = [...CONTROL_INVENTORY, ...DATA_SURFACES].find((candidate) => candidate.id === entryId)
  return escapeCell(entry?.gap ?? '')
}

function entryEvidence(entryId: string | null): string {
  if (!entryId) return ''
  const entry = [...CONTROL_INVENTORY, ...DATA_SURFACES].find((candidate) => candidate.id === entryId)
  if (!entry) return ''
  return escapeCell(evidenceList(entry.evidence).join(', '))
}

function writeReport(device: Device): void {
  const lines: string[] = []
  const push = (...rows: string[]) => lines.push(...rows)
  push(
    `# R16 control and data-surface coverage report (${device})`,
    '',
    'Generated by `gui/e2e/control-inventory.spec.ts` from the rendered Mission Control',
    `app on the \`${device}\` device project. Every row is matched by role and accessible`,
    'name (controls) or method and resource path (data), never by CSS or a locus count.',
    '',
    'Dispositions: `exercised` (a spec drives and asserts it), `disabled-by-design`',
    '(renders disabled, shows an explanation, fires no request), `unsupported` (the',
    'product cannot perform it), `unverified` (no proof yet - reason in the entry and',
    '`gaps.md`).',
    '',
  )

  const controlCounts = countBy(CONTROL_INVENTORY)
  const surfaceCounts = countBy(DATA_SURFACES)
  const matchedControls = new Set(controlRecords.filter((r) => r.entryId).map((r) => r.entryId))
  const matchedSurfaces = new Set(requestRecords.filter((r) => r.entryId).map((r) => r.entryId))
  push(
    '## Totals',
    '',
    '| Disposition | Controls | Data surfaces |',
    '|---|---|---|',
    ...DISPOSITION_ORDER.map(
      (disposition) =>
        `| ${disposition} | ${controlCounts.get(disposition) ?? 0} | ${surfaceCounts.get(disposition) ?? 0} |`,
    ),
    `| **declared** | **${CONTROL_INVENTORY.length}** | **${DATA_SURFACES.length}** |`,
    `| reached in this run | ${matchedControls.size} | ${matchedSurfaces.size} |`,
    '',
    `Rendered control observations: ${controlRecords.length}; mapped: ${
      controlRecords.filter((record) => record.entryId).length
    }; unmapped/ambiguous: ${controlRecords.filter((record) => record.problem).length}.`,
    `Observed API requests: ${requestRecords.length}; mapped: ${
      requestRecords.filter((record) => record.entryId).length
    }; unmapped/ambiguous: ${requestRecords.filter((record) => record.problem).length}.`,
    '',
  )

  const sceneKeys = [
    ...new Set([...controlRecords, ...requestRecords].map((record) => `${record.route}\u0000${record.scene}`)),
  ]
  push('## Per route and scene', '')
  for (const key of sceneKeys) {
    const [route, scene] = key.split('\u0000')
    push(`### ${route} · ${scene}`, '')
    const controls = controlRecords.filter((record) => record.route === route && record.scene === scene)
    if (controls.length > 0) {
      push(
        'Controls:',
        '',
        '| Role | Accessible name | State | Context | Entry | Disposition | Evidence | Gap | Problem |',
        '|---|---|---|---|---|---|---|---|---|',
        ...controls.map(
          (record) =>
            `| ${escapeCell(record.role)} | ${escapeCell(record.name || '(no name)')}${record.suffix} | ${
              record.enabled ? 'enabled' : 'disabled'
            } | ${escapeCell(record.context)} | ${record.entryId ?? '-'} | ${record.disposition ?? '-'} | ${entryEvidence(record.entryId)} | ${entryGap(
              record.entryId,
            )} | ${record.problem ?? ''} |`,
        ),
        '',
      )
    }
    const requests = requestRecords.filter((record) => record.route === route && record.scene === scene)
    if (requests.length > 0) {
      push(
        'Data surfaces:',
        '',
        '| Method | Resource | Query keys | Entry | Disposition | Evidence | Gap | Problem |',
        '|---|---|---|---|---|---|---|---|',
        ...requests.map(
          (record) =>
            `| ${record.method} | ${escapeCell(record.pathname)} | ${
              record.queryKeys.join(', ') || '-'
            } | ${record.entryId ?? '-'} | ${record.disposition ?? '-'} | ${entryEvidence(record.entryId)} | ${entryGap(
              record.entryId,
            )} | ${record.problem ?? ''} |`,
        ),
        '',
      )
    }
    if (controls.length === 0 && requests.length === 0) push('(nothing observed)', '')
  }

  const unreached = [...CONTROL_INVENTORY, ...DATA_SURFACES].filter(
    (entry) => (entryMatches.get(entry.id) ?? 0) === 0 && (!entry.device || entry.device === device),
  )
  push(
    '## Declared but not reached in this run',
    '',
    unreached.length === 0
      ? 'Every declared entry matched at least one observation.'
      : '| Entry | Route | Disposition | Reason |\n|---|---|---|---|\n' +
          unreached
            .map((entry) => {
              const reason =
                'gap' in entry && entry.gap
                  ? entry.gap
                  : 'phase' in entry && entry.phase === 'interaction'
                    ? `fires only on interaction; proof: ${evidenceList(entry.evidence).join(', ')}`
                    : '(no reason recorded)'
              return `| ${entry.id} | ${entry.route} | ${entry.disposition} | ${escapeCell(reason)} |`
            })
            .join('\n'),
    '',
  )

  fs.writeFileSync(path.join(HERE, `coverage-report-${device}.md`), `${lines.join('\n')}\n`, 'utf8')
}

/* ------------------------------------------------------------------ */
/* Structural checks                                                   */
/* ------------------------------------------------------------------ */

function evidenceList(evidence: string | readonly string[]): string[] {
  return typeof evidence === 'string' ? [evidence] : [...evidence]
}

function evidenceFile(evidence: string): string {
  return evidence.split(':')[0].trim()
}

/** Every '/api/...' or '/v1/...' path literal in the frontend source. */
function sourceEndpoints(): string[] {
  const files: string[] = []
  const walk = (directory: string): void => {
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const full = path.join(directory, entry.name)
      if (entry.isDirectory()) walk(full)
      else if (/\.(ts|tsx)$/.test(entry.name)) files.push(full)
    }
  }
  walk(path.join(HERE, '..', 'src'))
  const found = new Set<string>()
  for (const file of files) {
    const source = fs.readFileSync(file, 'utf8')
    for (const match of source.matchAll(/['`](\/(?:api|v1)\/[^'`\s]*)/g)) found.add(match[1])
  }
  return [...found].sort()
}

/**
 * A literal is declared when its concrete path (template holes become
 * `:param`) matches one entry, or when its concrete prefix belongs to a
 * declared template family (e.g. `/api/pilot/inventories/:param` against the
 * three per-kind entries).
 */
function declaredEndpointCovers(literal: string): boolean {
  const normalized = literal
    .split('?')[0]
    .split('/')
    .map((segment) => {
      if (!segment.includes('${')) return segment
      return segment.replace(/\$\{.*$/, '') || ':param'
    })
    .join('/')
  const sample = normalized.replaceAll(':param', 'sample')
  if (DATA_SURFACES.some((entry) => entry.resource.test(sample))) return true
  const prefix = normalized.split('/:param')[0]
  if (prefix.split('/').length < 3) return false
  return DATA_SURFACES.some((entry) => entry.resource.source.replace(/\\\//g, '/').includes(prefix))
}

test('the inventory covers every registry route and every entry is well formed', async ({ page }) => {
  // The parsed registry must be exactly what the app renders from its own list.
  await gotoMC(page, '/')
  const rendered = await page
    .locator('[data-testid="surface-registry"] li')
    .evaluateAll((elements) =>
      elements.map((element) => ({
        label: element.getAttribute('data-surface-label') ?? '',
        path: element.getAttribute('data-surface-path') ?? '',
      })),
    )
  expect(rendered).toEqual(SURFACES.map((surface) => ({ label: surface.label, path: surface.path })))

  const routeIds = new Set(SURFACES.map((surface) => surface.id))
  for (const surface of SURFACES) {
    const controls = CONTROL_INVENTORY.filter((entry) => entry.route === surface.id)
    const surfaces = DATA_SURFACES.filter((entry) => entry.route === surface.id)
    expect(controls.length, `${surface.id} has no control entries`).toBeGreaterThan(0)
    expect(surfaces.length, `${surface.id} has no data-surface entries`).toBeGreaterThan(0)
  }
  const ids = new Set<string>()
  for (const entry of [...CONTROL_INVENTORY, ...DATA_SURFACES]) {
    expect(routeIds.has(entry.route) || entry.route === '*', `${entry.id} names unknown route ${entry.route}`).toBe(
      true,
    )
    expect(ids.has(entry.id), `duplicate inventory id ${entry.id}`).toBe(false)
    ids.add(entry.id)
    for (const evidence of evidenceList(entry.evidence)) {
      expect(
        fs.existsSync(path.join(HERE, evidenceFile(evidence))),
        `${entry.id} evidence ${evidence} does not exist`,
      ).toBe(true)
    }
    if (entry.disposition === 'unverified' || entry.disposition === 'unsupported') {
      expect(entry.gap?.trim(), `${entry.id} is ${entry.disposition} without a written reason`).toBeTruthy()
    }
    if (entry.disposition === 'disabled-by-design') {
      const control = entry as ControlEntry
      expect(control.explanation?.trim(), `${entry.id} is disabled-by-design without nearby explanation`).toBeTruthy()
    }
  }
  const scenes = new Set<string>()
  for (const scene of SCENES) {
    expect(routeIds.has(scene.route), `scene ${scene.id} names unknown route ${scene.route}`).toBe(true)
    expect(scenes.has(`${scene.route}/${scene.id}`), `duplicate scene ${scene.id}`).toBe(false)
    scenes.add(`${scene.route}/${scene.id}`)
  }

  // Completeness of the data-surface inventory: every '/api/...' or '/v1/...'
  // path literal in the frontend source must be declared, so an endpoint can
  // never be forgotten by omission.
  const literals = sourceEndpoints()
  expect(literals.length).toBeGreaterThan(0)
  const undeclared = literals.filter((literal) => !declaredEndpointCovers(literal))
  expect(undeclared, 'every frontend endpoint literal must be declared in DATA_SURFACES').toEqual([])
})

/* ------------------------------------------------------------------ */
/* Per-route rendered scenes                                           */
/* ------------------------------------------------------------------ */

for (const surface of SURFACES) {
  test(`renders every control and data surface of ${surface.id} as inventoried`, async ({ page }, info) => {
    const device = deviceOf(info)
    const log = new RequestLog(page)

    // Locked landing state: no owner token.
    const lockedMark = log.mark()
    await gotoMC(page, surface.path)
    await page.waitForLoadState('networkidle', { timeout: 6_000 }).catch(() => {})
    await observeScene(page, log, { route: surface.id, scene: 'locked', device }, lockedMark)

    // Unlocked states: one real unlock (it returns to this route), then
    // client-side scene changes so the memory-only token survives.
    const unlockMark = log.mark()
    await unlock(page, surface)
    await observeScene(page, log, { route: surface.id, scene: 'default', device }, unlockMark)

    for (const scene of SCENES.filter(
      (candidate) => candidate.route === surface.id && (!candidate.device || candidate.device === device),
    )) {
      const mark = log.mark()
      if (scene.path) await openScene(page, scene.path)
      for (const step of scene.steps ?? []) {
        await page
          .getByRole(step.role as Parameters<Page['getByRole']>[0], { name: step.name })
          .first()
          .click()
      }
      await observeScene(page, log, { route: surface.id, scene: scene.id, device }, mark, scene.expect)
    }
  })
}

/* ------------------------------------------------------------------ */
/* Report + proof gate                                                 */
/* ------------------------------------------------------------------ */

test.afterAll(async () => {
  writeReport(deviceOf(test.info()))
})

test('every rendered control and request is mapped, and every mapped entry has a reason', () => {
  const device = deviceOf(test.info())
  const problems = [
    ...controlRecords
      .filter((record) => record.problem)
      .map(
        (record) =>
          `control ${record.role} "${record.name}" on ${record.route}/${record.scene}: ${record.problem}`,
      ),
    ...requestRecords
      .filter((record) => record.problem)
      .map(
        (record) =>
          `request ${record.method} ${record.pathname} on ${record.route}/${record.scene}: ${record.problem}`,
      ),
  ]
  expect(problems, 'every rendered control and request must have exactly one inventory entry').toEqual([])

  const unreached = [...CONTROL_INVENTORY, ...DATA_SURFACES].filter(
    (entry) =>
      (entryMatches.get(entry.id) ?? 0) === 0 &&
      !entry.optional &&
      // Entries for the other device are out of scope in this run.
      (!entry.device || entry.device === device) &&
      // Interaction surfaces need a control; this passive inventory never
      // fires them. Their proof is the evidence spec, recorded in the report.
      !('phase' in entry && entry.phase === 'interaction') &&
      entry.disposition !== 'unverified' &&
      entry.disposition !== 'unsupported',
  )
  expect(
    unreached.map((entry) => entry.id),
    'declared exercised/disabled entries must actually render (unverified entries keep their gap reason)',
  ).toEqual([])
})
