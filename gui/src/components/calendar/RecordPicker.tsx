/*
  Scoped record picker for Calendar's optional link (MC-P1b).

  The form's "Optional link" select decides the scope; this picker lists only
  records of that one kind from the existing owner reads, and writes the
  chosen ID into the same field the typed ID input edits. Manual entry stays
  the primary control: an empty or failed source is explained inline and the
  typed ID keeps working.
*/

import { useQuery } from '@tanstack/react-query'
import { fetchForgeStatus, fetchTasks, fetchThreads, pilotErrorMessage } from '../../api/pilot'
import { fetchPlanningItems } from '../../api/planning'
import { scopeKey, useScope } from '../Butler/queries'

const LINK_KINDS = ['task', 'forge_job', 'thread', 'planning_item'] as const
type LinkKind = (typeof LINK_KINDS)[number]

const KIND_LABELS: Record<LinkKind, string> = {
  task: 'task',
  forge_job: 'Forge job',
  thread: 'thread',
  planning_item: 'planning item',
}

interface LinkCandidate {
  id: string
  label: string
  detail: string | null
}

function isLinkKind(kind: string): kind is LinkKind {
  return (LINK_KINDS as readonly string[]).includes(kind)
}

async function loadCandidates(csrf: string | null, kind: LinkKind): Promise<LinkCandidate[]> {
  if (kind === 'task') {
    const response = await fetchTasks(csrf, 100)
    return response.tasks.map((task) => ({
      id: task.task_id,
      label: task.request_id,
      detail: task.state,
    }))
  }
  if (kind === 'forge_job') {
    const response = await fetchForgeStatus(csrf)
    return response.status.recent.map((job) => ({
      id: job.job_id,
      label: job.title,
      detail: job.state,
    }))
  }
  if (kind === 'thread') {
    const response = await fetchThreads(csrf)
    return response.threads.map((thread) => ({
      id: thread.id,
      label: thread.title,
      detail: thread.state,
    }))
  }
  const response = await fetchPlanningItems(csrf, { limit: 100 })
  return response.items.map((item) => ({ id: item.id, label: item.title, detail: item.status }))
}

export function RecordPicker({
  kind,
  selectedId,
  onSelect,
  csrf,
  token,
}: {
  /** The form's related-kind value; anything outside LINK_KINDS renders nothing. */
  kind: string
  selectedId: string
  onSelect: (id: string) => void
  csrf: string | null
  token: string | null
}) {
  const scope = useScope()
  const scoped = isLinkKind(kind) ? kind : null
  const label = scoped ? KIND_LABELS[scoped] : ''
  const options = useQuery({
    queryKey: scopeKey(scope, 'calendar-link-options', scoped),
    queryFn: () => loadCandidates(csrf, scoped as LinkKind),
    enabled: Boolean(scoped && token && csrf),
    staleTime: 30_000,
  })
  if (!scoped) return null
  const rows = options.data ?? []
  const selected = rows.some((row) => row.id === selectedId) ? selectedId : ''

  return (
    <div>
      <label htmlFor="event-related-pick" className="mc-label mb-1 block">
        Pick a {label}
      </label>
      {options.isPending ? <p className="mc-caption">Loading {label} records…</p> : null}
      {options.isError ? (
        <div className="space-y-1">
          <p className="mc-caption text-amber" role="alert">
            Could not load {label} records: {pilotErrorMessage(options.error)}
          </p>
          <button type="button" className="mc-btn" onClick={() => void options.refetch()}>
            Retry
          </button>
        </div>
      ) : null}
      {options.data && rows.length === 0 ? (
        <p className="mc-caption">
          No {label} records are available. Type an ID beside this picker instead.
        </p>
      ) : null}
      {rows.length > 0 ? (
        <select
          id="event-related-pick"
          className="mc-select w-full"
          value={selected}
          onChange={(event) => {
            if (event.target.value) onSelect(event.target.value)
          }}
        >
          <option value="">Choose a record…</option>
          {rows.map((row) => (
            <option key={row.id} value={row.id}>
              {row.label} · {row.id}
              {row.detail ? ` · ${row.detail}` : ''}
            </option>
          ))}
        </select>
      ) : null}
      <p className="mc-caption mt-1">
        The picker only fills the linked record ID; nothing is booked or run.
      </p>
    </div>
  )
}
