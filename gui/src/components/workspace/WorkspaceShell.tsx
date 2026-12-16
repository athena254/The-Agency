import type { ReactNode } from 'react'

/*
  Workspace shell scaffold (U04, first slice).

  Layout contract for the persistent workspace: one header slot, a navigation
  rail, a main working area that may shrink (min-width: 0), and an inspector
  slot that renders nothing until something is selected.

  WORKSPACE_SHELL stays false until the selection model and the header
  ownership move land, so the default layout in App.tsx is unchanged. The flag
  is the switch the wiring slice reads; nothing renders this shell yet.
*/
export const WORKSPACE_SHELL = false

export function WorkspaceShell({
  header,
  navigation,
  inspector,
  children,
}: {
  /** Single workspace header (product name, workspace switcher, account). */
  header?: ReactNode
  /** Navigation rail shown beside the main area. */
  navigation?: ReactNode
  /** Main working area; allowed to shrink below its content's width. */
  children: ReactNode
  /** Inspector for the current selection; omitted renders nothing. */
  inspector?: ReactNode
}) {
  return (
    <div className="flex h-full min-h-0 flex-col">
      {header ? <div className="flex-none">{header}</div> : null}
      <div className="flex min-h-0 min-w-0 flex-1">
        {navigation ? <div className="flex-none">{navigation}</div> : null}
        <div className="min-h-0 min-w-0 flex-1">{children}</div>
        {inspector ? (
          <div className="min-h-0 flex-none overflow-y-auto border-l border-line">
            {inspector}
          </div>
        ) : null}
      </div>
    </div>
  )
}
