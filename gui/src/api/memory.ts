/*
  Typed client for the owner-scoped /api/pilot/memory route family.

  Every call goes through pilotRequest, which reads the in-memory owner bearer
  and attaches the CSRF token for writes at call time. Nothing here caches a
  credential, invents a response, or puts a token into a URL. Query keys are
  built by callers with scopeKey/useScope (non-secret session + workspace).
*/

import { pilotRequest } from '../stores/auth'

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

export function searchMemory(
  csrf: string,
  input: SearchInput,
  signal?: AbortSignal,
): Promise<SearchResult> {
  return pilotRequest<SearchResult>('/api/pilot/memory/search', {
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
): Promise<MemoryRecord> {
  return pilotRequest<MemoryRecord>(recordPath(recordId), { csrf, signal })
}

export function proposeMemory(csrf: string, input: ProposalInput): Promise<MutationResult> {
  return pilotRequest<MutationResult>('/api/pilot/memory/proposals', {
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
): Promise<MutationResult> {
  return pilotRequest<MutationResult>(`${recordPath(recordId)}/${action}`, {
    method: 'POST',
    body: input,
    csrf,
  })
}

export function fetchMemoryMarkdown(csrf: string, recordId: string): Promise<MarkdownResult> {
  return pilotRequest<MarkdownResult>(`${recordPath(recordId)}/markdown`, { csrf })
}

export function previewImport(csrf: string, bundle: unknown): Promise<ImportPreview> {
  return pilotRequest<ImportPreview>('/api/pilot/memory/imports/preview', {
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
): Promise<{ applied: string[]; revisions: number[]; count: number; markdown_status: string }> {
  return pilotRequest('/api/pilot/memory/imports/apply', {
    method: 'POST',
    body: input,
    csrf,
  })
}

export function exportMemory(csrf: string, recordIds?: string[]): Promise<ExportBundle> {
  return pilotRequest<ExportBundle>('/api/pilot/memory/exports', {
    method: 'POST',
    body: recordIds ? { record_ids: recordIds } : {},
    csrf,
  })
}

export function memoryHealth(csrf: string): Promise<MemoryHealth> {
  return pilotRequest<MemoryHealth>('/api/pilot/memory/health', { csrf })
}
