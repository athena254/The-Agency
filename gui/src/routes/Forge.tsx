import { Fragment, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { RefreshCw, Search } from 'lucide-react'
import {
  dispatchForgeJob,
  fetchCapabilities,
  fetchForgeDispatch,
  fetchForgeJob,
  fetchForgeMetrics,
  fetchForgeStatus,
  submitForgeJob,
  useCsrf,
  type ForgeJob,
  type ForgeJobInput,
} from '../api/pilot'
import {
  fetchForgeApprovalReceipt,
  fetchForgeAttemptRecord,
  fetchForgeDeliveryReceipt,
  fetchForgeJobHistory,
  FORGE_MAP_NODE_PATTERN,
  FORGE_RECORD_REASONS,
  type ForgeApprovalRecord,
  type ForgeAttempt,
  type ForgeCheckRow,
  type ForgeDeliveryReceipt,
  type ForgeRepositoryMapView,
} from '../api/forgeRecords'
import { ForgeRepositoryMapPanel } from '../components/ForgeRepositoryMapPanel'
import { ForgeEvidenceLink, ForgeFactoryFlow } from '../components/ForgeFactoryFlow'
import { forgeStations, parseStationId, type StationId } from '../lib/forgeStations'
import { capabilityState, failureLabel, subsystemState, type OwnerCapabilities, type SubsystemAvailability } from '../api/planning'
import { useAuth } from '../stores/auth'
import { scopeKey, useScope } from '../components/Butler/queries'
import { useToast } from '../components/toast'
import {
  Badge,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Notice,
  PageHeader,
  Panel,
  Row,
  TabPanel,
  Tabs,
  ToggleGroup,
  FieldError,
  fieldErrorProps,
  focusFirstInvalid,
  parseFieldErrors,
  type FieldErrors,
} from '../components/ui'
import { formatDateTime } from '../lib/format'

/*
  Forge: a work order becomes a tested code candidate for human review. A gate
  pass is not an approval and never implies delivery.
*/

type ForgeTab = 'queue' | 'review' | 'attention' | 'history'
type JobTab = 'work_order' | 'attempts' | 'gates' | 'repository_map' | 'delivery'

interface GateRow {
  name: string
  result: string
  sha?: string
  at?: string
  evidence_id?: string
  explicitly_not_run?: boolean
}

interface JobExtras extends ForgeJob {
  role?: string
  scope?: string
  acceptance_ids?: string[]
  contract_sha256?: string
  heartbeat_at?: string
  lease_owner?: string
  trace?: {
    phases?: { name: string; duration_s: number }[]
    attempts?: { at?: string; actor?: string; outcome?: string; sha?: string }[]
    gates?: GateRow[]
    worker?: string
    worktree_ref?: string
    candidate_sha?: string
    approval?: { actor?: string; scope?: string; result?: string; binding?: string; at?: string }
    delivery?: { destination?: string; result?: string; receipt?: string; at?: string }
  }
}

const TABS: { key: ForgeTab; label: string }[] = [
  { key: 'queue', label: 'Queue' },
  { key: 'review', label: 'Needs review' },
  { key: 'attention', label: 'Needs attention' },
  { key: 'history', label: 'History' },
]
const JOB_TABS: { key: JobTab; label: string }[] = [
  { key: 'work_order', label: 'Work order' },
  { key: 'attempts', label: 'Attempts' },
  { key: 'gates', label: 'Gates & evidence' },
  { key: 'repository_map', label: 'Repository Map' },
  { key: 'delivery', label: 'Approval & delivery' },
]

function tabForState(state: string): ForgeTab {
  switch (String(state).toUpperCase()) {
    case 'QUEUED':
    case 'DISPATCHED':
      return 'queue'
    case 'AWAITING_HUMAN':
      return 'review'
    case 'BLOCKED':
    case 'UNCERTAIN':
      return 'attention'
    case 'PASSED':
    case 'FAILED':
      return 'history'
    default:
      return 'queue'
  }
}

function stateLabel(state: string): string {
  const value = String(state).toUpperCase()
  if (value === 'DISPATCHED') return 'In progress'
  return value || 'Unknown'
}

function dash(value: string | null | undefined): string {
  return value ? value : '—'
}

function resultTone(result: string | null): 'green' | 'red' | 'amber' {
  const value = String(result ?? '').toUpperCase()
  if (value === 'PASS' || value === 'PASSED' || value === 'OK') return 'green'
  if (value === 'FAIL' || value === 'FAILED' || value === 'DENIED' || value === 'REJECTED') return 'red'
  return 'amber'
}

function historyGroups(jobs: JobExtras[]): { label: string; jobs: JobExtras[] }[] {
  const groups: { label: string; jobs: JobExtras[] }[] = []
  for (const state of ['PASSED', 'FAILED']) {
    const inState = jobs.filter((job) => job.state === state)
    if (inState.length) {
      groups.push({ label: stateLabel(state), jobs: inState })
    }
  }
  const other = new Map<string, JobExtras[]>()
  for (const job of jobs) {
    if (job.state === 'PASSED' || job.state === 'FAILED') continue
    const key = job.state || 'UNKNOWN'
    const existing = other.get(key)
    if (existing) existing.push(job)
    else other.set(key, [job])
  }
  for (const [state, list] of other) groups.push({ label: stateLabel(state), jobs: list })
  return groups
}

function JobRow({
  job,
  stageName,
  onSelect,
}: {
  job: JobExtras
  stageName?: string
  onSelect: (id: string) => void
}) {
  return (
    <tr className="hover:bg-ink-1">
      <td className="mc-sticky-col px-4 py-2.5">
        <button type="button" className="mc-btn text-left" onClick={() => onSelect(job.job_id)}>
          {job.title || job.job_id.slice(0, 8)}
        </button>
        <div className="mc-value mc-text-2xs text-text-3">{job.job_id.slice(0, 12)}</div>
      </td>
      <td className="px-3 py-2.5 text-xs text-text-2">{stageName ?? 'Stage unavailable'}</td>
      <td className="px-3 py-2.5 text-xs text-text-2">{dash(job.worker ?? job.trace?.worker ?? job.role)}</td>
      <td className="px-3 py-2.5 mc-value mc-text-xs text-text-3">{formatDateTime(job.updated_at, true)}</td>
      <td className="px-4 py-2.5">
        <Badge tone={job.state === 'UNCERTAIN' || job.state === 'BLOCKED' ? 'amber' : job.state === 'FAILED' ? 'red' : 'muted'}>
          {stateLabel(job.state)}
        </Badge>
      </td>
    </tr>
  )
}

export function ForgePage() {
  const scope = useScope()
  const token = useAuth((s) => s.ownerToken)
  const csrf = useCsrf()
  const toast = useToast()
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const selectedId = params.get('job')
  const [tab, setTab] = useState<ForgeTab>('queue')
  // Every deep-linkable choice on this page changes the same query string:
  // the shared selection model keeps `job` (the record), while `station`,
  // `attempt`, `tab`, `view` and `node` describe how that one record is shown.
  const withParams = (change: (next: URLSearchParams) => void) => {
    const next = new URLSearchParams(params)
    change(next)
    setParams(next)
  }
  // The work order form is opened on request only; a `work_order` prefill
  // deep link still opens it with its content.
  const [workOrderOpen, setWorkOrderOpen] = useState(() => params.has('work_order'))
  // The selected job section is part of the deep link: refresh/back must
  // restore the Repository Map panel, not silently fall back to Work order.
  const [jobTab, setJobTab] = useState<JobTab>(() => {
    const requested = params.get('tab')
    return requested && JOB_TABS.some((item) => item.key === requested)
      ? (requested as JobTab)
      : 'work_order'
  })
  const [confirmDispatch, setConfirmDispatch] = useState(false)
  const [inspectId, setInspectId] = useState('')
  const [requestId, setRequestId] = useState<string>(() => crypto.randomUUID())
  const [goal, setGoal] = useState('')
  const [title, setTitle] = useState('')
  const [acceptance, setAcceptance] = useState('')
  const [testPaths, setTestPaths] = useState('')
  const [language, setLanguage] = useState('')
  const [jobScope, setJobScope] = useState<'' | 'docs' | 'code'>('')
  const [authorizeCode, setAuthorizeCode] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  const prefill = params.get('work_order')
  const effectiveTitle = title || prefill?.slice(0, 200) || ''
  const effectiveGoal = goal || prefill || ''

  const status = useQuery({
    queryKey: scopeKey(scope, 'pilot-forge-status'),
    queryFn: () => fetchForgeStatus(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 12_000,
  })
  const dispatch = useQuery({
    queryKey: scopeKey(scope, 'pilot-forge-dispatch'),
    queryFn: () => fetchForgeDispatch(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 5_000,
  })
  const metrics = useQuery({
    queryKey: scopeKey(scope, 'pilot-forge-metrics'),
    queryFn: () => fetchForgeMetrics(csrf),
    enabled: Boolean(token && csrf),
    refetchInterval: 30_000,
  })
  const capability = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf) as Promise<OwnerCapabilities>,
    enabled: Boolean(token && csrf),
    staleTime: 60_000,
  })
  const history = useInfiniteQuery({
    queryKey: scopeKey(scope, 'pilot-forge-jobs'),
    queryFn: ({ pageParam }) => fetchForgeJobHistory(csrf, pageParam, 50),
    initialPageParam: '',
    getNextPageParam: (lastPage) => lastPage.next_cursor || undefined,
    enabled: Boolean(token && csrf),
    retry: false,
  })
  const detail = useQuery({
    queryKey: scopeKey(scope, 'pilot-forge-job', selectedId),
    queryFn: () => fetchForgeJob(csrf, selectedId as string),
    enabled: Boolean(token && csrf && selectedId),
  })
  // Exact-attempt selection: URL `?attempt=` wins; otherwise the job's
  // recorded attempt count (latest attempt), defaulting to 1 before the
  // detail record lands. The bundle endpoint is per-attempt, so this must
  // be resolved before the attempt-record query below.
  const attemptParamValue = Number(params.get('attempt'))
  const urlAttempt =
    Number.isInteger(attemptParamValue) && attemptParamValue >= 1 && attemptParamValue <= 99
      ? attemptParamValue
      : null
  const detailAttemptCount = detail.data?.job.attempts ?? null
  const selectedAttempt =
    urlAttempt ?? (detailAttemptCount !== null && detailAttemptCount >= 1 ? detailAttemptCount : 1)
  const attemptRecord = useQuery({
    queryKey: [...scopeKey(scope, 'pilot-forge-record'), 'attempts', selectedId, selectedAttempt],
    queryFn: () => fetchForgeAttemptRecord(csrf, selectedId as string, selectedAttempt),
    enabled: Boolean(token && csrf && selectedId),
    retry: false,
  })
  const approvalReceipt = useQuery({
    queryKey: [...scopeKey(scope, 'pilot-forge-record'), 'approval', selectedId],
    queryFn: () => fetchForgeApprovalReceipt(csrf, selectedId as string),
    enabled: Boolean(token && csrf && selectedId),
    retry: false,
  })
  const deliveryReceipt = useQuery({
    queryKey: [...scopeKey(scope, 'pilot-forge-record'), 'delivery', selectedId],
    queryFn: () => fetchForgeDeliveryReceipt(csrf, selectedId as string),
    enabled: Boolean(token && csrf && selectedId),
    retry: false,
  })

  const dispatchCapability = subsystemState(
    capability.data,
    ['forge_dispatch', 'forge', 'forge.dispatch'],
    'Forge dispatch capability is not reported by the owner-pilot capability surface.',
  )
  const directChat = capabilityState(
    capability.data?.direct_chat as boolean | SubsystemAvailability | undefined,
    'Direct chat is not reported.',
  )
  const authority = subsystemState(
    capability.data,
    ['forge_approval', 'forge_delivery', 'forge_ship', 'forge.approval'],
    'No sanctioned approval or delivery authority path is exposed to this console.',
  )

  const recentJobs = useMemo<JobExtras[]>(() => (status.data?.status.recent ?? []) as JobExtras[], [status.data])
  const historyJobs = useMemo<JobExtras[]>(
    () => (history.data?.pages ?? []).flatMap((page) => page.jobs) as JobExtras[],
    [history.data],
  )
  const historyLive = Boolean(history.data)
  const showRecent = !historyLive || historyJobs.length === 0
  const historyUnavailable = Boolean(history.error) && !historyLive
  const listJobs = tab === 'history'
    ? (showRecent ? recentJobs : historyJobs)
    : recentJobs.filter((job) => tabForState(job.state) === tab)
  const groups = tab === 'history' ? historyGroups(listJobs) : []

  const runDispatch = useMutation({
    mutationFn: () => dispatchForgeJob(csrf),
    onSuccess: async () => {
      setConfirmDispatch(false)
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-dispatch') })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-status') })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-jobs') })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-record') })
      toast('Dispatch accepted. The receipt below names the job the server actually claimed.', 'success')
    },
  })

  const queuedCount = recentJobs.filter((job) => job.state === 'QUEUED').length
  const dispatchAllowed =
    Boolean(token && csrf) &&
    dispatchCapability.status === 'Available' &&
    queuedCount > 0 &&
    !dispatch.data?.running &&
    !dispatch.error &&
    !runDispatch.isPending

  const submit = useMutation({
    mutationFn: (input: ForgeJobInput) => submitForgeJob(csrf, input),
    onSuccess: async (result) => {
      toast(
        `${result.replayed ? 'Replayed' : 'Queued'} work order ${result.job.job_id.slice(0, 8)}. No ship or merge is performed.`,
        'success',
      )
      setRequestId(crypto.randomUUID())
      setGoal('')
      setTitle('')
      setAcceptance('')
      setTestPaths('')
      setLanguage('')
      setJobScope('')
      setAuthorizeCode(false)
      setSubmitError(null)
      // The request is complete: close the form and drop its prefill deep
      // link so a refresh cannot resurrect a submitted draft.
      setWorkOrderOpen(false)
      withParams((next) => next.delete('work_order'))
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-status') })
      await queryClient.invalidateQueries({ queryKey: scopeKey(scope, 'pilot-forge-jobs') })
    },
  })

  const locked = !token

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (locked || !effectiveTitle.trim() || !effectiveGoal.trim() || submit.isPending) return
    const acceptanceLines = acceptance.split('\n').map((line) => line.trim()).filter(Boolean)
    const testPathLines = testPaths.split('\n').map((line) => line.trim()).filter(Boolean)
    // Mirror the backend authorize_code validation (forge_api submit): code
    // authorization requires acceptance + test paths and cannot be combined
    // with an explicit docs scope. The approving owner is derived by the
    // server from the authenticated owner — the client sends flags only.
    if (authorizeCode) {
      if (jobScope === 'docs') {
        setSubmitError('Code authorization cannot be combined with a docs scope. Choose code scope or derive.')
        return
      }
      if (acceptanceLines.length === 0 || testPathLines.length === 0) {
        setSubmitError('Code authorization requires at least one acceptance criterion and one test path.')
        return
      }
    }
    setSubmitError(null)
    submit.mutate({
      request_id: requestId.trim(),
      title: effectiveTitle.trim(),
      task: effectiveGoal.trim(),
      acceptance: acceptanceLines,
      ...(testPathLines.length ? { test_paths: testPathLines } : {}),
      ...(language.trim() ? { language: language.trim() } : {}),
      ...(jobScope ? { scope: jobScope } : {}),
      ...(authorizeCode ? { authorize_code: true } : {}),
    })
  }

  // Per-field reasons from the submit failure payload (backend field names
  // mapped to form ids); the ErrorBlock summary below stays as backup.
  const intakeFormRef = useRef<HTMLFormElement>(null)
  const submitFieldErrors: FieldErrors = useMemo(() => {
    if (!submit.error) return {}
    const parsed = parseFieldErrors(submit.error)
    const aliases: Record<string, string> = {
      task: 'work-goal',
      goal: 'work-goal',
      title: 'work-title',
      acceptance: 'work-acceptance',
      request_id: 'work-request',
    }
    const mapped: FieldErrors = {}
    for (const [field, message] of Object.entries(parsed)) mapped[aliases[field] ?? field] = message
    return mapped
  }, [submit.error])
  useEffect(() => {
    if (submit.error && Object.keys(submitFieldErrors).length) {
      window.requestAnimationFrame(() => focusFirstInvalid(intakeFormRef.current))
    }
  }, [submit.error, submitFieldErrors])

  const selectJob = (id: string) => {
    withParams((next) => {
      // Attempt-bound qualifiers belong to the previous record; a deep link
      // that arrives with them is kept, but choosing another job is a new
      // selection and must not inherit a stale attempt or graph node.
      if (next.get('job') !== id) {
        next.delete('attempt')
        next.delete('node')
      }
      next.set('job', id)
    })
  }
  const claimed = dispatch.data?.last?.job_id ?? null
  const job = (detail.data?.job ?? null) as JobExtras | null

  const embeddedAttempts: ForgeAttempt[] = (job?.trace?.attempts ?? []).map((attempt) => ({
    at: attempt.at ?? null,
    actor: attempt.actor ?? null,
    outcome: attempt.outcome ?? null,
    candidate_sha: attempt.sha ?? null,
    worktree_ref: null,
    evidence_id: null,
  }))
  const attemptRows = attemptRecord.data?.attempts.length ? attemptRecord.data.attempts : embeddedAttempts

  // Repository Map deep-link state lives in the URL with the selected job, so
  // refresh/back restore the same attempt, view and opaque node. Invalid or
  // stale values degrade to a safe default instead of selecting other data.
  // `selectedAttempt` is resolved above (URL → job attempt count → 1) because
  // the exact-attempt query depends on it.
  const mapView: ForgeRepositoryMapView = params.get('view') === 'candidate' ? 'candidate' : 'base'
  const rawNode = params.get('node')
  const mapNode = rawNode && FORGE_MAP_NODE_PATTERN.test(rawNode) ? rawNode : null

  const selectMapAttempt = (attempt: number) =>
    withParams((next) => {
      next.set('attempt', String(attempt))
      next.delete('node')
    })
  const selectMapView = (view: ForgeRepositoryMapView) =>
    withParams((next) => {
      next.set('view', view)
      next.delete('node')
    })
  const selectMapNode = (node: string | null) =>
    withParams((next) => {
      if (node) next.set('node', node)
      else next.delete('node')
    })
  const selectJobTab = (key: JobTab) => {
    setJobTab(key)
    withParams((next) => {
      if (key === 'work_order') next.delete('tab')
      else next.set('tab', key)
      if (key === 'repository_map') {
        if (!next.has('attempt')) next.set('attempt', String(Math.max(1, attemptRows.length)))
        if (!next.has('view')) next.set('view', 'base')
      }
    })
  }

  const attemptReason = attemptRows.length
    ? null
    : attemptRecord.error
      ? failureLabel(attemptRecord.error)
      : attemptRecord.data
        ? 'No attempt timeline was recorded for this job.'
        : FORGE_RECORD_REASONS.attempts

  const embeddedChecks: ForgeCheckRow[] = (job?.trace?.gates ?? []).map((gate) => ({
    name: gate.name,
    result: gate.result ?? null,
    candidate_sha: gate.sha ?? null,
    at: gate.at ?? null,
    evidence_id: gate.evidence_id ?? null,
    explicitly_not_run: gate.explicitly_not_run === true,
  }))
  const checkRows = attemptRecord.data?.checks.length ? attemptRecord.data.checks : embeddedChecks
  const gateReason = checkRows.length
    ? null
    : attemptRecord.error
      ? failureLabel(attemptRecord.error)
      : attemptRecord.data
        ? 'No check rows were recorded for inspection, tests, review or holdout.'
        : FORGE_RECORD_REASONS.attempts

  const embeddedApproval: ForgeApprovalRecord | null = job?.trace?.approval
    ? {
        available: true,
        reason: null,
        scope: job.trace.approval.scope ?? null,
        actor: job.trace.approval.actor ?? null,
        result: job.trace.approval.result ?? null,
        binding: job.trace.approval.binding ?? null,
        at: job.trace.approval.at ?? null,
        evidence_id: null,
      }
    : null
  const approval = approvalReceipt.data ?? embeddedApproval
  const approvalReason = approval
    ? (approval.reason ?? FORGE_RECORD_REASONS.approval)
    : approvalReceipt.error
      ? failureLabel(approvalReceipt.error)
      : FORGE_RECORD_REASONS.approval
  const approvalHasData = Boolean(
    approval?.scope || approval?.actor || approval?.result || approval?.binding || approval?.at,
  )

  const embeddedDelivery: ForgeDeliveryReceipt | null = job?.trace?.delivery
    ? {
        available: true,
        reason: null,
        destination: job.trace.delivery.destination ?? null,
        result: job.trace.delivery.result ?? null,
        receipt: job.trace.delivery.receipt ?? null,
        scope: null,
        actor: null,
        binding: null,
        at: job.trace.delivery.at ?? null,
        evidence_id: null,
      }
    : null
  const delivery = deliveryReceipt.data ?? embeddedDelivery
  const deliveryReason = delivery
    ? (delivery.reason ?? FORGE_RECORD_REASONS.delivery)
    : deliveryReceipt.error
      ? failureLabel(deliveryReceipt.error)
      : FORGE_RECORD_REASONS.delivery
  const deliveryHasData = Boolean(
    delivery?.destination ||
      delivery?.result ||
      delivery?.receipt ||
      delivery?.scope ||
      delivery?.actor ||
      delivery?.binding ||
      delivery?.at,
  )

  // The factory line reads only this job's own records. Station choice is a
  // qualifier of the same selection (`?station=`), resolved after the model so
  // an invalid value degrades to the current recorded stage, never to another
  // record.
  const stations = forgeStations({
    job,
    jobState: detail.isPending ? 'loading' : detail.error ? 'unavailable' : 'available',
    jobReason: detail.error ? failureLabel(detail.error) : null,
    selectedAttempt,
    attemptCount: detail.data?.job.attempts ?? null,
    attempt: {
      state: attemptRecord.isPending ? 'loading' : attemptRecord.error ? 'unavailable' : 'available',
      data: attemptRecord.data ?? null,
      reason: attemptRecord.error ? failureLabel(attemptRecord.error) : null,
    },
    approval: {
      state: approvalReceipt.isPending ? 'loading' : approvalReceipt.error ? 'unavailable' : 'available',
      data: approval,
      reason: approvalReceipt.error ? failureLabel(approvalReceipt.error) : null,
    },
    delivery: {
      state: deliveryReceipt.isPending ? 'loading' : deliveryReceipt.error ? 'unavailable' : 'available',
      data: delivery,
      reason: deliveryReceipt.error ? failureLabel(deliveryReceipt.error) : null,
    },
    dispatch: dispatch.data
      ? {
          running: dispatch.data.running,
          lastJobId: dispatch.data.last?.job_id ?? null,
          lastState: dispatch.data.last?.state ?? null,
          lastError: dispatch.data.last?.error ?? null,
        }
      : null,
    draft: workOrderOpen && Boolean(effectiveTitle.trim() || effectiveGoal.trim()),
  })
  const currentStation = stations.find((entry) => entry.current) ?? null
  const selectedStation = parseStationId(params.get('station')) ?? currentStation?.id ?? 'intake'
  const selectStation = (id: StationId) => withParams((next) => next.set('station', id))
  // The queue table's "Current stage" column is the same recorded model, and
  // only for the selected job: other rows have no detail loaded.
  const stageFor = (id: string) =>
    selectedId === id && currentStation ? currentStation.label : undefined

  return (
    <div className="space-y-4">
      <Link className="mc-link" to="/board">Discussions</Link>
      <PageHeader
        title="Forge"
        detail="Forge turns scoped work orders into tested code candidates for review."
      />

      <div className="mc-panel flex flex-wrap items-center gap-3 px-5 py-3">
        <button
          type="button"
          className={workOrderOpen ? 'mc-btn' : 'mc-btn mc-btn-primary'}
          data-testid="forge-work-order"
          aria-expanded={workOrderOpen}
          aria-controls={workOrderOpen ? 'forge-intake' : undefined}
          onClick={() => {
            const opening = !workOrderOpen
            setWorkOrderOpen(opening)
            if (!opening && params.has('work_order')) {
              withParams((next) => next.delete('work_order'))
            }
            if (opening) {
              window.requestAnimationFrame(() =>
                document.getElementById('forge-intake')?.scrollIntoView({ block: 'center' }),
              )
            }
          }}
        >
          {workOrderOpen ? 'Close work order' : 'New work order'}
        </button>
        <button
          type="button"
          className="mc-btn"
          data-testid="forge-dispatch"
          disabled={!dispatchAllowed}
          onClick={() => setConfirmDispatch(true)}
          aria-busy={runDispatch.isPending}
        >
          Dispatch next <Badge tone="muted">queue-wide</Badge>
        </button>
        <button
          type="button"
          className="mc-icon-btn"
          aria-label="Refresh Forge status"
          onClick={() => void status.refetch()}
        >
          <RefreshCw size={13} className={status.isFetching ? 'animate-spin' : ''} />
        </button>
        <span className="mc-caption">
          {!dispatchCapability.status.includes('Available')
            ? `Dispatch: ${dispatchCapability.status} — ${dispatchCapability.reason}`
            : queuedCount === 0
              ? 'The queue has no eligible queued jobs.'
              : dispatch.data?.running
                ? 'A dispatch is already running.'
                : 'Only the server can claim the next job; it is not necessarily the inspected row.'}
        </span>
      </div>

      <ForgeFactoryFlow
        stations={stations}
        selected={selectedStation}
        onSelect={selectStation}
        jobId={selectedId}
      />

      {runDispatch.error ? (
        <ErrorBlock title="Dispatch failed" detail={failureLabel(runDispatch.error)} onRetry={() => runDispatch.mutate()} />
      ) : null}
      {dispatch.data?.last ? (
        <div className="mc-notice mc-notice-info" role="status">
          <div className="min-w-0 flex-1">
            <div className="text-xs font-medium">
              Dispatch receipt · Claimed job: {claimed ?? 'job ID not reported by the server'}
            </div>
            <div className="mc-caption mt-0.5">
              result: {dispatch.data.last.ok ? 'ok' : dispatch.data.last.error ?? 'not ok'} · state:{' '}
              {dispatch.data.last.state ?? 'not reported'}
            </div>
          </div>
        </div>
      ) : null}
      {!directChat.status.includes('Available') ? (
        <p className="mc-caption">Direct chat is {directChat.status.toLowerCase()}; Forge roles are not offered for direct chat here.</p>
      ) : null}

      <section className="mc-panel overflow-hidden" data-testid="forge-queue" aria-label="Forge jobs">
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
          {/* Job groups only switch which dataset the table shows — no
              labelled panels — so this is a pressed toggle group, not tabs. */}
          <ToggleGroup ariaLabel="Forge job groups" items={TABS} value={tab} onChange={setTab} />
          <form
            className="ml-auto flex items-center gap-2"
            onSubmit={(event) => {
              event.preventDefault()
              if (inspectId.trim()) selectJob(inspectId.trim())
            }}
          >
            <label htmlFor="forge-inspect" className="sr-only">Inspect job by ID</label>
            <input id="forge-inspect" className="mc-input w-40" placeholder="Inspect job ID" value={inspectId} onChange={(e) => setInspectId(e.target.value)} />
            <button type="submit" className="mc-btn"><Search size={13} /> Inspect</button>
          </form>
        </div>
        {status.isPending ? (
          <LoadingBlock label="Loading Forge jobs…" />
        ) : status.error ? (
          <div className="p-4"><ErrorBlock detail={failureLabel(status.error)} onRetry={() => void status.refetch()} /></div>
        ) : listJobs.length === 0 ? (
          <EmptyState
            title={tab === 'history' && historyUnavailable ? 'History unavailable' : `No jobs in ${TABS.find((t) => t.key === tab)?.label}`}
            detail={
              tab === 'history'
                ? `${historyUnavailable ? FORGE_RECORD_REASONS.history : 'No paginated history records have been recorded yet.'} Inspect a specific job by ID.`
                : 'The queue is empty. New work orders start with a scoped goal, then flow through build, verification and human review. No sample jobs are mixed into production data.'
            }
          />
        ) : (
          <>
            {tab === 'history' && historyUnavailable ? (
              <p className="mc-notice mc-notice-info border-b border-line px-4 py-2 mc-caption">
                History unavailable — {FORGE_RECORD_REASONS.history} Showing recent jobs below; inspect by ID for exact records.
              </p>
            ) : null}
            {tab === 'history' ? (
              <p className="border-b border-line px-4 py-2 mc-meta">
                {showRecent ? 'Recent jobs' : history.isPending ? 'Loading paginated history…' : 'History'}
              </p>
            ) : null}
            <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Forge jobs table">
              <table className="w-full text-left">
                <caption className="sr-only">Forge jobs in {TABS.find((t) => t.key === tab)?.label}</caption>
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="mc-meta mc-sticky-col px-4 py-2 font-normal">Job</th>
                    <th scope="col" className="mc-meta px-3 py-2 font-normal">Current stage</th>
                    <th scope="col" className="mc-meta px-3 py-2 font-normal">Worker</th>
                    <th scope="col" className="mc-meta px-3 py-2 font-normal">Updated</th>
                    <th scope="col" className="mc-meta px-4 py-2 font-normal">State</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {groups.length ? groups.map((group) => (
                    <Fragment key={group.label}>
                      <tr className="border-b border-line bg-ink-1">
                        <th scope="row" colSpan={5} className="mc-meta px-4 py-1.5 font-normal text-text-2">
                          {group.label} · {group.jobs.length}
                        </th>
                      </tr>
                      {group.jobs.map((item) => (
                        <JobRow key={item.job_id} job={item} stageName={stageFor(item.job_id)} onSelect={selectJob} />
                      ))}
                    </Fragment>
                  )) : listJobs.map((item) => (
                    <JobRow key={item.job_id} job={item} stageName={stageFor(item.job_id)} onSelect={selectJob} />
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
        {tab !== 'history' ? (
          <p className="border-t border-line px-4 py-2 mc-caption">
            Showing the recent job window from the status projection; an older job opens by exact ID
            above. A bounded window is never a total.
          </p>
        ) : null}
        {tab === 'history' && showRecent && !historyUnavailable ? (
          <p className="border-t border-line px-4 py-2 mc-caption">
            {historyLive
              ? 'Paginated history has no records yet; showing recent jobs. Inspect by ID for exact records.'
              : `Recent jobs only — ${history.isPending ? 'checking paginated history…' : FORGE_RECORD_REASONS.history}`}
          </p>
        ) : null}
        {tab === 'history' && !showRecent && history.hasNextPage ? (
          <div className="flex items-center justify-between gap-2 border-t border-line px-4 py-2">
            <span className="mc-caption">More history records are available by cursor.</span>
            <button
              type="button"
              className="mc-btn"
              disabled={history.isFetchingNextPage}
              aria-busy={history.isFetchingNextPage}
              onClick={() => void history.fetchNextPage()}
            >
              {history.isFetchingNextPage ? 'Loading…' : 'Next cursor →'}
            </button>
          </div>
        ) : null}
      </section>

      {selectedId ? (
        <Panel variant="padded" aria-label="Selected Forge job">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h3 className="mc-card-title">Selected job · {selectedId.slice(0, 12)}</h3>
            <button type="button" className="mc-btn" onClick={() => {
              const next = new URLSearchParams(params)
              for (const key of ['job', 'tab', 'attempt', 'view', 'node', 'station']) next.delete(key)
              setParams(next)
            }}>
              Close job
            </button>
          </div>
          {detail.isPending ? (
            <LoadingBlock label="Loading job…" />
          ) : detail.error ? (
            <ErrorBlock title="Job unavailable" detail={failureLabel(detail.error)} onRetry={() => void detail.refetch()} />
          ) : !job ? (
            <EmptyState title="No job returned" detail="Inspect a different job ID." />
          ) : (
            <>
              <p className="mc-caption">
                State: {stateLabel(job.state)}
                {stateLabel(job.state) !== job.state ? ` (${job.state})` : ''} · stage:{' '}
                {currentStation
                  ? `${currentStation.label} (${currentStation.state})`
                  : `Stage unavailable (known state ${job.state})`}
                {job.state === 'PASSED'
                  ? ' · A passed Forge gate is not an approval and never a release.'
                  : ''}
              </p>
              <Tabs
                items={JOB_TABS}
                value={jobTab}
                onChange={selectJobTab}
                idPrefix="forge-job"
                ariaLabel="Job detail sections"
                controlsId="forge-job-panel"
                className="mt-3"
              />
              <TabPanel id="forge-job-panel" labelledBy={`forge-job-tab-${jobTab}`} className="mt-4">
                {jobTab === 'work_order' ? (
                  <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
                    <Row label="Goal" value={job.task || '—'} stacked />
                    <Row label="Authorized scope" value={job.scope ?? 'not reported'} />
                    <Row label="Acceptance" value={job.acceptance.join(', ') || '—'} stacked />
                    <Row label="Approved contract" value={job.contract_sha256 || 'not reported'} />
                    <Row label="Repository / base" value={job.repo || 'not disclosed by this surface'} />
                    <Row label="Worker" value={job.worker ?? job.trace?.worker ?? job.role ?? 'Unknown'} />
                    <Row label="Worktree ref" value={attemptRecord.data?.worktree_ref_publishable && attemptRecord.data.worktree_ref ? attemptRecord.data.worktree_ref : 'Not publishable / not reported'} />
                    <Row label="Candidate SHA" value={attemptRecord.data?.candidate_sha ?? job.trace?.candidate_sha ?? job.artifact_sha256 ?? '—'} />
                    <Row label="Forge gate" value={job.gate || 'No gate reported'} />
                  </dl>
                ) : null}
                {jobTab === 'attempts' ? (
                  attemptRows.length ? (
                    <ol className="divide-y divide-line">
                      {attemptRows.map((attempt, index) => (
                        <li key={`${attempt.at ?? 'attempt'}-${index}`} className="grid grid-cols-1 gap-1 py-2.5 text-xs sm:grid-cols-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="mc-value text-text-3">Attempt #{attempt.attempt ?? index + 1}</span>
                            <span className="text-text-1">{attempt.actor || 'Worker not reported'}</span>
                            {attempt.outcome ? (
                              <Badge tone={resultTone(attempt.outcome)}>{attempt.outcome}</Badge>
                            ) : (
                              <span className="mc-caption">Outcome not reported</span>
                            )}
                          </div>
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mc-value mc-text-xs text-text-3 [overflow-wrap:anywhere]">
                            <span>Candidate SHA: {dash(attempt.candidate_sha)}</span>
                            {attemptRecord.data?.worktree_ref_publishable && attempt.worktree_ref ? <span>Worktree ref: {attempt.worktree_ref}</span> : null}
                            <span>{dash(attempt.at)}</span>
                            {attempt.evidence_id ? <ForgeEvidenceLink id={attempt.evidence_id} jobId={selectedId} /> : null}
                          </div>
                        </li>
                      ))}
                    </ol>
                  ) : (
                    <div>
                      <p className="mc-caption">
                        Attempt history unavailable — {attemptReason} A later attempt appears as a separate row when the server reports it.
                      </p>
                      {attemptRecord.isPending ? <p className="mc-caption mt-1">Loading exact-attempt record…</p> : null}
                    </div>
                  )
                ) : null}
                {jobTab === 'gates' ? (
                  <>
                    {checkRows.length ? (
                      <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Forge verification checks table">
                        <table className="w-full text-left">
                          <caption className="sr-only">Verification check rows for this job</caption>
                          <thead>
                            <tr className="border-b border-line">
                              <th scope="col" className="mc-meta mc-sticky-col px-2 py-2 font-normal">Check</th>
                              <th scope="col" className="mc-meta px-2 py-2 font-normal">Result</th>
                              <th scope="col" className="mc-meta px-2 py-2 font-normal">Candidate SHA</th>
                              <th scope="col" className="mc-meta px-2 py-2 font-normal">Time</th>
                              <th scope="col" className="mc-meta px-2 py-2 font-normal">Evidence</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-line">
                            {checkRows.map((check, index) => (
                              <tr key={`${check.name}-${index}`}>
                                <td className="mc-sticky-col px-2 py-2 text-xs text-text-1">{check.name}</td>
                                <td className="px-2 py-2 text-xs">
                                  {check.explicitly_not_run ? (
                                    <Badge tone="muted">Not run</Badge>
                                  ) : check.result ? (
                                    <Badge tone={resultTone(check.result)}>{check.result}</Badge>
                                  ) : (
                                    <span className="mc-caption">Result not reported</span>
                                  )}
                                </td>
                                <td className="px-2 py-2 mc-value mc-text-xs text-text-2">{dash(check.candidate_sha)}</td>
                                <td className="px-2 py-2 mc-value mc-text-xs text-text-3">{dash(check.at)}</td>
                                <td className="px-2 py-2">
                                  {check.evidence_id ? (
                                    <ForgeEvidenceLink id={check.evidence_id} jobId={selectedId} />
                                  ) : (
                                    <span className="mc-caption">No evidence available</span>
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <p className="mc-caption">No evidence available — {gateReason ?? 'no check rows were recorded'}. </p>
                    )}
                    <p className="mc-caption mt-2">
                      Forge gate: {job.gate || 'not reported'}. This is the Forge verification gate only;
                      approval and delivery remain separate records.
                    </p>
                   </>
                 ) : null}
                 {jobTab === 'repository_map' ? (
                   <ForgeRepositoryMapPanel
                     csrf={csrf}
                     jobId={selectedId as string}
                     attempt={selectedAttempt}
                     attemptCount={attemptRows.length}
                     view={mapView}
                     node={mapNode}
                     onAttemptChange={selectMapAttempt}
                     onViewChange={selectMapView}
                     onNodeChange={selectMapNode}
                   />
                 ) : null}
                 {jobTab === 'delivery' ? (
                  <div className="space-y-3">
                    <p className="mc-caption">
                      Forge gate: {job.gate || 'not reported'}. A Forge gate pass is not approval. Approval
                      and ship actions are unavailable here: {authority.reason}. Use the owner-approved
                      authority route; this console does not expose a sanctioned approval or delivery action.
                    </p>
                    <div className="mc-panel p-3" data-testid="forge-approval">
                      <div className="mc-meta mb-1">Human review</div>
                      {approval?.available === false ? (
                        <Notice tone="warning">Approval unavailable — {approvalReason}</Notice>
                      ) : null}
                      {approval && approvalHasData ? (
                        <>
                          <dl className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                            <Row label="Scope" value={dash(approval.scope)} />
                            <Row label="Actor" value={dash(approval.actor)} />
                            <Row label="Result" value={dash(approval.result)} />
                            <Row label="Binding" value={dash(approval.binding)} />
                            <Row label="Time" value={dash(approval.at)} />
                          </dl>
                          {approval.evidence_id ? <div className="mt-2"><ForgeEvidenceLink id={approval.evidence_id} jobId={selectedId} /></div> : null}
                        </>
                      ) : approval?.available === false ? null : approval ? (
                        <p className="mc-caption">No approval record reported for this job yet.</p>
                      ) : (
                        <p className="mc-caption">Approval unavailable — {approvalReason}</p>
                      )}
                    </div>
                    <div className="mc-panel p-3" data-testid="forge-delivery">
                      <div className="mc-meta mb-1">Delivery</div>
                      {delivery?.available === false ? (
                        <Notice tone="warning">Delivery unavailable — {deliveryReason}</Notice>
                      ) : null}
                      {delivery && deliveryHasData ? (
                        <>
                          <dl className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                            <Row label="Destination" value={dash(delivery.destination)} />
                            <Row label="Result" value={dash(delivery.result)} />
                            <Row label="Receipt" value={dash(delivery.receipt)} />
                            <Row label="Scope" value={dash(delivery.scope)} />
                            <Row label="Actor" value={dash(delivery.actor)} />
                            <Row label="Binding" value={dash(delivery.binding)} />
                            <Row label="Time" value={dash(delivery.at)} />
                          </dl>
                          {delivery.evidence_id ? <div className="mt-2"><ForgeEvidenceLink id={delivery.evidence_id} jobId={selectedId} /></div> : null}
                        </>
                      ) : delivery?.available === false ? null : delivery ? (
                        <p className="mc-caption">No delivery receipt reported for this job yet.</p>
                      ) : (
                        <p className="mc-caption">Delivery unavailable — {deliveryReason}</p>
                      )}
                      <p className="mc-caption mt-2">Nothing is shipped by this UI; a gate pass never creates a delivery receipt.</p>
                    </div>
                  </div>
                ) : null}
              </TabPanel>
            </>
          )}
        </Panel>
      ) : null}

      {workOrderOpen ? (
      <Panel id="forge-intake" variant="padded" aria-label="New work order">
        <div className="mb-3">
          <h3 className="mc-card-title">New work order</h3>
          <p className="mc-caption mt-1">
            Clear goal and acceptance criteria. Code scope is either derived by the server or
            authorized with the server-derived owner contract above; this intake cannot supply
            arbitrary repository or command text, and submitting never ships or approves a job.
          </p>
        </div>
        {locked ? (
          <div className="mb-3">
            <Notice tone="info">
              Owner token required — submitting a work order is disabled until you{' '}
              <Link className="mc-link" to="/settings">
                unlock in Settings
              </Link>
              .
            </Notice>
          </div>
        ) : null}
        <form ref={intakeFormRef} className="grid grid-cols-1 gap-3 sm:grid-cols-2" onSubmit={onSubmit}>
          <div>
            <label htmlFor="work-request" className="mc-label mb-1 block">Request ID</label>
            <input id="work-request" className="mc-input" value={requestId} disabled={locked} {...fieldErrorProps('work-request-error', submitFieldErrors['work-request'])} onChange={(e) => setRequestId(e.target.value)} />
            <FieldError id="work-request-error" message={submitFieldErrors['work-request']} />
          </div>
          <div>
            <label htmlFor="work-title" className="mc-label mb-1 block">Title</label>
            <input id="work-title" className="mc-input" value={effectiveTitle} disabled={locked} {...fieldErrorProps('work-title-error', submitFieldErrors['work-title'])} onChange={(e) => setTitle(e.target.value)} />
            <FieldError id="work-title-error" message={submitFieldErrors['work-title']} />
          </div>
          <div className="sm:col-span-2">
            <label htmlFor="work-goal" className="mc-label mb-1 block">Task</label>
            <textarea id="work-goal" aria-label="Task" className="mc-textarea" value={effectiveGoal} disabled={locked} {...fieldErrorProps('work-goal-error', submitFieldErrors['work-goal'])} onChange={(e) => setGoal(e.target.value)} placeholder="Describe the bounded change" />
            <FieldError id="work-goal-error" message={submitFieldErrors['work-goal']} />
          </div>
          <div className="sm:col-span-2">
            <label htmlFor="work-acceptance" className="mc-label mb-1 block">Acceptance criteria (one per line)</label>
            <textarea id="work-acceptance" className="mc-textarea" value={acceptance} disabled={locked} {...fieldErrorProps('work-acceptance-error', submitFieldErrors['work-acceptance'])} onChange={(e) => setAcceptance(e.target.value)} />
            <FieldError id="work-acceptance-error" message={submitFieldErrors['work-acceptance']} />
          </div>
          <div className="sm:col-span-2">
            <label htmlFor="work-test-paths" className="mc-label mb-1 block">Test paths (one per line)</label>
            <textarea id="work-test-paths" className="mc-textarea" value={testPaths} disabled={locked} onChange={(e) => setTestPaths(e.target.value)} placeholder="tests/test_example.py" />
          </div>
          <div>
            <label htmlFor="work-scope" className="mc-label mb-1 block">Scope</label>
            <select id="work-scope" className="mc-select" value={jobScope} disabled={locked} onChange={(e) => setJobScope(e.target.value as '' | 'docs' | 'code')}>
              <option value="">Derive from task</option>
              <option value="docs">docs</option>
              <option value="code">code</option>
            </select>
          </div>
          <div>
            <label htmlFor="work-language" className="mc-label mb-1 block">Language (optional)</label>
            <input id="work-language" className="mc-input" value={language} disabled={locked} onChange={(e) => setLanguage(e.target.value)} placeholder="python" />
          </div>
          <div className="sm:col-span-2">
            <label htmlFor="work-authorize-code" className="flex items-start gap-2 text-xs text-text-2">
              <input
                id="work-authorize-code"
                type="checkbox"
                className="mt-0.5"
                checked={authorizeCode}
                disabled={locked}
                onChange={(e) => setAuthorizeCode(e.target.checked)}
              />
              <span>
                Authorize code scope — sends the <span className="mc-value">authorize_code</span> flag only.
                The approving owner is derived by the server from your authenticated owner token; this
                never ships, merges or approves a job. Requires acceptance criteria and test paths, and
                cannot be combined with a docs scope.
              </span>
            </label>
          </div>
          <div className="sm:col-span-2">
            <button type="submit" className="mc-btn mc-btn-primary" disabled={locked || !effectiveTitle.trim() || !effectiveGoal.trim() || submit.isPending}>
              Submit work order
            </button>
          </div>
        </form>
        {submitError ? <div className="mt-3"><ErrorBlock detail={submitError} /></div> : null}
        {submit.error ? <div className="mt-3"><ErrorBlock detail={failureLabel(submit.error)} /></div> : null}
        <details className="mt-4 border-t border-line pt-3">
          <summary className="mc-meta cursor-pointer">Metrics and API diagnostics</summary>
          <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div className="rounded-control border border-line bg-ink-1 px-3 py-2">
              <div className="mc-meta">Total jobs</div>
              <div className="mc-value mt-1 text-sm text-text-1">{metrics.data?.metrics.total_jobs ?? '—'}</div>
            </div>
            <div className="rounded-control border border-line bg-ink-1 px-3 py-2">
              <div className="mc-meta">Passed gates</div>
              <div className="mc-value mt-1 text-sm text-text-1">{metrics.data?.metrics.passed ?? '—'}</div>
            </div>
            <div className="rounded-control border border-line bg-ink-1 px-3 py-2">
              <div className="mc-meta">Blocked</div>
              <div className="mc-value mt-1 text-sm text-text-1">{metrics.data?.metrics.blocked ?? '—'}</div>
            </div>
            <div className="rounded-control border border-line bg-ink-1 px-3 py-2">
              <div className="mc-meta">Verdict mix</div>
              <div className="mc-value mt-1 text-xs text-text-1">
                {Object.entries(metrics.data?.metrics.verdict_mix ?? {}).map(([k, v]) => `${k}:${v}`).join(', ') || '—'}
              </div>
            </div>
          </div>
          <p className="mc-caption mt-2">Caveats: {[...(status.data?.caveats ?? []), ...(metrics.data?.caveats ?? [])].join(', ') || 'none reported'}</p>
        </details>
      </Panel>
      ) : null}

      <ConfirmDialog
        open={confirmDispatch}
        title="Dispatch the next eligible job?"
        body="The server claims the next queued job under Blacksmith policy. The receipt names the job actually claimed. No ship, merge or release is performed."
        confirmLabel="Confirm dispatch"
        busy={runDispatch.isPending}
        onConfirm={() => runDispatch.mutate()}
        onCancel={() => setConfirmDispatch(false)}
      />
    </div>
  )
}
