/*
  Coding workspace (R08) - a T3 Code-inspired agent workspace.

  Layout at 1200 px and above: the authorized session list, the task brief
  with its bounded work record, and the change/receipt column. Between 768
  and 1199 px the details switch through Brief / Change / Receipt. Below
  768 px one pane at a time with an explicit Back to the session list.

  This page adds no chat backend. It reads the owner-pilot coding endpoints
  and the owner thread list, and every state it shows is one the server
  reported: no percentages, no invented events, and never a green success for
  an unverified or missing receipt. A task link (?task=) is intent only - the
  shared selection model validates it and the shared inspector explains links
  that cannot open, while the server still authorizes the record.
*/

import { useCallback, useState, type FormEvent } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, Code, Copy, Lock } from 'lucide-react'
import {
  fetchCodingReceipt,
  fetchCodingStatus,
  fetchThreads,
  isPilotAuthFailure,
  pilotErrorMessage,
  submitCodingTask,
  useCsrf,
  type CodingReceiptView,
  type CodingStatus,
} from '../api/pilot'
import { currentCacheScope } from '../api/client'
import { useTaskSettle } from '../api/useTaskSettle'
import { SessionList } from '../components/coding/SessionList'
import { ChangeSection, HashValue, ReceiptSection } from '../components/coding/TaskDetails'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useAuth } from '../stores/auth'
import { Badge, EmptyState, Notice, Row, ToggleGroup } from '../components/ui'
import { useToast } from '../components/toast'
import type { Tone } from '../components/tones'
import { formatWhen, shortValue, taskPhase, type TaskPhase } from '../lib/coding'
import { selectionForLocation } from '../lib/surfaces'
import { LockedPanel } from './Locked'
import { LoadingBlock, PilotErrorNote, PilotGate } from './PilotShared'

type DetailPane = 'brief' | 'change' | 'receipt'

const DETAIL_PANES: { key: DetailPane; label: string }[] = [
  { key: 'brief', label: 'Brief' },
  { key: 'change', label: 'Change' },
  { key: 'receipt', label: 'Receipt' },
]

/** Minimal pilot-config fragment for the bounded coding fixture. */
const CODING_CONFIG_SNIPPET = String.raw`"coding": {
  "repo": "C:\\path\\to\\fixture-repository"
}`

export function CodingPage() {
  const scope = useScope()
  // One mount per authority scope: a workspace switch or token change drops
  // every selection, draft and observed task instead of reusing them.
  return <CodingWorkspace key={`${scope.session}|${scope.workspace}`} />
}

