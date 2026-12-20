/*
  Forge as the software factory (R07).

  One pure model turns the selected job's own records into six stations:

    Intake → Queue → Build → Verify → Review → Delivery

  Each station reports only what its own record says:
  - a passing check is never an approval, and an approval is never a delivery;
  - "Not run", "Unknown" and "Unavailable" stay three different states;
  - a record that names another job or attempt is rejected, never merged;
  - a bounded record is never presented as progress the server did not report.

  Kept separate from JSX so the honesty rules are testable without a browser.
  The input types below are the minimal shape the factory reads, so the API
  records (ForgeAttemptRecord, ForgeApprovalRecord, …) stay assignable without
  this module depending on the transport layer.
*/

export const STATION_ORDER = [
  { id: 'intake', label: 'Intake' },
  { id: 'queue', label: 'Queue' },
  { id: 'build', label: 'Build' },
  { id: 'verify', label: 'Verify' },
  { id: 'review', label: 'Review' },
  { id: 'delivery', label: 'Delivery' },
] as const

export type StationId = (typeof STATION_ORDER)[number]['id']

const STATION_LABEL: Record<StationId, string> = {
  intake: 'Intake',
  queue: 'Queue',
  build: 'Build',
  verify: 'Verify',
  review: 'Review',
  delivery: 'Delivery',
}

/** Visual weight only; the state text always carries the meaning. */
export type StationTone = 'neutral' | 'positive' | 'attention' | 'negative' | 'muted'

export interface StationFact {
  label: string
  value: string
}

export type CheckCategory = 'passed' | 'failed' | 'not_run' | 'unknown' | 'unavailable' | 'stale'

export interface StationCheck {
  name: string
  /** Raw server result, kept beside the category so nothing is hidden. */
  result: string | null
  category: CheckCategory
  candidate_sha: string | null
  at: string | null
  evidence_id: string | null
}

export interface CheckTally {
  passed: number
  failed: number
  notRun: number
  unknown: number
  unavailable: number
  stale: number
}

export interface Station {
  id: StationId
  label: string
  /** Displayed state text (never colour alone). */
  state: string
  tone: StationTone
  summary: string
  facts: StationFact[]
  /** The station's own latest recorded server timestamp, when supplied. */
  at: string | null
  evidenceId?: string | null
  checks?: { tally: CheckTally; rows: StationCheck[] }
  /** True only for the selected job's current recorded stage. */
  current: boolean
}

export type SourceState = 'loading' | 'available' | 'unavailable'

/** One server projection: it answered, it is still loading, or it failed. */
export interface StationSource<T> {
  state: SourceState
  data: T | null
  /** Plain-language reason when unavailable. */
  reason?: string | null
}

/** The least a job record must expose for the factory line. */
export interface StationJob {
  job_id: string
  state: string
  title?: string | null
  scope?: string | null
  gate?: string | null
  attempts?: number | null
  worker?: string | null
  artifact_sha256?: string | null
  report_id?: string | null
  contract_sha256?: string | null
  acceptance?: string[] | null
  created_at?: string | null
  updated_at?: string | null
}

export interface DispatchSnapshot {
  running: boolean
  /** Job named by the latest dispatch receipt, if any. */
  lastJobId: string | null
  lastState?: string | null
  lastError?: string | null
}

/** Minimal check row (ForgeCheckRow is assignable). */
export interface StationCheckRow {
  name: string
  result: string | null
  candidate_sha: string | null
  at: string | null
  evidence_id: string | null
  explicitly_not_run: boolean
}

/** Minimal exact-attempt record (ForgeAttemptRecord is assignable). */
export interface StationAttempt {
  job_id: string | null
  attempt: number | null
  outcome: string | null
  timeline: { attempt: number | null; event: string | null; at: string | null }[]
  attempts: {
    attempt?: number | null
    at: string | null
    actor: string | null
    outcome: string | null
    candidate_sha: string | null
  }[]
  checks: StationCheckRow[]
  candidate_sha: string | null
}

