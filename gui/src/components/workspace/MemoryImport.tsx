/*
  Import review for one authorized memory scope.

  A pasted bundle is untrusted input: Preview runs the server's closed-schema
  validation and reports conflicts, and Apply is offered only for a fresh
  preview of the exact same text with no conflicts, sending that preview's
  hash. Editing the text drops the preview, so an old hash can never be
  applied to a changed bundle. Nothing is written before Apply.
*/

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import {
  applyImport,
  memoryReason,
  newRequestId,
  previewImport,
  type ImportPreview,
} from '../../api/memory'
import { useCsrf } from '../../api/pilot'
import { useScope } from '../Butler/queries'
import { Badge, ErrorBlock, Notice, Panel } from '../ui'

/** Plain-English conflict labels; the server reason stays visible as a code. */
function conflictLabel(reason: string): string {
  switch (reason) {
    case 'workspace_scope':
      return 'the bundle belongs to another workspace'
    case 'revision_conflict':
      return 'a newer revision already exists here'
    case 'scope_widening':
      return 'the bundle would change this record’s visibility'
    case 'not_visible':
      return 'the existing record is not visible to this session'
    case 'tombstoned':
      return 'the record was withdrawn here'
    case 'invalid_visibility':
      return 'the bundle declares an unknown visibility'
    default:
      return 'the server rejected this item'
  }
}

interface ReviewedBundle {
  text: string
  bundle: unknown
}

