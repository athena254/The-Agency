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

async function firstRecord<T>(paths: string[], csrf: string | null): Promise<T | null> {
  let lastError: unknown
  for (const path of paths) {
    try {
      return await pilotRequest<T>(path, { csrf })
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