/** Minimal approval record (ForgeApprovalRecord is assignable). */
export interface StationApproval {
  available: boolean
  reason: string | null
  scope: string | null
  actor: string | null
  result: string | null
  binding: string | null
  at: string | null
  evidence_id: string | null
}

/** Minimal delivery receipt (ForgeDeliveryReceipt is assignable). */
export interface StationDelivery {
  available: boolean
  reason: string | null
  destination: string | null
  result: string | null
  receipt: string | null
  scope: string | null
  actor: string | null
  binding: string | null
  at: string | null
  evidence_id: string | null
}

export interface ForgeStationInput {
  job: StationJob | null
  jobState: SourceState
  jobReason?: string | null
  /** Exact attempt requested by the URL (resolved before this model runs). */
  selectedAttempt: number | null
  /** Attempt count reported by the job record, when known. */
  attemptCount: number | null
  attempt: StationSource<StationAttempt>
  approval: StationSource<StationApproval>
  delivery: StationSource<StationDelivery>
  dispatch?: DispatchSnapshot | null
  /** A work order form is open with unsubmitted content. */
  draft?: boolean
}

/* ------------------------------------------------------------------ */
/* Small honest-text helpers                                           */
/* ------------------------------------------------------------------ */

const UNKNOWN = 'Unknown'
const NOT_REPORTED = 'Not reported'

function reported(value: string | null | undefined): string {
  return value && value.trim() ? value : UNKNOWN
}

function timeReported(value: string | null | undefined): string {
  return value && value.trim() ? value : NOT_REPORTED
}

function base(
  id: StationId,
  state: string,
  tone: StationTone,
  summary: string,
  facts: StationFact[] = [],
  at: string | null = null,
): Station {
  return { id, label: STATION_LABEL[id], state, tone, summary, facts, at, current: false }
}

function upper(value: string | null | undefined): string {
  return String(value ?? '').trim().toUpperCase()
}

const REASON_TEXT: Record<string, string> = {
  approval_service_absent: 'The approval projection is unavailable on this server.',
  delivery_service_absent: 'The delivery projection is unavailable on this server.',
  delivery_service_unavailable: 'The delivery service could not be read.',
}

/** Plain language for a server reason code, keeping the code traceable. */
function reasonSentence(reason: string | null | undefined, fallback: string): string {
  if (!reason) return fallback
  const known = REASON_TEXT[reason]
  return known ? `${known} (${reason})` : reason
}

/* ------------------------------------------------------------------ */
/* Intake                                                              */
/* ------------------------------------------------------------------ */

function intakeStation(input: ForgeStationInput): Station {
  const job = input.job
  if (input.jobState === 'loading') {
    return base('intake', 'Loading', 'muted', 'Reading the selected work order…')
  }
  if (input.jobState === 'unavailable') {
    return base(
      'intake',
      'Unavailable',
      'muted',
      input.jobReason || 'The job record could not be read.',
    )
  }
  if (!job) {
    return input.draft
      ? base(
          'intake',
          'Draft',
          'muted',
          'Draft work order - not submitted. Dispatch cannot see a draft.',
        )
      : base(
          'intake',
          UNKNOWN,
          'muted',
          'No work order is selected. Inspect a job or open a new work order.',
        )
  }
  if (upper(job.state) === 'DRAFT') {
    return base('intake', 'Draft', 'muted', 'Draft work order - not submitted.', [
      { label: 'Job', value: job.job_id },
      { label: 'Title', value: timeReported(job.title) },
    ], job.created_at ?? null)
  }
  const scope = job.scope ?? null
  const acceptance = job.acceptance?.length ?? 0
  return base(
    'intake',
    scope ? 'Accepted' : UNKNOWN,
    'neutral',
    scope
      ? `Accepted work order with authorized scope ${scope}.`
      : 'The work order was accepted, but its authorized scope was not reported.',
    [
      { label: 'Job', value: job.job_id },
      { label: 'Title', value: timeReported(job.title) },
      { label: 'Authorized scope', value: scope ?? UNKNOWN },
      { label: 'Acceptance', value: acceptance ? `${acceptance} criteria` : NOT_REPORTED },
      { label: 'Approved contract', value: timeReported(job.contract_sha256) },
      { label: 'Created', value: timeReported(job.created_at) },
      { label: 'Updated', value: timeReported(job.updated_at) },
    ],
    job.created_at ?? null,
  )
}

