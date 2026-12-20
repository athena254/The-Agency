import { PilotError, pilotRequest } from '../stores/auth'
import type { ForgeJob } from './pilot'

export interface ForgeHistoryPage {
  jobs: ForgeJob[]
  next_cursor: string | null
}

export interface ForgeAttempt {
  /** Exact attempt number reported by the server, when known. */
  attempt?: number | null
  at: string | null
  actor: string | null
  outcome: string | null
  candidate_sha: string | null
  worktree_ref: string | null
  evidence_id: string | null
}

export interface ForgeTimelineRow {
  sequence: number | null
  event: string | null
  from_state: string | null
  to_state: string | null
  at: string | null
  attempt: number | null
}

/** One check row carried inside an evidence receipt (pipeline or attempt shape). */
export interface ForgeEvidenceCheck {
  name: string
  /** Raw server result; null when the check was explicitly not run. */
  result: string | null
  candidate_sha: string | null
  at: string | null
  evidence_id: string | null
  /** True when the server says the check did not run (never rendered as a pass). */
  explicitly_not_run: boolean
}

/** Shape of GET /jobs/{id}/evidence/{evidence_id}?job_id=… (forge_records_api). */
export interface ForgeEvidenceRecord {
  job_id: string | null
  kind: string | null
  evidence_id: string | null
  created_at: string | null
  gate: string | null
  candidate_sha: string | null
  /** Checks recorded on the receipt; an explicitly skipped check stays visible. */
  checks: ForgeEvidenceCheck[]
  /** Check names the server says cannot count as evidence (failed, skipped, not run). */
  missing_evidence: string[]
  caveats: string[]
  /** Remaining scalar server fields (route, language, reviewed_sha, …). */
  fields: Record<string, string>
}

export interface ForgeCheckRow {
  name: string
  result: string | null
  candidate_sha: string | null
  at: string | null
  evidence_id: string | null
  explicitly_not_run: boolean
}

export interface ForgeAttemptRecord {
  job_id: string | null
  /** Exact attempt this bundle describes (backend `_attempt_bundle`). */
  attempt: number | null
  state: string | null
  outcome: string | null
  timeline: ForgeTimelineRow[]
  attempts: ForgeAttempt[]
  checks: ForgeCheckRow[]
  candidate_sha: string | null
  worktree_ref: string | null
  worktree_ref_publishable: boolean
}

export interface ForgeApprovalRecord {
  /** Server envelope flag: false means the approval service is unavailable (see `reason`). */
  available: boolean
  reason: string | null
  /** Summary of the server `scope` object (kind, job_id, required gates), when present. */
  scope: string | null
  actor: string | null
  result: string | null
  /** Summary of the server `binding` object (report/candidate/contract ids), when present. */
  binding: string | null
  at: string | null
  evidence_id: string | null
}

