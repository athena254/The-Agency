/*
  Pure paging and count rules for the agent directory.

  The roster, manifest and runtime views are complete loaded sets - no agent
  source exposes server-side paging - so paging here is presentation over what
  is already loaded. Every count is therefore a loaded-window statement, never
  a server total, and a source that failed is never counted as zero rows.
*/

export const AGENT_PAGE_SIZE = 25

export interface DirectoryPage<T> {
  /** Rows on the current page. */
  rows: T[]
  /** Clamped 1-based page number. */
  page: number
  pageCount: number
  /** 1-based index of the first row, 0 for an empty set. */
  start: number
  /** 1-based index of the last row, 0 for an empty set. */
  end: number
  /** Rows in the loaded set (not a server total). */
  total: number
}

export function pageCount(total: number, pageSize = AGENT_PAGE_SIZE): number {
  if (pageSize <= 0) return 1
  return Math.max(1, Math.ceil(Math.max(0, total) / pageSize))
}

export function clampPage(page: number, total: number, pageSize = AGENT_PAGE_SIZE): number {
  if (!Number.isFinite(page)) return 1
  return Math.min(Math.max(1, Math.trunc(page)), pageCount(total, pageSize))
}

export function directoryPage<T>(
  rows: readonly T[],
  page: number,
  pageSize = AGENT_PAGE_SIZE,
): DirectoryPage<T> {
  const total = rows.length
  const current = clampPage(page, total, pageSize)
  const startIndex = (current - 1) * pageSize
  const pageRows = rows.slice(startIndex, startIndex + pageSize)
  return {
    rows: pageRows,
    page: current,
    pageCount: pageCount(total, pageSize),
    start: pageRows.length ? startIndex + 1 : 0,
    end: startIndex + pageRows.length,
    total,
  }
}

export type DirectoryCountState = 'loading' | 'unavailable' | 'loaded'

/**
 * One-line directory count. `partial` marks a loaded set where at least one
 * source failed, so the number describes only the sources that answered.
 */
export function directoryCountLine(
  state: DirectoryCountState,
  visible: number,
  loaded: number,
  partial = false,
): string {
  if (state === 'loading') return 'Loading directory…'
  if (state === 'unavailable') return 'Directory unavailable'
  return `${visible} of ${loaded} loaded${partial ? ' · some sources unavailable' : ''}`
}