/* ------------------------------------------------------------------ */
/* Queue                                                               */
/* ------------------------------------------------------------------ */

function queueStateLabel(state: string): { label: string; tone: StationTone } {
  switch (upper(state)) {
    case 'QUEUED':
      return { label: 'Queued', tone: 'neutral' }
    case 'DISPATCHED':
      return { label: 'In progress', tone: 'neutral' }
    case 'AWAITING_HUMAN':
      return { label: 'Needs review', tone: 'attention' }
    case 'BLOCKED':
      return { label: 'Blocked', tone: 'attention' }
    case 'UNCERTAIN':
      return { label: 'Uncertain', tone: 'attention' }
    case 'FAILED':
      return { label: 'Failed', tone: 'negative' }
    // A passing Forge gate is not an approval and not a delivery: it never
    // earns a positive tone here.
    case 'PASSED':
      return { label: 'Gate passed', tone: 'neutral' }
    default:
      return { label: upper(state) || UNKNOWN, tone: 'muted' }
  }
}

function queueStation(input: ForgeStationInput): Station {
  if (input.jobState === 'loading') {
    return base('queue', 'Loading', 'muted', 'Reading the queue record…')
  }
  if (input.jobState === 'unavailable') {
    return base('queue', 'Unavailable', 'muted', input.jobReason || 'The queue record could not be read.')
  }
  const job = input.job
  if (!job) return base('queue', UNKNOWN, 'muted', 'No job is selected.')
  const { label, tone } = queueStateLabel(job.state)
  const last = input.dispatch?.lastJobId ?? null
  const receipt = !input.dispatch
    ? 'No dispatch status was read.'
    : last === null
      ? 'No dispatch receipt has been recorded yet.'
      : last === job.job_id
        ? 'The last dispatch receipt names this job.'
        : `The last dispatch receipt names a different job (${last}); this row keeps its own recorded state.`
  return base(
    'queue',
    label,
    tone,
    'Dispatch next is queue-wide: it claims the next eligible job, not necessarily the inspected row.',
    [
      { label: 'Job', value: job.job_id },
      { label: 'Recorded state', value: upper(job.state) || UNKNOWN },
      { label: 'Attempts', value: job.attempts === null || job.attempts === undefined ? NOT_REPORTED : String(job.attempts) },
      { label: 'Worker / lease', value: reported(job.worker) },
      { label: 'Updated', value: timeReported(job.updated_at) },
      {
        label: 'Dispatch',
        value: !input.dispatch
          ? NOT_REPORTED
          : input.dispatch.running
            ? 'A dispatch is running (it may claim another job).'
            : 'No dispatch is running.',
      },
      { label: 'Last receipt', value: receipt },
    ],
    job.updated_at ?? null,
  )
}

/* ------------------------------------------------------------------ */
/* Build                                                               */
/* ------------------------------------------------------------------ */

function wrongAttemptRecord(record: StationAttempt, jobId: string, attempt: number): string | null {
  if (record.job_id && record.job_id !== jobId) {
    return `The attempt record belongs to a different job (${record.job_id}); it was not rendered.`
  }
  if (record.attempt !== null && record.attempt !== attempt) {
    return `The attempt record describes attempt ${record.attempt}, not attempt ${attempt}; it was not rendered.`
  }
  return null
}

