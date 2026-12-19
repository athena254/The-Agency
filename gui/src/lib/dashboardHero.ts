/*
  Dashboard as hero (R04).

  One priority function decides the next useful action from server-reported
  records, kept separate from JSX so every state, tie-break and duplicate rule
  is testable without a browser.

  Contracts:
  - Only identical source AND ID are deduplicated; the same ID reported by a
    different source stays a separate record (the sources may disagree).
  - Ties break on the latest valid timestamp, then a stable ID. A record with
    no usable timestamp sorts after one with a timestamp, never as "now".
  - A bounded window is never a global total: window notes say "loaded N" or
    "showing N of total", never a bare count.
  - An empty hero is claimed only when every required source loaded. A missing
    source is reported as unavailable, never converted to zero.
*/

export type DashboardSourceId =
  | 'owner-snapshot'
  | 'observed-tasks'
  | 'forge-jobs'
  | 'pilot-tasks'
  | 'planning-items'
  | 'evidence'

export type SourceState = 'loading' | 'available' | 'unavailable'

export interface DashboardSource {
  id: DashboardSourceId
  label: string
  state: SourceState
  reason?: string | null
  /** Required sources gate the empty claim; optional ones only report failures. */
  required?: boolean
}

export type HeroBucket = 'uncertain' | 'review' | 'blocked' | 'working' | 'conversation'

/** One normalized attention record from one named source. */
export interface DashboardRecord {
  source: DashboardSourceId
  /** Stable server ID of the record. */
  id: string
  bucket: HeroBucket
  title: string
  reason?: string | null
  /** Latest valid server timestamp (ISO). Missing or invalid sorts last. */
  at?: string | null
  /** Exact in-app destination for the record. */
  href: string
  /** Actual agent, only when the source supplied one. */
  agent?: string | null
  /** Attempt number, only for records that have attempts. */
  attempt?: number | null
  /** Reported checks, only when the server supplied them. */
  checks?: string | null
  /** Last observed event/state label. */
  event?: string | null
}

/** A recent terminal outcome (finished work), separate from open attention. */
export interface DashboardChange {
  source: DashboardSourceId
  id: string
  title: string
  state: string
  at?: string | null
  href: string
  /** Set when the exact record has no valid selection and a surface is offered. */
  linkLabel?: string
}

/** A source whose loaded list is a window, not the whole set. */
export interface WindowNote {
  label: string
  loaded: number
  total?: number
}

export interface DashboardInput {
  locked: boolean
  sources: DashboardSource[]
  records: DashboardRecord[]
  changes?: DashboardChange[]
  windows?: WindowNote[]
  /** Direct-chat capability, when the capability source reported it. */
  chat?: { available: boolean; reason?: string | null } | null
}

export type HeroState =
  | 'locked'
  | HeroBucket
  | 'loading'
  | 'empty'
  | 'partial'
  | 'unavailable'

export interface HeroAction {
  label: string
  /** In-app destination for a link action. */
  to?: string
  /** A retry re-reads the same sources instead of navigating. */
  retry?: boolean
}

export interface DashboardHero {
  state: HeroState
  eyebrow: string
  title: string
  detail: string | null
  action: HeroAction | null
  record: DashboardRecord | null
}

export interface DashboardModel {
  hero: DashboardHero
  continueWorking: DashboardRecord[]
  whatChanged: DashboardChange[]
  sourceFailures: DashboardSource[]
  windowNotes: string[]
}

const BUCKET_RANK: Record<HeroBucket, number> = {
  uncertain: 0,
  review: 1,
  blocked: 2,
  working: 3,
  conversation: 4,
}

const BUCKET_ACTION: Record<HeroBucket, string> = {
  uncertain: 'Check outcome',
  review: 'Review candidate',
  blocked: 'Inspect failure',
  working: 'Follow work',
  conversation: 'Continue conversation',
}

const BUCKET_EYEBROW: Record<HeroBucket, string> = {
  uncertain: 'Needs your check',
  review: 'Awaiting review',
  blocked: 'Blocked or failed',
  working: 'In progress',
  conversation: 'Recent conversation',
}

/** Parse a timestamp; an absent or invalid value is no time at all. */
export function recordTime(value: string | null | undefined): number | null {
  if (!value) return null
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? null : parsed
}

/** Locale-independent ID order, so the tie-break is the same on every host. */
function compareIds(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0
}

/** Latest valid timestamp first, missing last, then stable source and ID. */
export function compareRecords(a: DashboardRecord, b: DashboardRecord): number {
  const at = recordTime(a.at)
  const bt = recordTime(b.at)
  if (at !== bt) {
    if (at === null) return 1
    if (bt === null) return -1
    return bt - at
  }
  return compareIds(a.id, b.id) || compareIds(a.source, b.source)
}

/** Deduplicate only identical source and ID; keep the freshest copy. */
export function dedupeRecords(records: DashboardRecord[]): DashboardRecord[] {
  const byKey = new Map<string, DashboardRecord>()
  for (const record of records) {
    const key = `${record.source}:${record.id}`
    const existing = byKey.get(key)
    if (!existing || compareRecords(record, existing) < 0) byKey.set(key, record)
  }
  return [...byKey.values()]
}

/** Priority order: bucket first, then the record tie-break. */
export function rankRecords(records: DashboardRecord[]): DashboardRecord[] {
  return dedupeRecords(records).sort(
    (a, b) => BUCKET_RANK[a.bucket] - BUCKET_RANK[b.bucket] || compareRecords(a, b),
  )
}