export interface ForgeDeliveryReceipt {
  /** Server envelope flag: false means the delivery service is unavailable (see `reason`). */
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

export const FORGE_RECORD_REASONS = {
  history: 'Paginated history is not exposed by this owner Forge API yet; only status.recent is available.',
  attempts: 'No exact-attempt record was returned for this job and attempt.',
  approval: 'No approval receipt projection is exposed by this owner Forge API yet.',
  delivery: 'No delivery receipt projection is exposed by this owner Forge API yet.',
  repository_map:
    'No repository graph is published for this job attempt. Older jobs were recorded without a source snapshot, so there is no map to show.',
}

function objectOf(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function first(...values: unknown[]): string | null {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value
  }
  return null
}

/** Render a server object field (scope/binding) as a compact `k: v · k: v` summary. */
function objectSummary(value: unknown): string | null {
  const direct = first(value)
  if (direct) return direct
  const row = objectOf(value)
  if (!row) return null
  const parts: string[] = []
  for (const [key, entry] of Object.entries(row)) {
    if (entry === null || entry === undefined || entry === '') continue
    if (Array.isArray(entry)) {
      const items = entry.map((item) => String(item)).filter(Boolean)
      if (items.length) parts.push(`${key}: ${items.join(', ')}`)
    } else if (typeof entry === 'string' || typeof entry === 'number' || typeof entry === 'boolean') {
      parts.push(`${key}: ${String(entry)}`)
    } else {
      const nested = objectSummary(entry)
      if (nested) parts.push(`${key}: ${nested}`)
    }
  }
  return parts.length ? parts.join(' · ') : null
}

function scalarOrSummary(...values: unknown[]): string | null {
  for (const value of values) {
    const text = first(value) ?? objectSummary(value)
    if (text) return text
  }
  return null
}

async function firstRecord<T>(paths: string[], csrf: string | null, signal?: AbortSignal): Promise<T | null> {
  let lastError: unknown
  for (const path of paths) {
    try {
      return await pilotRequest<T>(path, { csrf, signal })
    } catch (error) {
      if (error instanceof PilotError && (error.status === 401 || error.status === 403)) throw error
      lastError = error
    }
  }
  const status = lastError instanceof PilotError ? lastError.status : null
  if (status !== 404 && status !== 405 && status !== 501) throw lastError
  return null
}

export function fetchForgeJobHistory(
  csrf: string | null,
  cursor = '',
  limit = 50,
): Promise<ForgeHistoryPage> {
  const query = new URLSearchParams({ cursor, limit: String(limit) }).toString()
  return pilotRequest<ForgeHistoryPage>(`/api/pilot/forge/jobs?${query}`, { csrf })
}

function normalizeAttempt(value: unknown): ForgeAttempt {
  const row = objectOf(value) ?? {}
  // Backend `_attempt_bundle` carries outcome as an object
  // ({event, result, result_label, recorded_at}), not a scalar.
  const outcome = objectOf(row.outcome)
  const attemptNumber = typeof row.attempt === 'number' && Number.isFinite(row.attempt) ? row.attempt : null
  return {
    attempt: attemptNumber,
    at: first(outcome?.recorded_at, row.at, row.recorded_at, row.time, row.created_at),
    actor: first(row.actor, row.worker, row.role),
    outcome: first(outcome?.result, row.outcome, row.result, row.status),
    candidate_sha: first(row.candidate_sha, row.sha, row.sha256, row.artifact_sha256),
    worktree_ref: first(row.worktree_ref, row.ref),
    evidence_id: first(row.evidence_id, row.evidence_ref, row.result_ref),
  }
}

function normalizeTimelineRow(value: unknown): ForgeTimelineRow {
  const row = objectOf(value) ?? {}
  const sequence = typeof row.sequence === 'number' && Number.isFinite(row.sequence) ? row.sequence : null
  const attempt = typeof row.attempt === 'number' && Number.isFinite(row.attempt) ? row.attempt : null
  return {
    sequence,
    event: first(row.event),
    from_state: first(row.from_state),
    to_state: first(row.to_state),
    at: first(row.at, row.recorded_at, row.time),
    attempt,
  }
}

function normalizeCheck(value: unknown): ForgeCheckRow {
  const row = objectOf(value) ?? {}
  const result = first(row.result, row.verdict, row.status)
  const explicitlyNotRun =
    row.explicitly_not_run === true ||
    row.not_run === true ||
    (result !== null && ['NOT_RUN', 'NOT RUN', 'SKIPPED'].includes(result.toUpperCase()))
  const displayResult =
    result !== null && result.toUpperCase() === 'NO_EVIDENCE_AVAILABLE'
      ? (first(row.result_label) ?? result)
      : result
  return {
    name: first(row.name, row.check, row.kind, row.type) ?? 'Unnamed check',
    result: explicitlyNotRun ? null : displayResult,
    // Backend `_checks` rows use `sha256` for the candidate binding.
    candidate_sha: first(row.candidate_sha, row.sha, row.sha256, row.artifact_sha256),
    at: first(row.at, row.recorded_at, row.time),
    evidence_id: first(row.evidence_id, row.evidence_ref, row.result_ref),
    explicitly_not_run: explicitlyNotRun,
  }
}

/** States that mean "this check produced no evidence", never a pass. */
const NOT_RUN_RESULTS = new Set(['NOT_RUN', 'NOT RUN', 'NO_EVIDENCE_AVAILABLE', 'MISSING'])

/** String entries of a server list, dropping non-strings and blanks. */
function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .map((entry) => (typeof entry === 'string' ? entry.trim() : ''))
    .filter((entry) => entry.length > 0)
}