function buildStation(input: ForgeStationInput): Station {
  const job = input.job
  const attempt = input.selectedAttempt
  if (!job) return base('build', UNKNOWN, 'muted', 'No job is selected.')
  if (attempt === null) return base('build', UNKNOWN, 'muted', 'No attempt is selected.')
  const source = input.attempt
  if (source.state === 'loading') {
    return base('build', 'Loading', 'muted', `Reading attempt ${attempt}…`)
  }
  if (source.state === 'unavailable') {
    return base(
      'build',
      'Unavailable',
      'muted',
      source.reason || 'The exact-attempt record could not be read.',
    )
  }
  const record = source.data
  if (!record) {
    return base(
      'build',
      'Not recorded',
      'muted',
      `No exact-attempt record was returned for attempt ${attempt}. A later attempt would appear separately.`,
    )
  }
  const mismatch = wrongAttemptRecord(record, job.job_id, attempt)
  if (mismatch) return base('build', 'Unavailable', 'muted', mismatch)

  const row = record.attempts.find((entry) => entry.attempt === attempt) ?? null
  const events = record.timeline.filter((event) => event.attempt === null || event.attempt === attempt)
  const excluded = record.timeline.length - events.length
  const last = events.length ? events[events.length - 1] : null
  const worker = row?.actor ?? job.worker ?? null
  const candidate = record.candidate_sha ?? null
  const outcome = record.outcome ?? row?.outcome ?? null
  const outcomeTone: StationTone =
    upper(outcome) === 'FAIL' || upper(outcome) === 'FAILED'
      ? 'negative'
      : ['AWAITING_HUMAN', 'BLOCKED', 'UNCERTAIN'].includes(upper(outcome))
        ? 'attention'
        : 'neutral'
  const state = outcome ? upper(outcome) : events.length ? 'Events recorded' : 'No events'
  return base(
    'build',
    state,
    outcomeTone,
    [
      `Attempt ${attempt}${input.attemptCount ? ` of ${input.attemptCount}` : ''}.`,
      worker ? '' : 'The worker was not reported.',
      candidate ? '' : 'No candidate SHA was reported.',
      'No completion percentage is invented: only recorded events are listed.',
    ]
      .filter(Boolean)
      .join(' '),
    [
      {
        label: 'Attempt',
        value: input.attemptCount ? `${attempt} of ${input.attemptCount}` : String(attempt),
      },
      { label: 'Worker', value: reported(worker) },
      { label: 'Candidate SHA', value: reported(candidate) },
      { label: 'Outcome', value: outcome ? upper(outcome) : NOT_REPORTED },
      { label: 'Recorded events', value: `${events.length}${excluded ? ` (${excluded} from other attempts excluded)` : ''}` },
      {
        label: 'Last event',
        value: last ? `${last.event ?? 'event'} · ${timeReported(last.at)}` : NOT_REPORTED,
      },
      { label: 'Attempt recorded', value: timeReported(row?.at) },
      { label: 'Job updated', value: timeReported(job.updated_at) },
    ],
    last?.at ?? row?.at ?? null,
  )
}

/* ------------------------------------------------------------------ */
/* Verify                                                              */
/* ------------------------------------------------------------------ */

const PASS_RESULTS = new Set(['PASS', 'PASSED', 'OK', 'SUCCESS'])
const FAIL_RESULTS = new Set(['FAIL', 'FAILED', 'DENIED', 'REJECTED', 'ERROR'])
const NOT_RUN_RESULTS = new Set(['NOT_RUN', 'NOTRUN', 'SKIPPED', 'SKIP'])

function normalizedResult(result: string | null): string {
  return upper(result).replace(/[\s-]+/g, '_')
}

function isNoEvidence(result: string | null): boolean {
  const value = normalizedResult(result)
  return value === 'NO_EVIDENCE_AVAILABLE' || value === 'NO_EVIDENCE'
}

/**
 * One check row. The six categories are exclusive and "Not run", "Unknown"
 * and "Unavailable" are never folded into a pass or a fail.
 */