function CodingWorkspace() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const csrf = useCsrf()
  const toast = useToast()
  const location = useLocation()
  const [params, setParams] = useSearchParams()

  const selection = selectionForLocation(location.pathname, location.search, {
    ownerToken: Boolean(token),
  }).selection
  const selectedTaskId = selection?.kind === 'task' ? selection.id : null

  const [threadId, setThreadId] = useState('')
  const [requestId, setRequestId] = useState(() => `ui-${Date.now().toString(36)}`)
  const [taskText, setTaskText] = useState('Set x to integer 2')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [pane, setPane] = useState<DetailPane>('brief')
  const [mobileView, setMobileView] = useState<'sessions' | 'workspace'>(() =>
    selectedTaskId || !window.matchMedia('(max-width: 767px)').matches
      ? 'workspace'
      : 'sessions',
  )

  const status = useQuery({
    queryKey: scopeKey(scope, 'pilot-coding-status'),
    queryFn: () => fetchCodingStatus(csrf),
    enabled: Boolean(token),
    refetchInterval: 30_000,
  })

  const threads = useQuery({
    queryKey: scopeKey(scope, 'pilot-threads'),
    queryFn: () => fetchThreads(csrf),
    enabled: Boolean(token),
    refetchInterval: 15_000,
  })

  const handleAuthFailure = useCallback(
    (message: string) => {
      setAuthNotice(message)
      setOwnerToken(null)
    },
    [setAuthNotice, setOwnerToken],
  )

  const settleReceipt = useCallback(
    (id: string) => fetchCodingReceipt(csrf, id),
    [csrf],
  )

  const {
    view,
    settled: receiptView,
    error: pollError,
  } = useTaskSettle<CodingReceiptView>({
    csrf,
    // Never request a private task while locked; the URL intent stays.
    taskId: token ? selectedTaskId : null,
    intervalMs: 1500,
    settle: settleReceipt,
    onAuthFailure: handleAuthFailure,
  })

  const copyConfigSnippet = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(CODING_CONFIG_SNIPPET)
      toast('Config snippet copied', 'success')
    } catch {
      toast('Copy failed - select the snippet and copy it manually.', 'danger')
    }
  }, [toast])

  const setParam = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value === null || value === '') next.delete(key)
    else next.set(key, value)
    setParams(next)
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const id = requestId.trim()
    const text = taskText.trim()
    if (!id || !threadId || !text || submitting || !csrf) return
    const scopeAtSubmit = currentCacheScope()
    setSubmitting(true)
    setSubmitError(null)
    setNotice(null)
    try {
      const next = await submitCodingTask(csrf, {
        request_id: id,
        thread_id: threadId,
        profile_id: 'literal-assignment-v1',
        task: text,
      })
      if (currentCacheScope() !== scopeAtSubmit) return
      // A retry reuses the same request ID until the server accepts it; a
      // new ID is minted only after an acknowledged submission.
      setRequestId(`ui-${Date.now().toString(36)}`)
      setNotice(
        next.replayed
          ? `Replayed: request ${id} already produced this coding task.`
          : `Coding task ${next.task_id} accepted.`,
      )
      setParam('task', next.task_id)
      setPane('receipt')
      toast('Coding task submitted', 'success')
    } catch (err) {
      if (currentCacheScope() !== scopeAtSubmit) return
      if (isPilotAuthFailure(err)) handleAuthFailure(pilotErrorMessage(err))
      setSubmitError(pilotErrorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }

  const threadList = threads.data?.threads ?? []
  const selectedThread = threadList.find((thread) => thread.id === threadId) ?? null
  const available = status.data?.available ?? false
  const phase = taskPhase(view)
  const tone = phaseTone(phase, receiptView)
  const taskTitle = selectedTaskId
    ? `Task ${shortValue(selectedTaskId, 10)}`
    : (selectedThread?.title ?? 'Coding workspace')

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PilotGate>
        {status.isPending ? (
          <div className="mc-panel mb-3">
            <LoadingBlock label="Checking coding availability…" />
          </div>
        ) : status.isError ? (
          <div className="mc-panel mb-3 space-y-2 p-4">
            <PilotErrorNote error={status.error} />
            <button type="button" className="mc-btn" onClick={() => void status.refetch()}>
              Retry availability check
            </button>
          </div>
        ) : status.data && !available ? (
          <div className="mb-3">
            <UnavailablePanel status={status.data} onCopy={copyConfigSnippet} />
          </div>
        ) : null}
        <div className="flex min-h-0 flex-1 flex-col gap-3 md:flex-row">
          <div
            className={`flex min-h-0 flex-col md:w-[260px] md:flex-none ${
              mobileView === 'workspace' ? 'max-md:hidden' : ''
            }`}
          >
            <SessionList
              threads={threadList}
              loading={threads.isPending}
              error={threads.isError ? pilotErrorMessage(threads.error) : null}
              updatedAt={threads.dataUpdatedAt || null}
              refreshing={threads.isFetching}
              selectedId={threadId}
              onSelect={(id) => {
                setThreadId(id)
                setMobileView('workspace')
              }}
              onRefresh={() => void threads.refetch()}
            />
          </div>

          <div
            className={`flex min-h-0 min-w-0 flex-1 flex-col gap-3 ${
              mobileView === 'sessions' ? 'max-md:hidden' : ''
            }`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="mc-btn md:hidden"
                onClick={() => setMobileView('sessions')}
              >
                <ArrowLeft size={13} aria-hidden="true" /> Back
              </button>
              <h2
                data-testid="coding-workspace-title"
                className="mc-card-title min-w-0 break-words"
              >
                {taskTitle}
                {selectedTaskId ? (
                  <span className="sr-only"> (full task ID: {selectedTaskId})</span>
                ) : null}
              </h2>
              {view ? <Badge tone={tone}>{view.state}</Badge> : null}
              {view ? <span className="mc-caption">{phase.label}</span> : null}
            </div>

            {phase.kind === 'uncertain' ? <Notice tone="warning">{phase.detail}</Notice> : null}

            <div className="wide:hidden">
              <ToggleGroup
                ariaLabel="Coding detail"
                items={DETAIL_PANES}
                value={pane}
                onChange={setPane}
              />
            </div>

            <div className="flex min-h-0 flex-1 flex-col gap-3 wide:flex-row">
              <div className="min-w-0 flex-1 space-y-3 pb-16 wide:pb-0">
                <section
                  aria-label="Task brief"
                  className={`space-y-3 ${pane === 'brief' ? '' : 'max-wide:hidden'}`}
                >
                  {available ? (
                    <section aria-label="Coding request" className="mc-panel p-4">
                      <div className="mb-2 flex items-center gap-2">
                        <Code size={14} aria-hidden="true" className="text-text-3" />
                        <h3 className="mc-card-title">
                          {view ? 'Follow-up request' : 'Request'}
                        </h3>
                        <span className="mc-meta ml-auto">literal-assignment-v1</span>
                      </div>
                      <p className="mc-caption mb-3">
                        This profile makes exactly one bounded edit to m.py (baseline x = 1) in
                        the fixture repository, with one model call. It runs no tests and grants
                        no release authority.
                      </p>

                      <form className="space-y-3" onSubmit={(event) => void submit(event)}>
                        <div>
                          <div className="mc-label">Session</div>
                          {selectedThread ? (
                            <>
                              <p className="break-words text-sm text-text-1">
                                {selectedThread.title}
                              </p>
                              <p className="mc-caption">
                                Thread <HashValue value={selectedThread.id} label="thread ID" />
                              </p>
                            </>
                          ) : (
                            <p className="text-xs text-amber">
                              Select a session on the left to scope this request.
                            </p>
                          )}
                          <button
                            type="button"
                            className="mc-btn mt-2 md:hidden"
                            onClick={() => setMobileView('sessions')}
                          >
                            Change session
                          </button>
                        </div>

                        <div>
                          <label htmlFor="coding-task" className="mc-label mb-1 block">
                            Request
                          </label>
                          <textarea
                            id="coding-task"
                            className="mc-input"
                            rows={4}
                            value={taskText}
                            onChange={(event) => setTaskText(event.target.value)}
                            maxLength={8000}
                            autoComplete="off"
                          />
                          <p className="mt-1 mc-text-xs text-text-3">
                            The planner must propose exactly one bounded edit to m.py.
                          </p>
                        </div>

                        {!requestId.trim() ? (
                          <p role="status" className="mc-text-xs text-amber">
                            Request ID is required to submit - open “Advanced - request ID”
                            below.
                          </p>
                        ) : null}
                        <details>
                          <summary className="mc-meta flex min-h-6 cursor-pointer items-center py-1">
                            Advanced - request ID
                          </summary>
                          <div className="mt-2">
                            <label htmlFor="coding-request" className="mc-label mb-1 block">
                              Request ID
                            </label>
                            <input
                              id="coding-request"
                              className="mc-input"
                              value={requestId}
                              onChange={(event) => setRequestId(event.target.value)}
                              maxLength={128}
                              autoComplete="off"
                            />
                            <p className="mt-1 mc-text-xs text-text-3">
                              A failed submission keeps this ID, so a retry repeats the exact
                              request instead of creating a second task.
                            </p>
                          </div>
                        </details>

                        <button
                          type="submit"
                          className="mc-btn mc-btn-primary w-full justify-center"
                          aria-busy={submitting}
                          disabled={
                            submitting ||
                            !csrf ||
                            !threadId ||
                            !requestId.trim() ||
                            !taskText.trim()
                          }
                        >
                          <Code size={13} aria-hidden="true" /> Submit coding task
                        </button>
                      </form>

                      {submitError ? (
                        <div className="mt-3" role="alert">
                          <Notice tone="danger">{submitError}</Notice>
                        </div>
                      ) : null}
                      {notice ? (
                        <div className="mt-3">
                          <Notice tone="success">{notice}</Notice>
                        </div>
                      ) : null}
                    </section>
                  ) : null}

                  <section aria-labelledby="coding-activity" className="mc-panel p-4">
                    <h3 id="coding-activity" className="mc-card-title">
                      Activity
                    </h3>
                    <p className="mc-caption mt-1">
                      Observed by this page from server responses. Bounded to the current task;
                      no progress estimate is invented.
                    </p>
                    {view ? (
                      <dl className="mt-3 space-y-1.5">
                        <Row label="Session">{selectedThread?.title ?? 'not selected'}</Row>
                        <Row label="Task">
                          <HashValue value={view.task_id} label="task ID" />
                        </Row>
                        <Row label="Request">
                          <HashValue value={view.request_id} label="request ID" />
                        </Row>
                        <Row label="Thread (server)">
                          <HashValue value={view.thread_id} label="thread ID" />
                        </Row>
                        <Row label="State">
                          {view.state} · {phase.label}
                        </Row>
                        <Row label="Server updated">{formatWhen(view.updated_at)}</Row>
                        <Row label="Working agent">
                          <HashValue
                            value={receiptView?.receipt?.binding.runtime_agent_id ?? null}
                            label="runtime agent ID"
                          />
                        </Row>
                        <Row label="Usage">
                          {`${view.usage.model_attempts} model / ${view.usage.tool_attempts} tool attempts`}
                        </Row>
                        {pollError ? <Row label="Last error">{explainTaskError(pollError)}</Row> : null}
                      </dl>
                    ) : (
                      <EmptyState
                        title="No task activity yet"
                        detail="Submit a request or open a task link to watch it here."
                      />
                    )}
                  </section>
                </section>
              </div>

              <div className="flex flex-col gap-3 wide:w-[360px] wide:flex-none">
                <section
                  aria-label="Change details"
                  className={`${pane === 'change' ? '' : 'max-wide:hidden'}`}
                >
                  <div className="mc-panel p-4">
                    <ChangeSection view={view} receipt={receiptView} />
                  </div>
                </section>
                <section
                  aria-label="Receipt details"
                  className={`${pane === 'receipt' ? '' : 'max-wide:hidden'}`}
                >
                  <div className="mc-panel p-4">
                    <ReceiptSection
                      view={view}
                      receipt={receiptView}
                      error={pollError ? explainTaskError(pollError) : null}
                    />
                  </div>
                </section>
              </div>
            </div>
          </div>
        </div>
      </PilotGate>
    </div>
  )
}

