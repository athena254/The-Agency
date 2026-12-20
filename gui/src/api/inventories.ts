/*
  Read-only owner inventory projections (inventories_api): factory blueprints,
  prompts and workflows. Each GET returns
  `{available, reason, version, state, provenance, rows:[{id,version,state,provenance}]}`.
  No body, definition or secret is returned by the server.
*/

import { pilotRequest } from '../stores/auth'

export const INVENTORY_KINDS = ['blueprints', 'prompts', 'workflows'] as const

export type InventoryKind = (typeof INVENTORY_KINDS)[number]

export interface InventoryRow {
  id: string
  version: string
  state: string
  provenance: string
}

export interface InventoryView {
  available: boolean
  /** Machine reason code; never rendered - show `message` instead. */
  reason: string | null
  /** Plain-English explanation of the source state. */
  message?: string | null
  /** Plain-English next step, or null when available. */
  fix?: string | null
  version: string | null
  state: string | null
  provenance: string | null
  rows: InventoryRow[]
}

export function fetchInventory(
  csrf: string | null,
  kind: InventoryKind,
  signal?: AbortSignal,
): Promise<InventoryView> {
  return pilotRequest<InventoryView>(`/api/pilot/inventories/${kind}`, { csrf, signal })
}
