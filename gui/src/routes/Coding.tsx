import { useCallback, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Code, Copy, Lock } from 'lucide-react'
import {
  fetchCodingReceipt,
  fetchCodingStatus,
  fetchThreads,
  isPilotAuthFailure,
  pilotErrorMessage,
  submitCodingTask,
  useCsrf,
  type CodingReceiptView,
} from '../api/pilot'
import { currentCacheScope } from '../api/client'
import { useTaskSettle } from '../api/useTaskSettle'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useAuth } from '../stores/auth'
import { EmptyState, PageHeader, Panel } from '../components/ui'
import { useToast } from '../components/toast'
import { stateTone } from '../components/tones'
import { LockedPanel } from './Locked'
import { Chip, LoadingBlock, PanelRow, PilotErrorNote, PilotGate, StateChip } from './PilotShared'

/** Minimal pilot-config fragment for the bounded coding fixture. */
const CODING_CONFIG_SNIPPET = String.raw`"coding": {
  "repo": "C:\\path\\to\\fixture-repository"
}`

export function CodingPage() {
  const scope = useScope()
  const scopeId = `${scope.session}|${scope.workspace}`
  const [renderedScope, setRenderedScope] = useState(scopeId)
  const token = useAuth((s) => s.ownerToken)
  const setOwnerToken = useAuth((s) => s.setOwnerToken)
  const setAuthNotice = useAuth((s) => s.setAuthNotice)
  const csrf = useCsrf()
  const toast = useToast()

  const [requestId, setRequestId] = useState(() => `ui-${Date.now()}`)
  const [threadId, setThreadId] = useState('')
  const [task, setTask] = useState('Set x to integer 2')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  if (renderedScope !== scopeId) {
    setRenderedScope(scopeId)
    setRequestId(`ui-${scope.session}`)
    setThreadId('')
    setTask('Set x to integer 2')
    setSubmitting(false)
    setError(null)
    setNotice(null)
    setTaskId(null)
  }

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

  const copyConfigSnippet = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(CODING_CONFIG_SNIPPET)
      toast('Config snippet copied', 'success')
    } catch {
      toast('Copy failed — select the snippet and copy it manually.', 'danger')
    }
  }, [toast])

  const { view, settled: receipt, error: pollError } = useTaskSettle<CodingReceiptView>({
    csrf,
    taskId,
    intervalMs: 1500,
    settle: settleReceipt,
    onAuthFailure: handleAuthFailure,
  })

  const submit = useCallback(async () => {
    const id = requestId.trim()
    const text = task.trim()
    if (!id || !threadId || !text || submitting) return
    const scopeAtSubmit = scopeId
    setSubmitting(true)
    setError(null)
    setNotice(null)
    try {
      const next = await submitCodingTask(csrf, {
        request_id: id,
        thread_id: threadId,
        profile_id: 'literal-assignment-v1',
        task: text,
      })
      if (currentCacheScope() !== scopeAtSubmit) return
      setTaskId(next.task_id)
      setRequestId(`ui-${Date.now()}`)
      setNotice(
        next.replayed
          ? 'Replayed: this request ID already produced the coding task.'
          : 'Coding task accepted.',
      )
      toast('Coding task submitted', 'success')
    } catch (err) {
      if (currentCacheScope() !== scopeAtSubmit) return
      if (isPilotAuthFailure(err)) {
        handleAuthFailure(pilotErrorMessage(err))
      }
      setError(pilotErrorMessage(err))
    } finally {
      setSubmitting(false)
    }
  }, [requestId, threadId, task, submitting, csrf, handleAuthFailure, toast, scopeId])

  const threadList = threads.data?.threads ?? []
  const available = status.data?.available ?? false
  // Only `not_configured` tells us something precise (the fixture is not
  // configured). Every other reason stays generic — do not guess which
  // requirement is failing.
  const notConfigured = status.data?.reason === 'not_configured'
  const needsItems = [
    {
      label: 'Pilot coding fixture configured',
      hint: 'Add the coding section to the pilot config (it may also be auto-enabled at startup), then restart.',
      marker: notConfigured ? '✕' : '○',
      status: notConfigured ? 'Missing' : 'Not ready',
    },
    {
      label: 'Fixture repository initialized',
      hint: 'The fixture repository contains m.py with the baseline x = 1.',
      marker: '○',
      status: notConfigured ? 'Check once the fixture is configured' : 'Not ready',
    },
    {
      label: 'Reachable model provider',
      hint: 'The configured model provider must be reachable for the one model call this fixture makes.',
      marker: '○',
      status: notConfigured ? 'Check once the fixture is configured' : 'Not ready',
    },
  ]

  return (
    <div className="space-y-4">
      <PageHeader
        title="Owner pilot coding"
        detail="Bounded literal-assignment-v1 fixture: one edit to m.py, one model call, no tests and no release authority."
      />

      <PilotGate>
        {status.isLoading ? (
          <LoadingBlock label="Checking coding availability…" />
        ) : status.error ? (
          <PilotErrorNote error={status.error} />
        ) : status.data && !available ? (
          <>
            <LockedPanel
              icon={Lock}
              title="Coding is unavailable"
              detail={
                notConfigured
                  ? 'This pilot has no coding executor configured yet, so no coding task can be submitted and no receipt can be read. The steps below show what to set up — and where to go meanwhile.'
                  : 'The coding executor is not ready yet, so no coding task can be submitted and no receipt can be read. The steps below show what to check — and where to go meanwhile.'
              }
              gates={[notConfigured ? 'coding executor not configured' : 'coding executor not ready']}
            />

            <Panel variant="padded" className="mt-4 space-y-5">
              <div>
                <h3 className="text-sm font-semibold text-text-1">What this page needs</h3>
                <ul className="mt-3 space-y-2">
                  {needsItems.map((item) => (
                    <li key={item.label} className="flex gap-2 text-sm text-text-2">
                      <span aria-hidden="true" className="flex-none text-amber">
                        {item.marker}
                      </span>
                      <span>
                        <span className="font-medium text-text-1">
                          {item.label} — {item.status}
                        </span>
                        <span className="block text-xs leading-relaxed text-text-3">{item.hint}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              </div>

              <div>
                <div className="mc-meta mb-2">
                  Add this coding section to your pilot config (replace the repository path):
                </div>
                <pre className="whitespace-pre-wrap rounded-control border border-line bg-ink-1 px-3 py-2 mc-value mc-text-xs text-text-1">
                  {CODING_CONFIG_SNIPPET}
                </pre>
                <p className="mt-2 text-xs leading-relaxed text-text-3">
                  Use an absolute path outside the pilot data directory.
                </p>
                <button
                  type="button"
                  className="mc-btn mt-2"
                  onClick={() => void copyConfigSnippet()}
                >
                  <Copy size={13} aria-hidden="true" /> Copy config snippet
                </button>
              </div>

              <div className="flex flex-wrap gap-2">
                <Link className="mc-btn mc-btn-primary" to="/threads">
                  Open Threads to talk to Butler
                </Link>
                <Link className="mc-btn" to="/settings">
                  Review provider in Settings
                </Link>
                <Link className="mc-btn" to="/forge">
                  Open Forge
                </Link>
              </div>

              <details>
                <summary className="mc-meta flex min-h-6 cursor-pointer items-center py-1">
                  Technical detail
                </summary>
                <div className="mt-2 space-y-1 text-xs leading-relaxed text-text-3">
                  <p>
                    Reason code: <span className="mc-value">{status.data.reason}</span>
                  </p>
                  <p>
                    Submit endpoint: <span className="mc-value">POST /api/pilot/coding-tasks</span>
                  </p>
                </div>
              </details>
            </Panel>
          </>
        ) : (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <Panel variant="padded" className="flex flex-col">
              <div className="mb-4 flex items-center justify-between gap-3">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-text-1">
                  <Code size={14} className="text-text-3" /> Coding task
                </h3>
                <span className="mc-meta">literal-assignment-v1</span>
              </div>

              <form
                className="space-y-3"
                onSubmit={(e) => {
                  e.preventDefault()
                  void submit()
                }}
              >
                {!requestId.trim() ? (
                  <p role="status" className="mc-text-xs text-amber">
                    Request ID is required to submit — open “Advanced — request ID” below.
                  </p>
                ) : null}
                <details>
                  <summary className="mc-meta flex min-h-6 cursor-pointer items-center py-1">
                    Advanced — request ID
                  </summary>
                  <div className="mt-2">
                    <label htmlFor="coding-request" className="mc-label mb-1 block">
                      Request ID
                    </label>
                    <input
                      id="coding-request"
                      className="mc-input"
                      value={requestId}
                      onChange={(e) => setRequestId(e.target.value)}
                      maxLength={128}
                      autoComplete="off"
                    />
                  </div>
                </details>
                <div>
                  <label htmlFor="coding-thread" className="mc-label mb-1 block">
                    Thread
                  </label>
                  <select
                    id="coding-thread"
                    className="mc-input"
                    value={threadId}
                    onChange={(e) => setThreadId(e.target.value)}
                  >
                    <option value="">— select thread —</option>
                    {threadList.map((thread) => (
                      <option key={thread.id} value={thread.id}>
                        {thread.title}
                      </option>
                    ))}
                  </select>
                  {threadList.length === 0 ? (
                    <p className="mt-1 mc-text-xs text-amber">
                      No threads yet —{' '}
                      <Link className="mc-link" to="/threads">
                        create one on the Threads page
                      </Link>
                      .
                    </p>
                  ) : null}
                </div>
                <div>
                  <label htmlFor="coding-task" className="mc-label mb-1 block">
                    Task
                  </label>
                  <textarea
                    id="coding-task"
                    className="mc-input"
                    rows={4}
                    value={task}
                    onChange={(e) => setTask(e.target.value)}
                    maxLength={8000}
                    autoComplete="off"
                  />
                  <p className="mt-1 mc-text-xs text-text-3">
                    The planner must propose exactly one bounded edit to m.py (baseline x = 1).
                  </p>
                </div>
                <button
                  type="submit"
                  className="mc-btn mc-btn-primary w-full justify-center"
                  aria-busy={submitting}
                  disabled={
                    submitting || !csrf || !threadId || !requestId.trim() || !task.trim()
                  }
                >
                  <Code size={13} /> Submit coding task
                </button>
              </form>

              {error || pollError ? (
                <div className="mt-3" role="alert">
                  <PilotErrorNote error={error ?? pollError} />
                </div>
              ) : null}
              {notice ? (
                <div
                  className="mt-3 rounded-control border border-green/30 bg-green/10 px-3 py-2 text-xs text-green"
                  role="status"
                >
                  {notice}
                </div>
              ) : null}
            </Panel>

            <Panel variant="padded" className="flex flex-col" aria-live="polite">
              <div className="mb-4 flex items-center justify-between gap-3">
                <h3 className="flex items-center gap-2 text-sm font-semibold text-text-1">
                  <Code size={14} className="text-text-3" /> Receipt &amp; evidence
                </h3>
                <span className="mc-meta">GET /api/pilot/coding-tasks/:id</span>
              </div>

              {!view ? (
                <EmptyState
                  title="No coding task yet"
                  detail="Submit a coding task to read its typed receipt and committed diff."
                />
              ) : (
                <>
                  <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
                    <PanelRow label="Task">{view.task_id}</PanelRow>
                    <PanelRow label="State">
                      <StateChip state={view.state} />
                    </PanelRow>
                    <PanelRow label="Replayed">{view.replayed ? 'yes' : 'no'}</PanelRow>
                    <PanelRow label="Uncertain">{view.uncertain ? 'yes' : 'no'}</PanelRow>
                    <PanelRow label="Error code">{view.error_code ?? '—'}</PanelRow>
                    <PanelRow label="Usage">
                      {`${view.usage.model_attempts} model / ${view.usage.tool_attempts} tool`}
                    </PanelRow>
                  </dl>

                  {receipt ? (
                    <ReceiptBody data={receipt} />
                  ) : (
                    <p className="mt-4 border-t border-line pt-4 text-xs leading-relaxed text-text-3">
                      The receipt appears after the task settles.
                    </p>
                  )}

                  {view.response ? (
                    <div className="mt-4 border-t border-line pt-4">
                      <div className="mc-meta mb-1">Committed response / diff</div>
                      <pre className="whitespace-pre-wrap rounded-control border border-line bg-ink-1 px-3 py-2 mc-text-115 text-text-1">
                        {view.response}
                      </pre>
                    </div>
                  ) : null}
                </>
              )}
            </Panel>
          </div>
        )}
      </PilotGate>
    </div>
  )
}

function ReceiptBody({ data }: { data: CodingReceiptView }) {
  const receipt = data.receipt
  return (
    <div className="mt-4 space-y-4 border-t border-line pt-4">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
        <PanelRow label="Task">{data.task_id}</PanelRow>
        <PanelRow label="Execution">{data.execution_state}</PanelRow>
        <PanelRow label="Reason">
          <Chip tone={stateTone(data.reason === 'available' ? 'passed' : 'uncertain')}>
            {data.reason}
          </Chip>
        </PanelRow>
      </dl>

      {receipt ? (
        <>
          <div>
            <div className="mc-meta mb-2">Coding receipt</div>
            <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2">
              <PanelRow label="Objective">
                <Chip tone={stateTone(receipt.objective_status)}>
                  {receipt.objective_status}
                </Chip>
              </PanelRow>
              <PanelRow label="Reason">{receipt.reason}</PanelRow>
              <PanelRow label="Plan sha256">
                <Hash value={receipt.plan_sha256} />
              </PanelRow>
              <PanelRow label="Patch sha256">
                <Hash value={receipt.patch_sha256} />
              </PanelRow>
              <PanelRow label="Artifact sha256">
                <Hash value={receipt.artifact_sha256} />
              </PanelRow>
              <PanelRow label="Forge report">{receipt.forge_report_id}</PanelRow>
              <PanelRow label="Forge sha256">
                <Hash value={receipt.forge_report_sha256} />
              </PanelRow>
              <PanelRow label="Release authorized">
                {receipt.release_authorized ? 'yes' : 'no'}
              </PanelRow>
              <PanelRow label="Tests run">{receipt.tests_run ? 'yes' : 'no'}</PanelRow>
            </dl>
          </div>

          <div>
            <div className="mc-meta mb-2">Binding</div>
            <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2">
              <PanelRow label="Profile">{receipt.binding.profile_id}</PanelRow>
              <PanelRow label="Blueprint">
                {`${receipt.binding.blueprint_id}@${receipt.binding.blueprint_version}`}
              </PanelRow>
              <PanelRow label="Base commit">
                <Hash value={receipt.binding.base_commit} />
              </PanelRow>
              <PanelRow label="Runtime agent">
                <Hash value={receipt.binding.runtime_agent_id} />
              </PanelRow>
              <PanelRow label="Checker">
                <Hash value={receipt.binding.checker_sha256} />
              </PanelRow>
              <PanelRow label="Criteria">
                <Hash value={receipt.binding.criteria_sha256} />
              </PanelRow>
            </dl>
          </div>
        </>
      ) : (
        <p className="text-xs leading-relaxed text-text-3">
          No receipt is bound to this task (reason: {data.reason}). A receipt is published only for
          a completed coding task with a passed objective.
        </p>
      )}
    </div>
  )
}

function Hash({ value }: { value: string | null }) {
  return <span className="mc-value mc-text-115 text-text-1">{value ?? '—'}</span>
}
