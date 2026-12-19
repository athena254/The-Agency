import type { ReactNode } from 'react'

/*
  Workspace shell (U04/R03).

  Layout contract for the persistent workspace: one header slot, a navigation
  rail, a main working area that may shrink (min-width: 0), and an inspector
  slot for the current selection.

  WORKSPACE_SHELL is the reversible deployment switch and stays off by
  default; the ?shell=1 query only overrides it for verification, so both
  positions can be tested against the same bundle. R18 owns changing the
  default entry.
*/
export const WORKSPACE_SHELL = false

/** Effective shell position for a location: deployment switch + test override. */
export function workspaceShellEnabled(search: string): boolean {
  const requested = new URLSearchParams(search).get('shell')
  if (requested === '1') return true
  if (requested === '0') return false
  return WORKSPACE_SHELL
}

export function WorkspaceShell({
  header,
  navigation,
  inspector,
  children,
}: {
  /** Single workspace header (product name, workspace switcher, account). */
  header?: ReactNode
  /** Navigation rail shown beside the main area (includes its mobile drawer). */
  navigation?: ReactNode
  /** Main working area; allowed to shrink below its content's width. */
  children: ReactNode
  /** Inspector for the current selection; omitted renders nothing. */
  inspector?: ReactNode
}) {
  return (
    <div
      data-testid="workspace-shell"
      className="flex h-full min-h-0 min-w-0 flex-1 flex-col"
    >
      {header ? <div className="flex-none">{header}</div> : null}
      <div className="flex min-h-0 min-w-0 flex-1">
        {navigation ? <div className="flex-none">{navigation}</div> : null}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">{children}</div>
        {inspector}
      </div>
    </div>
  )
}
