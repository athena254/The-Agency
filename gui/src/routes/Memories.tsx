import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState, type FormEvent } from 'react'
import { Download, RefreshCw } from 'lucide-react'
import { pilotErrorMessage, useCsrf } from '../api/pilot'
import {
  BROWSE_QUERY,
  MEMORY_KINDS,
  exportMemory,
  fetchMemoryMarkdown,
  getMemoryRecord,
  memoryHealth,
  mutateMemory,
  proposeMemory,
  searchMemory,
  type ExportBundle,
  type MemoryItem,
  type MemoryKind,
  type MemoryRecord,
  type ProposalInput,
  type SearchResult,
  type SourceRef,
} from '../api/memory'
import { scopeKey, useScope } from '../components/Butler/queries'
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Notice,
  PageHeader as Header,
  Panel,
  Row,
  ToggleGroup,
  FieldError,
  fieldErrorProps,
  focusFirstInvalid,
  parseFieldErrors,
  type FieldErrors,
  type Tone,
} from '../components/ui'
import { formatAge, formatDateTime } from '../lib/format'
import { PilotError, useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Mission Control memory workspace. Every row comes from the authorized
  /api/pilot/memory service: the page never invents a record, a source or a
  Markdown state. Cache keys are built from the non-secret session/workspace
  scope — the bearer and CSRF token are read by the client at call time only.
*/

type Tab = 'search' | 'decisions' | 'documents' | 'checkpoints' | 'proposals'

interface TabDef {
  id: Tab
  label: string
  kind?: MemoryKind
}

const TABS: TabDef[] = [
  { id: 'search', label: 'Search' },
  { id: 'decisions', label: 'Decisions', kind: 'decision' },
  { id: 'documents', label: 'Documents', kind: 'document' },
  { id: 'checkpoints', label: 'Checkpoints', kind: 'checkpoint' },
  { id: 'proposals', label: 'Proposals' },
]

const EMPTY_PROPOSAL = {
  kind: 'decision' as MemoryKind,
  target_scope: 'private',
  title: '',
  body_md: '',
  refs: '',
}

const SOURCE_KINDS = new Set(['message', 'file', 'forge_job', 'evidence', 'thread', 'task', 'source'])

function newRequestId(prefix: string): string {
  const suffix =
    typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`
  return `${prefix}-${suffix}`
}

/** Prefer the server's safe reason over a raw JSON error body. */
function memoryReason(error: unknown): string {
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

function markdownLabel(status: string): string {
  switch (status) {
    case 'ready':
      return 'Markdown ready'
    case 'pending':
      return 'Markdown pending'
    case 'conflict':
      return 'Markdown conflict'
    case 'failed':
      return 'Markdown failed'
    default:
      return `Markdown ${status}`
  }
}

function markdownTone(status: string): Tone {
  switch (status) {
    case 'ready':
      return 'green'
    case 'pending':
      return 'amber'
    case 'conflict':
    case 'failed':
      return 'red'
    default:
      return 'muted'
  }
}

function sourceLabel(refs: SourceRef[]): string {
  if (refs.length === 0) return '—'
  const first = `${refs[0].kind}:${refs[0].id}`
  return refs.length > 1 ? `${first} +${refs.length - 1}` : first
}

function parseRefs(value: string): SourceRef[] | null {
  const parts = value
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
  if (parts.length === 0) return []
  const refs: SourceRef[] = []
  for (const part of parts) {
    const split = part.indexOf(':')
    if (split <= 0) return null
    const kind = part.slice(0, split).trim()
    const id = part.slice(split + 1).trim()
    if (!SOURCE_KINDS.has(kind) || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(id)) return null
    refs.push({ kind, id })
  }
  return refs
}

export function MemoriesPage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const client = useQueryClient()

  const [tab, setTab] = useState<Tab>('search')
  const [term, setTerm] = useState('')
  const [submitted, setSubmitted] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [showSources, setShowSources] = useState(false)
  const [forgetting, setForgetting] = useState(false)
  const [correction, setCorrection] = useState<{ title: string; body_md: string } | null>(null)
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [proposal, setProposal] = useState(EMPTY_PROPOSAL)
  const [proposalError, setProposalError] = useState<string | null>(null)
  const [proposalFieldErrors, setProposalFieldErrors] = useState<FieldErrors>({})
  const [bundle, setBundle] = useState<ExportBundle | null>(null)

  const active = TABS.find((entry) => entry.id === tab) ?? TABS[0]
  const hasQuery = tab !== 'search' || submitted.length > 0
  const enabled = Boolean(token && csrf && hasQuery)
  const signedInCsrf = csrf as string

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: ['mc', scope.session] })
  }

  const listing = useInfiniteQuery<SearchResult>({
    queryKey: scopeKey(scope, 'memory-search', `${active.id}:${submitted}:${active.kind ?? ''}`),
    queryFn: ({ signal, pageParam }) =>
      searchMemory(
        signedInCsrf,
        {
          query: tab === 'search' ? submitted : BROWSE_QUERY,
          kind: active.kind,
          limit: 100,
          cursor: typeof pageParam === 'string' && pageParam ? pageParam : undefined,
        },
        signal,
      ),
    initialPageParam: '',
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled,
    refetchOnWindowFocus: false,
  })

  const health = useQuery({
    queryKey: scopeKey(scope, 'memory-health'),
    queryFn: () => memoryHealth(signedInCsrf),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })

  const detail = useQuery<MemoryRecord>({
    queryKey: scopeKey(scope, 'memory-record', selectedId),
    queryFn: ({ signal }) => getMemoryRecord(signedInCsrf, selectedId as string, signal),
    enabled: Boolean(token && csrf && selectedId),
    refetchInterval: (query) =>
      query.state.data?.markdown_status === 'pending' ? 3_000 : false,
  })

  const items = useMemo(() => {
    const rows = (listing.data?.pages ?? []).flatMap((page) => page.items)
    return tab === 'proposals' ? rows.filter((row) => row.lifecycle === 'proposed') : rows
  }, [listing.data, tab])

  const propose = useMutation({
    mutationFn: (input: ProposalInput) => proposeMemory(signedInCsrf, input),
    onSuccess: (result) => {
      invalidate()
      setNotice(`Proposal saved: ${result.record_id}`)
      setProposal(EMPTY_PROPOSAL)
      setProposalError(null)
      setProposalFieldErrors({})
    },
    onError: (error) => {
      setProposalError(memoryReason(error))
      const parsed = parseFieldErrors(error)
      const aliases: Record<string, string> = {
        title: 'title',
        body_md: 'body_md',
        kind: 'kind',
        target_scope: 'target_scope',
        source_refs: 'refs',
        refs: 'refs',
      }
      const mapped: FieldErrors = {}
      for (const [field, message] of Object.entries(parsed)) mapped[aliases[field] ?? field] = message
      if (Object.keys(mapped).length) {
        setProposalFieldErrors(mapped)
        window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('memory-proposal-form')))
      }
    },
  })

  interface CorrectionInput {
    recordId: string
    expected_revision: number
    title: string
    body_md: string
  }

  const revise = useMutation({
    mutationFn: ({ recordId, expected_revision, title, body_md }: CorrectionInput) =>
      mutateMemory(signedInCsrf, recordId, 'revise', {
        request_id: newRequestId('revise'),
        expected_revision,
        title,
        body_md,
      }),
    onSuccess: () => {
      invalidate()
      setCorrection(null)
      setNotice('Correction saved as a new revision.')
    },
  })

  interface WithdrawInput {
    recordId: string
    expected_revision: number
  }

  const withdraw = useMutation({
    mutationFn: ({ recordId, expected_revision }: WithdrawInput) =>
      mutateMemory(signedInCsrf, recordId, 'withdraw', {
        request_id: newRequestId('withdraw'),
        expected_revision,
      }),
    onSuccess: () => {
      invalidate()
      setSelectedId(null)
      setForgetting(false)
      setNotice('Record withdrawn and removed from recall, counts and exports.')
    },
  })

  const exportPreview = useMutation({
    mutationFn: () => exportMemory(signedInCsrf),
    onSuccess: (result) => setBundle(result),
  })

  function openRecord(recordId: string) {
    setSelectedId(recordId)
    setShowSources(false)
    setForgetting(false)
    setCorrection(null)
    setDownloadError(null)
  }

  async function download(record: MemoryRecord) {
    setDownloadError(null)
    try {
      const result = await fetchMemoryMarkdown(signedInCsrf, record.record_id)
      if (!result.markdown) {
        setDownloadError(
          `Markdown ${result.markdown_status}: the server has no published file for this revision${
            result.projection_lag ? ' (projection pending)' : ''
          }.`,
        )
        return
      }
      const url = URL.createObjectURL(new Blob([result.markdown], { type: 'text/markdown' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `${record.record_id}.md`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch (error) {
      setDownloadError(memoryReason(error))
    }
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSubmitted(term.trim())
  }

  const clearProposalField = (key: string) =>
    setProposalFieldErrors((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })

  function submitProposal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const local: FieldErrors = {}
    if (!proposal.title.trim()) local.title = 'A title is required.'
    if (!proposal.body_md.trim()) local.body_md = 'A body is required.'
    const refs = parseRefs(proposal.refs)
    if (refs === null) local.refs = 'Source refs must be kind:id, separated by commas.'
    if (Object.keys(local).length) {
      setProposalFieldErrors(local)
      setProposalError(Object.values(local)[0])
      window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('memory-proposal-form')))
      return
    }
    setProposalFieldErrors({})
    propose.mutate({
      request_id: newRequestId('propose'),
      kind: proposal.kind,
      title: proposal.title.trim(),
      body_md: proposal.body_md,
      source_refs: refs!,
      target_scope: proposal.target_scope,
    })
  }

  function pinAsDecision(record: MemoryRecord) {
    setProposal({
      kind: 'decision',
      target_scope: proposal.target_scope,
      title: record.title,
      body_md: record.body_md,
      refs: `source:${record.record_id}`,
    })
    setProposalError(null)
    setProposalFieldErrors({})
    document.getElementById('memory-proposal-title')?.focus()
  }

  const record = detail.data
  const canRevise = Boolean(record?.available_actions.includes('revise'))
  const canWithdraw = Boolean(record?.available_actions.includes('withdraw'))
  const syncError = revise.error ?? withdraw.error
  const correctionFieldErrors: FieldErrors = revise.error ? parseFieldErrors(revise.error) : {}
  const countLabel = listing.data
    ? `${items.length}${listing.hasNextPage ? '+' : ''} ${items.length === 1 ? 'record' : 'records'}`
    : '—'

  return (
    <div className="space-y-4">
      <Header
        title="Memory"
        detail="Workspace-scoped recall, proposals and real Markdown files. Records appear only when the authorized service returns them."
      />

      <PilotGate>
        {health.data ? (
          <div className="mc-caption flex flex-wrap gap-x-5 gap-y-1">
            <span>
              Store: <span className="mc-value">{health.data.db ? 'ready' : 'unavailable'}</span>
            </span>
            <span>
              Search index: <span className="mc-value">{health.data.fts ? 'ready' : 'unavailable'}</span>
            </span>
            <span>
              Markdown conflicts: <span className="mc-value">{health.data.conflicts}</span>
            </span>
          </div>
        ) : health.error ? (
          <Notice tone="warning">Memory store unavailable: {memoryReason(health.error)}</Notice>
        ) : null}

        <Panel variant="section" aria-label="Memory filters">
          {/* Categories only switch the record dataset (the results region
              is not a tabpanel), so this is a pressed toggle group. */}
          <ToggleGroup
            ariaLabel="Memory filters"
            items={TABS.map((entry) => ({ key: entry.id, label: entry.label }))}
            value={tab}
            onChange={(id) => {
              setTab(id)
              setNotice(null)
            }}
          />
          <form onSubmit={submitSearch} className="mt-4 flex flex-wrap items-center gap-2">
            <label htmlFor="memory-query" className="sr-only">
              Search memory
            </label>
            <input
              id="memory-query"
              data-testid="memory-search"
              className="mc-input flex-1"
              placeholder={
                tab === 'search' ? 'Search by exact ID (BRIDGE-314) or keyword' : 'Select Search to run a query'
              }
              value={term}
              disabled={tab !== 'search'}
              onChange={(event) => setTerm(event.target.value)}
              autoComplete="off"
              spellCheck={false}
            />
            <button
              type="submit"
              className="mc-btn mc-btn-primary flex-none"
              disabled={tab !== 'search' || !term.trim() || listing.isFetching}
            >
              Search
            </button>
          </form>
          {tab !== 'search' ? (
            <p className="mc-caption mt-2">
              {tab === 'proposals'
                ? 'Proposed records from the current authorized page of a broad lexical sweep. Use Search for exact IDs.'
                : `${active.label} from the current authorized page of a broad lexical sweep. Use Search for exact IDs.`}
            </p>
          ) : null}
        </Panel>

        {notice ? <Notice tone="success">{notice}</Notice> : null}
        {syncError ? (
          <ErrorBlock title="Memory change failed" detail={memoryReason(syncError)} />
        ) : null}

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(19rem,22rem)]">
          <section id="memory-results" className="mc-panel overflow-hidden" aria-label="Memory records">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3">
              <div className="flex items-center gap-3">
                <span className="mc-meta">Records</span>
                <span className="mc-value text-xs text-text-3" data-testid="memory-count">
                  {countLabel}
                </span>
              </div>
              <button
                type="button"
                className="mc-icon-btn"
                onClick={() => void listing.refetch()}
                disabled={!enabled || listing.isFetching}
                aria-label="Refresh memory records"
              >
                <RefreshCw size={14} className={listing.isFetching ? 'animate-spin' : ''} aria-hidden="true" />
              </button>
            </div>

            {!hasQuery ? (
              <EmptyState
                title="Enter a query"
                detail="Search an exact identifier such as BRIDGE-314, or choose a category filter."
              />
            ) : listing.isPending ? (
              <LoadingBlock label="Loading memory records…" />
            ) : listing.error ? (
              <ErrorBlock
                title="Memory search unavailable"
                detail={memoryReason(listing.error)}
                onRetry={() => void listing.refetch()}
              />
            ) : (
              <>
                {listing.data?.pages[0]?.retrieval_status === 'degraded' ? (
                  <div className="p-3">
                    <Notice tone="warning">
                      Search index degraded; these are best-effort results from the authorized store.
                    </Notice>
                  </div>
                ) : null}
                {items.length === 0 ? (
                  <EmptyState
                    title="No matching records"
                    detail="Nothing in your authorized scope matched. Try an exact ID or change the filter."
                  />
                ) : (
                  <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Scrollable memory records">
                    <table data-testid="memory-table" className="w-full text-left">
                      <caption className="sr-only">Memory records in the current scope</caption>
                      <thead>
                        <tr className="border-b border-line">
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Type</th>
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Record</th>
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Source</th>
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Scope</th>
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Updated</th>
                          <th scope="col" className="mc-meta px-3 py-2 font-normal">Markdown</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line">
                        {items.map((item: MemoryItem) => (
                          <tr key={item.record_id} className="hover:bg-ink-1">
                            <td className="px-3 py-1.5">
                              <Badge tone="muted">{item.kind}</Badge>
                            </td>
                            <td className="max-w-72 px-3 py-1.5">
                              <button
                                type="button"
                                aria-pressed={selectedId === item.record_id}
                                className={`w-full rounded-control px-1 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-signal)] ${
                                  selectedId === item.record_id ? 'bg-signal-dim' : ''
                                }`}
                                onClick={() => openRecord(item.record_id)}
                              >
                                <span className="block truncate mc-text-base text-text-1">{item.title}</span>
                                <span className="block truncate mc-text-xs text-text-3">{item.snippet}</span>
                              </button>
                            </td>
                            <td className="px-3 py-1.5">
                              <span
                                className="mc-value block max-w-40 truncate mc-text-xs text-text-2"
                                title={item.source_refs.map((ref) => `${ref.kind}:${ref.id}`).join(', ')}
                              >
                                {sourceLabel(item.source_refs)}
                              </span>
                            </td>
                            <td className="px-3 py-1.5">
                              <span className="mc-value mc-text-xs text-text-2">{item.scope_label}</span>
                            </td>
                            <td className="px-3 py-1.5">
                              <span
                                className="mc-value mc-text-xs text-text-3"
                                title={formatDateTime(item.updated_at, true)}
                              >
                                {formatAge(item.updated_at)}
                              </span>
                            </td>
                            <td className="px-3 py-1.5">
                              <Badge tone={markdownTone(item.markdown_status)}>
                                {markdownLabel(item.markdown_status)}
                              </Badge>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-5 py-2">
                  <p className="mc-caption">
                    Loaded window — up to 100 records per page.
                    {listing.hasNextPage ? ' More records exist in this scope.' : ''}
                  </p>
                  {listing.hasNextPage ? (
                    <button
                      type="button"
                      className="mc-btn min-h-11"
                      disabled={listing.isFetchingNextPage}
                      aria-busy={listing.isFetchingNextPage}
                      onClick={() => void listing.fetchNextPage()}
                    >
                      {listing.isFetchingNextPage ? 'Loading…' : 'Load more records'}
                    </button>
                  ) : null}
                </div>
              </>
            )}
          </section>

          <Panel data-testid="memory-detail" variant="section" aria-label="Record detail">
            <h3 className="mc-card-title">Record detail</h3>
            {!selectedId ? (
              <div className="mt-3">
                <EmptyState title="No record selected" detail="Choose a row to see its source, revision and Markdown state." />
              </div>
            ) : detail.isPending ? (
              <div className="mt-3">
                <LoadingBlock label="Loading record…" />
              </div>
            ) : detail.error ? (
              <div className="mt-3">
                <ErrorBlock title="Record unavailable" detail={memoryReason(detail.error)} onRetry={() => void detail.refetch()} />
              </div>
            ) : !record ? (
              <div className="mt-3">
                <EmptyState title="Record unavailable" detail="The service did not return this record." />
              </div>
            ) : (
              <div className="mt-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <p className="text-sm text-text-1">{record.title}</p>
                  <Badge tone={markdownTone(record.markdown_status)}>{markdownLabel(record.markdown_status)}</Badge>
                </div>
                <dl className="mt-3 space-y-2">
                  <Row label="Record" value={<span className="break-all">{record.record_id}</span>} />
                  <Row label="Revision" value={String(record.revision)} />
                  <Row label="Type" value={record.kind} />
                  <Row label="Lifecycle" value={record.lifecycle} />
                  <Row label="Scope" value={record.scope_label} />
                  <Row label="Updated" value={formatDateTime(record.updated_at, true)} />
                  <Row label="Freshness" value={record.freshness} />
                </dl>
                <div className="mt-3">
                  <div className="mc-meta mb-1">Body</div>
                  <div className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-control border border-line bg-ink-0 p-3 text-xs text-text-2">
                    {record.body_md}
                  </div>
                </div>

                {showSources ? (
                  <div className="mt-3">
                    <div className="mc-meta mb-1">Sources (rechecked at read time)</div>
                    {record.source_refs.length === 0 ? (
                      <p className="mc-caption">No source references were recorded.</p>
                    ) : (
                      <ul className="space-y-1">
                        {record.source_refs.map((ref) => (
                          <li key={`${ref.kind}:${ref.id}`} className="mc-value mc-text-xs text-text-2">
                            {ref.kind}: {ref.id}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : null}

                {correction ? (
                  <div className="mt-4 space-y-2 rounded-control border border-line p-3">
                    <label className="block" htmlFor="correction-title">
                      <span className="mc-label mb-1 block">Corrected title</span>
                      <input
                        id="correction-title"
                        className="mc-input"
                        value={correction.title}
                        {...fieldErrorProps('correction-title-error', correctionFieldErrors.title)}
                        onChange={(event) => setCorrection({ ...correction, title: event.target.value })}
                      />
                      <FieldError id="correction-title-error" message={correctionFieldErrors.title} />
                    </label>
                    <label className="block" htmlFor="correction-body">
                      <span className="mc-label mb-1 block">Corrected body</span>
                      <textarea
                        id="correction-body"
                        className="mc-textarea"
                        value={correction.body_md}
                        {...fieldErrorProps('correction-body-error', correctionFieldErrors.body_md)}
                        onChange={(event) => setCorrection({ ...correction, body_md: event.target.value })}
                      />
                      <FieldError id="correction-body-error" message={correctionFieldErrors.body_md} />
                    </label>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="mc-btn"
                        disabled={revise.isPending || !correction.title.trim() || !correction.body_md.trim()}
                        onClick={() =>
                          revise.mutate({
                            recordId: record.record_id,
                            expected_revision: record.revision,
                            title: correction.title.trim(),
                            body_md: correction.body_md,
                          })
                        }
                      >
                        Save correction
                      </button>
                      <button type="button" className="mc-btn" onClick={() => setCorrection(null)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : null}

                {forgetting ? (
                  <div className="mt-4 rounded-control border border-red/30 bg-red/10 p-3">
                    <p className="text-xs text-text-1">Withdraw this record from recall, counts and exports?</p>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="mc-btn mc-btn-danger"
                        disabled={withdraw.isPending}
                        onClick={() =>
                          withdraw.mutate({ recordId: record.record_id, expected_revision: record.revision })
                        }
                      >
                        {withdraw.isPending ? 'Withdrawing…' : 'Confirm forget'}
                      </button>
                      <button type="button" className="mc-btn" onClick={() => setForgetting(false)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : null}

                <div className="mt-4 flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="mc-btn"
                    aria-expanded={showSources}
                    onClick={() => setShowSources((value) => !value)}
                  >
                    Source ({record.source_refs.length})
                  </button>
                  {canRevise ? (
                    <button
                      type="button"
                      className="mc-btn"
                      onClick={() => setCorrection({ title: record.title, body_md: record.body_md })}
                    >
                      Correct
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="mc-btn"
                    onClick={() => pinAsDecision(record)}
                    aria-label="Pin this record as a decision proposal"
                  >
                    Pin as decision
                  </button>
                  {canWithdraw ? (
                    <button type="button" className="mc-btn" onClick={() => setForgetting(true)}>
                      Forget
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="mc-btn mc-btn-primary"
                    onClick={() => void download(record)}
                  >
                    <Download size={13} aria-hidden="true" /> Download
                  </button>
                </div>

                {downloadError ? <div className="mt-3"><Notice tone="warning">{downloadError}</Notice></div> : null}
              </div>
            )}
          </Panel>
        </div>

        <Panel data-testid="memory-proposal" variant="section" aria-label="New memory proposal">
          <h3 className="mc-card-title">New proposal</h3>
          <p className="mc-caption mt-1">
            Proposals are saved as unapproved records. Publishing needs a separate authorized review.
          </p>
          <form id="memory-proposal-form" onSubmit={submitProposal} className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="block" htmlFor="memory-proposal-kind">
              <span className="mc-label mb-1 block">Kind</span>
              <select
                id="memory-proposal-kind"
                className="mc-select"
                value={proposal.kind}
                {...fieldErrorProps('memory-proposal-kind-error', proposalFieldErrors.kind)}
                onChange={(event) => { setProposal({ ...proposal, kind: event.target.value as MemoryKind }); clearProposalField('kind') }}
              >
                {MEMORY_KINDS.map((kind) => (
                  <option key={kind} value={kind}>
                    {kind}
                  </option>
                ))}
              </select>
              <FieldError id="memory-proposal-kind-error" message={proposalFieldErrors.kind} />
            </label>
            <label className="block" htmlFor="memory-proposal-scope">
              <span className="mc-label mb-1 block">Target scope</span>
              <select
                id="memory-proposal-scope"
                className="mc-select"
                value={proposal.target_scope}
                {...fieldErrorProps('memory-proposal-scope-error', proposalFieldErrors.target_scope)}
                onChange={(event) => { setProposal({ ...proposal, target_scope: event.target.value }); clearProposalField('target_scope') }}
              >
                <option value="private">private</option>
                <option value="workspace">workspace</option>
              </select>
              <FieldError id="memory-proposal-scope-error" message={proposalFieldErrors.target_scope} />
            </label>
            <label className="block sm:col-span-2" htmlFor="memory-proposal-title">
              <span className="mc-label mb-1 block">Title</span>
              <input
                id="memory-proposal-title"
                className="mc-input"
                value={proposal.title}
                {...fieldErrorProps('memory-proposal-title-error', proposalFieldErrors.title)}
                onChange={(event) => { setProposal({ ...proposal, title: event.target.value }); clearProposalField('title') }}
              />
              <FieldError id="memory-proposal-title-error" message={proposalFieldErrors.title} />
            </label>
            <label className="block sm:col-span-2" htmlFor="memory-proposal-body">
              <span className="mc-label mb-1 block">Body (Markdown)</span>
              <textarea
                id="memory-proposal-body"
                className="mc-textarea"
                value={proposal.body_md}
                {...fieldErrorProps('memory-proposal-body-error', proposalFieldErrors.body_md)}
                onChange={(event) => { setProposal({ ...proposal, body_md: event.target.value }); clearProposalField('body_md') }}
              />
              <FieldError id="memory-proposal-body-error" message={proposalFieldErrors.body_md} />
            </label>
            <label className="block sm:col-span-2" htmlFor="memory-proposal-refs">
              <span className="mc-label mb-1 block">Source refs — kind:id, comma separated</span>
              <input
                id="memory-proposal-refs"
                className="mc-input"
                placeholder="task:BRIDGE-314"
                value={proposal.refs}
                {...fieldErrorProps('memory-proposal-refs-error', proposalFieldErrors.refs)}
                onChange={(event) => { setProposal({ ...proposal, refs: event.target.value }); clearProposalField('refs') }}
              />
              <FieldError id="memory-proposal-refs-error" message={proposalFieldErrors.refs} />
            </label>
            <div className="flex flex-wrap items-center justify-end gap-2 sm:col-span-2">
              {propose.error ? (
                <span className="text-xs text-red" role="alert">
                  {memoryReason(propose.error)}
                </span>
              ) : null}
              {proposalError ? (
                <span className="text-xs text-red" role="alert">
                  {proposalError}
                </span>
              ) : null}
              <button type="submit" className="mc-btn mc-btn-primary" disabled={propose.isPending}>
                {propose.isPending ? 'Saving…' : 'Propose'}
              </button>
            </div>
          </form>
        </Panel>

        <Panel variant="section" aria-label="Export preview">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="mc-card-title">Export preview</h3>
              <p className="mc-caption mt-1">
                A scoped manifest of real Markdown files. Withdrawn records are excluded by the server.
              </p>
            </div>
            <button
              type="button"
              className="mc-btn mc-btn-primary"
              disabled={exportPreview.isPending}
              onClick={() => exportPreview.mutate()}
            >
              {exportPreview.isPending ? 'Preparing…' : 'Preview export'}
            </button>
          </div>
          {exportPreview.error ? (
            <div className="mt-3">
              <ErrorBlock title="Export unavailable" detail={memoryReason(exportPreview.error)} />
            </div>
          ) : null}
          {bundle ? (
            <div className="mt-3">
              <p className="mc-caption" aria-live="polite">
                {bundle.manifest.count} {bundle.manifest.count === 1 ? 'item' : 'items'} ·{' '}
                {Object.keys(bundle.files).length} Markdown files
              </p>
              {bundle.manifest.items.length === 0 ? (
                <p className="mc-caption mt-2">No records are authorized for export in this scope.</p>
              ) : (
                <ul className="mt-2 space-y-1">
                  {bundle.manifest.items.map((item) => (
                    <li key={item.id} className="mc-value mc-text-xs text-text-2">
                      {item.kind} · rev {item.revision} · {item.title} · {item.id}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ) : null}
        </Panel>
      </PilotGate>
    </div>
  )
}
