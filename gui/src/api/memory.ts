/*
  Typed client for the owner-scoped /api/pilot/memory route family.

  Every call goes through pilotRequest, which reads the in-memory owner bearer
  and attaches the CSRF token for writes at call time. Nothing here caches a
  credential, invents a response, or puts a token into a URL. Query keys are
  built by callers with scopeKey/useScope (non-secret session + workspace).
*/

import { pilotErrorMessage } from './pilot'
import { pilotRequest, PilotError } from '../stores/auth'

export const MEMORY_KINDS = [
  'decision',
  'fact',
  'preference',
  'constraint',
  'checkpoint',
  'document',
] as const

export const MEMORY_VISIBILITIES = ['private', 'thread', 'project', 'workspace'] as const

export type MemoryKind = (typeof MEMORY_KINDS)[number]
export type MemoryVisibility = (typeof MEMORY_VISIBILITIES)[number]
export type MemoryAction = 'approve' | 'revise' | 'withdraw'

/**
 * Broad lexical sweep used only by the category filters. The service quotes
 * every token before handing it to FTS5 and ORs the prefix terms, so two-letter
 * prefixes covering the alphabet match any alphabetic token in the authorized
 * corpus. This is a real server search, not a fabricated listing: it still
 * applies scope, kind and lifecycle checks before returning a row.
 */
export const BROWSE_QUERY = 'ab cd ef gh ij kl mn op qr st uv wx yz'

export interface SourceRef {
  kind: string
  id: string
}

export interface MemoryItem {
  record_id: string
  revision: number
  kind: string
  title: string
  snippet: string
  source_refs: SourceRef[]
  scope_label: string
  markdown_status: 'ready' | 'pending' | 'conflict' | 'failed' | string
  available_actions: string[]
  freshness: 'fresh' | 'aging' | 'stale' | 'unknown' | string
  lifecycle: 'proposed' | 'active' | 'superseded' | 'withdrawn' | string
  updated_at: string
  workspace_id: string
}

export interface MemoryRecord extends MemoryItem {
  body_md: string
  owner_id: string
  visibility: MemoryVisibility | string
  thread_id: string | null
  project_id: string | null
  content_hash: string
}

export interface SearchResult {
  items: MemoryItem[]
  next_cursor: string | null
  retrieval_status: 'ok' | 'no_results' | 'degraded' | string
}

export interface SearchInput {
  query: string
  scope_filter?: MemoryVisibility
  kind?: MemoryKind
  limit?: number
  cursor?: string
}

export interface ProposalInput {
  request_id: string
  kind: MemoryKind
  title: string
  body_md: string
  source_refs: SourceRef[]
  target_scope?: string
}

export interface MutationInput {
  request_id: string
  expected_revision: number
  title?: string
  body_md?: string
  base_digest?: string
}

export interface MutationResult {
  record_id: string
  revision: number
  lifecycle: string
  markdown_status: string
  withdrawn?: boolean
}

export interface MarkdownResult {
  record_id: string
  revision: number
  markdown: string | null
  markdown_status: string
  projection_lag: boolean
  projected_revision: number | null
}

export interface ExportItem {
  id: string
  kind: string
  revision: number
  visibility: string
  origin: string
  title: string
  digest: string
  path: string
  source_refs: SourceRef[]
}

export interface ExportBundle {
  manifest: {
    schema: string
    workspace_id: string
    exported_at: string
    count: number
    items: ExportItem[]
  }
  files: Record<string, string>
}

export interface ImportPreview {
  items: {
    id: string
    revision: number
    kind: string
    visibility: string
    title: string
    digest: string
    path: string
  }[]
  conflicts: { id: string; reason: string }[]
  preview_hash: string
  target_workspace: string | null
}

export interface MemoryHealth {
  db: boolean
  fts: boolean
  watermark: number
  queue_age: number
  conflicts: number
  sources: number
}

function recordPath(recordId: string): string {
  return `/api/pilot/memory/records/${encodeURIComponent(recordId)}`
}