/**
 * One check from a receipt. Pipeline receipts carry `checks` as a
 * name → state object (`passed`, `failed`, `skipped`, `not_run`); attempt
 * receipts carry rows. Only an explicit not-run state is relabelled; a failed
 * check stays failed, and `missing_evidence` is rendered as its own notice.
 */
function normalizeEvidenceCheck(name: string, value: unknown): ForgeEvidenceCheck {
  const row = objectOf(value) ?? {}
  const raw = first(row.result, row.verdict, row.status, row.gate) ?? first(value)
  const result = raw && raw.toUpperCase() === 'NO_EVIDENCE_AVAILABLE' ? null : raw
  const upper = result?.toUpperCase() ?? ''
  const explicitlyNotRun =
    row.explicitly_not_run === true || row.not_run === true || NOT_RUN_RESULTS.has(upper)
  return {
    name,
    result: explicitlyNotRun ? null : result,
    candidate_sha: first(row.candidate_sha, row.sha, row.sha256, row.artifact_sha256),
    at: first(row.at, row.recorded_at, row.time),
    evidence_id: first(row.evidence_id, row.evidence_ref, row.result_ref),
    explicitly_not_run: explicitlyNotRun,
  }
}

function normalizeEvidenceChecks(value: unknown): ForgeEvidenceCheck[] {
  if (Array.isArray(value)) {
    return value
      .map((entry, index) => {
        const row = objectOf(entry) ?? {}
        const name = first(row.name, row.check, row.kind, row.type) ?? `Check ${index + 1}`
        return normalizeEvidenceCheck(name, entry)
      })
      .filter((row) => row.result !== null || row.explicitly_not_run || row.evidence_id)
  }
  const row = objectOf(value)
  if (!row) return []
  return Object.entries(row).map(([name, entry]) => normalizeEvidenceCheck(name, entry))
}

/**
 * Exact-attempt record. The backend route is
 * GET /jobs/{job_id}/attempts/{attempt} (`_attempt_bundle`); there is no
 * collection/list route, so the selected attempt number is required.
 * 404/405/501 (unknown job or attempt beyond the recorded count) yield null.
 */
export async function fetchForgeAttemptRecord(
  csrf: string | null,
  jobId: string,
  attempt: number,
  signal?: AbortSignal,
): Promise<ForgeAttemptRecord | null> {
  if (!Number.isInteger(attempt) || attempt < 1) return null
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/jobs/${id}/attempts/${encodeURIComponent(String(attempt))}`],
    csrf,
    signal,
  )
  if (!raw) return null
  const timelineRows: unknown[] = Array.isArray(raw.timeline) ? raw.timeline : []
  const timeline = timelineRows.map(normalizeTimelineRow)
  const attemptNumber =
    typeof raw.attempt === 'number' && Number.isFinite(raw.attempt) ? raw.attempt : attempt
  // The bundle describes ONE attempt: synthesize its row from the bundle's
  // worker/outcome/candidate fields (timeline supplies the last event time).
  const synthesized = normalizeAttempt({
    attempt: attemptNumber,
    worker: raw.worker,
    outcome: raw.outcome,
    candidate_sha: raw.candidate_sha,
    worktree_ref: raw.worktree_ref,
    evidence_id: raw.evidence_id ?? raw.result_ref,
    at: timeline.length ? timeline[timeline.length - 1].at : null,
  })
  const attemptRows: unknown[] = Array.isArray(raw.attempts) ? raw.attempts : [synthesized]
  const checkRows: unknown[] = Array.isArray(raw.checks)
    ? raw.checks
    : Array.isArray(raw.gates)
      ? raw.gates
      : []
  const outcomeRow = objectOf(raw.outcome)
  return {
    job_id: first(raw.job_id, raw.jobId),
    attempt: attemptNumber,
    state: first(raw.state),
    outcome: first(outcomeRow?.result, raw.outcome),
    timeline,
    attempts: attemptRows
      .map(normalizeAttempt)
      .filter((row) => row.actor || row.outcome || row.candidate_sha || row.at || row.evidence_id),
    checks: checkRows
      .map(normalizeCheck)
      .filter((row) => row.name !== 'Unnamed check' || row.result || row.evidence_id),
    candidate_sha: first(raw.candidate_sha, raw.candidateSha),
    worktree_ref: first(raw.worktree_ref, raw.worktreeRef),
    worktree_ref_publishable:
      raw.worktree_ref_publishable === true || raw.worktreeRefPublishable === true,
  }
}

/**
 * Evidence-by-ID read: GET /evidence/{evidence_id}?job_id={job_id}. The job
 * scope is mandatory on the backend, so both IDs are required. A missing
 * record (404) yields null so callers can render a graceful missing state;
 * 401/403 propagate.
 */
export async function fetchForgeEvidence(
  csrf: string | null,
  evidenceId: string,
  jobId: string,
  signal?: AbortSignal,
): Promise<ForgeEvidenceRecord | null> {
  const evidence = evidenceId.trim()
  const job = jobId.trim()
  if (!evidence || !job) return null
  const query = new URLSearchParams({ job_id: job }).toString()
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/evidence/${encodeURIComponent(evidence)}?${query}`],
    csrf,
    signal,
  )
  if (!raw) return null
  const view = objectOf(raw.evidence) ?? raw
  const missing = stringList(view.missing_evidence)
  const fields: Record<string, string> = {}
  for (const [key, value] of Object.entries(view)) {
    if (
      ['job_id', 'kind', 'report_id', 'created_at', 'gate', 'candidate_sha', 'checks', 'missing_evidence', 'caveats'].includes(
        key,
      )
    ) {
      continue
    }
    if (typeof value === 'string' && value.trim()) fields[key] = value
    else if (typeof value === 'number' || typeof value === 'boolean') fields[key] = String(value)
  }
  return {
    job_id: first(view.job_id, raw.job_id),
    kind: first(view.kind),
    evidence_id: first(view.report_id, raw.result_ref, evidence),
    created_at: first(view.created_at, view.recorded_at),
    gate: first(view.gate),
    candidate_sha: first(view.candidate_sha, view.reviewed_sha),
    checks: normalizeEvidenceChecks(view.checks),
    missing_evidence: missing,
    caveats: stringList(view.caveats),
    fields,
  }
}

