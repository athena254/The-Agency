import { PilotError, pilotRequest } from '../stores/auth'
import type { ForgeJob } from './pilot'

export interface ForgeHistoryPage {
  jobs: ForgeJob[]
  next_cursor: string | null
}

export interface ForgeAttempt {
  at: string | null
  actor: string | null
  outcome: string | null
  candidate_sha: string | null
  worktree_ref: string | null
  evidence_id: string | null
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
  attempts: ForgeAttempt[]
  checks: ForgeCheckRow[]
  candidate_sha: string | null
  worktree_ref: string | null
  worktree_ref_publishable: boolean
}

export interface ForgeApprovalRecord {
  scope: string | null
  actor: string | null
  result: string | null
  binding: string | null
  at: string | null
  evidence_id: string | null
}

export interface ForgeDeliveryReceipt {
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
  attempts: 'Exact-attempt records are not exposed by this owner Forge API yet.',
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
  return {
    at: first(row.at, row.recorded_at, row.time, row.created_at),
    actor: first(row.actor, row.worker, row.role),
    outcome: first(row.outcome, row.result, row.status),
    candidate_sha: first(row.candidate_sha, row.sha, row.artifact_sha256),
    worktree_ref: first(row.worktree_ref, row.ref),
    evidence_id: first(row.evidence_id, row.evidence_ref),
  }
}

function normalizeCheck(value: unknown): ForgeCheckRow {
  const row = objectOf(value) ?? {}
  const result = first(row.result, row.verdict, row.status)
  const explicitlyNotRun =
    row.explicitly_not_run === true ||
    row.not_run === true ||
    (result !== null && ['NOT_RUN', 'NOT RUN', 'SKIPPED'].includes(result.toUpperCase()))
  return {
    name: first(row.name, row.check, row.kind, row.type) ?? 'Unnamed check',
    result: explicitlyNotRun ? null : result,
    candidate_sha: first(row.candidate_sha, row.sha, row.artifact_sha256),
    at: first(row.at, row.recorded_at, row.time),
    evidence_id: first(row.evidence_id, row.evidence_ref),
    explicitly_not_run: explicitlyNotRun,
  }
}

export async function fetchForgeAttemptRecord(
  csrf: string | null,
  jobId: string,
): Promise<ForgeAttemptRecord | null> {
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [
      `/api/pilot/forge/jobs/${id}/attempts`,
      `/api/pilot/forge/attempts/${id}`,
      `/api/pilot/forge/jobs/${id}/record`,
    ],
    csrf,
  )
  if (!raw) return null
  const attemptRows: unknown[] = Array.isArray(raw.attempts)
    ? raw.attempts
    : Array.isArray(raw.timeline)
      ? raw.timeline
      : []
  const checkRows: unknown[] = Array.isArray(raw.checks)
    ? raw.checks
    : Array.isArray(raw.gates)
      ? raw.gates
      : []
  return {
    job_id: first(raw.job_id, raw.jobId),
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

export async function fetchForgeApprovalReceipt(
  csrf: string | null,
  jobId: string,
): Promise<ForgeApprovalRecord | null> {
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/jobs/${id}/approval`, `/api/pilot/forge/approvals/${id}`],
    csrf,
  )
  if (!raw) return null
  return {
    scope: first(raw.scope, raw.authorized_scope),
    actor: first(raw.actor, raw.approver, raw.actor_id),
    result: first(raw.result, raw.decision, raw.verdict),
    binding: first(raw.binding, raw.binding_sha256, raw.contract_sha256),
    at: first(raw.at, raw.recorded_at, raw.time),
    evidence_id: first(raw.evidence_id, raw.evidence_ref, raw.receipt_id),
  }
}

export async function fetchForgeDeliveryReceipt(
  csrf: string | null,
  jobId: string,
): Promise<ForgeDeliveryReceipt | null> {
  const id = encodeURIComponent(jobId)
  const raw = await firstRecord<Record<string, unknown>>(
    [`/api/pilot/forge/jobs/${id}/delivery`, `/api/pilot/forge/deliveries/${id}`],
    csrf,
  )
  if (!raw) return null
  return {
    destination: first(raw.destination, raw.target, raw.expected_destination),
    result: first(raw.result, raw.status, raw.verdict),
    receipt: first(raw.receipt, raw.receipt_id, raw.delivery_id),
    scope: first(raw.scope, raw.authorized_scope),
    actor: first(raw.actor, raw.actor_id),
    binding: first(raw.binding, raw.binding_sha256, raw.artifact_sha256),
    at: first(raw.at, raw.recorded_at, raw.time),
    evidence_id: first(raw.evidence_id, raw.evidence_ref),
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