/** One request ID per intent; a retry of the same intent reuses it. */
export function newRequestId(prefix: string): string {
  const suffix =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`
  return `${prefix}-${suffix}`
}

/** Prefer the server's safe reason over a raw JSON error body. */
export function memoryReason(error: unknown): string {
  if (error instanceof PilotError) {
    try {
      const parsed = JSON.parse(error.body) as { reason?: unknown; error?: unknown }
      const reason = parsed.reason ?? parsed.error
      if (typeof reason === 'string' && reason) return `${error.status}: ${reason}`
    } catch {
      // Fall through to the already-sanitized PilotError message.
    }
  }
  return pilotErrorMessage(error)
}

/**
 * Attach the selected workspace to a memory request.
 *
 * The service resolves the workspace from the verified session (a human
 * workspace selection) or falls back to the session's own scope. It is a
 * query parameter only: identity, owner and write authority never travel in
 * a body. No workspace selected means the request keeps the session default.
 */
function scoped(path: string, workspaceId?: string | null): string {
  return workspaceId ? `${path}?workspace_id=${encodeURIComponent(workspaceId)}` : path
}

export function searchMemory(
  csrf: string,
  input: SearchInput,
  signal?: AbortSignal,
  workspaceId?: string | null,
): Promise<SearchResult> {
  return pilotRequest<SearchResult>(scoped('/api/pilot/memory/search', workspaceId), {
    method: 'POST',
    body: input,
    csrf,
    signal,
  })
}

export function getMemoryRecord(
  csrf: string,
  recordId: string,
  signal?: AbortSignal,
  workspaceId?: string | null,
): Promise<MemoryRecord> {
  return pilotRequest<MemoryRecord>(scoped(recordPath(recordId), workspaceId), { csrf, signal })
}

export function proposeMemory(
  csrf: string,
  input: ProposalInput,
  workspaceId?: string | null,
): Promise<MutationResult> {
  return pilotRequest<MutationResult>(scoped('/api/pilot/memory/proposals', workspaceId), {
    method: 'POST',
    body: input,
    csrf,
  })
}

export function mutateMemory(
  csrf: string,
  recordId: string,
  action: MemoryAction,
  input: MutationInput,
  workspaceId?: string | null,
): Promise<MutationResult> {
  return pilotRequest<MutationResult>(scoped(`${recordPath(recordId)}/${action}`, workspaceId), {
    method: 'POST',
    body: input,
    csrf,
  })
}

export function fetchMemoryMarkdown(
  csrf: string,
  recordId: string,
  workspaceId?: string | null,
): Promise<MarkdownResult> {
  return pilotRequest<MarkdownResult>(scoped(`${recordPath(recordId)}/markdown`, workspaceId), {
    csrf,
  })
}

export function previewImport(
  csrf: string,
  bundle: unknown,
  workspaceId?: string | null,
): Promise<ImportPreview> {
  return pilotRequest<ImportPreview>(scoped('/api/pilot/memory/imports/preview', workspaceId), {
    method: 'POST',
    body: { bundle },
    csrf,
  })
}

export function applyImport(
  csrf: string,
  input: {
    request_id: string
    preview_hash: string
    bundle: unknown
    target_workspace?: string
  },
  workspaceId?: string | null,
): Promise<{ applied: string[]; revisions: number[]; count: number; markdown_status: string }> {
  return pilotRequest(scoped('/api/pilot/memory/imports/apply', workspaceId), {
    method: 'POST',
    body: input,
    csrf,
  })
}

export function exportMemory(
  csrf: string,
  recordIds?: string[],
  workspaceId?: string | null,
): Promise<ExportBundle> {
  return pilotRequest<ExportBundle>(scoped('/api/pilot/memory/exports', workspaceId), {
    method: 'POST',
    body: recordIds ? { record_ids: recordIds } : {},
    csrf,
  })
}

export function memoryHealth(csrf: string, workspaceId?: string | null): Promise<MemoryHealth> {
  return pilotRequest<MemoryHealth>(scoped('/api/pilot/memory/health', workspaceId), { csrf })
}