/**
 * Approval envelope: GET /jobs/{id}/approval returns
 * `{available, reason, record:{scope:{…},binding:{…},actor,result,recorded_at,…}}`
 * (`forge_records_api._approval_view`). Unwrap `record`, summarize the
 * scope/binding objects, and preserve `available`/`reason` so callers can
 * render an unavailable state instead of dash rows. There is no
 * `/approvals/{id}` route — only the job-scoped path is requested.
 */
export async function fetchForgeApprovalReceipt(
  csrf: string | null,
  jobId: string,
): Promise<ForgeApprovalRecord | null> {
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/jobs/${id}/approval`],
    csrf,
  )
  if (!raw) return null
  const enveloped = 'record' in raw || 'available' in raw
  const record = objectOf(raw.record) ?? (enveloped ? {} : raw)
  return {
    available: typeof raw.available === 'boolean' ? raw.available : !enveloped,
    reason: first(raw.reason),
    scope: scalarOrSummary(record.scope, record.authorized_scope),
    actor: first(record.actor, record.approver, record.actor_id),
    result: first(record.result, record.decision, record.verdict),
    binding:
      scalarOrSummary(record.binding) ??
      first(record.binding_sha256, record.contract_sha256),
    at: first(record.at, record.recorded_at, record.time),
    evidence_id: first(record.evidence_id, record.evidence_ref, record.receipt_id, record.result_ref),
  }
}

/**
 * Delivery envelope: GET /jobs/{id}/delivery returns
 * `{available, reason, receipt:{scope:{…},binding:{…},destination,actor,result,recorded_at,…}}`
 * (`forge_records_api._delivery_view`); `receipt` is null when no delivery has
 * been recorded. Unwrap `receipt` and preserve `available`/`reason`. There is
 * no `/deliveries/{id}` route — only the job-scoped path is requested.
 */
export async function fetchForgeDeliveryReceipt(
  csrf: string | null,
  jobId: string,
): Promise<ForgeDeliveryReceipt | null> {
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/jobs/${id}/delivery`],
    csrf,
  )
  if (!raw) return null
  const enveloped = 'receipt' in raw || 'available' in raw
  const receipt = objectOf(raw.receipt) ?? (enveloped ? {} : raw)
  return {
    available: typeof raw.available === 'boolean' ? raw.available : !enveloped,
    reason: first(raw.reason),
    destination: first(receipt.destination, receipt.target, receipt.expected_destination),
    result: first(receipt.result, receipt.status, receipt.verdict),
    receipt: first(receipt.receipt, receipt.receipt_id, receipt.delivery_id),
    scope: scalarOrSummary(receipt.scope, receipt.authorized_scope),
    actor: first(receipt.actor, receipt.actor_id),
    binding:
      scalarOrSummary(receipt.binding) ??
      first(receipt.binding_sha256, receipt.artifact_sha256),
    at: first(receipt.at, receipt.recorded_at, receipt.time),
    evidence_id: first(receipt.evidence_id, receipt.evidence_ref, receipt.result_ref),
  }
}