function compareChanges(a: DashboardChange, b: DashboardChange): number {
  const at = recordTime(a.at)
  const bt = recordTime(b.at)
  if (at !== bt) {
    if (at === null) return 1
    if (bt === null) return -1
    return bt - at
  }
  return compareIds(a.id, b.id) || compareIds(a.source, b.source)
}

function lockedHero(): DashboardHero {
  return {
    state: 'locked',
    eyebrow: 'Workspace locked',
    title: 'Unlock your workspace',
    detail:
      'The owner token is memory-only, so this tab starts locked after a reload. Unlock in Settings to read your workspace.',
    action: { label: 'Unlock in Settings', to: '/settings' },
    record: null,
  }
}

function loadingHero(): DashboardHero {
  return {
    state: 'loading',
    eyebrow: 'Checking',
    title: 'Loading your workspace…',
    detail: 'No state is claimed until the sources answer.',
    action: null,
    record: null,
  }
}

function unavailableHero(sources: DashboardSource[]): DashboardHero {
  return {
    state: 'unavailable',
    eyebrow: 'Unavailable',
    title: "Couldn't load your workspace",
    detail: sources.length
      ? sources.map((source) => `${source.label}: ${source.reason ?? 'not reported'}`).join(' · ')
      : 'No source responded and none was named.',
    action: { label: 'Retry', retry: true },
    record: null,
  }
}

function partialHero(failures: DashboardSource[]): DashboardHero {
  return {
    state: 'partial',
    eyebrow: 'Partly unavailable',
    title: "Some of your workspace couldn't load",
    detail: `${failures
      .map((source) => `${source.label}: ${source.reason ?? 'not reported'}`)
      .join(' · ')}. Nothing here is a zero total.`,
    action: { label: 'Retry', retry: true },
    record: null,
  }
}

function emptyHero(chat: DashboardInput['chat']): DashboardHero {
  const unavailable = chat?.available === false
  return {
    state: 'empty',
    eyebrow: 'Ready',
    title: 'What should the Agency work on?',
    detail: unavailable
      ? `Every required source loaded and reported nothing. Conversation is not available: ${
          chat?.reason ?? 'not reported'
        }.`
      : 'Every required source loaded and reported nothing. Start in Threads; the Butler is one launcher away.',
    action: unavailable
      ? { label: 'Open Threads', to: '/threads' }
      : { label: 'Start a conversation', to: '/threads' },
    record: null,
  }
}

function recordHero(record: DashboardRecord): DashboardHero {
  const base = {
    state: record.bucket,
    eyebrow: BUCKET_EYEBROW[record.bucket],
    title: record.title,
    action: { label: BUCKET_ACTION[record.bucket], to: record.href },
    record,
  }
  if (record.bucket === 'uncertain') {
    return {
      ...base,
      detail: [
        record.reason ?? 'The server reported an uncertain outcome for this work.',
        'Check the recorded outcome before doing anything else; a retry could duplicate it.',
      ].join(' '),
    }
  }
  if (record.bucket === 'review') {
    const facts = [
      record.attempt == null ? null : `Attempt ${record.attempt}`,
      record.checks ? `Reported checks: ${record.checks}` : null,
    ].filter(Boolean)
    return {
      ...base,
      detail: [
        facts.length ? `${facts.join(' · ')}.` : 'No attempt or check details were reported.',
        'Reviewing opens the exact detail; nothing is approved from here.',
      ].join(' '),
    }
  }
  if (record.bucket === 'blocked') {
    return {
      ...base,
      detail: `${record.reason ?? 'The source reported failed work.'} Open the exact record to inspect the failure.`,
    }
  }
  if (record.bucket === 'working') {
    const facts = [
      record.agent ? `Agent ${record.agent}` : null,
      record.event ? `Last observed event: ${record.event}` : null,
    ].filter(Boolean)
    return {
      ...base,
      detail: facts.length
        ? `${facts.join(' · ')}. Follow the exact record for its current state.`
        : 'Follow the exact record for its current state.',
    }
  }
  return {
    ...base,
    detail: 'Open the conversation to continue where you left off.',
  }
}

/** Window note text: loaded counts are labelled, totals only when supplied. */
export function windowNoteText(note: WindowNote): string {
  return note.total != null
    ? `${note.label}: showing ${note.loaded} of ${note.total}.`
    : `${note.label}: loaded ${note.loaded}; the server may hold more.`
}

/**
 * The whole dashboard decision: hero, the two resume/history groups, source
 * failures to show beside the hero, and bounded-window labels.
 */
export function dashboardModel(input: DashboardInput): DashboardModel {
  const required = input.sources.filter((source) => source.required !== false)
  const failures = input.sources.filter((source) => source.state === 'unavailable')
  const ranked = rankRecords(input.records)
  const changes = [...(input.changes ?? [])].sort(compareChanges)

  let hero: DashboardHero
  if (input.locked) {
    hero = lockedHero()
  } else if (ranked.length > 0) {
    hero = recordHero(ranked[0])
  } else if (required.some((source) => source.state === 'loading')) {
    hero = loadingHero()
  } else if (!required.some((source) => source.state === 'available')) {
    hero = unavailableHero(failures)
  } else if (required.some((source) => source.state === 'unavailable')) {
    hero = partialHero(required.filter((source) => source.state === 'unavailable'))
  } else {
    hero = emptyHero(input.chat)
  }

  return {
    hero,
    continueWorking: ranked
      .filter((record) => record.bucket === 'working' || record.bucket === 'conversation')
      .slice(0, 3),
    whatChanged: changes.slice(0, 3),
    sourceFailures: failures,
    windowNotes: (input.windows ?? []).map(windowNoteText),
  }
}
