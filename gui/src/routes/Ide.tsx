import { useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { submitForgeJob, useCsrf } from '../api/pilot'
import {
  closeIdeSession,
  createIdeSession,
  fetchIdeChanges,
  fetchIdeDiff,
  fetchIdeEvents,
  fetchIdeOptions,
  fetchIdeSession,
  fetchIdeSessions,
  ideProblem,
  stopIdeSession,
  submitIdeTurn,
  type IdeEvent,
} from '../api/ide'
import { scopeKey, useScope } from '../components/Butler/queries'
import { Inspector } from '../components/workspace/Inspector'
import { Badge, ErrorBlock, LoadingBlock, Notice, Row } from '../components/ui'
import { formatDateTime } from '../lib/format'
import { sanitizeWorkbenchText, WORKBENCH_LIMITS, workbenchLabel } from '../lib/workbench'
import { useAuth } from '../stores/auth'

/*
  IDE workbench (R09).

  Backed by the owner-only IDE service (``/api/pilot/ide``), in its supported
  read-only mode: session directory, session detail, the bounded event window
  and changed-file inspection. File *contents* have no reviewed read contract
  yet, so the Explorer lists changed paths and the Preview explains the gap
  instead of showing an empty editor with inert Save/Run/Terminal actions.
  Turns, stop and terminal traffic are separate write contracts and are not
  offered here.

  Editor tabs, line numbers, find, quick-open (Ctrl/Cmd+P with an accessible
  alternative) and a selected file revision wait for that read contract;
  ``ide-files.spec.ts`` is added only for supported file modes. Every server
  string goes through ``sanitizeWorkbenchText`` so terminal control sequences
  never reach the DOM, and the output pane has a fixed line/character budget.
*/

const MAX_SESSIONS = 8
const MAX_CHANGED_FILES = 100

function label(value: unknown, maxChars: number): string {
  return workbenchLabel(value, maxChars)
}

/** Owner-facing text of one event: known fields only, never a raw payload dump. */
function eventLine(event: IdeEvent): string {
  const payload = event.payload ?? {}
  if (typeof payload.text === 'string' && payload.text) {
    return `#${event.seq} ${event.kind}: ${payload.text}`
  }
  const facts: string[] = []
  for (const key of ['phase', 'exit_code', 'state', 'outcome', 'message', 'reason']) {
    const value = payload[key]
    if (value === null || value === undefined) continue
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
      facts.push(`${key}=${String(value)}`)
    }
  }
  return `#${event.seq} ${event.kind}: ${facts.length ? facts.join(' ') : 'No text was reported for this event.'}`
}

function shortId(id: string): string {
  return id.length > 24 ? `${id.slice(0, 23)}…` : id
}

