/* Shell-header workspace picker. Renders only when two or more are accessible. */

import { useEffect, useMemo } from 'react'
import { useAuth } from '../../stores/auth'
import { useWorkspaces } from './queries'

export function WorkspaceSelector() {
  const workspaces = useWorkspaces()
  const workspaceId = useAuth((s) => s.workspaceId)
  const setWorkspaceId = useAuth((s) => s.setWorkspaceId)
  const options = useMemo(() => workspaces.data?.workspaces ?? [], [workspaces.data])

  useEffect(() => {
    if (options.length < 2) return
    if (!workspaceId || !options.some((workspace) => workspace.id === workspaceId)) {
      setWorkspaceId(options[0].id)
    }
  }, [options, workspaceId, setWorkspaceId])

  if (options.length < 2) return null

  return (
    <div className="flex flex-none items-center gap-1.5">
      <label className="mc-label" htmlFor="workspace-selector">
        Workspace
      </label>
      <select
        id="workspace-selector"
        data-testid="workspace-selector"
        className="mc-select w-auto max-w-44 min-w-28"
        value={workspaceId ?? options[0].id}
        onChange={(event) => setWorkspaceId(event.target.value || null)}
      >
        {options.map((workspace) => (
          <option key={workspace.id} value={workspace.id}>
            {workspace.role ? `${workspace.name} · ${workspace.role}` : workspace.name}
          </option>
        ))}
      </select>
    </div>
  )
}