/* ------------------------------------------------------------------ */
/* Repository map (Forge-owned read projection)                        */
/* ------------------------------------------------------------------ */

export type ForgeRepositoryMapView = 'base' | 'candidate'
export type ForgeRepositoryMapStatus = 'unavailable' | 'building' | 'ready' | 'failed'
export type ForgeEdgeConfidence = 'extracted' | 'inferred' | 'unknown'

export interface ForgeRepositoryMapNode {
  id: string
  label: string
  kind: string
  path: string | null
  line: number | null
  /** Only a validated, same-origin record link is ever accepted. */
  source_link: string | null
}

export interface ForgeRepositoryMapEdge {
  source: string
  target: string
  relation: string
  confidence: ForgeEdgeConfidence
}

export interface ForgeRepositoryMapSnapshot {
  snapshot_id: string
  kind: string
  git_commit: string | null
  source_digest: string | null
  extractor_version: string | null
  schema_version: string | null
  node_count: number | null
  edge_count: number | null
  created_at: string | null
}

export interface ForgeRepositoryMap {
  job_id: string
  attempt: number
  view: ForgeRepositoryMapView
  status: ForgeRepositoryMapStatus
  reason: string | null
  snapshot: ForgeRepositoryMapSnapshot | null
  results: ForgeRepositoryMapNode[]
  edges: ForgeRepositoryMapEdge[]
  truncated: boolean
}

export interface ForgeRepositoryMapQuery {
  jobId: string
  attempt: number
  view: ForgeRepositoryMapView
  query?: string
  node?: string | null
  depth?: number
  signal?: AbortSignal
}

/** Opaque node IDs are URL-safe tokens; anything else is treated as absent. */
export const FORGE_MAP_NODE_PATTERN = /^[A-Za-z0-9._:-]{1,128}$/

function boundedText(value: unknown, max = 200): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  return text ? text.slice(0, max) : null
}

function boundedNumber(value: unknown, max = 1_000_000): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.min(max, Math.max(0, Math.floor(value)))
}

function countOf(value: unknown, max = 1_000_000): number | null {
  if (typeof value === 'number') return boundedNumber(value, max)
  if (typeof value === 'string' && /^\d{1,9}$/.test(value.trim())) {
    return boundedNumber(Number(value.trim()), max)
  }
  return null
}

function textOrNumber(value: unknown, max = 200): string | null {
  const text = boundedText(value, max)
  if (text) return text
  const number = countOf(value, max)
  return number === null ? null : String(number)
}

function mapStatus(value: unknown): ForgeRepositoryMapStatus {
  const text = boundedText(value, 32)?.toLowerCase()
  if (text === 'ready' || text === 'building' || text === 'failed' || text === 'unavailable') return text
  return 'unavailable'
}

function edgeConfidence(value: unknown): ForgeEdgeConfidence {
  const text = boundedText(value, 32)?.toLowerCase()
  if (text === 'extracted' || text === 'inferred') return text
  return 'unknown'
}

/**
 * A source link is only ever a same-origin, app-owned record path. Raw
 * upstream URLs and arbitrary hrefs are dropped and replaced by scoped
 * path + line text in the panel.
 */
function safeRecordLink(row: Record<string, unknown>): string | null {
  const evidence = boundedText(row.evidence_id ?? row.evidence_ref, 128)
  if (evidence && FORGE_MAP_NODE_PATTERN.test(evidence)) {
    return `/evidence?evidence=${encodeURIComponent(evidence)}`
  }
  const link = boundedText(row.link, 240)
  if (link && /^\/(?:evidence\?evidence=|api\/pilot\/forge\/)[A-Za-z0-9._?&=:/%-]+$/.test(link)) {
    return link
  }
  return null
}

