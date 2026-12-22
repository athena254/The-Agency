import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLayoutEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'
import { Download, RefreshCw, X } from 'lucide-react'
import { useCsrf } from '../api/pilot'
import {
  BROWSE_QUERY,
  MEMORY_KINDS,
  exportMemory,
  fetchMemoryMarkdown,
  getMemoryRecord,
  memoryHealth,
  memoryReason,
  mutateMemory,
  newRequestId,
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
import { MemoryImport } from '../components/workspace/MemoryImport'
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
import { selectionForLocation } from '../lib/surfaces'
import { PilotError, useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Mission Control memory workspace. Every row comes from the authorized
  /api/pilot/memory service: the page never invents a record, a source or a
  Markdown state. Cache keys are built from the non-secret session/workspace
  scope — the bearer and CSRF token are read by the client at call time only.
*/

/*
  There is no Proposals tab: the service indexes only active records for
  lexical search, so a tab that filtered the sweep for proposed records could
  never return one. Proposals are opened by exact ID or from the saved notice.
*/
type Tab = 'search' | 'decisions' | 'documents' | 'checkpoints'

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
]

const EMPTY_PROPOSAL = {
  kind: 'decision' as MemoryKind,
  target_scope: 'private',
  title: '',
  body_md: '',
  refs: '',
}

/*
  One page of search results. The service merges at most 60 candidates per
  lane (MAX_CANDIDATES), so a 50-row page is guaranteed to leave a next page
  whenever more candidates exist; a 100-row request could never page.
*/
const MEMORY_PAGE_SIZE = 50

const SOURCE_KINDS = new Set(['message', 'file', 'forge_job', 'evidence', 'thread', 'task', 'source'])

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

/** A proposal is not accepted knowledge; say so wherever a record is named. */
function lifecycleTone(lifecycle: string): Tone {
  switch (lifecycle) {
    case 'proposed':
      return 'amber'
    case 'active':
      return 'green'
    case 'withdrawn':
      return 'red'
    default:
      return 'muted'
  }
}

function isDenied(error: unknown): boolean {
  return error instanceof PilotError && (error.status === 401 || error.status === 403)
}

/** Denials name only the session and the link; never whether a record exists. */
function denialDetail(error: unknown): string {
  return `${memoryReason(error)}. This token or workspace does not authorize the request; no record was shown.`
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
  const location = useLocation()
  const [params, setParams] = useSearchParams()

  const [tab, setTab] = useState<Tab>('search')
  const [term, setTerm] = useState('')
  const [submitted, setSubmitted] = useState('')
  const [showSources, setShowSources] = useState(false)
  const [forgetting, setForgetting] = useState(false)
  const [correction, setCorrection] = useState<{ title: string; body_md: string } | null>(null)
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [noticeRecordId, setNoticeRecordId] = useState<string | null>(null)
  const [proposal, setProposal] = useState(EMPTY_PROPOSAL)
  const [proposalError, setProposalError] = useState<string | null>(null)
  const [proposalFieldErrors, setProposalFieldErrors] = useState<FieldErrors>({})
  const [bundle, setBundle] = useState<ExportBundle | null>(null)

  // Record selection is URL intent, resolved by the same rule set as the
  // shared inspector: a parameter this surface does not own, or an invalid ID,
  // is explained there and never fetched here.
  const resolution = selectionForLocation(location.pathname, location.search, {
    ownerToken: Boolean(token),
  })
  const selectedId =
    resolution.selection?.kind === 'memory-record' ? resolution.selection.id : null
  const requestedRecord = params.get('record')

  /*
    A new owner session or workspace is a new private scope. Drop the prior
    selection, previews, drafts and notices before the browser paints it, so
    nothing from the old scope is ever restored over the new one.
  */
  const scopeStamp = `${scope.session}|${scope.workspace}`
  const previousScope = useRef(scopeStamp)
  useLayoutEffect(() => {
    if (previousScope.current === scopeStamp) return
    previousScope.current = scopeStamp
    setParams(
      (previous) => {
        if (!previous.has('record')) return previous
        const next = new URLSearchParams(previous)
        next.delete('record')
        return next
      },
      { replace: true },
    )
    setTab('search')
    setTerm('')
    setSubmitted('')
    setShowSources(false)
    setForgetting(false)
    setCorrection(null)
    setDownloadError(null)
    setNotice(null)
    setNoticeRecordId(null)
    setProposal(EMPTY_PROPOSAL)
    setProposalError(null)
    setProposalFieldErrors({})
    setBundle(null)
  }, [scopeStamp, setParams])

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
          limit: MEMORY_PAGE_SIZE,
          cursor: typeof pageParam === 'string' && pageParam ? pageParam : undefined,
        },
        signal,
        scope.workspaceId,
      ),
    initialPageParam: '',
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled,
    refetchOnWindowFocus: false,
  })

  const health = useQuery({
    queryKey: scopeKey(scope, 'memory-health'),
    queryFn: () => memoryHealth(signedInCsrf, scope.workspaceId),
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })

  const detail = useQuery<MemoryRecord>({
    queryKey: scopeKey(scope, 'memory-record', selectedId),
    queryFn: ({ signal }) =>
      getMemoryRecord(signedInCsrf, selectedId as string, signal, scope.workspaceId),
    enabled: Boolean(token && csrf && selectedId),
    refetchInterval: (query) =>
      query.state.data?.markdown_status === 'pending' ? 3_000 : false,
  })

  /*
    Offset cursors can overlap when records are added between page reads; a
    record ID renders once, in the server's page order, so a duplicate page
    never becomes a duplicate row or an inflated window count.
  */
  const items = useMemo(() => {
    const seen = new Set<string>()
    const merged: MemoryItem[] = []
    for (const page of listing.data?.pages ?? []) {
      for (const item of page.items) {
        if (seen.has(item.record_id)) continue
        seen.add(item.record_id)
        merged.push(item)
      }
    }
    return merged
  }, [listing.data])

  const propose = useMutation({
    mutationFn: (input: ProposalInput) => proposeMemory(signedInCsrf, input, scope.workspaceId),
    onSuccess: (result) => {
      invalidate()
      setNotice(`Proposal saved: ${result.record_id}`)
      // A proposal is not in the lexical index, so the notice is its way back.
      setNoticeRecordId(result.record_id)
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
      mutateMemory(
        signedInCsrf,
        recordId,
        'revise',
        {
          request_id: newRequestId('revise'),
          expected_revision,
          title,
          body_md,
        },
        scope.workspaceId,
      ),
    onSuccess: () => {
      invalidate()
      setCorrection(null)
      setNotice('Correction saved as a new revision.')
    },
    onError: (_error, variables) => {
      // A conflict means this page held a stale revision: refresh the record
      // so the next attempt sends the server's revision, and keep the edits.
      void client.invalidateQueries({
        queryKey: scopeKey(scope, 'memory-record', variables.recordId),
      })
    },
  })

  interface WithdrawInput {
    recordId: string
    expected_revision: number
  }

  const withdraw = useMutation({
    mutationFn: ({ recordId, expected_revision }: WithdrawInput) =>
      mutateMemory(
        signedInCsrf,
        recordId,
        'withdraw',
        {
          request_id: newRequestId('withdraw'),
          expected_revision,
        },
        scope.workspaceId,
      ),
    onSuccess: () => {
      invalidate()
      setRecordParam(null)
      setForgetting(false)
      setNotice('Record withdrawn and removed from recall, counts and exports.')
    },
    onError: (_error, variables) => {
      void client.invalidateQueries({
        queryKey: scopeKey(scope, 'memory-record', variables.recordId),
      })
    },
  })

  const exportPreview = useMutation({
    mutationFn: () => exportMemory(signedInCsrf, undefined, scope.workspaceId),
    onSuccess: (result) => setBundle(result),
  })

  function setRecordParam(recordId: string | null) {
    setParams((previous) => {
      const next = new URLSearchParams(previous)
      if (recordId) next.set('record', recordId)
      else next.delete('record')
      return next
    })
  }

  function openRecord(recordId: string) {
    setRecordParam(recordId)
    setShowSources(false)
    setForgetting(false)
    setCorrection(null)
    setDownloadError(null)
  }

  async function download(record: MemoryRecord) {
    setDownloadError(null)
    try {
      const result = await fetchMemoryMarkdown(signedInCsrf, record.record_id, scope.workspaceId)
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
    if (!csrf) {
      setProposalError('Waiting for the secure session. Try again when ready.')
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
  // The service only accepts revise/withdraw on an active record; a proposal
  // is decided by an authorized review, never edited away from this page.
  const canRevise = record?.lifecycle === 'active' && record.available_actions.includes('revise')
  const canWithdraw = record?.lifecycle === 'active' && record.available_actions.includes('withdraw')
  const syncError = revise.error ?? withdraw.error
  const correctionFieldErrors: FieldErrors = revise.error ? parseFieldErrors(revise.error) : {}
  const degraded = Boolean(
    listing.data?.pages.some((page) => page.retrieval_status === 'degraded'),
  )
  /*
    The header count is a window, never a total: a '+' means the server
    returned a next cursor. An unavailable, denied or degraded result says so
    instead of a zero that would read as "nothing exists".
  */
  const countLabel = !hasQuery
    ? 'not queried'
    : listing.error
      ? 'unavailable'
      : listing.isPending
        ? 'loading'
        : !listing.data
          ? 'not queried'
          : degraded
            ? items.length === 0
              ? 'index degraded'
              : `${items.length}${listing.hasNextPage ? '+' : ''} best-effort`
            : items.length === 0
              ? 'no matches'
              : `${items.length}${listing.hasNextPage ? '+' : ''} ${items.length === 1 ? 'record' : 'records'}`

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
              disabled={!csrf || tab !== 'search' || !term.trim() || listing.isFetching}
            >
              Search
            </button>
          </form>
          {tab !== 'search' ? (
            <p className="mc-caption mt-2">
              {active.label} from the current authorized page of a broad lexical sweep. Use
              Search for exact IDs.
            </p>
          ) : null}
        </Panel>

        {notice ? (
          <Notice tone="success">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>{notice}</span>
              {noticeRecordId ? (
                <button
                  type="button"
                  className="mc-btn"
                  onClick={() => openRecord(noticeRecordId)}
                >
                  Open record
                </button>
              ) : null}
            </div>
          </Notice>
        ) : null}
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
            ) : listing.error && !listing.data ? (
              <ErrorBlock
                title={isDenied(listing.error) ? 'Memory search denied' : 'Memory search unavailable'}
                detail={
                  isDenied(listing.error) ? denialDetail(listing.error) : memoryReason(listing.error)
                }
                onRetry={() => void listing.refetch()}
              />
            ) : (
              <>
                {listing.error ? (
                  <div className="p-3">
                    <Notice tone="warning">
                      The next page failed: {memoryReason(listing.error)}. The loaded window is
                      unchanged.
                    </Notice>
                  </div>
                ) : null}
                {degraded ? (
                  <div className="p-3">
                    <Notice tone="warning">
                      Search index degraded; these are best-effort results from the authorized
                      store, so an empty result does not prove nothing matches.
                    </Notice>
                  </div>
                ) : null}
                {items.length === 0 ? (
                  degraded ? (
                    <EmptyState
                      title="Results unavailable"
                      detail="The search index is degraded, so no match cannot be claimed. Retry, or search an exact record ID."
                    />
                  ) : (
                    <EmptyState
                      title="No matching records"
                      detail="Nothing in your authorized scope matched. Try an exact ID or change the filter."
                    />
                  )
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
                              <div className="flex flex-wrap items-center gap-1">
                                <Badge tone="muted">{item.kind}</Badge>
                                {item.lifecycle !== 'active' ? (
                                  <Badge tone={lifecycleTone(item.lifecycle)}>{item.lifecycle}</Badge>
                                ) : null}
                              </div>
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
                <div
                  data-testid="memory-paging"
                  className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-5 py-2"
                >
                  <p className="mc-caption">
                    Loaded window — up to {MEMORY_PAGE_SIZE} records per page.
                    {listing.hasNextPage
                      ? ' More records exist in this scope.'
                      : ' No next page was reported.'}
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
                {requestedRecord ? (
                  <EmptyState
                    title="Record not opened"
                    detail="The requested record link cannot open here. The inspector explains why; nothing was fetched."
                  />
                ) : (
                  <EmptyState
                    title="No record selected"
                    detail="Choose a row to see its source, revision and Markdown state."
                  />
                )}
              </div>
            ) : detail.isPending ? (
              <div className="mt-3">
                <LoadingBlock label="Loading record…" />
              </div>
            ) : detail.error ? (
              <div className="mt-3">
                <ErrorBlock
                  title={isDenied(detail.error) ? 'Record access denied' : 'Record unavailable'}
                  detail={
                    isDenied(detail.error)
                      ? denialDetail(detail.error)
                      : `${memoryReason(detail.error)}. The record may not exist, may belong to another workspace, or may have been withdrawn.`
                  }
                  onRetry={() => void detail.refetch()}
                />
              </div>
            ) : !record ? (
              <div className="mt-3">
                <EmptyState title="Record unavailable" detail="The service did not return this record." />
              </div>
            ) : (
              <div className="mt-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <p className="text-sm text-text-1">{record.title}</p>
                  <div className="flex flex-none items-center gap-1">
                    <Badge tone={markdownTone(record.markdown_status)}>{markdownLabel(record.markdown_status)}</Badge>
                    <button
                      type="button"
                      className="mc-icon-btn"
                      aria-label="Close record details"
                      onClick={() => setRecordParam(null)}
                    >
                      <X size={14} aria-hidden="true" />
                    </button>
                  </div>
                </div>
                {record.lifecycle === 'proposed' ? (
                  <div className="mt-3">
                    <Notice tone="warning">
                      Proposed record — not accepted knowledge. It appears in recall as a proposal
                      only until an authorized review approves it.
                    </Notice>
                  </div>
                ) : null}
                <dl className="mt-3 space-y-2">
                  <Row label="Record" value={<span className="break-all">{record.record_id}</span>} />
                  <Row label="Revision" value={`${record.revision} · current`} />
                  <Row label="Type" value={record.kind} />
                  <Row
                    label="Lifecycle"
                    value={
                      <span className="inline-flex items-center gap-1">
                        <Badge tone={lifecycleTone(record.lifecycle)}>{record.lifecycle}</Badge>
                        {record.lifecycle === 'proposed' ? (
                          <span className="text-text-3">not accepted</span>
                        ) : null}
                      </span>
                    }
                  />
                  <Row label="Scope" value={record.scope_label} />
                  <Row label="Updated" value={formatDateTime(record.updated_at, true)} />
                  <Row label="Freshness" value={record.freshness} />
                  <Row
                    label="Permissions"
                    value={
                      record.available_actions.length
                        ? record.available_actions.join(', ')
                        : 'none reported'
                    }
                  />
                </dl>
                <p className="mc-caption mt-2">
                  Compact history: revision {record.revision} at{' '}
                  {formatDateTime(record.updated_at, true)}. The service exposes only the current
                  revision, so earlier revisions cannot be listed here.
                </p>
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
                    <p id="memory-withdraw-question" className="text-xs text-text-1">
                      Withdraw this record from recall, counts and exports? Withdrawal cannot be
                      undone.
                    </p>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="mc-btn mc-btn-danger"
                        disabled={withdraw.isPending}
                        aria-describedby="memory-withdraw-question"
                        aria-label={`Confirm withdrawal of ${record.record_id}`}
                        onClick={() =>
                          withdraw.mutate({ recordId: record.record_id, expected_revision: record.revision })
                        }
                      >
                        {withdraw.isPending ? 'Withdrawing…' : 'Confirm withdrawal'}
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
                      Correct record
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
                      Withdraw record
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
                {record.lifecycle === 'proposed' ? (
                  <p className="mc-caption mt-2">
                    Correction and withdrawal apply to accepted records. This proposal is decided
                    by an authorized review, not from this page.
                  </p>
                ) : null}

                {downloadError ? <div className="mt-3"><Notice tone="warning">{downloadError}</Notice></div> : null}
              </div>
            )}
          </Panel>
        </div>

        <Panel data-testid="memory-proposal" variant="section" aria-label="New memory proposal">
          <h3 className="mc-card-title">New proposal</h3>
          <p className="mc-caption mt-1">
            Proposals are saved as unapproved records. Publishing needs a separate authorized
            review. A proposal is not in the keyword index until it is approved; open it by exact
            ID or from the saved notice.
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
              <button type="submit" className="mc-btn mc-btn-primary" disabled={!csrf || propose.isPending}>
                {propose.isPending ? 'Saving…' : 'Propose'}
              </button>
            </div>
          </form>
        </Panel>

        <Panel data-testid="memory-export" variant="section" aria-label="Export preview">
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
              disabled={!csrf || exportPreview.isPending}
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
              <p className="mc-caption mt-2">
                This is the manifest only. Exported Markdown content is downloaded per record from
                its detail view, never printed here.
              </p>
            </div>
          ) : null}
        </Panel>

        {/* Remounted per scope so a pasted bundle or preview never crosses scopes. */}
        <MemoryImport key={scopeStamp} />
      </PilotGate>
    </div>
  )
}
