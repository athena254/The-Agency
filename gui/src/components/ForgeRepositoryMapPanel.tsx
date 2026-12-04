import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronLeft, Search } from 'lucide-react'
import {
  fetchForgeRepositoryMap,
  FORGE_RECORD_REASONS,
  type ForgeEdgeConfidence,
  type ForgeRepositoryMap,
  type ForgeRepositoryMapEdge,
  type ForgeRepositoryMapView,
} from '../api/forgeRecords'
import { failureLabel } from '../api/planning'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Badge, ErrorBlock, LoadingBlock, Notice, Row, type Tone } from '../components/ui'
import { ForgeRepositoryMapGraph } from './ForgeRepositoryMapGraph'

/*
  Repository Map: list → detail is the authoritative keyboard/screen-reader
  path; Graph mode renders the same Forge-owned projection as a neighborhood
  view. No iframe or upstream script. Every value comes from the Forge-owned
  read projection; raw extractor paths and URLs never reach this component.
*/

const STATUS_TONE: Record<ForgeRepositoryMap['status'], Tone> = {
  ready: 'green',
  building: 'amber',
  unavailable: 'muted',
  failed: 'red',
}
const STATUS_LABEL: Record<ForgeRepositoryMap['status'], string> = {
  ready: 'Ready',
  building: 'Building',
  unavailable: 'Unavailable',
  failed: 'Failed',
}
const CONFIDENCE_LABEL: Record<ForgeEdgeConfidence, string> = {
  extracted: 'Extracted',
  inferred: 'Inferred',
  unknown: 'Unconfirmed',
}
const CONFIDENCE_TONE: Record<ForgeEdgeConfidence, Tone> = {
  extracted: 'green',
  inferred: 'amber',
  unknown: 'muted',
}
const REASON_LABEL: Record<string, string> = {
  map_not_enabled: 'Repository maps are not enabled on this server.',
  map_service_unavailable: 'The repository-map service is unavailable on this server.',
  map_not_ready: 'No map snapshot is published for this attempt yet.',
  map_building: 'The map for this attempt is still being built.',
  map_failed: 'The map for this attempt could not be built.',
  map_data_unreadable: 'The stored map data could not be read.',
}

function reasonText(reason: string | null): string {
  if (!reason) return FORGE_RECORD_REASONS.repository_map
  // Keep the stable reason code next to the plain-language sentence so support
  // can trace the server state without exposing raw error text.
  const label = REASON_LABEL[reason] ?? FORGE_RECORD_REASONS.repository_map
  return `${label} (${reason})`
}

export interface ForgeRepositoryMapPanelProps {
  csrf: string | null
  jobId: string
  attempt: number
  attemptCount: number
  view: ForgeRepositoryMapView
  node: string | null
  onAttemptChange: (attempt: number) => void
  onViewChange: (view: ForgeRepositoryMapView) => void
  onNodeChange: (node: string | null) => void
}

function sourceReference(path: string | null, line: number | null): string {
  if (!path) return 'No scoped source location was recorded.'
  return line && line > 0 ? `${path}:${line}` : path
}

