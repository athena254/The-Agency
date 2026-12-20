import { useState } from 'react'
import { useQueries } from '@tanstack/react-query'
import { Layers, RefreshCw } from 'lucide-react'
import { pilotErrorMessage, useCsrf } from '../api/pilot'
import {
  INVENTORY_KINDS,
  fetchInventory,
  type InventoryKind,
  type InventoryRow,
  type InventoryView,
} from '../api/inventories'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Inspector } from '../components/workspace/Inspector'
import {
  EmptyState,
  Notice,
  PageHeader as Header,
  Panel,
  Row,
  StateBadge,
  TabPanel,
} from '../components/ui'
import { useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Read-only inventory explorer (blueprints, prompts, workflows). Metadata
  only: no prompt/definition body is published by the server, and listing a
  row here never implies it can run.

  Each kind is its own source: it loads (or fails) on its own, its count is
  shown only once it answered, and switching kinds drops the previous
  selection instead of showing a record from another registry.
*/

const KIND_LABELS: Record<InventoryKind, string> = {
  blueprints: 'Blueprints',
  prompts: 'Prompts',
  workflows: 'Workflows',
}

export function InventoriesPage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const [kind, setKind] = useState<InventoryKind>('blueprints')
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<InventoryRow | null>(null)
  const inventory = useQueries({
    queries: INVENTORY_KINDS.map((entry) => ({
      queryKey: scopeKey(scope, 'pilot-inventories', entry),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchInventory(csrf, entry, signal),
      enabled: Boolean(token && csrf),
      // Only the registry on screen polls; the others refresh on demand.
      refetchInterval: entry === kind ? 30_000 : (false as const),
    })),
  })
  const active = inventory[INVENTORY_KINDS.indexOf(kind)]
  const view = active.data
  const rows = view?.available ? view.rows : []
  const needle = search.trim().toLowerCase()
  const filtered = needle
    ? rows.filter((row) =>
        [row.id, row.version, row.state, row.provenance].some((value) =>
          value.toLowerCase().includes(needle),
        ),
      )
    : rows
  const label = KIND_LABELS[kind]

  function countOf(entry: InventoryKind): number | undefined {
    const data = inventory[INVENTORY_KINDS.indexOf(entry)].data
    return data?.available ? data.rows.length : undefined
  }

  function switchKind(next: InventoryKind) {
    setKind(next)
    // A selection belongs to its registry; switching kind is a scope change.
    setSelected(null)
  }

  return (
    <div className="space-y-4">
      <Header
        title="Inventories"
        detail="Registered blueprints, prompts and workflows: identity, version, state and provenance only."
      />

      <Notice tone="info">
        <Layers size={14} className="mt-0.5 flex-none" aria-hidden="true" />
        <span>
          Read-only registry view. No prompt or definition body is shown, and metadata here does
          not mean an item can run.
        </span>
      </Notice>

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap gap-1" role="tablist" aria-label="Inventory kinds">
          {INVENTORY_KINDS.map((entry) => {
            const count = countOf(entry)
            return (
              <button
                key={entry}
                id={`inventory-tab-${entry}`}
                type="button"
                role="tab"
                aria-selected={kind === entry}
                aria-controls="inventory-panel"
                className={`mc-btn${kind === entry ? ' mc-btn-primary' : ''}`}
                onClick={() => switchKind(entry)}
              >
                {KIND_LABELS[entry]}
                {count === undefined ? null : (
                  <span
                    className="mc-value ml-1 text-xs opacity-80"
                    data-testid={`inventory-count-${entry}`}
                  >
                    {count}
                  </span>
                )}
              </button>
            )
          })}
        </div>
        <span
          className="mc-value ml-auto text-xs text-text-3"
          aria-live="polite"
          data-testid="inventory-summary"
        >
          {view?.available
            ? needle
              ? `${filtered.length} of ${rows.length} rows`
              : `${rows.length} rows`
            : ''}
        </span>
        <button
          type="button"
          className="mc-icon-btn"
          onClick={() => active.refetch()}
          disabled={active.isFetching || !token}
          aria-label="Refresh inventories"
        >
          <RefreshCw size={13} className={active.isFetching ? 'animate-spin' : ''} />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor="inventory-search" className="sr-only">
          Search {label.toLowerCase()}
        </label>
        <input
          id="inventory-search"
          data-testid="inventory-search"
          type="search"
          className="mc-input min-w-40 flex-1"
          placeholder={`Search ${label.toLowerCase()} by ID, version, state or provenance`}
          value={search}
          disabled={!token}
          onChange={(event) => setSearch(event.target.value)}
          autoComplete="off"
          spellCheck={false}
        />
        {search ? (
          <button type="button" className="mc-btn flex-none" onClick={() => setSearch('')}>
            Clear
          </button>
        ) : null}
      </div>

      <TabPanel id="inventory-panel" labelledBy={`inventory-tab-${kind}`}>
        <PilotGate>
          <InventoryBody
            kind={kind}
            view={view}
            error={active.error}
            pending={active.isPending}
            retry={() => active.refetch()}
            filtered={filtered}
            onOpen={setSelected}
            onClearSearch={() => setSearch('')}
          />
        </PilotGate>
      </TabPanel>

      <Inspector
        open={selected !== null}
        title={selected?.id ?? 'Inventory entry'}
        onClose={() => setSelected(null)}
        testId="inventory-inspector"
      >
        {selected ? <InventoryDetail kind={kind} row={selected} view={view} /> : null}
      </Inspector>
    </div>
  )
}