export function MemoryImport() {
  const scope = useScope()
  const csrf = useCsrf()
  const client = useQueryClient()
  const [text, setText] = useState('')
  const [reviewed, setReviewed] = useState<ReviewedBundle | null>(null)
  const [preview, setPreview] = useState<ImportPreview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [applied, setApplied] = useState<string | null>(null)

  const ready = Boolean(csrf)
  // A preview only describes the text it was made from.
  const fresh = reviewed !== null && preview !== null && reviewed.text === text

  const previewMutation = useMutation({
    mutationFn: (input: ReviewedBundle) => previewImport(csrf as string, input.bundle, scope.workspaceId),
    onSuccess: (result, input) => {
      setPreview(result)
      setReviewed(input)
      setApplied(null)
      setError(null)
    },
    onError: (failure) => {
      setPreview(null)
      setReviewed(null)
      setError(memoryReason(failure))
    },
  })

  const applyMutation = useMutation({
    mutationFn: (input: { preview: ImportPreview; reviewed: ReviewedBundle }) =>
      applyImport(
        csrf as string,
        {
          request_id: newRequestId('import'),
          preview_hash: input.preview.preview_hash,
          bundle: input.reviewed.bundle,
          target_workspace: scope.workspaceId ?? undefined,
        },
        scope.workspaceId,
      ),
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: ['mc', scope.session] })
      setApplied(
        `Imported ${result.count} ${result.count === 1 ? 'record' : 'records'}${
          result.revisions.length ? ` at revision ${result.revisions.join(', ')}` : ''
        }. Markdown projection: ${result.markdown_status}.`,
      )
      setError(null)
      setText('')
      setReviewed(null)
      setPreview(null)
    },
    onError: (failure) => {
      setError(memoryReason(failure))
      // The server may have rejected the preview after a concurrent change:
      // force a fresh review instead of letting the old hash be retried.
      setPreview(null)
      setReviewed(null)
    },
  })

  function startPreview() {
    setError(null)
    setApplied(null)
    const trimmed = text.trim()
    if (!trimmed) {
      setPreview(null)
      setReviewed(null)
      setError('Paste an exported bundle first.')
      return
    }
    let bundle: unknown
    try {
      bundle = JSON.parse(trimmed)
    } catch {
      setPreview(null)
      setReviewed(null)
      setError('The bundle is not valid JSON. Paste the exported bundle object unchanged.')
      return
    }
    previewMutation.mutate({ text, bundle })
  }

  const canApply = fresh && preview !== null && preview.conflicts.length === 0 && !applyMutation.isPending

  return (
    <Panel data-testid="memory-import" variant="section" aria-label="Import memory bundle">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="mc-card-title">Import bundle</h3>
          <p className="mc-caption mt-1">
            Paste an export bundle. Preview is required: nothing is written until Apply, and a
            preview with conflicts cannot be applied.
          </p>
        </div>
        <Badge tone="muted">Review before apply</Badge>
      </div>

      <label className="mt-3 block" htmlFor="memory-import-text">
        <span className="mc-label mb-1 block">Bundle JSON</span>
        <textarea
          id="memory-import-text"
          data-testid="memory-import-text"
          className="mc-textarea min-h-32 font-mono"
          spellCheck={false}
          disabled={applyMutation.isPending}
          value={text}
          onChange={(event) => {
            setText(event.target.value)
            setError(null)
            setApplied(null)
          }}
          placeholder='{"manifest": {"schema": "agency-memory-bundle/v1", ...}, "files": {...}}'
        />
      </label>

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="mc-btn"
          disabled={!ready || !text.trim() || previewMutation.isPending}
          aria-busy={previewMutation.isPending}
          onClick={startPreview}
        >
          {previewMutation.isPending ? 'Previewing…' : 'Preview import'}
        </button>
        <button
          type="button"
          className="mc-btn mc-btn-primary"
          disabled={!canApply}
          aria-busy={applyMutation.isPending}
          onClick={() => {
            const current = reviewed
            const currentPreview = preview
            if (!current || !currentPreview) return
            applyMutation.mutate({ preview: currentPreview, reviewed: current })
          }}
        >
          {applyMutation.isPending ? 'Applying…' : 'Apply import'}
        </button>
        {!fresh && text.trim() ? (
          <span className="mc-caption">Preview this exact text before applying.</span>
        ) : null}
      </div>

      {error ? (
        <div className="mt-3">
          <ErrorBlock title="Import not applied" detail={error} />
        </div>
      ) : null}
      {applied ? (
        <div className="mt-3">
          <Notice tone="success">{applied}</Notice>
        </div>
      ) : null}

      {preview ? (
        <div className="mt-3" data-testid="memory-import-preview">
          <p className="mc-caption">
            Target workspace:{' '}
            <span className="mc-value" data-testid="memory-import-target">
              {preview.target_workspace ?? 'session default'}
            </span>{' '}
            · {preview.items.length} {preview.items.length === 1 ? 'item' : 'items'} · preview hash{' '}
            <span className="mc-value break-all" title={preview.preview_hash}>
              {preview.preview_hash ? `${preview.preview_hash.slice(0, 16)}…` : 'none'}
            </span>
          </p>
          {preview.conflicts.length > 0 ? (
            <div className="mt-2" data-testid="memory-import-conflicts">
              <Notice tone="warning">
                <div>
                  <p>
                    {preview.conflicts.length}{' '}
                    {preview.conflicts.length === 1 ? 'item conflicts' : 'items conflict'} with this
                    scope; nothing can be applied until a new preview is clean.
                  </p>
                  <ul className="mt-1 space-y-0.5">
                    {preview.conflicts.map((conflict) => (
                      <li
                        key={`${conflict.id}:${conflict.reason}`}
                        data-testid="memory-import-conflict"
                        className="mc-value mc-text-xs"
                      >
                        {conflict.id} · {conflictLabel(conflict.reason)}{' '}
                        <span className="text-text-3">({conflict.reason})</span>
                      </li>
                    ))}
                  </ul>
                </div>
              </Notice>
            </div>
          ) : (
            <div className="mt-2">
              <Notice tone="info">No conflicts reported by the server. Review the items, then Apply.</Notice>
            </div>
          )}
          {preview.items.length > 0 ? (
            <ul className="mt-2 max-h-48 space-y-1 overflow-auto" aria-label="Import items">
              {preview.items.map((item) => (
                <li key={`${item.id}@${item.revision}`} className="mc-text-xs text-text-2">
                  <span className="mc-value">{item.id}</span> · rev {item.revision} · {item.kind} ·{' '}
                  {item.visibility} · {item.title} · <span className="text-text-3">{item.path}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </Panel>
  )
}