export function classifyCheck(check: StationCheckRow, candidate: string | null): StationCheck {
  const result = check.result
  const value = normalizedResult(result)
  const boundTo = check.candidate_sha
  let category: CheckCategory
  if (check.explicitly_not_run || NOT_RUN_RESULTS.has(value)) {
    category = 'not_run'
  } else if (isNoEvidence(result)) {
    category = 'unavailable'
  } else if (!result) {
    category = 'unknown'
  } else if (boundTo && candidate && boundTo !== candidate) {
    category = 'stale'
  } else if (!boundTo || !candidate) {
    // A result that cannot be bound to this attempt's candidate is not
    // proof about it, however green its label looks.
    category = 'unknown'
  } else if (PASS_RESULTS.has(value)) {
    category = 'passed'
  } else if (FAIL_RESULTS.has(value)) {
    category = 'failed'
  } else {
    category = 'unknown'
  }
  return {
    name: check.name,
    result,
    category,
    candidate_sha: boundTo,
    at: check.at,
    evidence_id: check.evidence_id,
  }
}

function tally(rows: StationCheck[]): CheckTally {
  const counts: CheckTally = {
    passed: 0,
    failed: 0,
    notRun: 0,
    unknown: 0,
    unavailable: 0,
    stale: 0,
  }
  for (const row of rows) {
    if (row.category === 'passed') counts.passed += 1
    else if (row.category === 'failed') counts.failed += 1
    else if (row.category === 'not_run') counts.notRun += 1
    else if (row.category === 'unavailable') counts.unavailable += 1
    else if (row.category === 'stale') counts.stale += 1
    else counts.unknown += 1
  }
  return counts
}

function verifyStation(input: ForgeStationInput): Station {
  const job = input.job
  const attempt = input.selectedAttempt
  if (!job || attempt === null) {
    return base('verify', UNKNOWN, 'muted', 'No job attempt is selected.')
  }
  const source = input.attempt
  if (source.state === 'loading') {
    return base('verify', 'Loading', 'muted', `Reading checks for attempt ${attempt}…`)
  }
  if (source.state === 'unavailable') {
    return base(
      'verify',
      'Unavailable',
      'muted',
      source.reason || 'The exact-attempt record could not be read, so no check can be attributed.',
    )
  }
  const record = source.data
  if (!record) {
    return base(
      'verify',
      'Not recorded',
      'muted',
      `No exact-attempt record was returned for attempt ${attempt}; no check can be attributed.`,
    )
  }
  const mismatch = wrongAttemptRecord(record, job.job_id, attempt)
  if (mismatch) return base('verify', 'Unavailable', 'muted', mismatch)
  if (record.checks.length === 0) {
    return base(
      'verify',
      UNKNOWN,
      'muted',
      'No check rows were recorded for inspection, tests, review or holdout.',
    )
  }
  const candidate = record.candidate_sha
  const rows = record.checks.map((check) => classifyCheck(check, candidate))
  const counts = tally(rows)
  const state: { label: string; tone: StationTone } = counts.failed
    ? { label: 'Failed', tone: 'negative' }
    : counts.stale
      ? { label: 'Stale', tone: 'attention' }
      : counts.unavailable
        ? { label: 'Unavailable', tone: 'muted' }
        : counts.unknown
          ? { label: UNKNOWN, tone: 'muted' }
          : counts.notRun
            ? { label: 'Not run', tone: 'muted' }
            : { label: 'Passed', tone: 'positive' }
  const summary = [
    `${counts.passed} passed · ${counts.failed} failed · ${counts.notRun} not run · ${counts.unknown} unknown · ${counts.unavailable} unavailable${counts.stale ? ` · ${counts.stale} stale` : ''}.`,
    candidate
      ? `Only checks bound to candidate ${candidate.slice(0, 12)} count as this attempt's results.`
      : 'No candidate SHA was reported, so no check can be proven to match this attempt; results are shown as unbound.',
    counts.failed || counts.notRun || counts.unknown || counts.unavailable || counts.stale
      ? 'A partial or missing check set is never a pass.'
      : 'All matching checks passed. That is verification, not approval and not delivery.',
  ].join(' ')
  return {
    ...base('verify', state.label, state.tone, summary, [
      { label: 'Candidate bound', value: reported(candidate) },
      { label: 'Check rows', value: String(rows.length) },
      { label: 'Evidence links', value: String(rows.filter((row) => row.evidence_id).length) },
      { label: 'Attempt', value: String(attempt) },
    ], rows.reduce<string | null>((latest, row) => row.at ?? latest, null)),
    checks: { tally: counts, rows },
  }
}