/** Overall tone for the task chip: only a passed objective may read green. */
function phaseTone(phase: TaskPhase, receipt: CodingReceiptView | null): Tone {
  if (phase.kind === 'uncertain') return 'amber'
  if (phase.kind === 'completed') {
    const objective = receipt?.receipt?.objective_status ?? receipt?.objective_status
    return objective === 'passed' ? 'green' : 'amber'
  }
  if (phase.kind === 'failed' || phase.kind === 'denied') return 'red'
  if (phase.kind === 'cancelled') return 'muted'
  if (phase.kind === 'queued' || phase.kind === 'running') return 'signal'
  return 'neutral'
}

/** A pilot error message as a plain-language cause, keeping the status code. */
function explainTaskError(message: string): string {
  const status = /^(\d{3}):/.exec(message)?.[1]
  if (status === '401') return 'The owner token was rejected (401). Unlock again in Settings.'
  if (status === '403') {
    return 'The server denied this task for the current workspace or session (403).'
  }
  if (status === '404') return 'No task with this ID is available to this owner (404).'
  if (/timed out/i.test(message)) return `${message} Reopen the task to check again.`
  return message
}

function UnavailablePanel({ status, onCopy }: { status: CodingStatus; onCopy: () => void }) {
  const notConfigured = status.reason === 'not_configured'
  const needs = [
    {
      label: 'Coding executor configured',
      state: notConfigured ? 'missing' : 'reported not ready',
      hint: 'Add the coding section to the pilot config, then restart the server.',
    },
    {
      label: 'Fixture repository initialized',
      state: notConfigured ? 'checked after the executor is configured' : 'not reported',
      hint: 'The fixture repository contains m.py with the baseline x = 1.',
    },
    {
      label: 'Reachable model provider',
      state: notConfigured ? 'checked after the executor is configured' : 'not reported',
      hint: 'The configured provider must be reachable for the one model call this fixture makes.',
    },
  ]

  return (
    <div className="space-y-3">
      <LockedPanel
        icon={Lock}
        title="Coding is unavailable"
        detail={
          notConfigured
            ? 'The coding executor is not configured on this server, so no coding task can be submitted. You can still read a task receipt by opening its link, and Threads stays usable.'
            : 'The coding executor is not ready on this server, so no coding task can be submitted. You can still read a task receipt by opening its link, and Threads stays usable.'
        }
        gates={[notConfigured ? 'coding executor not configured' : 'coding executor not ready']}
      />

      <section aria-labelledby="coding-unavailable-next" className="mc-panel p-4">
        <h3 id="coding-unavailable-next" className="mc-card-title">
          What you can do
        </h3>
        <p className="mc-caption mt-1">
          Reason reported by the server: <span className="mc-value">{status.reason}</span> ·
          profile <span className="mc-value">{status.profile_id ?? 'not reported'}</span>
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Link className="mc-btn mc-btn-primary" to="/threads">
            Open Threads
          </Link>
          <Link className="mc-btn" to="/settings">
            Review Settings
          </Link>
        </div>

        <details className="mt-4">
          <summary className="mc-meta flex min-h-6 cursor-pointer items-center py-1">
            Configuration details
          </summary>
          <div className="mt-3 space-y-4">
            <ul className="space-y-2">
              {needs.map((item) => (
                <li key={item.label} className="text-sm text-text-2">
                  <span className="font-medium text-text-1">
                    {item.label} - {item.state}
                  </span>
                  <span className="block text-xs leading-relaxed text-text-3">
                    {item.hint}
                  </span>
                </li>
              ))}
            </ul>
            <div>
              <div className="mc-meta mb-2">
                Required pilot config section (replace the repository path):
              </div>
              <pre className="mc-value mc-text-xs whitespace-pre-wrap rounded-control border border-line bg-ink-1 px-3 py-2 text-text-1">
                {CODING_CONFIG_SNIPPET}
              </pre>
              <p className="mt-2 text-xs leading-relaxed text-text-3">
                Use an absolute path outside the pilot data directory.
              </p>
              <button type="button" className="mc-btn mt-2" onClick={onCopy}>
                <Copy size={13} aria-hidden="true" /> Copy config snippet
              </button>
            </div>
            <p className="text-xs leading-relaxed text-text-3">
              Submit endpoint:{' '}
              <span className="mc-value">POST /api/pilot/coding-tasks</span>
            </p>
          </div>
        </details>
      </section>
    </div>
  )
}