export function ForgeRepositoryMapPanel({
  csrf,
  jobId,
  attempt,
  attemptCount,
  view,
  node,
  onAttemptChange,
  onViewChange,
  onNodeChange,
}: ForgeRepositoryMapPanelProps) {
  const scope = useScope()
  const [input, setInput] = useState('')
  const [query, setQuery] = useState('')
  const [changedOnly, setChangedOnly] = useState(false)
  const [mode, setMode] = useState<'list' | 'graph'>('list')
  const detailHeading = useRef<HTMLHeadingElement>(null)
  const resultsPane = useRef<HTMLDivElement>(null)
  const graphPane = useRef<HTMLDivElement>(null)
  const restoreFocus = useRef<string | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(input), 250)
    return () => window.clearTimeout(timer)
  }, [input])

  const otherView: ForgeRepositoryMapView = view === 'base' ? 'candidate' : 'base'
  // Depth 1 is the default list read. Only a graph selection asks the
  // Forge-owned projection for the bounded neighborhood around that node;
  // node/depth are part of the key so a stale neighborhood never leaks into
  // another attempt, view or search term.
  const graphNode = mode === 'graph' ? node : null
  const depth = graphNode ? 2 : 1
  const primary = useQuery({
    queryKey: [
      ...scopeKey(scope, 'pilot-forge-repository-map'),
      jobId,
      String(attempt),
      view,
      query,
      String(depth),
      graphNode ?? '',
    ],
    queryFn: ({ signal }) =>
      fetchForgeRepositoryMap(csrf, { jobId, attempt, view, query, node: graphNode, depth, signal }),
    enabled: Boolean(csrf && jobId),
    retry: false,
  })
  const comparison = useQuery({
    queryKey: [...scopeKey(scope, 'pilot-forge-repository-map'), jobId, String(attempt), otherView, query],
    queryFn: ({ signal }) =>
      fetchForgeRepositoryMap(csrf, { jobId, attempt, view: otherView, query, depth: 1, signal }),
    enabled: Boolean(csrf && jobId) && changedOnly,
    retry: false,
  })

  const map = primary.data
  const results = useMemo(() => map?.results ?? [], [map])
  const edges = useMemo(() => map?.edges ?? [], [map])
  const labelById = useMemo(() => new Map(results.map((item) => [item.id, item.label])), [results])

  const otherPaths = useMemo(
    () =>
      new Set(
        (comparison.data?.results ?? [])
          .map((item) => item.path)
          .filter((path): path is string => Boolean(path)),
      ),
    [comparison.data],
  )
  const canCompare = changedOnly && comparison.data !== null && comparison.data?.status === 'ready'
  const visibleResults = useMemo(() => {
    if (!canCompare) return results
    return results.filter((item) => item.path !== null && !otherPaths.has(item.path))
  }, [canCompare, otherPaths, results])

  const selectedNode = node ? results.find((item) => item.id === node) ?? null : null
  const selectedNodeId = selectedNode?.id ?? null
  const outgoing = selectedNode
    ? edges.filter((edge) => edge.source === selectedNode.id)
    : []
  const incoming = selectedNode
    ? edges.filter((edge) => edge.target === selectedNode.id)
    : []

  useEffect(() => {
    if (selectedNodeId) detailHeading.current?.focus()
  }, [selectedNodeId])

  useEffect(() => {
    if (node !== null || restoreFocus.current === null) return
    const previousNode = restoreFocus.current
    restoreFocus.current = null
    if (mode === 'graph') {
      const target = graphPane.current?.querySelector<HTMLButtonElement>(`button[data-node-id="${previousNode}"]`)
        ?? graphPane.current?.querySelector<HTMLButtonElement>('button')
      target?.focus()
    } else {
      resultsPane.current?.querySelector<HTMLButtonElement>('button[data-result-id]')?.focus()
    }
  }, [node, mode])

  const goBack = () => {
    restoreFocus.current = node ?? ''
    onNodeChange(null)
  }

  const status: ForgeRepositoryMap['status'] = map?.status ?? 'unavailable'
  const reason = reasonText(map?.reason ?? null)

  const renderEdge = (edge: ForgeRepositoryMapEdge, direction: 'incoming' | 'outgoing', index: number) => {
    const endpoint = direction === 'outgoing' ? edge.target : edge.source
    const label = labelById.get(endpoint) ?? endpoint.slice(0, 16)
    return (
      <li key={`${direction}-${edge.source}-${edge.target}-${index}`} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-2 text-xs">
        <span className="mc-label">{direction === 'outgoing' ? 'Outgoing' : 'Incoming'}</span>
        <button
          type="button"
          className="mc-link text-left"
          disabled={!labelById.has(endpoint)}
          onClick={() => onNodeChange(endpoint)}
        >
          {label}
        </button>
        <span className="text-text-2">{edge.relation}</span>
        <Badge tone={CONFIDENCE_TONE[edge.confidence]}>{CONFIDENCE_LABEL[edge.confidence]}</Badge>
      </li>
    )
  }

  return (
    <section className="mc-panel p-4" data-testid="forge-repo-map" aria-label="Repository map">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="mc-card-title">Repository map</h4>
          <p className="mc-caption mt-1">
            Source context from the recorded snapshot. A relationship is a clue, not verification;
            approval and delivery stay with their own records.
          </p>
        </div>
        <Badge tone={STATUS_TONE[status]}>{STATUS_LABEL[status]}</Badge>
      </div>

      <div className="mt-3 flex flex-wrap items-end gap-3">
        <div>
          <label htmlFor="repo-map-attempt" className="mc-label mb-1 block">Attempt</label>
          <select
            id="repo-map-attempt"
            className="mc-select w-auto min-w-24"
            value={attempt}
            onChange={(event) => onAttemptChange(Number(event.target.value))}
          >
            {Array.from({ length: Math.max(1, attemptCount) }, (_, index) => index + 1).map((number) => (
              <option key={number} value={number}>Attempt #{number}</option>
            ))}
          </select>
        </div>
        <div role="group" aria-label="Repository map view" className="flex flex-wrap gap-1">
          {(['base', 'candidate'] as const).map((option) => (
            <button
              key={option}
              type="button"
              className={`mc-btn${view === option ? ' mc-btn-primary' : ''}`}
              aria-pressed={view === option}
              onClick={() => onViewChange(option)}
            >
              {option === 'base' ? 'Base' : 'Candidate'}
            </button>
          ))}
        </div>
        <div role="group" aria-label="Repository map display" className="flex flex-wrap gap-1">
          {(['list', 'graph'] as const).map((option) => (
            <button
              key={option}
              type="button"
              className={`mc-btn${mode === option ? ' mc-btn-primary' : ''}`}
              aria-pressed={mode === option}
              onClick={() => setMode(option)}
            >
              {option === 'list' ? 'List' : 'Graph'}
            </button>
          ))}
        </div>
        <form
          className="flex min-w-48 flex-1 items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            setQuery(input)
          }}
        >
          <label htmlFor="repo-map-search" className="sr-only">Search symbols or files</label>
          <input
            id="repo-map-search"
            className="mc-input"
            placeholder="Search symbols or files"
            value={input}
            onChange={(event) => setInput(event.target.value)}
          />
          <button type="submit" className="mc-btn" aria-label="Search repository map"><Search size={13} /> Search</button>
        </form>
        <label className="flex items-center gap-2 text-xs text-text-2">
          <input
            type="checkbox"
            className="mc-input h-4 w-4 flex-none"
            checked={changedOnly}
            onChange={(event) => setChangedOnly(event.target.checked)}
          />
          Changed files only
        </label>
      </div>

      <div className="mt-3" data-testid="repo-map-status">
        {primary.isPending ? <LoadingBlock label="Loading repository map…" /> : null}
        {primary.error ? (
          <ErrorBlock
            title="Repository map unavailable"
            detail={failureLabel(primary.error)}
            onRetry={() => void primary.refetch()}
          />
        ) : null}
        {!primary.error && !primary.isPending && status !== 'ready' ? (
          <Notice tone={status === 'failed' ? 'danger' : 'warning'}>
            Repository map {STATUS_LABEL[status].toLowerCase()} — {reason}
          </Notice>
        ) : null}
        {map?.snapshot ? (
          <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
            <Row label="Snapshot" value={map.snapshot.snapshot_id} />
            <Row label="Snapshot kind" value={map.snapshot.kind} />
            <Row label="Git commit" value={map.snapshot.git_commit ?? 'not reported'} />
            <Row label="Source digest" value={map.snapshot.source_digest ?? 'not reported'} />
            <Row label="Extractor / schema" value={`${map.snapshot.extractor_version ?? '?'} / ${map.snapshot.schema_version ?? '?'}`} />
            <Row label="Nodes / edges" value={`${map.snapshot.node_count ?? '?'} / ${map.snapshot.edge_count ?? '?'}`} />
            <Row label="Created" value={map.snapshot.created_at ?? 'not reported'} />
          </dl>
        ) : (
          !primary.isPending && !primary.error ? (
            <p className="mc-caption mt-2">No snapshot identity is bound to this attempt.</p>
          ) : null
        )}
        {map?.truncated ? (
          <p className="mc-caption mt-2">Results are truncated; refine the search to see more. Omitted nodes have no relationships here.</p>
        ) : null}
        {changedOnly && comparison.isPending ? (
          <p className="mc-caption mt-2">Comparing with the other recorded view…</p>
        ) : null}
        {changedOnly && !canCompare && !comparison.isPending ? (
          <Notice tone="warning">
            Changed-file comparison is unavailable —{' '}
            {comparison.error ? failureLabel(comparison.error) : reasonText(comparison.data?.reason ?? null)}{' '}
            Showing all recorded results.
          </Notice>
        ) : null}
      </div>

      <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2">
        {mode === 'list' ? (
        <div ref={resultsPane} className={node ? 'hidden min-w-0 md:block' : 'min-w-0'}>
          <div className="mc-label mb-1">Results</div>
          {visibleResults.length ? (
            <ul className="divide-y divide-line" aria-label="Repository map results" data-testid="repo-map-results">
              {visibleResults.map((item) => (
                <li key={item.id} className="py-2">
                  <button
                    type="button"
                    data-result-id={item.id}
                    className={`flex w-full flex-col gap-1 text-left text-xs${node === item.id ? ' mc-notice-info rounded-control px-2 py-1' : ''}`}
                    aria-pressed={node === item.id}
                    onClick={() => onNodeChange(item.id)}
                  >
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="text-text-1">{item.label}</span>
                      <Badge tone="muted">{item.kind}</Badge>
                    </span>
                    <span className="mc-value text-[11px] text-text-3">{sourceReference(item.path, item.line)}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mc-caption" data-testid="repo-map-results">
              {status === 'ready' ? 'No symbols or files matched this search.' : 'No results are published for this attempt.'}
            </p>
          )}
        </div>
        ) : (
        <div ref={graphPane} className="min-w-0">
          <div className="mc-label mb-1">Graph</div>
          <ForgeRepositoryMapGraph
            results={results}
            edges={edges}
            selectedNode={selectedNodeId}
            view={view}
            attempt={attempt}
            onSelect={onNodeChange}
          />
          <p className="mc-caption mt-1">
            Select a node to expand its bounded neighborhood. The List view remains the keyboard and
            screen-reader path to every result.
          </p>
        </div>
        )}

        <div className={node ? 'min-w-0' : 'hidden min-w-0 md:block'} data-testid="repo-map-detail">
          <div className="flex items-center gap-2">
            <button type="button" className="mc-btn md:hidden" onClick={goBack}>
              <ChevronLeft size={13} /> Back to results
            </button>
            <div className="mc-label">Details</div>
          </div>
          <h4
            ref={detailHeading}
            tabIndex={-1}
            className="mc-card-title mt-2 break-words"
            data-testid="repo-map-detail-title"
          >
            {selectedNode ? selectedNode.label : 'Select a symbol or file'}
          </h4>
          {!selectedNode ? (
            <p className="mc-caption mt-2">
              {node
                ? 'The linked node is not part of this snapshot or attempt. Choose a result below, or clear the link from the address bar.'
                : 'Choose a result to see its source reference and relationships.'}
            </p>
          ) : (
            <div className="mt-2 space-y-3">
              <dl className="grid grid-cols-1 gap-2">
                <Row label="Kind" value={selectedNode.kind} />
                <Row label="Node" value={selectedNode.id} />
              </dl>
              <div>
                <div className="mc-label mb-1">Source reference</div>
                {selectedNode.source_link ? (
                  <>
                    <a href={selectedNode.source_link} className="mc-link break-all text-xs">Open source record</a>
                    <div className="mc-value mt-1 break-all text-[11px] text-text-3">
                      {sourceReference(selectedNode.path, selectedNode.line)}
                    </div>
                  </>
                ) : (
                  <div className="mc-value break-all text-[11px] text-text-2">
                    {sourceReference(selectedNode.path, selectedNode.line)}
                  </div>
                )}
              </div>
              <div>
                <div className="mc-label mb-1">Relationships</div>
                {outgoing.length || incoming.length ? (
                  <ul className="divide-y divide-line">
                    {outgoing.map((edge, index) => renderEdge(edge, 'outgoing', index))}
                    {incoming.map((edge, index) => renderEdge(edge, 'incoming', index))}
                  </ul>
                ) : (
                  <p className="mc-caption">No direct relationships were recorded for this node in the current view.</p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      <p className="mc-caption mt-3">
        Changed files are paths present in this view but not in the other recorded view for the same
        search. A graph omits what the extractor could not read; inspect the source and real tests before
        relying on a relationship.
      </p>
    </section>
  )
}