/* ------------------------------------------------------------------ */
/* Review                                                              */
/* ------------------------------------------------------------------ */

function approvalFacts(data: StationApproval): StationFact[] {
  const any =
    data.result || data.actor || data.scope || data.binding || data.at || data.evidence_id
  if (!any) return []
  return [
    { label: 'Result', value: reported(data.result) },
    { label: 'Actor', value: reported(data.actor) },
    { label: 'Scope', value: reported(data.scope) },
    { label: 'Binding', value: reported(data.binding) },
    { label: 'Time', value: timeReported(data.at) },
  ]
}

function reviewStation(input: ForgeStationInput): Station {
  const source = input.approval
  if (source.state === 'loading') {
    return base('review', 'Loading', 'muted', 'Reading the approval record…')
  }
  const data = source.data
  const facts = data ? approvalFacts(data) : []
  const unavailableReason =
    source.state === 'unavailable'
      ? source.reason || 'The approval record could not be read.'
      : data && data.available === false
        ? reasonSentence(data.reason, 'The approval projection is unavailable on this server.')
        : null
  if (unavailableReason) {
    return {
      ...base(
        'review',
        'Unavailable',
        'muted',
        `${unavailableReason}${
          facts.length
            ? ' A recorded decision event is shown below, but it is not a live approval projection.'
            : ''
        }`,
        facts,
        data?.at ?? null,
      ),
      evidenceId: data?.evidence_id ?? null,
    }
  }
  if (!data) {
    return base(
      'review',
      'Unavailable',
      'muted',
      'No approval record was returned by this server.',
    )
  }
  const result = upper(data.result)
  const tone: StationTone =
    ['APPROVED', 'PASS', 'PASSED'].includes(result)
      ? 'positive'
      : ['REJECTED', 'DENIED', 'FAIL', 'FAILED'].includes(result)
        ? 'negative'
        : 'muted'
  return {
    ...base(
      'review',
      result || UNKNOWN,
      result ? tone : 'muted',
      result
        ? `Approval record recorded by the server${
            data.actor ? ` for ${data.actor}` : ''
          }. Approval is not a delivery.`
        : 'An approval record exists but no decision was recorded; nothing is approved.',
      facts,
      data.at ?? null,
    ),
    evidenceId: data.evidence_id,
  }
}

/* ------------------------------------------------------------------ */
/* Delivery                                                            */
/* ------------------------------------------------------------------ */

function hasDeliveryReceipt(data: StationDelivery | null | undefined): boolean {
  return Boolean(
    data &&
      data.available !== false &&
      (data.destination || data.result || data.receipt || data.at),
  )
}

/**
 * Delivery sees only its own projection. The signature deliberately cannot
 * read the job state, the Forge gate, the checks or the approval, so a PASS
 * or an approval can never light this station.
 */