function InventoryBody({
  kind,
  view,
  error,
  pending,
  retry,
  filtered,
  onOpen,
  onClearSearch,
}: {
  kind: InventoryKind
  view: InventoryView | undefined
  error: unknown
  pending: boolean
  retry: () => void
  filtered: InventoryRow[]
  onOpen: (row: InventoryRow) => void
  onClearSearch: () => void
}) {
  const label = KIND_LABELS[kind]
  if (pending) {
    return (
      <div className="mc-panel px-5 py-10 text-center text-sm text-text-3" role="status">
        Loading {label.toLowerCase()}…
      </div>
    )
  }
  if (error) {
    return (
      <div className="mc-notice mc-notice-warning" role="alert">
        <span>
          {label} inventory unavailable: {pilotErrorMessage(error)}
        </span>
        <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
          Retry
        </button>
      </div>
    )
  }
  if (!view?.available) {
    // The server sends a plain-English message and next step; the raw reason
    // code stays out of the UI entirely.
    return (
      <Panel
        as="div"
        variant="section"
        data-testid={`inventory-unavailable-${kind}`}
        aria-label={`${label} registry unavailable`}
      >
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <p className="text-sm text-text-2">
              {view?.message ?? `${label} are not available to read right now.`}
            </p>
            {view?.fix ? <p className="mt-1 text-xs text-text-3">{view.fix}</p> : null}
          </div>
          <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
            Retry
          </button>
        </div>
      </Panel>
    )
  }
  if (view.rows.length === 0) {
    return (
      <div className="mc-panel">
        <EmptyState
          title={`No ${label.toLowerCase()} registered`}
          detail={`The ${label.toLowerCase()} registry is empty — entries appear here after registration.`}
        />
      </div>
    )
  }
  if (filtered.length === 0) {
    return (
      <div className="mc-panel">
        <EmptyState
          title={`No ${label.toLowerCase()} match this search`}
          detail="Clear the search or try a different ID, version, state or provenance."
          action={
            <button type="button" className="mc-btn" onClick={onClearSearch}>
              Clear search
            </button>
          }
        />
      </div>
    )
  }

  return (
    <div className="mc-panel overflow-hidden">
      <div
        className="mc-table-wrap"
        tabIndex={0}
        role="region"
        aria-label="Scrollable data table"
      >
        <table className="w-full text-left">
          <caption className="sr-only">{label} inventory</caption>
          <thead>
            <tr className="border-b border-line">
              <th scope="col" className="mc-meta px-5 py-3 font-normal">
                ID
              </th>
              <th scope="col" className="mc-meta px-3 py-3 font-normal">
                Version
              </th>
              <th scope="col" className="mc-meta px-3 py-3 font-normal">
                State
              </th>
              <th scope="col" className="mc-meta px-5 py-3 font-normal">
                Provenance
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {filtered.map((row) => (
              <tr key={`${row.id}@${row.version}`} className="hover:bg-ink-1">
                <td className="max-w-72 px-5 py-3">
                  <button
                    type="button"
                    className="mc-value block max-w-full truncate text-left mc-text-xs text-text-2 hover:text-text-1"
                    title={row.id}
                    aria-label={`Open ${row.id} version ${row.version}`}
                    onClick={() => onOpen(row)}
                  >
                    {row.id}
                  </button>
                </td>
                <td className="px-3 py-3">
                  <span className="mc-value mc-text-xs text-text-2">{row.version}</span>
                </td>
                <td className="px-3 py-3">
                  <StateBadge state={row.state} />
                </td>
                <td className="px-5 py-3">
                  <span className="mc-value mc-text-xs text-text-3">{row.provenance}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/** Metadata inspector for one selected entry plus its registry projection. */
function InventoryDetail({
  kind,
  row,
  view,
}: {
  kind: InventoryKind
  row: InventoryRow
  view: InventoryView | undefined
}) {
  return (
    <>
      <dl className="space-y-2" data-testid="inventory-entry">
        <Row label="Kind" value={KIND_LABELS[kind]} />
        <Row label="ID" value={row.id} />
        <Row label="Version" value={row.version} />
        <Row label="State">
          <StateBadge state={row.state} />
        </Row>
        <Row label="Provenance" value={row.provenance} />
      </dl>
      <details className="mt-4 border-t border-line pt-3">
        <summary className="mc-meta cursor-pointer">Details</summary>
        <dl className="mt-2 space-y-2">
          <Row label="Registry state" value={(view?.state ?? 'unknown').replaceAll('_', ' ')} />
          <Row label="Projection version" value={view?.version ?? 'unknown'} />
          <Row label="Registry provenance" value={view?.provenance ?? 'unknown'} />
          <Row
            label="Execution"
            value="Not offered here: this registry is metadata only."
          />
        </dl>
        {view?.message ? <p className="mc-caption mt-2">{view.message}</p> : null}
      </details>
    </>
  )
}