function normalizeMapNode(value: unknown): ForgeRepositoryMapNode | null {
  const row = objectOf(value) ?? {}
  const id = first(row.id, row.node_id)
  if (!id || !FORGE_MAP_NODE_PATTERN.test(id)) return null
  const line = boundedNumber(row.line, 1_000_000)
  return {
    id,
    label: boundedText(first(row.label, row.name, row.symbol), 160) ?? id,
    kind: boundedText(first(row.kind, row.type), 40) ?? 'node',
    path: boundedText(first(row.path, row.file, row.file_path), 240),
    line: line && line > 0 ? line : null,
    source_link: safeRecordLink(row),
  }
}

function normalizeMapEdge(value: unknown): ForgeRepositoryMapEdge | null {
  const row = objectOf(value) ?? {}
  const source = first(row.source, row.source_id, row.from)
  const target = first(row.target, row.target_id, row.to)
  if (!source || !target || !FORGE_MAP_NODE_PATTERN.test(source) || !FORGE_MAP_NODE_PATTERN.test(target)) {
    return null
  }
  return {
    source,
    target,
    relation: boundedText(first(row.relation, row.kind, row.type), 80) ?? 'related to',
    confidence: edgeConfidence(row.confidence ?? row.provenance),
  }
}

function normalizeMapSnapshot(value: unknown): ForgeRepositoryMapSnapshot | null {
  const row = objectOf(value)
  if (!row) return null
  const snapshotId = boundedText(first(row.snapshot_id, row.id), 128)
  if (!snapshotId) return null
  return {
    snapshot_id: snapshotId,
    kind: boundedText(first(row.kind, row.type), 40) ?? 'unknown',
    git_commit: boundedText(first(row.git_commit, row.commit), 80),
    source_digest: boundedText(first(row.source_digest, row.digest), 128),
    extractor_version: boundedText(row.extractor_version, 64),
    schema_version: textOrNumber(row.schema_version, 64),
    node_count: countOf(row.node_count ?? row.nodes),
    edge_count: countOf(row.edge_count ?? row.edges),
    created_at: boundedText(first(row.created_at, row.at), 64),
  }
}

function normalizeRepositoryMap(value: unknown): ForgeRepositoryMap {
  const row = objectOf(value) ?? {}
  const results = Array.isArray(row.results)
    ? row.results.map(normalizeMapNode).filter((node): node is ForgeRepositoryMapNode => node !== null)
    : []
  const edges = Array.isArray(row.edges)
    ? row.edges.map(normalizeMapEdge).filter((edge): edge is ForgeRepositoryMapEdge => edge !== null)
    : []
  const attempt = boundedNumber(row.attempt, 99) ?? 1
  const view = boundedText(row.view, 16) === 'candidate' ? 'candidate' : 'base'
  return {
    job_id: boundedText(first(row.job_id, row.jobId), 128) ?? '',
    attempt: attempt > 0 ? attempt : 1,
    view,
    status: mapStatus(row.status),
    reason: boundedText(row.reason, 200),
    snapshot: normalizeMapSnapshot(row.snapshot),
    results,
    edges,
    truncated: row.truncated === true,
  }
}

/**
 * Read-only map projection. 401/403 propagate immediately (a stale or
 * unauthorized bearer must never look like an empty graph); 404/405/501
 * return null so the panel can show an honest unavailable reason.
 */
export async function fetchForgeRepositoryMap(
  csrf: string | null,
  options: ForgeRepositoryMapQuery,
): Promise<ForgeRepositoryMap | null> {
  const { jobId, attempt, view, query, node, depth, signal } = options
  const params = new URLSearchParams({ view })
  const term = boundedText(query, 200)
  if (term) params.set('query', term)
  if (node && FORGE_MAP_NODE_PATTERN.test(node)) params.set('node', node)
  const cappedDepth = Math.min(3, Math.max(1, Math.floor(depth ?? 1)))
  params.set('depth', String(cappedDepth))
  const path =
    `/api/pilot/forge/jobs/${encodeURIComponent(jobId)}/attempts/${encodeURIComponent(String(attempt))}/repository-map?${params}`
  const raw = await firstRecord<Record<string, unknown>>(
    [path],
    csrf,
    signal,
  )
  return raw ? normalizeRepositoryMap(raw) : null
}