export function IdePage() {
  const scope = useScope()
  const scopeId = `${scope.session}|${scope.workspace}`
  const token = useAuth((state) => state.ownerToken)
  const csrf = useCsrf()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const requestedSessionId = params.get('session')
  const requestedFile = params.get('file')

  const [renderedScope, setRenderedScope] = useState(scopeId)
  const [outputOpen, setOutputOpen] = useState(false)
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [selectedRepo, setSelectedRepo] = useState('')
  const [selectedProfile, setSelectedProfile] = useState('')
  const [turnPrompt, setTurnPrompt] = useState('')
  const [actionError, setActionError] = useState<string | null>(null)
  const outputToggle = useRef<HTMLButtonElement>(null)

  // A new owner generation drops page-local panels before the next paint.
  // The URL keeps only opaque IDs as intent; no private content renders
  // without the current session's reads.
  if (renderedScope !== scopeId) {
    setRenderedScope(scopeId)
    setOutputOpen(false)
    setDetailsOpen(false)
  }

  const update = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(patch)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next)
  }

  const sessions = useQuery({
    queryKey: scopeKey(scope, 'ide-sessions'),
    queryFn: ({ signal }) => fetchIdeSessions(scope.workspaceId, signal),
    enabled: Boolean(token),
    retry: false,
  })
  const options = useQuery({
    queryKey: scopeKey(scope, 'ide-options'),
    queryFn: ({ signal }) => fetchIdeOptions(signal),
    enabled: Boolean(token),
    retry: false,
  })
  const session = useQuery({
    queryKey: scopeKey(scope, 'ide-session', requestedSessionId),
    queryFn: ({ signal }) =>
      fetchIdeSession(scope.workspaceId, requestedSessionId as string, signal),
    enabled: Boolean(token && requestedSessionId),
    refetchInterval: (query) => {
      const conn = query.state.data?.connection
      return conn === 'running' || conn === 'starting' || conn === 'stopping' ? 2000 : false
    },
    retry: false,
  })
  const changes = useQuery({
    queryKey: [...scopeKey(scope, 'ide-changes', requestedSessionId), session.data?.generation ?? 0],
    queryFn: ({ signal }) => fetchIdeChanges(scope.workspaceId, requestedSessionId as string, signal),
    enabled: Boolean(token && requestedSessionId && session.isSuccess),
    refetchInterval: session.data?.connection === 'running' ? 2000 : false,
    retry: false,
  })
  const events = useQuery({
    queryKey: [...scopeKey(scope, 'ide-events', requestedSessionId), session.data?.generation ?? 0],
    queryFn: ({ signal }) =>
      fetchIdeEvents(scope.workspaceId, requestedSessionId as string, 0, 200, signal),
    enabled: Boolean(token && requestedSessionId && session.isSuccess),
    refetchInterval:
      session.data?.connection === 'running' || session.data?.connection === 'stopping'
        ? 2000
        : false,
    retry: false,
  })
  const fileDiff = useQuery({
    queryKey: [
      ...scopeKey(scope, 'ide-diff', requestedSessionId),
      requestedFile,
      session.data?.generation ?? 0,
    ],
    queryFn: ({ signal }) =>
      fetchIdeDiff(scope.workspaceId, requestedSessionId as string, requestedFile ?? '', signal),
    enabled: Boolean(token && requestedSessionId && requestedFile && session.isSuccess),
    retry: false,
  })

  const availableRepos = (options.data?.repositories ?? []).filter((r) => r.available)
  const profileChoices = options.data?.profiles ?? []
  const activeRepo = selectedRepo || availableRepos[0]?.id || ''
  const activeProfile = selectedProfile || profileChoices[0]?.id || ''

  const createSessionMutation = useMutation({
    mutationFn: () => createIdeSession(scope.workspaceId, activeRepo, activeProfile),
    onSuccess: (res) => {
      setActionError(null)
      void sessions.refetch()
      update({ session: res.session.id, file: null })
    },
    onError: (err) => setActionError(ideProblem(err).message),
  })

  const submitTurnMutation = useMutation({
    mutationFn: (prompt: string) =>
      submitIdeTurn(scope.workspaceId, requestedSessionId as string, prompt),
    onSuccess: () => {
      setActionError(null)
      setTurnPrompt('')
      setOutputOpen(true)
      void session.refetch()
      void events.refetch()
      void changes.refetch()
    },
    onError: (err) => setActionError(ideProblem(err).message),
  })

  const stopSessionMutation = useMutation({
    mutationFn: () => stopIdeSession(scope.workspaceId, requestedSessionId as string),
    onSuccess: () => {
      setActionError(null)
      void session.refetch()
      void events.refetch()
    },
    onError: (err) => setActionError(ideProblem(err).message),
  })

  const closeSessionMutation = useMutation({
    mutationFn: () => closeIdeSession(scope.workspaceId, requestedSessionId as string),
    onSuccess: () => {
      setActionError(null)
      void sessions.refetch()
      void session.refetch()
    },
    onError: (err) => setActionError(ideProblem(err).message),
  })

  const sendToForgeMutation = useMutation({
    mutationFn: () => {
      const current = session.data
      if (!current) throw new Error('No active session')
      const files = changedFiles.slice(0, 20)
      const testPaths = changedFiles.filter((f) => f.startsWith('tests/')).slice(0, 10)
      const branch = `ide/${current.id}`
      return submitForgeJob(csrf, {
        request_id: `ide-forge-${current.id}-g${current.generation}`,
        title: `IDE ${current.repository_id}: ${files[0] ?? current.id}`,
        task: `Review and gate changes from IDE session ${current.id} (branch ${branch}) in ${current.repository_id}.${files.length ? ` Changed files: ${files.join(', ')}.` : ''}`,
        scope: 'code',
        base_ref: branch,
        ...(testPaths.length
          ? {
              authorize_code: true,
              test_paths: testPaths,
              acceptance: [`Verify changes on branch ${branch}`],
            }
          : {}),
      })
    },
    onSuccess: (res) => {
      setActionError(null)
      void navigate(`/build?tab=forge&job=${encodeURIComponent(res.job.job_id)}`)
    },
    onError: (err) => setActionError(ideProblem(err).message),
  })

  const sessionRows = sessions.data?.sessions ?? []
  const visibleSessions = sessionRows.slice(0, MAX_SESSIONS)
  const changedFiles = changes.data?.files ?? []
  const visibleFiles = changedFiles.slice(0, MAX_CHANGED_FILES)
  const listed = requestedSessionId
    ? (sessionRows.find((row) => row.id === requestedSessionId) ?? null)
    : null
  const unlisted =
    Boolean(requestedSessionId) &&
    !listed &&
    sessions.isSuccess &&
    !sessions.error
  const fileInChangeSet = requestedFile ? changedFiles.includes(requestedFile) : false

  const eventsText = sanitizeWorkbenchText((events.data?.events ?? []).map(eventLine).join('\n'), {
    maxLines: WORKBENCH_LIMITS.outputLines,
    maxChars: WORKBENCH_LIMITS.outputChars,
  })
  const outputState = !requestedSessionId
    ? 'No session is selected; there is no output to read.'
    : !token
      ? 'Locked: unlock to read session output.'
      : events.isPending
        ? 'Reading the bounded event window…'
        : events.error
          ? ideProblem(events.error).message
          : eventsText.text || 'The event window is empty for this session.'

  const sessionProblem = session.error ? ideProblem(session.error) : null
  const sessionsProblem = sessions.error ? ideProblem(sessions.error) : null
  const optionsProblem = options.error ? ideProblem(options.error) : null

  const fetchedAt = (updatedAt: number) =>
    updatedAt ? formatDateTime(new Date(updatedAt).toISOString(), true) : null

  return (
    <div className="flex min-h-0 flex-col gap-3" data-testid="ide-workbench">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <nav aria-label="Breadcrumb" className="min-w-0">
          <ol className="flex min-w-0 items-center gap-1 text-xs text-text-3">
            <li>
              <Link className="mc-link" to="/ide">
                IDE
              </Link>
            </li>
            {session.data ? (
              <>
                <li aria-hidden="true">/</li>
                <li className="truncate">{label(session.data.repository_id, 32)}</li>
                <li aria-hidden="true">/</li>
                <li className="mc-value truncate">{shortId(session.data.id)}</li>
              </>
            ) : null}
            {requestedFile ? (
              <>
                <li aria-hidden="true">/</li>
                <li aria-current="page" className="truncate text-text-1">
                  {label(requestedFile.split(/[\\/]/).filter(Boolean).pop() || requestedFile, 48)}
                </li>
              </>
            ) : (
              <li aria-current="page" className="truncate text-text-1">
                {session.data ? 'Session' : 'Repository overview'}
              </li>
            )}
          </ol>
        </nav>
        <Badge tone="muted">Read-only workbench</Badge>
      </div>

      <div className="flex min-h-0 flex-col gap-3 lg:flex-row">
        <aside
          aria-labelledby="ide-explorer-title"
          className={`mc-panel min-w-0 flex-none p-4 lg:w-64 ${requestedSessionId ? 'hidden lg:block' : ''}`}
          data-testid="ide-explorer"
        >
          <div className="flex items-center justify-between gap-2">
            <h2 id="ide-explorer-title" className="mc-section-title">
              Explorer
            </h2>
            {token ? (
              <button
                type="button"
                className="mc-icon-btn"
                aria-label="Refresh sessions"
                onClick={() => void sessions.refetch()}
              >
                <RefreshCw
                  size={12}
                  aria-hidden="true"
                  className={sessions.isFetching ? 'animate-spin' : undefined}
                />
              </button>
            ) : null}
          </div>

          <section className="mt-4" aria-labelledby="ide-sessions-title">
            <h3 id="ide-sessions-title" className="mc-meta">
              Sessions
            </h3>
            {!token ? (
              <div className="mt-2 text-xs leading-relaxed text-text-2" data-testid="ide-sessions-locked">
                Sessions need the owner token.{' '}
                <Link className="mc-link" to="/settings">
                  Unlock sessions in Settings
                </Link>
                .
              </div>
            ) : sessions.isPending ? (
              <LoadingBlock label="Loading sessions…" />
            ) : sessionsProblem ? (
              <div className="mt-2">
                <ErrorBlock
                  title="Sessions unavailable"
                  detail={label(sessionsProblem.message, 200)}
                  onRetry={() => void sessions.refetch()}
                />
              </div>
            ) : sessionRows.length === 0 ? (
              <p className="mt-2 text-xs leading-relaxed text-text-2">
                No IDE sessions yet. A session is created by the IDE service when development work
                starts; this workbench only reads them.
              </p>
            ) : (
              <ul className="mt-2 space-y-0.5" aria-label="IDE sessions" data-testid="ide-sessions-list">
                {visibleSessions.map((row) => {
                  const active = row.id === requestedSessionId
                  return (
                    <li key={row.id}>
                      <button
                        type="button"
                        data-session-id={row.id}
                        aria-pressed={active}
                        className={`flex min-h-8 w-full min-w-0 flex-col rounded-control px-2 py-1 text-left text-xs ${
                          active ? 'bg-signal-dim text-text-1' : 'text-text-2 hover:bg-ink-3'
                        }`}
                        onClick={() => update({ session: row.id, file: null })}
                      >
                        <span className="mc-value w-full truncate">{label(row.repository_id, 32)}</span>
                        <span className="mc-meta truncate">
                          {shortId(row.id)} · {label(row.connection, 16)} · g{row.generation}
                        </span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
            {sessionRows.length > MAX_SESSIONS ? (
              <p className="mc-caption mt-2" data-testid="ide-sessions-window">
                Showing {MAX_SESSIONS} of {sessionRows.length} loaded sessions.
              </p>
            ) : null}
            {fetchedAt(sessions.dataUpdatedAt) ? (
              <p className="mc-caption mt-1" data-testid="ide-sessions-meta">
                Fetched {fetchedAt(sessions.dataUpdatedAt)} · {sessionRows.length} loaded
              </p>
            ) : null}
          </section>
        </aside>

        <section
          aria-labelledby="ide-preview-title"
          className="mc-panel min-w-0 flex-1 p-5"
          data-testid="ide-preview"
        >
          {requestedSessionId ? (
            <button
              type="button"
              className="mc-btn mb-3 lg:hidden"
              data-testid="ide-back"
              onClick={() => update({ session: null, file: null })}
            >
              <ArrowLeft size={13} aria-hidden="true" /> Back to sessions
            </button>
          ) : null}

          {!requestedSessionId ? (
            <div data-testid="ide-overview">
              <h2 id="ide-preview-title" className="mc-section-title">
                Repository overview
              </h2>
              <p className="mc-caption mt-1">
                What this workbench can read right now, and where each record actually lives.
              </p>

              {!token ? (
                <div className="mt-4">
                  <Notice tone="info">
                    The IDE service needs the owner token.{' '}
                    <Link className="mc-link" to="/settings">
                      Unlock in Settings
                    </Link>{' '}
                    to read sessions, changed paths and bounded output.
                  </Notice>
                </div>
              ) : options.isPending ? (
                <LoadingBlock label="Reading IDE options…" />
              ) : optionsProblem ? (
                <div className="mt-4">
                  <Notice tone="warning">
                    {label(optionsProblem.message, 200)} No repository or profile is assumed.{' '}
                    <Link className="mc-link" to="/forge">
                      Open Forge
                    </Link>{' '}
                    to inspect repository maps meanwhile.
                  </Notice>
                </div>
              ) : (
                <div className="mt-4 space-y-3">
                  {options.data?.reason ? (
                    <Notice tone="warning">
                      The IDE service reports <span className="mc-value">{label(options.data.reason, 80)}</span>.
                      No repository is assumed available.
                    </Notice>
                  ) : null}
                  <div>
                    <div className="mc-meta mb-1">Approved repositories</div>
                    {options.data?.repositories.length ? (
                      <ul className="divide-y divide-line">
                        {options.data.repositories.map((repo) => (
                          <li key={repo.id} className="flex items-center justify-between gap-2 py-2">
                            <span className="mc-value text-xs text-text-1">{label(repo.id, 80)}</span>
                            <Badge tone={repo.available ? 'green' : 'muted'}>
                              {repo.available ? 'Available' : 'Unavailable'}
                            </Badge>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mc-caption">No approved repository is registered.</p>
                    )}
                  </div>
                  <div>
                    <div className="mc-meta mb-1">Approved profiles</div>
                    {options.data?.profiles.length ? (
                      <ul className="divide-y divide-line">
                        {options.data.profiles.map((profile) => (
                          <li key={profile.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                            <span className="mc-value text-xs text-text-1">{label(profile.id, 48)}</span>
                            <span className="mc-caption">
                              {label(profile.executor, 24)} · {label(profile.adapter || 'no adapter', 32)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="mc-caption">No launch profile is registered.</p>
                    )}
                  </div>
                  {availableRepos.length > 0 && profileChoices.length > 0 ? (
                    <form
                      className="mt-4 rounded-control border border-line bg-ink-2 p-3"
                      data-testid="ide-create-form"
                      onSubmit={(e) => {
                        e.preventDefault()
                        createSessionMutation.mutate()
                      }}
                    >
                      <div className="mc-meta mb-2">Start coding session</div>
                      <div className="flex flex-wrap items-end gap-2">
                        <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs text-text-2">
                          Repository
                          <select
                            aria-label="IDE repository"
                            className="mc-input"
                            value={activeRepo}
                            onChange={(e) => setSelectedRepo(e.target.value)}
                          >
                            {availableRepos.map((r) => (
                              <option key={r.id} value={r.id}>
                                {r.id}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs text-text-2">
                          Profile
                          <select
                            aria-label="IDE profile"
                            className="mc-input"
                            value={activeProfile}
                            onChange={(e) => setSelectedProfile(e.target.value)}
                          >
                            {profileChoices.map((p) => (
                              <option key={p.id} value={p.id}>
                                {p.id} ({p.executor})
                              </option>
                            ))}
                          </select>
                        </label>
                        <button
                          type="submit"
                          className="mc-btn"
                          disabled={createSessionMutation.isPending}
                        >
                          {createSessionMutation.isPending ? 'Starting…' : 'Start session'}
                        </button>
                      </div>
                      {actionError ? (
                        <p className="mt-2 text-xs text-rose-400">{label(actionError, 200)}</p>
                      ) : null}
                    </form>
                  ) : null}
                </div>
              )}

              <ul className="mt-4 divide-y divide-line" data-testid="ide-overview-sources">
                <li className="flex flex-wrap items-center justify-between gap-2 py-3">
                  <div className="min-w-0">
                    <div className="text-sm text-text-1">File contents</div>
                    <div className="mc-caption">
                      The IDE service exposes changed paths and session output. It does not expose
                      file contents, so no editor is shown.
                    </div>
                  </div>
                  <Badge tone="muted">Unavailable</Badge>
                </li>
                <li className="flex flex-wrap items-center justify-between gap-2 py-3">
                  <div className="min-w-0">
                    <div className="text-sm text-text-1">Repository map metadata</div>
                    <div className="mc-caption">
                      Job-scoped snapshot with paths, symbols and relationships.{' '}
                      <Link className="mc-link" to="/forge">
                        Open Forge
                      </Link>
                    </div>
                  </div>
                  <Badge tone="muted">Available with a job</Badge>
                </li>
                <li className="flex flex-wrap items-center justify-between gap-2 py-3">
                  <div className="min-w-0">
                    <div className="text-sm text-text-1">Coding receipts</div>
                    <div className="mc-caption">
                      Bounded task, objective status and checks.{' '}
                      <Link className="mc-link" to="/coding">
                        Open Coding
                      </Link>
                    </div>
                  </div>
                  <Badge tone="muted">Owner token required</Badge>
                </li>
                <li className="flex flex-wrap items-center justify-between gap-2 py-3">
                  <div className="min-w-0">
                    <div className="text-sm text-text-1">Conversations</div>
                    <div className="mc-caption">
                      Durable sessions with receipts.{' '}
                      <Link className="mc-link" to="/threads">
                        Open Threads
                      </Link>
                    </div>
                  </div>
                  <Badge tone="muted">Owner token required</Badge>
                </li>
              </ul>

              <div className="mt-4">
                <Notice tone="info">
                  Editing, commands and terminals are not part of this workbench. A file preview
                  appears only after the server publishes a reviewed, path-constrained read
                  contract.
                </Notice>
              </div>
            </div>
          ) : !token ? (
            <div data-testid="ide-session-locked">
              <h2 id="ide-preview-title" className="mc-section-title">
                Session locked
              </h2>
              <Notice tone="info">
                The owner token is needed to read this session.{' '}
                <Link className="mc-link" to="/settings">
                  Unlock in Settings
                </Link>
                . The session ID stays in the address bar; nothing is read until the token is
                verified.
              </Notice>
            </div>
          ) : session.isPending ? (
            <LoadingBlock label="Reading session…" />
          ) : sessionProblem ? (
            <div data-testid="ide-session-problem">
              <h2 id="ide-preview-title" className="mc-section-title">
                Session unavailable
              </h2>
              <Notice tone="warning">
                {label(sessionProblem.message, 200)} This session is not opened for the current
                owner and workspace; no output or changed path is requested.
              </Notice>
              <button
                type="button"
                className="mc-btn mt-3"
                onClick={() => update({ session: null, file: null })}
              >
                Back to sessions
              </button>
            </div>
          ) : session.data ? (
            <div data-testid="ide-session-preview">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <h2 id="ide-preview-title" className="mc-section-title break-words">
                    {label(session.data.repository_id, 80)} · {shortId(session.data.id)}
                  </h2>
                  <p className="mc-caption mt-1">
                    Read-only session metadata from the owner IDE service.
                  </p>
                </div>
                <div className="flex flex-wrap gap-1">
                  <Badge tone="muted">{label(session.data.connection, 24)}</Badge>
                  <Badge tone="muted">{label(session.data.interaction, 24)}</Badge>
                  <Badge tone="muted">evidence: {label(session.data.evidence, 16)}</Badge>
                </div>
              </div>

              {unlisted ? (
                <div className="mt-3">
                  <Notice tone="info">
                    Session <span className="mc-value">{shortId(requestedSessionId ?? '')}</span> is
                    not in the loaded directory. It is opened by ID; the server decides whether you
                    can read it.
                  </Notice>
                </div>
              ) : null}

              <dl className="mt-4 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
                <Row label="Session" value={label(session.data.id, WORKBENCH_LIMITS.field)} />
                <Row label="Repository" value={label(session.data.repository_id, WORKBENCH_LIMITS.field)} />
                <Row label="Profile" value={label(session.data.profile_id, WORKBENCH_LIMITS.field)} />
                <Row label="Executor" value={label(session.data.executor, WORKBENCH_LIMITS.field)} />
                <Row label="Base ref" value={label(session.data.base_ref, WORKBENCH_LIMITS.field)} />
                <Row label="Base commit" value={label(session.data.base_commit || 'not resolved', WORKBENCH_LIMITS.field)} />
                <Row label="Generation" value={String(session.data.generation)} />
                <Row label="Updated" value={label(session.data.updated_at, WORKBENCH_LIMITS.field)} />
              </dl>

              <div className="mt-4 flex flex-wrap gap-2">
                <button type="button" className="mc-btn" onClick={() => setDetailsOpen(true)}>
                  Session details
                </button>
                <button
                  type="button"
                  className="mc-btn"
                  onClick={() => {
                    void session.refetch()
                    void changes.refetch()
                    void events.refetch()
                  }}
                >
                  <RefreshCw size={13} aria-hidden="true" /> Refresh files and output
                </button>
                {session.data.connection !== 'exited' && session.data.connection !== 'stopping' ? (
                  <button
                    type="button"
                    className="mc-btn"
                    disabled={stopSessionMutation.isPending}
                    onClick={() => stopSessionMutation.mutate()}
                  >
                    {stopSessionMutation.isPending ? 'Stopping…' : 'Stop session'}
                  </button>
                ) : null}
                {session.data.connection !== 'exited' ? (
                  <button
                    type="button"
                    className="mc-btn"
                    disabled={closeSessionMutation.isPending}
                    onClick={() => closeSessionMutation.mutate()}
                  >
                    {closeSessionMutation.isPending ? 'Closing…' : 'Close & clean worktree'}
                  </button>
                ) : null}
                {changedFiles.length > 0 ? (
                  <button
                    type="button"
                    className="mc-btn mc-btn-primary"
                    disabled={sendToForgeMutation.isPending}
                    onClick={() => sendToForgeMutation.mutate()}
                  >
                    {sendToForgeMutation.isPending ? 'Sending…' : 'Send to Forge'}
                  </button>
                ) : null}
              </div>

              {session.data.connection !== 'exited' ? (
                <form
                  className="mt-4 rounded-control border border-line bg-ink-2 p-3"
                  data-testid="ide-turn-form"
                  onSubmit={(e) => {
                    e.preventDefault()
                    const trimmed = turnPrompt.trim()
                    if (trimmed) submitTurnMutation.mutate(trimmed)
                  }}
                >
                  <label className="flex flex-col gap-1 text-xs text-text-2">
                    Coding turn prompt
                    <textarea
                      aria-label="Coding turn prompt"
                      className="mc-input min-h-20 w-full resize-y"
                      placeholder="Describe the change or command to run in this session's worktree…"
                      value={turnPrompt}
                      onChange={(e) => setTurnPrompt(e.target.value)}
                    />
                  </label>
                  <div className="mt-2 flex items-center justify-between gap-2">
                    <span className="mc-caption">
                      Runs in the isolated worktree; output streams to Checks / Output.
                    </span>
                    <button
                      type="submit"
                      className="mc-btn"
                      disabled={submitTurnMutation.isPending || !turnPrompt.trim()}
                    >
                      {submitTurnMutation.isPending ? 'Sending…' : 'Send turn'}
                    </button>
                  </div>
                  {actionError ? (
                    <p className="mt-2 text-xs text-rose-400">{label(actionError, 200)}</p>
                  ) : null}
                </form>
              ) : null}

              {requestedFile ? (
                <section
                  aria-labelledby="ide-file-title"
                  className="mt-5 border-t border-line pt-4"
                  data-testid="ide-file-preview"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 id="ide-file-title" className="mc-card-title break-all">
                      {label(requestedFile, 240)}
                    </h3>
                    <Badge tone={fileInChangeSet ? 'green' : 'amber'}>
                      {fileInChangeSet ? 'In change set' : 'Not in change set'}
                    </Badge>
                  </div>
                  <p className="mc-caption mt-1">
                    Changed path reported by the session worktree.
                  </p>
                  {fileDiff.isPending ? (
                    <p className="mc-caption mt-3">Loading diff…</p>
                  ) : fileDiff.error ? (
                    <p className="mc-caption mt-3">{label(ideProblem(fileDiff.error).message, 200)}</p>
                  ) : (
                    <pre
                      className="mt-3 max-h-80 overflow-auto rounded-control border border-line bg-ink-1 p-3 font-mono text-xs text-text-1"
                      data-testid="ide-file-diff"
                    >
                      {sanitizeWorkbenchText(fileDiff.data?.diff || 'No diff recorded.', {
                        maxLines: WORKBENCH_LIMITS.outputLines,
                        maxChars: WORKBENCH_LIMITS.outputChars,
                      }).text}
                    </pre>
                  )}
                  <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
                    <Row label="Session" value={shortId(session.data.id)} />
                    <Row label="Generation" value={String(changes.data?.generation ?? session.data.generation)} />
                    <Row label="Owner" value="Current owner and workspace only" />
                    <Row label="Revision" value="Not selectable in this build" />
                  </dl>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button
                      type="button"
                      className="mc-btn"
                      onClick={() => update({ file: null })}
                    >
                      Back to session
                    </button>
                    <Link className="mc-btn" to="/forge">
                      Inspect repository maps in Forge
                    </Link>
                  </div>
                </section>
              ) : null}

              <section className="mt-5" aria-labelledby="ide-changes-title" data-testid="ide-changes">
                <div className="flex items-center justify-between gap-2">
                  <h3 id="ide-changes-title" className="mc-card-title">
                    Changed files
                  </h3>
                  <span className="mc-caption">
                    {changes.isPending
                      ? 'reading…'
                      : changes.error
                        ? 'unavailable'
                        : `${changedFiles.length} reported`}
                  </span>
                </div>
                {changes.error ? (
                  <div className="mt-2">
                    <ErrorBlock
                      title="Changed files unavailable"
                      detail={label(ideProblem(changes.error).message, 200)}
                      onRetry={() => void changes.refetch()}
                    />
                  </div>
                ) : changes.isPending ? (
                  <p className="mc-caption mt-2">Reading the session worktree…</p>
                ) : changedFiles.length === 0 ? (
                  <p className="mc-caption mt-2">No changed path is recorded for this session.</p>
                ) : (
                  <>
                    <ul className="mt-2 divide-y divide-line" aria-label="Changed files">
                      {visibleFiles.map((path) => {
                        const active = path === requestedFile
                        return (
                          <li key={path}>
                            <button
                              type="button"
                              data-file-path={path}
                              aria-pressed={active}
                              className={`flex min-h-8 w-full items-center gap-2 rounded-control px-2 py-1 text-left mc-value mc-text-xs ${
                                active ? 'bg-signal-dim text-text-1' : 'text-text-2 hover:bg-ink-3'
                              }`}
                              onClick={() => update({ file: path })}
                            >
                              {label(path, 240)}
                            </button>
                          </li>
                        )
                      })}
                    </ul>
                    {changedFiles.length > MAX_CHANGED_FILES ? (
                      <p className="mc-caption mt-1">
                        Showing {MAX_CHANGED_FILES} of {changedFiles.length} changed paths.
                      </p>
                    ) : null}
                    {requestedFile && !fileInChangeSet ? (
                      <p className="mc-caption mt-1" data-testid="ide-stale-file">
                        The requested path is not in the current change set. It may have been
                        reverted since the link was made; nothing is opened.
                      </p>
                    ) : null}
                    {fetchedAt(changes.dataUpdatedAt) ? (
                      <p className="mc-caption mt-1">Fetched {fetchedAt(changes.dataUpdatedAt)}</p>
                    ) : null}
                  </>
                )}
              </section>

              <p className="mc-caption mt-4">
                Turns, stop and terminal input are separate write contracts and are not offered in
                this read-only workbench.
              </p>
            </div>
          ) : null}
        </section>
      </div>

      <section className="mc-panel" aria-label="Checks and output" data-testid="ide-output-panel">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2">
          <button
            ref={outputToggle}
            type="button"
            className="mc-btn"
            aria-expanded={outputOpen}
            aria-controls="ide-output"
            onClick={() => setOutputOpen((open) => !open)}
          >
            Checks / Output
          </button>
          <span className="mc-meta">
            {requestedSessionId ? 'Bounded event window' : 'No session selected'}
          </span>
        </div>
        <div id="ide-output">
          {outputOpen ? (
            <div className="border-t border-line px-4 py-3">
              {requestedSessionId && events.data ? (
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <span className="mc-caption">
                    {events.data.events.length} events loaded · next after {events.data.next_after}
                  </span>
                  <button
                    type="button"
                    className="mc-btn"
                    onClick={() => void events.refetch()}
                  >
                    <RefreshCw size={12} aria-hidden="true" /> Refresh output
                  </button>
                </div>
              ) : null}
              {events.data?.truncated ? (
                <Notice tone="warning">
                  Older output was pruned by the server. This is a bounded reconnect window, not
                  the full history.
                </Notice>
              ) : null}
              <pre
                tabIndex={0}
                aria-label="Workbench output"
                className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap mc-value mc-text-xs text-text-2"
                onKeyDown={(event) => {
                  if (event.key !== 'Escape') return
                  event.preventDefault()
                  setOutputOpen(false)
                  outputToggle.current?.focus()
                }}
              >
                {outputState}
              </pre>
              {eventsText.truncated ? (
                <p className="mc-caption mt-1">
                  Display is bounded to {WORKBENCH_LIMITS.outputLines} lines /{' '}
                  {WORKBENCH_LIMITS.outputChars} characters; the event window above remains the
                  source.
                </p>
              ) : null}
              <p className="mc-caption mt-1">
                Output is plain text: terminal control sequences are removed before rendering.
              </p>
            </div>
          ) : null}
        </div>
      </section>

      <Inspector
        open={Boolean(detailsOpen && session.data)}
        docked
        title="Session details"
        testId="ide-session-inspector"
        onClose={() => setDetailsOpen(false)}
      >
        {session.data ? (
          <div data-testid="ide-session-detail">
            <p className="mc-card-title break-all">{label(session.data.repository_id, 80)}</p>
            <dl className="mt-4 space-y-2">
              <Row label="Session" value={label(session.data.id, WORKBENCH_LIMITS.field)} />
              <Row label="Connection" value={label(session.data.connection, WORKBENCH_LIMITS.field)} />
              <Row label="Interaction" value={label(session.data.interaction, WORKBENCH_LIMITS.field)} />
              <Row label="Evidence" value={label(session.data.evidence, WORKBENCH_LIMITS.field)} />
              <Row label="Adapter" value={`${label(session.data.adapter, 32)} ${label(session.data.adapter_version, 16)}`} />
              <Row label="Profile revision" value={String(session.data.profile_revision)} />
              <Row label="Created" value={label(session.data.created_at, WORKBENCH_LIMITS.field)} />
            </dl>
            <p className="mc-caption mt-4">
              The worktree reference is a server-side path and is deliberately not shown. The exact
              session ID above is the selection identity.
            </p>
            <Link className="mc-btn mt-3" to="/coding">
              Open Coding
            </Link>
          </div>
        ) : null}
      </Inspector>
    </div>
  )
}