function deliveryStation(source: StationSource<StationDelivery>): Station {
  if (source.state === 'loading') {
    return base('delivery', 'Loading', 'muted', 'Reading the delivery receipt…')
  }
  const data = source.data
  const facts: StationFact[] = data
    ? [
        { label: 'Destination', value: reported(data.destination) },
        { label: 'Result', value: reported(data.result) },
        { label: 'Receipt', value: reported(data.receipt) },
        { label: 'Scope', value: reported(data.scope) },
        { label: 'Actor', value: reported(data.actor) },
        { label: 'Binding', value: reported(data.binding) },
        { label: 'Time', value: timeReported(data.at) },
      ]
    : []
  const unavailableReason =
    source.state === 'unavailable'
      ? source.reason || 'The delivery record could not be read.'
      : data && data.available === false
        ? reasonSentence(data.reason, 'The delivery projection is unavailable on this server.')
        : null
  if (unavailableReason) {
    return {
      ...base(
        'delivery',
        'Unavailable',
        'muted',
        `${unavailableReason} A passing check or an approval never creates a delivery receipt.`,
        facts,
        data?.at ?? null,
      ),
      evidenceId: data?.evidence_id ?? null,
    }
  }
  if (!data) {
    return base(
      'delivery',
      'Unavailable',
      'muted',
      'No delivery record was returned by this server.',
    )
  }
  if (!hasDeliveryReceipt(data)) {
    return base(
      'delivery',
      'No receipt',
      'muted',
      'The server reports no delivery receipt for this job. A passing check or an approval never creates one.',
      facts,
      data.at ?? null,
    )
  }
  const result = upper(data.result)
  const tone: StationTone = ['FAIL', 'FAILED', 'REJECTED', 'DENIED'].includes(result)
    ? 'negative'
    : ['PASS', 'PASSED', 'OK', 'SUCCESS', 'DELIVERED'].includes(result)
      ? 'positive'
      : 'neutral'
  return {
    ...base(
      'delivery',
      result || 'Receipt recorded',
      tone,
      'A delivery receipt was recorded for this job; it is the only thing that lights this station.',
      facts,
      data.at ?? null,
    ),
    evidenceId: data.evidence_id,
  }
}

/* ------------------------------------------------------------------ */
/* Current recorded stage and the whole line                           */
/* ------------------------------------------------------------------ */

/**
 * The selected job's current recorded stage. Records decide; the job state
 * only moves the marker to Review when the server says a human decision is
 * awaited. A PASSED state never advances past Verify on its own.
 */
export function currentStationId(input: ForgeStationInput): StationId | null {
  const job = input.job
  if (!job) return null
  const approvalRecorded =
    input.approval.state === 'available' &&
    input.approval.data !== null &&
    input.approval.data.available !== false &&
    Boolean(input.approval.data.result)
  const deliveryRecorded =
    input.delivery.state === 'available' && hasDeliveryReceipt(input.delivery.data)
  const attemptRecorded = input.attempt.state === 'available' && input.attempt.data !== null
  const checksRecorded = Boolean(input.attempt.data?.checks.length)
  const awaitingHuman = upper(job.state) === 'AWAITING_HUMAN'

  let index = 1 // an accepted job is at least in the queue
  if (attemptRecorded) index = 2
  if (checksRecorded) index = 3
  if (approvalRecorded) index = 4
  if (deliveryRecorded) index = 5
  if (awaitingHuman) index = Math.max(index, 4)
  // Review is only the current stage when its record exists (or a human
  // decision is explicitly awaited); a PASSED gate alone stays at Verify.
  if (index === 4 && !approvalRecorded && !awaitingHuman) index = 3
  return STATION_ORDER[index]?.id ?? null
}

/** All six stations, each from its own record, with exactly one current stage. */
export function forgeStations(input: ForgeStationInput): Station[] {
  const current = currentStationId(input)
  const stations: Station[] = [
    intakeStation(input),
    queueStation(input),
    buildStation(input),
    verifyStation(input),
    reviewStation(input),
    deliveryStation(input.delivery),
  ]
  return stations.map((station) => ({ ...station, current: station.id === current }))
}

/** The station a URL selection names, or null when the value is not one. */
export function parseStationId(value: string | null): StationId | null {
  return STATION_ORDER.find((station) => station.id === value)?.id ?? null
}
