import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Layers, RefreshCw } from 'lucide-react'
import { pilotErrorMessage, useCsrf } from '../api/pilot'
import {
  INVENTORY_KINDS,
  fetchInventory,
  type InventoryKind,
  type InventoryView,
} from '../api/inventories'
import { scopeKey, useScope } from '../components/Butler/queries'
import {
  EmptyState,
  Notice,
  PageHeader as Header,
  Panel,
  StateBadge,
} from '../components/ui'
import { useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Read-only inventory view (blueprints, prompts, workflows). Metadata only:
  no prompt/definition body is published by the server, and listing a row
  here never implies it can run.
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
  const inventory = useQuery({
    queryKey: scopeKey(scope, 'pilot-inventories', kind),
    queryFn: ({ signal }) => fetchInventory(csrf, kind, signal),
    enabled: Boolean(token && csrf),
    refetchInterval: 30_000,
  })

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
          {INVENTORY_KINDS.map((entry) => (
            <button
              key={entry}
              type="button"
              role="tab"
              aria-selected={kind === entry}
              className={`mc-btn${kind === entry ? ' mc-btn-primary' : ''}`}
              onClick={() => setKind(entry)}
            >
              {KIND_LABELS[entry]}
            </button>
          ))}
        </div>
        <span className="mc-value ml-auto text-xs text-text-3" aria-live="polite">
          {inventory.data?.available ? `${inventory.data.rows.length} rows` : ''}
        </span>
        <button
          type="button"
          className="mc-icon-btn"
          onClick={() => inventory.refetch()}
          disabled={inventory.isFetching || !token}
          aria-label="Refresh inventories"
        >
          <RefreshCw size={13} className={inventory.isFetching ? 'animate-spin' : ''} />
        </button>
      </div>

      <PilotGate>
        <InventoryBody
          kind={kind}
          view={inventory.data}
          error={inventory.error}
          pending={inventory.isPending}
          retry={() => inventory.refetch()}
        />
      </PilotGate>
    </div>
  )
}

function InventoryBody({
  kind,
  view,
  error,
  pending,
  retry,
}: {
  kind: InventoryKind
  view: InventoryView | undefined
  error: unknown
  pending: boolean
  retry: () => void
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
        <span>{label} inventory unavailable: {pilotErrorMessage(error)}</span>
        <button type="button" className="mc-btn mc-btn-primary flex-none" onClick={retry}>
          Retry
        </button>
      </div>
    )
  }
  if (!view?.available) {
    return (
      <Panel as="div" variant="section">
        <p className="mc-caption">
          {label} inventory unavailable: {view?.reason ?? 'not collected'}
        </p>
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
            {view.rows.map((row) => (
              <tr key={`${row.id}@${row.version}`} className="hover:bg-ink-1">
                <td className="max-w-72 px-5 py-3">
                  <div className="mc-value truncate mc-text-xs text-text-2" title={row.id}>
                    {row.id}
                  </div>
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
