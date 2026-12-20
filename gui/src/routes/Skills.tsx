import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RefreshCw, Sparkles } from 'lucide-react'
import { pilotErrorMessage, useCsrf } from '../api/pilot'
import { fetchObserveSkills, type SkillView, type SkillsView } from '../api/observe'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Inspector } from '../components/workspace/Inspector'
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Notice,
  PageHeader as Header,
  Row,
  StateBadge,
  ToggleGroup,
} from '../components/ui'
import { formatDateTime } from '../lib/format'
import {
  ALL_SKILL_STATUSES,
  filterSkills,
  skillCountLabel,
  skillKey,
  skillStatuses,
} from '../lib/skillCatalogue'
import { useAuth } from '../stores/auth'
import { PilotGate } from './PilotShared'

/*
  Capability catalogue over the skill registry (observe surface).

  Every row is a *registered version*, not a runnable command: the registry
  records metadata and lifecycle, while execution stays behind the separate
  capability-lifecycle gate (P4). The page therefore offers no Run action in
  any state, and a PUBLISHED badge is never presented as execution permission.
  Selection opens the shared workspace inspector; the console never writes.
*/

export function SkillsPage() {
  const scope = useScope()
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const skills = useQuery({
    queryKey: scopeKey(scope, 'observe-skills'),
    queryFn: () => fetchObserveSkills(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 30_000,
  })
  const [term, setTerm] = useState('')
  const [status, setStatus] = useState<string>(ALL_SKILL_STATUSES)
  const [selectedKey, setSelectedKey] = useState<string | null>(null)

  const view = skills.data
  const rows = useMemo(() => view?.skills ?? [], [view])
  const statuses = useMemo(() => skillStatuses(rows), [rows])
  const filtered = useMemo(
    () => filterSkills(rows, { term, status }),
    [rows, term, status],
  )
  const selected = rows.find((skill) => skillKey(skill) === selectedKey) ?? null
  const loadedAt = skills.dataUpdatedAt
    ? formatDateTime(new Date(skills.dataUpdatedAt).toISOString(), true)
    : 'not loaded'
  const count = !view
    ? ''
    : !view.available
      ? 'registry unavailable'
      : `${skillCountLabel(filtered.skills.length, rows.length)}${
          view.truncated ? ' · list truncated (server cap 200)' : ''
        }`

  return (
    <div className="space-y-4">
      <Header
        title="Skills"
        detail="Capability catalogue: every registered version with its lifecycle, provenance and declared permissions. Metadata only — nothing here runs."
      />

      <Notice tone="info">
        <Sparkles size={14} className="mt-0.5 flex-none" aria-hidden="true" />
        <span>
          Read-only registry view. A published version is not runnable: execution needs the
          separate capability-lifecycle gate, and this console offers no Run action.
        </span>
      </Notice>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="mc-caption" data-testid="skills-source">
          Source: <span className="mc-value">/api/pilot/observe/skills</span> · Scope: owner
          session · Loaded {loadedAt}
        </p>
        <div className="flex items-center gap-2">
          <Badge tone="muted">Metadata only</Badge>
          <span className="mc-value text-xs text-text-3" data-testid="skills-count">
            {count}
          </span>
          <button
            type="button"
            className="mc-icon-btn"
            onClick={() => skills.refetch()}
            disabled={skills.isFetching || !token}
            aria-label="Refresh skills"
          >
            <RefreshCw
              size={13}
              className={skills.isFetching ? 'animate-spin' : ''}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>

      <PilotGate>
        <SkillsBody
          view={view}
          error={skills.error}
          pending={skills.isPending}
          retry={() => skills.refetch()}
          shown={filtered.skills}
          statuses={statuses}
          status={filtered.status}
          onStatus={setStatus}
          term={term}
          onTerm={setTerm}
          selectedKey={selectedKey}
          onSelect={setSelectedKey}
        />
      </PilotGate>

      <Inspector
        open={selected !== null}
        title={selected?.name ?? 'Skill details'}
        onClose={() => setSelectedKey(null)}
        testId="skill-detail"
      >
        {selected ? <SkillDetail skill={selected} /> : null}
      </Inspector>
    </div>
  )
}

interface SkillsBodyProps {
  view: SkillsView | undefined
  error: unknown
  pending: boolean
  retry: () => void
  shown: SkillView[]
  statuses: string[]
  status: string
  onStatus: (status: string) => void
  term: string
  onTerm: (term: string) => void
  selectedKey: string | null
  onSelect: (key: string) => void
}

function SkillsBody({
  view,
  error,
  pending,
  retry,
  shown,
  statuses,
  status,
  onStatus,
  term,
  onTerm,
  selectedKey,
  onSelect,
}: SkillsBodyProps) {
  if (pending) {
    return <LoadingBlock label="Loading skills…" />
  }
  if (error) {
    return (
      <ErrorBlock
        title="Skill registry unavailable"
        detail={pilotErrorMessage(error)}
        onRetry={retry}
      />
    )
  }
  if (!view?.available) {
    return (
      <div className="mc-panel px-5 py-6" role="status" data-testid="skills-unavailable">
        <p className="text-sm text-text-2">Skill registry unavailable</p>
        <p className="mt-1 text-xs text-text-3">
          The observe surface answered without registry data
          {view?.reason ? ` (${view.reason})` : ''}. No list is shown rather than a guessed one.
        </p>
        <button type="button" className="mc-btn mt-3" onClick={retry}>
          Retry
        </button>
      </div>
    )
  }
  if (view.skills.length === 0) {
    return (
      <div className="mc-panel">
        <EmptyState
          title="No skills registered"
          detail="The registry is empty — skills appear here after import or distillation. An empty registry proves nothing about execution."
        />
      </div>
    )
  }

  return (
    <>
      <div className="mc-panel px-5 py-4" role="search" aria-label="Skill filters">
        <div className="flex flex-wrap items-end gap-4">
          <div className="min-w-48 flex-1">
            <label className="mc-label mb-1 block" htmlFor="skills-search">
              Filter skills
            </label>
            <input
              id="skills-search"
              data-testid="skills-search"
              type="search"
              className="mc-input w-full"
              placeholder="Name or skill ID"
              value={term}
              onChange={(event) => onTerm(event.target.value)}
              autoComplete="off"
              spellCheck={false}
            />
          </div>
          <div className="min-w-0">
            <span className="mc-label mb-1 block">Lifecycle status</span>
            <ToggleGroup
              ariaLabel="Filter by lifecycle status"
              items={[
                { key: ALL_SKILL_STATUSES, label: 'All', testId: 'skill-status-all' },
                ...statuses.map((item) => ({
                  key: item,
                  label: item,
                  testId: `skill-status-${item}`,
                })),
              ]}
              value={status}
              onChange={onStatus}
            />
          </div>
        </div>
      </div>

      {shown.length === 0 ? (
        <div className="mc-panel">
          <EmptyState
            title="No skills match"
            detail={`Nothing in the loaded window matches${
              term.trim() ? ` "${term.trim()}"` : ''
            }${status !== ALL_SKILL_STATUSES ? ` with status ${status}` : ''}.`}
            action={
              <button
                type="button"
                className="mc-btn"
                onClick={() => {
                  onTerm('')
                  onStatus(ALL_SKILL_STATUSES)
                }}
              >
                Clear filters
              </button>
            }
          />
        </div>
      ) : (
        <div className="mc-panel overflow-hidden">
          <div
            className="mc-table-wrap"
            tabIndex={0}
            role="region"
            aria-label="Skill registry table"
          >
            <table className="w-full text-left" data-testid="skills-table">
              <caption className="sr-only">
                Registered skill versions in the loaded window
              </caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta px-5 py-3 font-normal">
                    Skill
                  </th>
                  <th scope="col" className="mc-meta px-3 py-3 font-normal">
                    Version
                  </th>
                  <th scope="col" className="mc-meta px-3 py-3 font-normal">
                    Lifecycle
                  </th>
                  <th scope="col" className="mc-meta px-3 py-3 font-normal">
                    Provenance
                  </th>
                  <th scope="col" className="mc-meta px-5 py-3 font-normal">
                    Permissions
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {shown.map((skill) => {
                  const key = skillKey(skill)
                  return (
                    <tr key={key} data-testid="skill-row" className="hover:bg-ink-1">
                      <td className="max-w-72 px-5 py-3">
                        <button
                          type="button"
                          aria-expanded={selectedKey === key}
                          aria-label={`Inspect ${skill.name}, ${skill.skill_id}@${skill.version}`}
                          className={`w-full rounded-control px-1 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-signal)] ${
                            selectedKey === key ? 'bg-signal-dim' : ''
                          }`}
                          onClick={() => onSelect(key)}
                        >
                          <span className="block mc-text-base text-text-1 [overflow-wrap:anywhere]">
                            {skill.name}
                          </span>
                          <span className="mc-value block mc-text-2xs text-text-3 [overflow-wrap:anywhere]">
                            {skill.skill_id}
                          </span>
                        </button>
                      </td>
                      <td className="px-3 py-3">
                        <span className="mc-value mc-text-xs text-text-2">{skill.version}</span>
                      </td>
                      <td className="px-3 py-3">
                        <StateBadge state={skill.status} />
                      </td>
                      <td className="px-3 py-3">
                        <span className="mc-value mc-text-xs text-text-3">
                          {skill.provenance}
                        </span>
                      </td>
                      <td className="px-5 py-3">
                        {skill.permissions.length > 0 ? (
                          <span className="mc-value mc-text-xs text-text-2">
                            {skill.permissions.length} declared
                          </span>
                        ) : (
                          <span className="mc-value mc-text-xs text-text-3">none declared</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  )
}

function SkillDetail({ skill }: { skill: SkillView }) {
  const published = skill.status.toUpperCase() === 'PUBLISHED'
  return (
    <div>
      <div className="flex flex-wrap items-center gap-2">
        <StateBadge state={skill.status} />
        {published ? <Badge tone="amber">Published · not runnable here</Badge> : null}
      </div>
      <div className="mt-4">
        <div className="mc-meta mb-1">Description</div>
        <p
          data-testid="skill-description"
          className="whitespace-pre-wrap break-words text-sm text-text-2"
        >
          {skill.description || 'No description was registered.'}
        </p>
      </div>
      <dl className="mt-4 space-y-2">
        <Row
          label="Skill ID"
          value={<span data-testid="skill-id" className="break-all">{skill.skill_id}</span>}
        />
        <Row label="Version" value={<span data-testid="skill-version">{skill.version}</span>} />
        <Row label="Lifecycle" value={<span data-testid="skill-lifecycle">{skill.status}</span>} />
        <Row label="Provenance" value={skill.provenance || 'Not reported'} />
        <Row
          label="Permissions"
          value={
            skill.permissions.length > 0 ? skill.permissions.join(', ') : 'None declared'
          }
        />
        <Row label="Execution" value="Not offered here" />
        {skill.event_count !== null ? (
          <Row label="Lifecycle events" value={String(skill.event_count)} />
        ) : null}
      </dl>
      <div className="mt-4">
        <Notice tone="info">
          Metadata only. This console cannot run a skill, and a published version grants no
          execution permission — running it needs the capability-lifecycle gate with its own
          authorization.
        </Notice>
      </div>
    </div>
  )
}
