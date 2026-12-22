import { useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Copy, Plus } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, isAuthRequired, type HealthResponse } from '../api/client'
import { fetchCapabilities, fetchToolStatus, useCsrf } from '../api/pilot'
import { fetchObserveRuntime } from '../api/observe'
import {
  capabilityState,
  failureLabel,
  humanizeCode,
  humanizeReasonCode,
  type CapabilityStatus,
  type OwnerCapabilities,
  type SubsystemAvailability,
} from '../api/planning'
import {
  createAgentConnection,
  fetchAgentConnections,
  hasConnectionAction,
  revokeAgentConnection,
  rotateAgentConnection,
  updateAgentConnection,
  type AgentConnection,
} from '../api/agentConnections'
import {
  addWorkspaceMember,
  fetchWorkspaceContext,
  fetchWorkspaceDirectory,
  fetchWorkspaceMembers,
  fetchWorkspaceResource,
  fetchWorkspaceResources,
  fetchWorkspaceShares,
  isWorkspaceAuthFailure,
  removeWorkspaceMember,
  signInHuman,
  signOutHuman,
  workspaceErrorReason,
  workspaceResourceHref,
  type WorkspaceMember,
  type WorkspaceResource,
  PENDING_CHANNEL_PROFILES,
  channelLabel,
  channelStates,
} from '../api/conversation'
import { useAuth } from '../stores/auth'
import { scopeKey, useChannelDirectory, useScope } from '../components/Butler/queries'
import { UnlockPanel } from './Locked'
import { formatDateTime } from '../lib/format'
import {
  Badge,
  ConfirmDialog,
  EmptyState,
  ErrorBlock,
  FieldError,
  LoadingBlock,
  Notice,
  PageHeader,
  Panel,
  Row,
  fieldErrorProps,
  focusFirstInvalid,
  parseFieldErrors,
  useModalDialog,
  type FieldErrors,
} from '../components/ui'

/*
  Settings exposes honest capability availability. Missing additive keys stay
  Unavailable during rollout; read-only observe surfaces are documented, never
  presented as browser write permission. No secrets are rendered here.
*/

const REPO_GUIDANCE = 'https://github.com/athena254/The-Agency/blob/main/README.md'

/*
  One Settings inspector, six named sections. The index never hides a panel:
  every section stays on the page so a deep link, Back and a mid-page refresh
  keep the same content, and a section that cannot load says why in place.
*/
const SETTINGS_SECTIONS = [
  { id: 'settings-account', label: 'Account' },
  { id: 'settings-workspace-access', label: 'Workspace access' },
  { id: 'settings-agent-connections', label: 'Agent connections' },
  { id: 'settings-channels', label: 'Channels' },
  { id: 'settings-usage', label: 'Usage' },
  { id: 'settings-diagnostics', label: 'Diagnostics' },
] as const

function SettingsSection({
  id,
  title,
  children,
}: {
  id: (typeof SETTINGS_SECTIONS)[number]['id']
  title: string
  children: ReactNode
}) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-24 space-y-4">
      <h2 id={`${id}-title`} className="mc-section-title border-b border-line pb-1">
        {title}
      </h2>
      {children}
    </section>
  )
}

interface SubsystemRow {
  label: string
  keys: string[]
  documented: string
  documentedStatus: CapabilityStatus
  linkLabel: string
  href?: string
  external?: boolean
}

const SUBSYSTEMS: SubsystemRow[] = [
  {
    label: 'Butler and channels',
    keys: ['butler', 'channels', 'direct_chat', 'group_chat', 'collaboration_runs'],
    documented: 'Butler chat is available. Direct chat, group chat, and team runs may not be reported by this server yet; use Threads in the meantime.',
    documentedStatus: 'Available',
    linkLabel: 'Open Threads',
    href: '/threads',
  },
  {
    label: 'Agents and blueprints',
    keys: ['agents', 'blueprints'],
    documented: 'Registered agents can be viewed here. Blueprints cannot be viewed yet — check Agents for the current list.',
    documentedStatus: 'Read only',
    linkLabel: 'View agents',
    href: '/agents',
  },
  {
    label: 'Prompts',
    keys: ['prompts', 'prompt_library'],
    documented: 'Prompts cannot be viewed here yet. Check Skills for related guidance, or check back after this server is updated.',
    documentedStatus: 'Unavailable',
    linkLabel: 'View skills',
    href: '/skills',
  },
  {
    label: 'Tools and skills',
    keys: ['tools', 'skills'],
    documented: 'Tools and skills can be viewed here, but changes are not made from the browser.',
    documentedStatus: 'Read only',
    linkLabel: 'View skills',
    href: '/skills',
  },
  {
    label: 'Workflows',
    keys: ['workflows', 'automation'],
    documented: 'Workflows cannot be viewed here yet. Check Observability for running activity, or check back after an update.',
    documentedStatus: 'Unavailable',
    linkLabel: 'View observability',
    href: '/observability',
  },
  {
    label: 'Tasks and autonomy loop',
    keys: ['tasks', 'autonomy'],
    documented: 'You can view tasks and add planning items. Adding a planning item does not start it running.',
    documentedStatus: 'Read only',
    linkLabel: 'View tasks',
    href: '/tasks',
  },
  {
    label: 'Memory',
    keys: ['memory'],
    documented: 'Memories can be viewed here. Changes happen outside the browser.',
    documentedStatus: 'Read only',
    linkLabel: 'View memories',
    href: '/memories',
  },
  {
    label: 'Evidence and audit',
    keys: ['evidence', 'audit'],
    documented: 'Evidence and the audit log can be viewed here.',
    documentedStatus: 'Read only',
    linkLabel: 'View evidence',
    href: '/evidence',
  },
  {
    label: 'Forge and approvals',
    keys: ['forge', 'approvals'],
    documented: 'Forge jobs can be viewed, but approvals and shipping are not connected in the browser yet. Use the Forge page to check job status.',
    documentedStatus: 'Unavailable',
    linkLabel: 'Open Forge',
    href: '/forge',
  },
  {
    label: 'Forge scheduler (CLI)',
    keys: ['forge_scheduler'],
    documented: 'Schedules are run from the command line, not the browser. See the repository guidance for how to run them.',
    documentedStatus: 'CLI only',
    linkLabel: 'Repository guidance',
    external: true,
  },
  {
    label: 'Lattice and peers',
    keys: ['lattice', 'peers'],
    documented: 'Lattice proposals can be viewed when you have the right permission. Voting still happens in a separate flow.',
    documentedStatus: 'Requires authority',
    linkLabel: 'View Lattice',
    href: '/lattice',
  },
  {
    label: 'Bridges',
    keys: ['bridges'],
    documented: 'Bridge health cannot be viewed here yet. Check Observability for connected services and errors.',
    documentedStatus: 'Unavailable',
    linkLabel: 'View observability',
    href: '/observability',
  },
  {
    label: 'Provider and usage',
    keys: ['provider', 'usage'],
    documented: 'Provider readiness and usage can be viewed here. Secret values are never shown.',
    documentedStatus: 'Read only',
    linkLabel: 'View observability',
    href: '/observability',
  },
]

export function SettingsPage() {
  const scope = useScope()
  const { ownerToken, tokenVerified, workspaceId, setWorkspaceId, humanId, setHumanId, govGrant, authNotice } = useAuth()
  const queryClient = useQueryClient()
  // Bumped on Lock all: remounts the unlock panel so no pasted bearer,
  // rejection notice or verification state survives the lock.
  const [lockGeneration, setLockGeneration] = useState(0)
  const csrf = useCsrf()
  const [params, setParams] = useSearchParams()
  const workspace = workspaceId ?? params.get('workspace') ?? ''
  const [workspaceDraft, setWorkspaceDraft] = useState<string | null>(null)
  const [connectionsOpen, setConnectionsOpen] = useState(false)
  const [instanceName, setInstanceName] = useState('')
  const [connectorType, setConnectorType] = useState('')
  const [connectionWorkspaceDraft, setConnectionWorkspaceDraft] = useState<string | null>(null)
  const [taskClasses, setTaskClasses] = useState('')
  const [minted, setMinted] = useState<{ secret: string; label: string } | null>(null)
  const [copied, setCopied] = useState(false)
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [connectionFieldErrors, setConnectionFieldErrors] = useState<FieldErrors>({})
  const clearConnectionField = (key: string) =>
    setConnectionFieldErrors((prev) => {
      const next = { ...prev }
      delete next[key]
      return next
    })
  const [actionError, setActionError] = useState<string | null>(null)
  const [revokeTarget, setRevokeTarget] = useState<AgentConnection | null>(null)
  const [humanDraft, setHumanDraft] = useState('')
  const [secretDraft, setSecretDraft] = useState('')
  const [humanBusy, setHumanBusy] = useState(false)
  const [humanError, setHumanError] = useState<string | null>(null)
  const [memberDraft, setMemberDraft] = useState('')
  const [memberRole, setMemberRole] = useState('Operator')
  const [memberBusy, setMemberBusy] = useState(false)
  const [memberError, setMemberError] = useState<string | null>(null)
  const [memberTarget, setMemberTarget] = useState<WorkspaceMember | null>(null)
  const [selectedResource, setSelectedResource] = useState<WorkspaceResource | null>(null)
  const dismissRef = useRef<HTMLButtonElement>(null)
  const secretDialogRef = useRef<HTMLDivElement>(null)

  const workspaceInput = workspaceDraft ?? workspace
  const connectionWorkspace = connectionWorkspaceDraft ?? workspace

  // Shared modal discipline for the shown-once secret: seed focus on the
  // safe dismiss action, trap Tab, inert the page, Escape clears it, and
  // focus returns to the invoking Rotate/Create control.
  useModalDialog(secretDialogRef, {
    active: Boolean(minted),
    initialFocusRef: dismissRef,
    onEscape: () => {
      setMinted(null)
      setCopied(false)
    },
  })

  // A scope change (workspace switch, human sign-in/out, lock) drops every
  // workspace-scoped selection, preview and draft before the next paint, so a
  // record or minted secret from the previous scope can never render in the
  // new one.
  useLayoutEffect(() => {
    setSelectedResource(null)
    setMinted(null)
    setCopied(false)
    setWorkspaceDraft(null)
    setConnectionWorkspaceDraft(null)
    setMemberDraft('')
    setMemberError(null)
    setMemberTarget(null)
  }, [scope.session, scope.workspace])

  /** True while the session captured before an await is still the live one. */
  const stillCurrent = (session: string) => useAuth.getState().sessionId === session
  /**
   * True while both the session and the workspace captured before an await
   * are still live. A write started in workspace A must never paint its
   * result or error into workspace B after a switch.
   */
  const stillCurrentScope = (session: string, workspaceAtStart: string) =>
    useAuth.getState().sessionId === session &&
    (useAuth.getState().workspaceId ?? '') === workspaceAtStart

  // Workspace context rides the human cookie session (conversation.ts), not
  // the owner bearer: agent-connections CRUD below stays on the owner token.
  const context = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-context'), workspace, humanId],
    queryFn: ({ signal }) => fetchWorkspaceContext(workspace, signal),
    enabled: Boolean(humanId && workspace),
  })
  const membersQuery = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-members'), workspace, humanId],
    queryFn: ({ signal }) => fetchWorkspaceMembers(workspace, signal),
    enabled: Boolean(humanId && workspace),
  })
  const sharesQuery = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-shares'), workspace, humanId],
    queryFn: ({ signal }) => fetchWorkspaceShares(workspace, signal),
    enabled: Boolean(humanId && workspace),
  })
  const resourcesQuery = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-resources'), workspace, humanId],
    queryFn: ({ signal }) => fetchWorkspaceResources(workspace, signal),
    enabled: Boolean(humanId && workspace),
  })
  const resourceDetail = useQuery({
    queryKey: [...scopeKey(scope, 'workspace-resource'), selectedResource?.id ?? 'none'],
    queryFn: ({ signal }) =>
      fetchWorkspaceResource(workspace, selectedResource!.kind, selectedResource!.id, signal),
    enabled: Boolean(humanId && workspace && selectedResource),
  })
  const connections = useQuery({
    queryKey: [...scopeKey(scope, 'agent-connections'), workspace],
    queryFn: () => fetchAgentConnections(csrf),
    enabled: Boolean(ownerToken && csrf),
  })
  // Verified channel state is owner-scoped and read-only here: identities and
  // bindings are provisioned by trusted server code, never by this page.
  const channelDirectory = useChannelDirectory(csrf, ownerToken)

  const health = useQuery({
    queryKey: scopeKey(scope, 'health'),
    queryFn: () => api.get<HealthResponse>('/api/health'),
    // Locked: do not poll a 401-gated surface; the row below names the lock.
    enabled: Boolean(ownerToken),
    refetchInterval: 10_000,
  })
  const capabilities = useQuery({
    queryKey: scopeKey(scope, 'pilot-capabilities'),
    queryFn: () => fetchCapabilities(csrf) as Promise<OwnerCapabilities>,
    enabled: Boolean(ownerToken && csrf),
    staleTime: 60_000,
  })
  const toolStatus = useQuery({
    queryKey: scopeKey(scope, 'pilot-tool-status'),
    queryFn: () => fetchToolStatus(csrf),
    enabled: Boolean(ownerToken && csrf),
    staleTime: 60_000,
  })
  const runtime = useQuery({
    queryKey: scopeKey(scope, 'observe-runtime'),
    queryFn: () => fetchObserveRuntime(csrf),
    enabled: Boolean(ownerToken && csrf),
  })

  const sentence = (text: string) => {
    const trimmed = text.trim()
    if (!trimmed) return trimmed
    const capitalized = trimmed.charAt(0).toUpperCase() + trimmed.slice(1)
    return /[.!?]$/.test(capitalized) ? capitalized : `${capitalized}.`
  }

  const statusFor = (
    row: SubsystemRow,
  ): {
    status: CapabilityStatus
    reason: string
    fix?: string | null
    missingNote?: string
    rawReason?: string | null
  } => {
    // Evaluate every reported key for the row: the row is available only when
    // all reported keys are available. The documented text/status is used
    // only when the server reports no entry for any of the row's keys
    // (never to mask a reported false). Visible reason text is the server
    // `message` when present, else the humanized reason code; the raw code
    // is kept only for the cell's title attribute.
    const caps = capabilities.data as
      | (OwnerCapabilities & Record<string, unknown>)
      | undefined
    const map = { ...(caps?.subsystems ?? {}), ...(caps?.availability ?? {}) } as Record<
      string,
      boolean | SubsystemAvailability
    >
    const reported = row.keys.filter(
      (key) => key in map || (caps !== undefined && key in caps),
    )
    if (reported.length === 0) {
      return { status: row.documentedStatus, reason: sentence(row.documented) }
    }
    const states = reported.map((key) => ({
      key,
      state: capabilityState(
        (key in map ? map[key] : caps?.[key]) as
          | boolean
          | SubsystemAvailability
          | undefined,
        row.documented,
      ),
    }))
    const missing = row.keys.filter((key) => !reported.includes(key))
    const missingNote = missing.length
      ? `Not reported by this server: ${missing.map((key) => humanizeCode(key)).join(', ')}.`
      : undefined
    const pick = (entries: typeof states) =>
      entries.find((entry) => entry.state.message) ?? entries[0]
    const primaryOf = (entry: (typeof states)[number]) =>
      sentence(
        entry.state.message ??
          humanizeReasonCode(entry.state.rawReason ?? entry.state.reason),
      )
    // Distinct primary sentences across entries, in reported-key order, so
    // no unavailable key's explanation is dropped and duplicates collapse.
    const distinctPrimariesOf = (entries: typeof states) =>
      Array.from(new Set(entries.map((entry) => primaryOf(entry))))
    const fixOf = (entries: typeof states) =>
      entries.find((entry) => entry.state.fix)?.state.fix ?? null
    const rawOf = (entries: typeof states) =>
      entries
        .map((entry) => entry.state.rawReason)
        .filter((value): value is string => Boolean(value))
        .join('; ') || null
    const unavailable = states.filter((entry) => entry.state.status === 'Unavailable')
    if (unavailable.length > 0) {
      return {
        status: 'Unavailable' as CapabilityStatus,
        reason: distinctPrimariesOf(unavailable).join(' '),
        fix: fixOf(unavailable),
        missingNote,
        rawReason: rawOf(unavailable),
      }
    }
    const readOnly = states.filter((entry) => entry.state.status === 'Read only')
    if (readOnly.length > 0) {
      return {
        status: 'Read only' as CapabilityStatus,
        reason: primaryOf(pick(readOnly)),
        fix: fixOf(readOnly),
        missingNote,
        rawReason: rawOf(readOnly),
      }
    }
    const authority = states.filter(
      (entry) =>
        entry.state.status === 'Requires authority' || entry.state.status === 'CLI only',
    )
    if (authority.length > 0) {
      // Status comes from the first authority/CLI entry (existing
      // precedence); pick() may only choose which entry's message/fix text
      // is shown, never which status wins.
      return {
        status: authority[0].state.status,
        reason: primaryOf(pick(authority)),
        fix: fixOf(authority),
        missingNote,
        rawReason: rawOf(authority),
      }
    }
    const withMessage = states.find((entry) => entry.state.message)
    return {
      status: 'Available' as CapabilityStatus,
      reason: withMessage
        ? primaryOf(withMessage)
        : 'Working — all reported parts available.',
      fix: fixOf(states),
      missingNote,
      rawReason: rawOf(states),
    }
  }

  const chatKeys = ['direct_chat', 'group_chat', 'collaboration_runs'] as const
  const chatStates = chatKeys.map((key) => ({
    key,
    label: humanizeCode(key).replace(/^./, (first) => first.toUpperCase()),
    state: capabilityState(
      capabilities.data?.[key] as boolean | SubsystemAvailability | undefined,
      "Chat isn't reported by this server yet.",
    ),
  }))

  const subsystemRows = SUBSYSTEMS.map((row) => ({ row, result: statusFor(row) }))
  const channelStateRows = channelStates(channelDirectory.data)
  const channelThreads = channelDirectory.data?.threads ?? []
  const countFor = (status: CapabilityStatus) =>
    subsystemRows.filter(({ result }) => result.status === status).length
  const summaryChips = (
    [
      { status: 'Available', label: 'working', tone: 'green', dot: '●' },
      { status: 'Read only', label: 'read-only', tone: 'signal', dot: '◐' },
      { status: 'Requires authority', label: 'requires authority', tone: 'amber', dot: '●' },
      { status: 'CLI only', label: 'CLI only', tone: 'amber', dot: '●' },
      { status: 'Unavailable', label: 'unavailable', tone: 'muted', dot: '●' },
    ] as const
  )
    .map((chip) => ({ ...chip, count: countFor(chip.status) }))
    .filter((chip) => chip.count > 0)

  const can = (action: string) => {
    if (!ownerToken) return false
    if (!workspace) return true
    if (context.isPending || context.error || !context.data) return false
    return hasConnectionAction(context.data, action)
  }
  const connectionState = (row: AgentConnection) => row.credential_status.toLowerCase()
  /**
   * A revoked (or expired) credential is terminal: the server refuses every
   * change, so the row offers no action and says what to do instead. State is
   * checked before authority, never after.
   */
  const connectionTerminal = (row: AgentConnection) =>
    ['revoked', 'expired', 'disabled'].includes(connectionState(row))
  const rowCan = (row: AgentConnection, action: string) =>
    !connectionTerminal(row) &&
    can(action) &&
    (row.available_actions.length === 0 ||
      row.available_actions.some(
        (value) => value === action || value === 'manage_agent_connections',
      ))

  const workspaceStatus: { status: CapabilityStatus; reason: string } = !humanId
    ? capabilityState(false, 'No human workspace session is active. Sign in to workspaces to read membership and role.')
    : !workspace
      ? capabilityState(undefined, 'No workspace selected. Enter a workspace ID to read membership and role.')
      : context.isPending
        ? { status: 'Unavailable', reason: 'Loading workspace context…' }
        : context.error
          ? capabilityState(
              false,
              isWorkspaceAuthFailure(context.error)
                ? 'No human workspace session is active. Sign in to workspaces to continue.'
                : workspaceErrorReason(context.error),
            )
        : can('manage_agent_connections')
          ? { status: 'Available', reason: 'The server reports workspace management actions.' }
          : context.data?.role?.toLowerCase() === 'viewer'
            ? capabilityState(
                { read_only: true },
                'Viewer role — inspection only; management requires administrator authority.',
              )
            : {
                status: 'Requires authority',
                reason: 'The server did not report connection management actions for this workspace.',
              }

  const setWorkspace = (event: FormEvent) => {
    event.preventDefault()
    const value = workspaceInput.trim()
    setWorkspaceId(value || null)
    setWorkspaceDraft(null)
    setConnectionWorkspaceDraft(null)
    setParams((previous) => {
      const next = new URLSearchParams(previous)
      if (value) next.set('workspace', value)
      else next.delete('workspace')
      return next
    })
  }

  const canManageMembers = Boolean(
    context.data?.available_actions.includes('members.manage'),
  )

  const dropWorkspaceQueries = () => {
    queryClient.removeQueries({
      predicate: (query) =>
        query.queryKey.some(
          (key) =>
            typeof key === 'string' &&
            (key.startsWith('workspace-') || key === 'workspaces' || key.startsWith('channel-')),
        ),
    })
  }

  const submitHumanSignIn = async (event: FormEvent) => {
    event.preventDefault()
    if (humanBusy || !humanDraft.trim() || !secretDraft) return
    const sessionAtStart = useAuth.getState().sessionId
    setHumanBusy(true)
    setHumanError(null)
    try {
      const session = await signInHuman(humanDraft.trim(), secretDraft)
      // A lock or identity switch while the sign-in was in flight wins: do
      // not revive a session the person already dismissed. The server cookie
      // was just created, so close it again instead of leaving it active.
      if (!stillCurrent(sessionAtStart)) {
        void signOutHuman().catch(() => {})
        return
      }
      // The secret is never stored; only non-secret identifiers are kept.
      setSecretDraft('')
      setHumanId(session.human_id)
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey.includes('workspaces'),
      })
      try {
        const directory = await fetchWorkspaceDirectory()
        const first = directory.workspaces[0]
        if (first && !workspace) {
          setWorkspaceId(first.id)
          setParams((previous) => {
            const next = new URLSearchParams(previous)
            next.set('workspace', first.id)
            return next
          })
        }
      } catch {
        // Signed in; the workspace section surfaces the directory failure.
      }
    } catch (error) {
      if (!stillCurrent(sessionAtStart)) return
      setHumanError(
        isWorkspaceAuthFailure(error)
          ? 'Sign-in was rejected. Check the human ID and secret, then try again.'
          : workspaceErrorReason(error),
      )
    } finally {
      setHumanBusy(false)
    }
  }

  const submitHumanSignOut = async () => {
    if (humanBusy) return
    setHumanBusy(true)
    setHumanError(null)
    try {
      await signOutHuman()
    } catch {
      // An expired session is already signed out server-side; clear locally.
    } finally {
      setHumanId(null)
      setWorkspaceId(null)
      setWorkspaceDraft(null)
      setSelectedResource(null)
      // The typed secret never outlives the session it was entered for.
      setSecretDraft('')
      setHumanDraft('')
      setHumanBusy(false)
      dropWorkspaceQueries()
      setParams((previous) => {
        const next = new URLSearchParams(previous)
        next.delete('workspace')
        return next
      })
    }
  }

  const submitAddMember = async (event: FormEvent) => {
    event.preventDefault()
    if (memberBusy || !memberDraft.trim() || !workspace) return
    const session = useAuth.getState().sessionId
    const workspaceAtStart = workspace
    setMemberBusy(true)
    setMemberError(null)
    try {
      await addWorkspaceMember(workspaceAtStart, memberDraft.trim(), memberRole)
      if (!stillCurrentScope(session, workspaceAtStart)) return
      setMemberDraft('')
      void context.refetch()
      void membersQuery.refetch()
    } catch (error) {
      if (stillCurrentScope(session, workspaceAtStart)) setMemberError(workspaceErrorReason(error))
    } finally {
      setMemberBusy(false)
    }
  }

  const submitRemoveMember = async (member: WorkspaceMember) => {
    if (memberBusy || !workspace) return
    const session = useAuth.getState().sessionId
    const workspaceAtStart = workspace
    setMemberBusy(true)
    setMemberError(null)
    try {
      await removeWorkspaceMember(workspaceAtStart, member.id)
      if (!stillCurrentScope(session, workspaceAtStart)) return
      setMemberTarget(null)
      void context.refetch()
      void membersQuery.refetch()
    } catch (error) {
      if (stillCurrentScope(session, workspaceAtStart)) setMemberError(workspaceErrorReason(error))
    } finally {
      setMemberBusy(false)
    }
  }

  /**
   * U05 deliberate lock: clear every in-memory authority, drop private
   * caches, selections, previews and drafts, and close the human server
   * session (or say that it could not be closed). Pending server-side jobs
   * are untouched.
   */
  const lockEverything = async () => {
    const human = useAuth.getState().humanId
    useAuth.getState().lockAll()
    setLockGeneration((value) => value + 1)
    setHumanDraft('')
    setSecretDraft('')
    setHumanError(null)
    setActionError(null)
    setFormError(null)
    setConnectionsOpen(false)
    setRevokeTarget(null)
    setParams((previous) => {
      const next = new URLSearchParams(previous)
      next.delete('workspace')
      return next
    })
    await queryClient.cancelQueries()
    dropWorkspaceQueries()
    if (!human) return
    try {
      await signOutHuman()
    } catch {
      useAuth.getState().setAuthNotice(
        `Locked this browser as ${human}, but the workspace server session could not be closed. It may stay active until it expires.`,
      )
    }
  }

  const showSecret = (secret: string | null, label: string) => {
    if (!secret) throw new Error('The server did not return a credential. Nothing was displayed or stored.')
    setMinted({ secret, label })
    setCopied(false)
  }

  const createConnection = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || !instanceName.trim() || !connectorType.trim()) return
    const session = useAuth.getState().sessionId
    setBusy(true)
    setFormError(null)
    setActionError(null)
    try {
      if (!connectionWorkspace.trim()) {
        setFormError('An allowed workspace is required to provision a connection.')
        setConnectionFieldErrors({ 'connection-workspace': 'An allowed workspace is required to provision a connection.' })
        window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('connection-form')))
        return
      }
      const allowed = taskClasses.split(',').map((entry) => entry.trim()).filter(Boolean)
      const known = ['research', 'marketing', 'coding', 'software_build']
      if (!allowed.length || allowed.some((value) => !known.includes(value))) {
        setFormError('Enter allowed task classes from: research, marketing, coding, software_build.')
        setConnectionFieldErrors({ 'connection-classes': 'Enter allowed task classes from: research, marketing, coding, software_build.' })
        window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('connection-form')))
        return
      }
      setConnectionFieldErrors({})
      const result = await createAgentConnection(csrf, {
        display_name: instanceName.trim(),
        connector_type: connectorType.trim(),
        workspace_id: connectionWorkspace.trim(),
        allowed_work_types: allowed,
      })
      if (!stillCurrent(session)) return
      showSecret(result.secret, `${result.connection?.instance_name ?? instanceName.trim()} — credential`)
      setInstanceName('')
      setConnectorType('')
      setTaskClasses('')
      setConnectionWorkspaceDraft(null)
      setConnectionsOpen(false)
      void connections.refetch()
    } catch (error) {
      if (!stillCurrent(session)) return
      setFormError(failureLabel(error))
      const parsed = parseFieldErrors(error)
      const mapped: FieldErrors = {}
      const aliases: Record<string, string> = {
        display_name: 'connection-name',
        instance_name: 'connection-name',
        connector_type: 'connection-type',
        workspace_id: 'connection-workspace',
        allowed_workspace: 'connection-workspace',
        allowed_work_types: 'connection-classes',
        allowed_task_classes: 'connection-classes',
      }
      for (const [field, message] of Object.entries(parsed)) {
        mapped[aliases[field] ?? field] = message
      }
      if (Object.keys(mapped).length) {
        setConnectionFieldErrors(mapped)
        window.requestAnimationFrame(() => focusFirstInvalid(document.getElementById('connection-form')))
      }
    } finally {
      setBusy(false)
    }
  }

  const rotateConnection = async (row: AgentConnection) => {
    if (busy) return
    const session = useAuth.getState().sessionId
    setBusy(true)
    setActionError(null)
    try {
      const result = await rotateAgentConnection(csrf, { id: row.id, version: row.version })
      if (!stillCurrent(session)) return
      showSecret(result.secret, `${row.instance_name} — rotated credential`)
      void connections.refetch()
    } catch (error) {
      if (stillCurrent(session)) setActionError(failureLabel(error))
    } finally {
      setBusy(false)
    }
  }

  const togglePause = async (row: AgentConnection) => {
    if (busy) return
    const session = useAuth.getState().sessionId
    setBusy(true)
    setActionError(null)
    try {
      await updateAgentConnection(csrf, row.id, {
        version: row.version,
        status: row.credential_status.toLowerCase() === 'paused' ? 'active' : 'paused',
      })
      if (!stillCurrent(session)) return
      void connections.refetch()
    } catch (error) {
      if (stillCurrent(session)) setActionError(failureLabel(error))
    } finally {
      setBusy(false)
    }
  }

  const confirmRevoke = async () => {
    if (!revokeTarget || busy) return
    const session = useAuth.getState().sessionId
    setBusy(true)
    setActionError(null)
    try {
      await revokeAgentConnection(csrf, revokeTarget.id)
      if (!stillCurrent(session)) return
      setRevokeTarget(null)
      void connections.refetch()
    } catch (error) {
      if (stillCurrent(session)) setActionError(failureLabel(error))
    } finally {
      setBusy(false)
    }
  }

  const copySecret = async () => {
    if (!minted) return
    try {
      await navigator.clipboard.writeText(minted.secret)
      setCopied(true)
    } catch {
      setActionError('Clipboard unavailable. Select the secret and copy it manually before dismissing.')
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader title="Settings" detail="Account, workspace access, agent connections, channels, usage and diagnostics in one place." />

      <nav aria-label="Settings sections" className="mc-panel px-3 py-2">
        <ul className="flex flex-wrap gap-2">
          {SETTINGS_SECTIONS.map((section) => (
            <li key={section.id}>
              <a className="mc-btn" href={`#${section.id}`}>
                {section.label}
              </a>
            </li>
          ))}
        </ul>
      </nav>

      <SettingsSection id="settings-account" title="Account">
      <Panel variant="section">
        <h3 className="mc-section-title mb-3">Owner connection</h3>
        <p className="mb-3 text-xs leading-relaxed text-text-3">
          The bearer authorizes the owner-pilot surface. It is held in memory for this session only —
          never written to disk, logs or the repository.
        </p>
        <UnlockPanel key={lockGeneration} />
      </Panel>

      <Panel variant="section" aria-label="Access and lock">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="mc-section-title">Access and lock</h3>
            <p className="mc-caption mt-1">
              Owner token, governance grant and the human workspace session are separate authorities.
            </p>
          </div>
          <button type="button" className="mc-btn mc-btn-danger min-h-11" onClick={() => void lockEverything()}>
            Lock all
          </button>
        </div>
        <dl className="grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-3">
          <Row
            label="Owner token"
            value={ownerToken ? (tokenVerified ? 'Verified for this session' : 'Set, not verified yet') : 'None'}
          />
          <Row label="Governance grant" value={govGrant ? 'Set for this session' : 'None'} />
          <Row label="Human workspace session" value={humanId ? `Signed in as ${humanId}` : 'None'} />
        </dl>
        <p className="mc-caption mt-2">
          Lock all clears the owner token and governance grant from this tab, drops cached private
          results, selections, previews and drafts, and signs out the human workspace session.
          Pending work on the server keeps running; only this browser loses access.
        </p>
        {authNotice ? (
          <div className="mt-2"><Notice tone="warning">{authNotice}</Notice></div>
        ) : null}
      </Panel>
      </SettingsSection>

      <SettingsSection id="settings-workspace-access" title="Workspace access">
      <section className="mc-panel px-5 py-4" aria-label="Human workspace sign-in" id="human-workspace-signin">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h3 className="mc-section-title">Human workspace sign-in</h3>
          <Badge tone={humanId ? 'green' : 'muted'}>
            {humanId ? `Signed in as ${humanId}` : 'Not signed in'}
          </Badge>
        </div>
        <p className="mb-3 text-xs leading-relaxed text-text-3">
          Human workspaces use their own cookie session, separate from the owner token above. The
          secret is sent once at sign-in and is never stored in this page. Whether sessions,
          members and shares survive a restart depends on this deployment: a server configured
          with a workspace database keeps them, an in-memory server does not. This page cannot
          confirm which storage the connected server uses.
        </p>
        {humanId ? (
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-text-1">Signed in as {humanId}</span>
            <p className="mc-caption">Signing out clears the workspace session and its private views on this device.</p>
            <button
              type="button"
              className="mc-btn mc-btn-danger min-h-11"
              disabled={humanBusy}
              onClick={() => void submitHumanSignOut()}
            >
              Sign out of workspaces
            </button>
          </div>
        ) : (
          <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => void submitHumanSignIn(event)}>
            <div className="min-w-[10rem] flex-1">
              <label htmlFor="human-workspace-id" className="mc-label mb-1 block">Human ID</label>
              <input
                id="human-workspace-id"
                className="mc-input min-h-11"
                value={humanDraft}
                onChange={(event) => setHumanDraft(event.target.value)}
                autoComplete="username"
                spellCheck={false}
              />
            </div>
            <div className="min-w-[10rem] flex-1">
              <label htmlFor="human-workspace-secret" className="mc-label mb-1 block">Secret</label>
              <input
                id="human-workspace-secret"
                className="mc-input min-h-11"
                type="password"
                value={secretDraft}
                onChange={(event) => setSecretDraft(event.target.value)}
                autoComplete="current-password"
                spellCheck={false}
              />
            </div>
            <button
              type="submit"
              className="mc-btn mc-btn-primary min-h-11"
              disabled={humanBusy || !humanDraft.trim() || !secretDraft}
            >
              {humanBusy ? 'Signing in…' : 'Sign in to workspaces'}
            </button>
          </form>
        )}
        {humanError ? (
          <div className="mt-3"><ErrorBlock detail={humanError} onRetry={() => setHumanError(null)} /></div>
        ) : null}
      </section>

      <Panel variant="section" aria-label="Workspace membership and role">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h3 className="mc-section-title">Workspace</h3>
          <Badge tone={workspaceStatus.status === 'Available' ? 'green' : workspaceStatus.status === 'Read only' ? 'signal' : workspaceStatus.status === 'Requires authority' ? 'amber' : 'muted'}>
            {workspaceStatus.status}: {workspaceStatus.reason}
          </Badge>
        </div>
        <form className="mb-2 flex flex-wrap items-end gap-2" onSubmit={setWorkspace}>
          <div className="min-w-[12rem] flex-1">
            <label htmlFor="settings-workspace" className="mc-label mb-1 block">Workspace ID</label>
            <input
              id="settings-workspace"
              className="mc-input"
              placeholder="workspace id"
              value={workspaceInput}
              onChange={(event) => setWorkspaceDraft(event.target.value)}
              autoComplete="off"
            />
          </div>
          <button type="submit" className="mc-btn">Use workspace</button>
        </form>
        <p className="mc-caption">The selected workspace is kept in the URL and used by Tasks → Incoming and agent connections. Workspace sessions, members, shares and channel bindings survive a restart only when this deployment runs with a workspace database; otherwise they are held in memory. This page cannot confirm which storage the connected server uses.</p>
        {!humanId ? (
          <div className="mt-3">
            <Notice tone="info">
              Sign in with a human workspace account above to read membership and role — the owner
              token alone does not unlock workspaces.{' '}
              <a className="mc-link" href="#human-workspace-signin">Sign in to workspaces</a>
            </Notice>
          </div>
        ) : !workspace ? (
          <div className="mt-3"><Notice tone="info">No workspace selected. Enter a workspace ID to read its context.</Notice></div>
        ) : context.isPending ? (
          <LoadingBlock label="Loading workspace context…" />
        ) : context.error ? (
          isWorkspaceAuthFailure(context.error) ? (
            <div className="mt-3">
              <Notice tone="warning">
                Your human workspace session is no longer active.{' '}
                <a className="mc-link" href="#human-workspace-signin">Sign in to workspaces</a> to continue.
              </Notice>
            </div>
          ) : (
            <div className="mt-3"><ErrorBlock detail={workspaceErrorReason(context.error)} onRetry={() => void context.refetch()} /></div>
          )
        ) : (
          <div className="mt-3 space-y-3">
            <dl className="grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-3">
              <Row label="Workspace" value={context.data?.id ?? workspace} />
              <Row label="Role" value={context.data?.role ?? 'Not reported'} />
              <Row
                label="Available actions"
                value={context.data?.available_actions.length ? context.data.available_actions.join(', ') : 'None reported'}
              />
            </dl>
            {context.data?.memberSummary ? (
              <p className="mc-caption">Membership: {context.data.memberSummary}</p>
            ) : null}
            {memberError ? (
              <div><ErrorBlock detail={memberError} onRetry={() => setMemberError(null)} /></div>
            ) : null}
            <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Workspace members table">
              <table className="w-full text-left">
                <caption className="sr-only">Workspace members</caption>
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Member</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Role</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {(membersQuery.data ?? context.data?.members ?? []).length ? (
                    (membersQuery.data ?? context.data?.members ?? []).map((member) => (
                      <tr key={member.id}>
                        <td className="px-2 py-1.5 text-xs text-text-1">{member.name}</td>
                        <td className="px-2 py-1.5 text-xs text-text-2">{member.role ?? 'Not reported'}</td>
                        <td className="px-2 py-1.5">
                          {canManageMembers ? (
                            <button
                              type="button"
                              className="mc-btn min-h-11"
                              disabled={memberBusy}
                              aria-label={`Remove member ${member.name}`}
                              onClick={() => setMemberTarget(member)}
                            >
                              Remove
                            </button>
                          ) : (
                            <span className="mc-caption">Requires members.manage</span>
                          )}
                        </td>
                      </tr>
                    ))
                  ) : (
                    <tr><td colSpan={3} className="px-2 py-2 mc-caption">Individual members are not reported; the server exposes a role summary instead.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            {canManageMembers ? (
              <form className="flex flex-wrap items-end gap-2" data-testid="add-member-form" onSubmit={(event) => void submitAddMember(event)}>
                <div className="min-w-[10rem] flex-1">
                  <label htmlFor="new-member-id" className="mc-label mb-1 block">New member human ID</label>
                  <input id="new-member-id" className="mc-input min-h-11" value={memberDraft} onChange={(event) => setMemberDraft(event.target.value)} autoComplete="off" spellCheck={false} />
                </div>
                <div>
                  <label htmlFor="new-member-role" className="mc-label mb-1 block">Role</label>
                  <select id="new-member-role" className="mc-select min-h-11 w-auto" value={memberRole} onChange={(event) => setMemberRole(event.target.value)}>
                    <option>Administrator</option>
                    <option>Operator</option>
                    <option>Viewer</option>
                  </select>
                </div>
                <button type="submit" className="mc-btn min-h-11" disabled={memberBusy || !memberDraft.trim()}>
                  {memberBusy ? 'Adding…' : 'Add member'}
                </button>
              </form>
            ) : (
              <p className="mc-caption">Adding or removing members requires the members.manage action.</p>
            )}
            <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Workspace connectors table">
              <table className="w-full text-left">
                <caption className="sr-only">Workspace connector summary</caption>
                <thead>
                  <tr className="border-b border-line">
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Connector</th>
                    <th scope="col" className="mc-meta px-2 py-2 font-normal">Status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {context.data?.connectors.length ? (
                    context.data.connectors.map((connector) => (
                      <tr key={`${connector.name}-${connector.status}`}>
                        <td className="px-2 py-1.5 text-xs text-text-1">{connector.name}</td>
                        <td className="px-2 py-1.5 text-xs text-text-2">{connector.status}</td>
                      </tr>
                    ))
                  ) : (
                    <tr><td colSpan={2} className="px-2 py-2 mc-caption">No connectors reported by the server.</td></tr>
                  )}
                </tbody>
              </table>
            </div>

            <div>
              <h4 className="mc-label mb-2">Shares</h4>
              {sharesQuery.isPending ? (
                <LoadingBlock label="Loading shares…" />
              ) : sharesQuery.error ? (
                isWorkspaceAuthFailure(sharesQuery.error) ? (
                  <Notice tone="warning">Your human workspace session is no longer active. <a className="mc-link" href="#human-workspace-signin">Sign in to workspaces</a> to continue.</Notice>
                ) : (
                  <ErrorBlock detail={workspaceErrorReason(sharesQuery.error)} onRetry={() => void sharesQuery.refetch()} />
                )
              ) : !(sharesQuery.data ?? []).length ? (
                <p className="mc-caption">No shares are recorded for this workspace.</p>
              ) : (
                <div className="mc-table-wrap">
                  <table className="w-full text-left" data-testid="workspace-shares-table">
                    <caption className="sr-only">Workspace shares</caption>
                    <thead>
                      <tr className="border-b border-line">
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Resource</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Visibility</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Shared with</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Shared by</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Reason</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {(sharesQuery.data ?? []).map((share) => (
                        <tr key={share.id}>
                          <td className="px-2 py-1.5 text-xs text-text-1">{share.resource.kind}:{share.resource.id}</td>
                          <td className="px-2 py-1.5 text-xs text-text-2">{share.visibility}</td>
                          <td className="px-2 py-1.5 text-xs text-text-2">{share.shared_with.length ? share.shared_with.join(', ') : '—'}</td>
                          <td className="px-2 py-1.5 text-xs text-text-2">{share.shared_by}</td>
                          <td className="px-2 py-1.5 text-xs text-text-2">{share.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div>
              <h4 className="mc-label mb-2">Resources</h4>
              {resourcesQuery.isPending ? (
                <LoadingBlock label="Loading resources…" />
              ) : resourcesQuery.error ? (
                isWorkspaceAuthFailure(resourcesQuery.error) ? (
                  <Notice tone="warning">Your human workspace session is no longer active. <a className="mc-link" href="#human-workspace-signin">Sign in to workspaces</a> to continue.</Notice>
                ) : (
                  <ErrorBlock detail={workspaceErrorReason(resourcesQuery.error)} onRetry={() => void resourcesQuery.refetch()} />
                )
              ) : !(resourcesQuery.data ?? []).length ? (
                <p className="mc-caption">No resources are visible to this session in this workspace.</p>
              ) : (
                <div className="mc-table-wrap">
                  <table className="w-full text-left" data-testid="workspace-resources-table">
                    <caption className="sr-only">Workspace resources</caption>
                    <thead>
                      <tr className="border-b border-line">
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Title</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Kind</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Visibility</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Owner</th>
                        <th scope="col" className="mc-label px-2 py-2 font-normal">Open</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {(resourcesQuery.data ?? []).map((resource) => {
                        const href = workspaceResourceHref(resource)
                        return (
                          <tr key={resource.id}>
                            <td className="px-2 py-1.5 text-xs text-text-1">{resource.title}</td>
                            <td className="px-2 py-1.5 text-xs text-text-2">{resource.kind}</td>
                            <td className="px-2 py-1.5 text-xs text-text-2">{resource.visibility}</td>
                            <td className="px-2 py-1.5 text-xs text-text-2">{resource.owner_human_id}</td>
                            <td className="px-2 py-1.5">
                              <div className="flex flex-wrap gap-1">
                                <button
                                  type="button"
                                  className="mc-btn min-h-11"
                                  aria-expanded={selectedResource?.id === resource.id}
                                  onClick={() => setSelectedResource(resource)}
                                >
                                  Details
                                </button>
                                {href ? (
                                  <Link className="mc-btn min-h-11" to={href}>Open</Link>
                                ) : null}
                              </div>
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
              {selectedResource ? (
                <div className="mc-panel mt-3 px-3 py-3" data-testid="workspace-resource-detail" aria-label="Resource details">
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <span className="mc-label">Resource details</span>
                    <button type="button" className="mc-btn min-h-11" onClick={() => setSelectedResource(null)}>Close</button>
                  </div>
                  {resourceDetail.isPending ? (
                    <LoadingBlock label="Loading resource…" />
                  ) : resourceDetail.error ? (
                    isWorkspaceAuthFailure(resourceDetail.error) ? (
                      <Notice tone="warning">Your human workspace session is no longer active. <a className="mc-link" href="#human-workspace-signin">Sign in to workspaces</a> to continue.</Notice>
                    ) : (
                      <ErrorBlock detail={workspaceErrorReason(resourceDetail.error)} onRetry={() => void resourceDetail.refetch()} />
                    )
                  ) : (
                    <dl className="grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-3">
                      <Row label="Title" value={(resourceDetail.data ?? selectedResource).title} />
                      <Row label="Kind" value={(resourceDetail.data ?? selectedResource).kind} />
                      <Row label="ID" value={(resourceDetail.data ?? selectedResource).id} />
                      <Row label="Visibility" value={(resourceDetail.data ?? selectedResource).visibility} />
                      <Row label="Owner" value={(resourceDetail.data ?? selectedResource).owner_human_id} />
                      <Row
                        label="Shared with"
                        value={(resourceDetail.data ?? selectedResource).shared_with.length
                          ? (resourceDetail.data ?? selectedResource).shared_with.join(', ')
                          : 'None'}
                      />
                      <Row
                        label="Linked record"
                        value={
                          typeof (resourceDetail.data ?? selectedResource).payload?.pilot_id === 'string'
                            ? String((resourceDetail.data ?? selectedResource).payload?.pilot_id)
                            : 'Not reported'
                        }
                      />
                      <Row
                        label="Updated"
                        value={(resourceDetail.data ?? selectedResource).updated_at ?? 'Not reported'}
                      />
                    </dl>
                  )}
                  {!workspaceResourceHref(selectedResource) ? (
                    <p className="mc-caption mt-2">This resource kind has no page to open yet; the metadata above is the honest detail view.</p>
                  ) : null}
                </div>
              ) : null}
            </div>
          </div>
        )}
      </Panel>
      </SettingsSection>

      <SettingsSection id="settings-agent-connections" title="Agent connections">
      <Panel variant="section" aria-label="Agent connections">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="mc-section-title">Agent connections</h3>
            <p className="mc-caption mt-1">Revocable machine identities for external agent instances. Secrets are never shown here.</p>
          </div>
          {can('create_agent_connection') && !connectionsOpen ? (
            <button
              type="button"
              className="mc-btn mc-btn-primary"
              aria-expanded={connectionsOpen}
              onClick={() => { setConnectionsOpen((open) => !open); setFormError(null) }}
            >
              <Plus size={13} /> New connection
            </button>
          ) : (
            <Badge tone="amber">Requires authority — management actions not granted</Badge>
          )}
        </div>

        {connectionsOpen && can('create_agent_connection') ? (
          <form id="connection-form" className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2" onSubmit={(event) => void createConnection(event)}>
            <div>
              <label htmlFor="connection-name" className="mc-label mb-1 block">Instance name</label>
              <input id="connection-name" className="mc-input" value={instanceName} {...fieldErrorProps('connection-name-error', connectionFieldErrors['connection-name'])} onChange={(event) => { setInstanceName(event.target.value); clearConnectionField('connection-name') }} />
              <FieldError id="connection-name-error" message={connectionFieldErrors['connection-name']} />
            </div>
            <div>
              <label htmlFor="connection-type" className="mc-label mb-1 block">Connector type</label>
              <input id="connection-type" className="mc-input" value={connectorType} {...fieldErrorProps('connection-type-error', connectionFieldErrors['connection-type'])} onChange={(event) => { setConnectorType(event.target.value); clearConnectionField('connection-type') }} />
              <FieldError id="connection-type-error" message={connectionFieldErrors['connection-type']} />
            </div>
            <div>
              <label htmlFor="connection-workspace" className="mc-label mb-1 block">Allowed workspace</label>
              <input id="connection-workspace" className="mc-input" value={connectionWorkspace} {...fieldErrorProps('connection-workspace-error', connectionFieldErrors['connection-workspace'])} onChange={(event) => { setConnectionWorkspaceDraft(event.target.value); clearConnectionField('connection-workspace') }} />
              <FieldError id="connection-workspace-error" message={connectionFieldErrors['connection-workspace']} />
            </div>
            <div>
              <label htmlFor="connection-classes" className="mc-label mb-1 block">Allowed task classes (comma separated)</label>
              <input id="connection-classes" className="mc-input" value={taskClasses} {...fieldErrorProps('connection-classes-error', connectionFieldErrors['connection-classes'])} onChange={(event) => { setTaskClasses(event.target.value); clearConnectionField('connection-classes') }} />
              <FieldError id="connection-classes-error" message={connectionFieldErrors['connection-classes']} />
            </div>
            <div className="flex flex-wrap gap-2 sm:col-span-2">
              <button type="submit" className="mc-btn mc-btn-primary" disabled={busy || !instanceName.trim() || !connectorType.trim()}>
                {busy ? 'Creating…' : 'Create connection'}
              </button>
              <button type="button" className="mc-btn" onClick={() => setConnectionsOpen(false)}>Cancel</button>
            </div>
            {formError ? <div className="sm:col-span-2"><ErrorBlock detail={formError} onRetry={() => setFormError(null)} /></div> : null}
          </form>
        ) : null}

        {actionError && !minted ? (
          <div className="mb-3"><ErrorBlock detail={actionError} onRetry={() => setActionError(null)} /></div>
        ) : null}

        {!ownerToken ? (
          <Notice tone="info">Sign in to read agent connections.</Notice>
        ) : connections.isPending ? (
          <LoadingBlock label="Loading agent connections…" />
        ) : connections.error ? (
          <ErrorBlock detail={failureLabel(connections.error)} onRetry={() => void connections.refetch()} />
        ) : !connections.data?.length ? (
          <EmptyState
            title="No agent connections"
            detail="An authorized administrator can provision a connection. No sample credentials are shown."
          />
        ) : (
          <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Agent connections table">
            <table data-testid="agent-connections-table" className="w-full text-left">
              <caption className="sr-only">Provisioned external agent connections</caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta mc-sticky-col px-2 py-2 font-normal">Instance name</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Connector type</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Allowed workspace</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Allowed task classes</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Usage limits</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Last accepted activity</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Credential status</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {connections.data.map((row) => (
                  <tr key={row.id}>
                    <td className="mc-sticky-col px-2 py-2 text-xs text-text-1">{row.instance_name}</td>
                    <td className="px-2 py-2 text-xs text-text-2">{row.connector_type}</td>
                    <td className="px-2 py-2 text-xs text-text-2">{row.allowed_workspace}</td>
                    <td className="px-2 py-2 text-xs text-text-2">
                      {row.allowed_task_classes.length ? row.allowed_task_classes.join(', ') : 'Not reported'}
                    </td>
                    <td className="px-2 py-2 text-xs text-text-2">{row.usage_limits}</td>
                    <td className="whitespace-nowrap px-2 py-2 mc-value text-xs text-text-2">
                      {row.last_accepted_activity ? formatDateTime(row.last_accepted_activity, true) : 'No accepted activity reported'}
                    </td>
                    <td className="px-2 py-2">
                      <Badge tone={connectionTerminal(row) ? 'red' : connectionState(row) === 'paused' ? 'amber' : 'green'}>
                        {row.credential_status}
                      </Badge>
                    </td>
                    <td className="px-2 py-2">
                      <div className="flex flex-wrap gap-1">
                        {connectionTerminal(row) ? (
                          <span className="mc-caption">
                            {connectionState(row) === 'expired' || connectionState(row) === 'disabled'
                              ? 'This credential is no longer usable. Provision a new connection instead.'
                              : 'This credential is revoked and cannot be used. Provision a new connection instead.'}
                          </span>
                        ) : (
                          <>
                            {rowCan(row, 'rotate_agent_connection') ? (
                              <button type="button" className="mc-btn" disabled={busy} onClick={() => void rotateConnection(row)}>Rotate</button>
                            ) : null}
                            {rowCan(row, 'pause_agent_connection') ? (
                              <button type="button" className="mc-btn" disabled={busy} onClick={() => void togglePause(row)}>
                                {row.credential_status.toLowerCase() === 'paused' ? 'Resume' : 'Pause'}
                              </button>
                            ) : null}
                            {rowCan(row, 'revoke_agent_connection') ? (
                              <button type="button" className="mc-btn mc-btn-danger" disabled={busy} onClick={() => setRevokeTarget(row)}>Revoke</button>
                            ) : null}
                            {!rowCan(row, 'rotate_agent_connection') && !rowCan(row, 'pause_agent_connection') && !rowCan(row, 'revoke_agent_connection') ? (
                              <span className="mc-caption">Requires authority</span>
                            ) : null}
                          </>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
      </SettingsSection>

      <SettingsSection id="settings-channels" title="Channels">
      <Panel variant="section" aria-label="Channels">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="mc-section-title">Channels</h3>
            <p className="mc-caption mt-1">
              Verified browser and Telegram bindings. Read-only: channel identities and bindings are
              provisioned by trusted server code, and no credential is ever shown here.
            </p>
          </div>
          {ownerToken ? (
            <button
              type="button"
              className="mc-btn"
              onClick={() => void channelDirectory.refetch()}
              disabled={channelDirectory.isFetching}
            >
              Refresh channels
            </button>
          ) : null}
        </div>
        {!ownerToken ? (
          <Notice tone="info">Sign in with the owner token to read channel state.</Notice>
        ) : channelDirectory.isPending ? (
          <LoadingBlock label="Loading channel state…" />
        ) : channelDirectory.error ? (
          <ErrorBlock
            detail={failureLabel(channelDirectory.error)}
            onRetry={() => void channelDirectory.refetch()}
          />
        ) : (
          <>
            <div className="mb-2 flex flex-wrap items-baseline gap-2">
              <span className="mc-caption">Source: /api/pilot/channels/threads · owner session</span>
              {channelDirectory.dataUpdatedAt ? (
                <span className="mc-caption">
                  · loaded {formatDateTime(new Date(channelDirectory.dataUpdatedAt).toISOString(), true)}
                </span>
              ) : null}
            </div>
            {!channelDirectory.data?.available ? (
              <div className="mb-2">
                <Notice tone="warning">
                  {channelDirectory.data?.message ??
                    humanizeReasonCode(channelDirectory.data?.reason ?? 'channel directory unavailable')}
                  {channelDirectory.data?.fix ? ` ${channelDirectory.data.fix}` : ''}
                </Notice>
              </div>
            ) : null}
            {channelStateRows.length ? (
              <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Channel profiles table">
                <table className="w-full text-left" data-testid="channel-profiles-table">
                  <caption className="sr-only">Channel profiles, verification and what each permits</caption>
                  <thead>
                    <tr className="border-b border-line">
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Channel</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">State</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Permits</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Detail</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {channelStateRows.map((row) => {
                      const verified = row.available && row.verified
                      return (
                        <tr key={row.channel}>
                          <td className="px-2 py-2 text-xs text-text-1">{channelLabel(row.channel)}</td>
                          <td className="px-2 py-2">
                            <Badge tone={verified ? 'green' : 'muted'}>
                              {verified ? 'Verified' : 'Unverified'}
                            </Badge>
                          </td>
                          <td className="px-2 py-2 text-xs text-text-2">
                            {verified ? 'History and relay through its binding' : 'No history · no relay'}
                          </td>
                          <td className="px-2 py-2 text-xs text-text-2">
                            {row.message ?? humanizeReasonCode(row.reason)}
                            {row.fix ? ` ${row.fix}` : null}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="mc-caption">The server did not report any channel profile.</p>
            )}
            <p className="mc-caption mt-2">
              Not exposed here: {PENDING_CHANNEL_PROFILES.map((channel) => channelLabel(channel)).join(', ')}.
              Each stays out of this workspace until its channel contract is implemented and
              verified; nothing on this page changes a permission or a memory scope.
            </p>
            <h4 className="mc-label mb-2 mt-4">Verified channel threads</h4>
            {channelThreads.length ? (
              <div className="mc-table-wrap">
                <table className="w-full text-left" data-testid="channel-threads-table">
                  <caption className="sr-only">Verified channel threads visible to this session</caption>
                  <thead>
                    <tr className="border-b border-line">
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Thread</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Origin</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Channels</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Visibility</th>
                      <th scope="col" className="mc-meta px-2 py-2 font-normal">Open</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {channelThreads.map((row) => (
                      <tr key={row.shared_thread_id}>
                        <td className="px-2 py-1.5 text-xs text-text-1">{row.title}</td>
                        <td className="px-2 py-1.5 text-xs text-text-2">{channelLabel(row.source_channel)}</td>
                        <td className="px-2 py-1.5 text-xs text-text-2">
                          {row.channels.length ? row.channels.map((channel) => channelLabel(channel)).join(', ') : 'Not reported'}
                        </td>
                        <td className="px-2 py-1.5 text-xs text-text-2">{row.visibility ?? 'Not reported'}</td>
                        <td className="px-2 py-1.5">
                          <Link className="mc-btn min-h-11" to={`/threads?thread=${encodeURIComponent(row.id)}`}>
                            Open
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="mc-caption">No verified channel threads are visible to this session.</p>
            )}
            <p className="mc-caption mt-2">
              Sending inside a verified channel thread relays through its binding; this page cannot
              relay, bind or revoke anything itself.
            </p>
          </>
        )}
      </Panel>
      </SettingsSection>

      <SettingsSection id="settings-usage" title="Usage">
      <Panel variant="section">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h3 className="mc-section-title">Runtime</h3>
          <span className="mc-caption">
            {runtime.data
              ? `butler ${runtime.data.butler_started ? 'started' : 'not started'} · pilot ${runtime.data.pilot_started ? 'started' : 'not started'}`
              : runtime.error
                ? failureLabel(runtime.error)
                : 'not loaded'}
          </span>
        </div>
        <dl className="grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-2">
          <Row label="Status" value={health.isPending ? (ownerToken ? '—' : 'token required') : (health.data?.status ?? (isAuthRequired(health.error) ? 'token required' : 'unavailable'))} />
          <Row label="Version" value={health.data?.version ?? 'not reported'} />
          <Row label="Provider ready" value={capabilities.data ? String(capabilities.data.provider_ready) : '—'} />
          <Row label="Pilot configured" value={runtime.data ? String(runtime.data.pilot_configured) : '—'} />
        </dl>
        {capabilities.error ? (
          <div className="mt-3"><ErrorBlock detail={failureLabel(capabilities.error)} onRetry={() => void capabilities.refetch()} /></div>
        ) : null}
      </Panel>
      </SettingsSection>

      <SettingsSection id="settings-diagnostics" title="Diagnostics">
      <Panel variant="section" aria-label="Authorized integration health">
        <h3 className="mc-section-title mb-3">Authorized tool guards</h3>
        {!ownerToken ? (
          <p className="mc-caption">Owner token required to read integration health.</p>
        ) : toolStatus.isPending ? (
          <LoadingBlock label="Loading tool guards…" />
        ) : toolStatus.error ? (
          <ErrorBlock detail={failureLabel(toolStatus.error)} onRetry={() => void toolStatus.refetch()} />
        ) : Object.keys(toolStatus.data ?? {}).length === 0 ? (
          <p className="mc-caption">No tool guards are reported by the server.</p>
        ) : (
          <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Integration guards table">
            <table className="w-full text-left">
              <caption className="sr-only">Integration guard health</caption>
              <thead>
                <tr className="border-b border-line">
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Integration</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Status</th>
                  <th scope="col" className="mc-meta px-2 py-2 font-normal">Reason / guard</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {Object.entries(toolStatus.data ?? {}).map(([name, entry]) => {
                  const guarded = Boolean(entry.guard) && /author|permission|grant/i.test(entry.guard)
                  return (
                    <tr key={name}>
                      <td className="px-2 py-2 text-xs text-text-1">{name}</td>
                      <td className="px-2 py-2">
                        <Badge tone={guarded ? 'amber' : entry.enabled ? 'green' : 'muted'}>
                          {guarded ? 'Requires authority' : entry.enabled ? 'Available' : 'Unavailable'}
                        </Badge>
                      </td>
                      <td className="px-2 py-2 text-xs text-text-2">{entry.reason || entry.guard || '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel variant="section" aria-label="Capability availability">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h3 className="mc-section-title">Capabilities</h3>
          <p className="mc-caption">Browser visibility never implies browser write permission.</p>
        </div>
        {summaryChips.length > 0 ? (
          <div className="mb-3 flex flex-wrap gap-2">
            {summaryChips.map((chip) => (
              <Badge key={chip.label} tone={chip.tone}>
                <span aria-hidden="true">{chip.dot}</span> {chip.count} {chip.label}
              </Badge>
            ))}
          </div>
        ) : null}
        <div className="mc-table-wrap" tabIndex={0} role="region" aria-label="Capability availability table">
          <table className="w-full text-left">
            <caption className="sr-only">Subsystem capability availability with reasons</caption>
            <thead>
              <tr className="border-b border-line">
                <th scope="col" className="mc-meta px-2 py-2 font-normal">Subsystem</th>
                <th scope="col" className="mc-meta px-2 py-2 font-normal">Status</th>
                <th scope="col" className="mc-meta px-2 py-2 font-normal">Reason</th>
                <th scope="col" className="mc-meta px-2 py-2 font-normal">Detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line" data-testid="capabilities-table">
              {subsystemRows.map(({ row, result }) => {
                return (
                  <tr key={row.label}>
                    <td className="px-2 py-2 text-xs text-text-1">{row.label}</td>
                    <td className="px-2 py-2">
                      <Badge tone={
                        result.status === 'Available' ? 'green'
                          : result.status === 'Read only' ? 'signal'
                            : result.status === 'Requires authority' || result.status === 'CLI only' ? 'amber'
                              : 'muted'
                      }>
                        {result.status}
                      </Badge>
                    </td>
                    <td className="px-2 py-2 text-xs text-text-2" title={result.rawReason ?? undefined}>
                      {result.reason}
                      {result.fix ? <span className="text-text-2"> {sentence(result.fix)}</span> : null}
                      {result.missingNote ? <span className="text-text-2"> {result.missingNote}</span> : null}
                      {result.rawReason ? <span className="sr-only"> Raw reason code: {result.rawReason}.</span> : null}
                    </td>
                    <td className="px-2 py-2 text-xs">
                      {row.external ? (
                        <a className="mc-link" href={REPO_GUIDANCE} aria-label={`${row.linkLabel} for ${row.label}`}>{row.linkLabel}</a>
                      ) : row.href ? (
                        <Link className="mc-link" to={row.href} aria-label={`${row.linkLabel} for ${row.label}`}>{row.linkLabel}</Link>
                      ) : (
                        <span className="mc-caption text-text-3" aria-hidden="true">—</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
        {ownerToken ? (
          <div className="mt-3 border-t border-line pt-3">
            <div className="mc-meta mb-2">Conversation capability keys</div>
            <ul className="flex flex-wrap gap-3">
              {chatStates.map((item) => (
                <li key={item.key} className="text-xs text-text-2">
                  <span title={item.key}>{item.label}<span className="sr-only"> Raw key: {item.key}.</span></span>: <Badge tone={item.state.status === 'Available' ? 'green' : 'muted'}>{item.state.status}</Badge>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <div className="mt-3"><Notice tone="info">Sign in to read server-backed capability keys.</Notice></div>
        )}
      </Panel>

      <Panel variant="section">
        <h3 className="mc-section-title mb-3">Authority model</h3>
        <ul className="space-y-2 text-xs text-text-2">
          <li className="flex gap-2"><span className="mc-status-dot mt-1.5 bg-amber" />Business API routes are closed until peer authority is available.</li>
          <li className="flex gap-2"><span className="mc-status-dot mt-1.5 bg-green" />The prototype surface is loopback-only and model-isolated.</li>
          <li className="flex gap-2"><span className="mc-status-dot mt-1.5 bg-green" />Owner decisions D-01–D-05 are approved and recorded.</li>
        </ul>
      </Panel>
      </SettingsSection>

      {minted ? (
        <div className="fixed inset-0 z-[var(--mc-z-overlay)] flex items-center justify-center p-4">
          <div className="mc-overlay" aria-hidden="true" />
          <div
            ref={secretDialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="mc-secret-title"
            aria-describedby="mc-secret-body"
            className="mc-panel-raised relative z-50 w-full max-w-md p-5"
          >
            <h3 id="mc-secret-title" className="mc-card-title">Save the minted credential</h3>
            <p id="mc-secret-body" className="mc-body mt-2">
              Shown once for {minted.label}. Copy it now — it will not be shown again.
            </p>
            <div className="mt-3 rounded-control border border-line bg-ink-0 p-2">
              <code className="mc-value break-all text-xs text-text-1">{minted.secret}</code>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <button type="button" className="mc-btn mc-btn-primary" onClick={() => void copySecret()}>
                <Copy size={13} /> {copied ? 'Copied' : 'Copy secret'}
              </button>
              <button
                ref={dismissRef}
                type="button"
                className="mc-btn"
                onClick={() => { setMinted(null); setCopied(false) }}
              >
                Done — I saved it
              </button>
            </div>
            <p className="mc-caption mt-2" role="status">
              {copied
                ? 'Copied to clipboard. Dismiss to clear it from this page.'
                : 'Never placed in a URL, log or query state.'}
            </p>
            {actionError ? <div className="mt-2"><ErrorBlock detail={actionError} onRetry={() => setActionError(null)} /></div> : null}
          </div>
        </div>
      ) : null}

      <ConfirmDialog
        open={revokeTarget !== null}
        title="Revoke this connection?"
        body={`Revoke ${revokeTarget?.instance_name ?? ''}. Existing requests and records stay visible to authorized humans; new requests stop.`}
        confirmLabel="Revoke connection"
        busy={busy}
        onConfirm={() => void confirmRevoke()}
        onCancel={() => setRevokeTarget(null)}
      />

      <ConfirmDialog
        open={memberTarget !== null}
        title="Remove this workspace member?"
        body={`Remove ${memberTarget?.name ?? ''} (${memberTarget?.id ?? ''}) from ${workspace || 'this workspace'}. Their existing session loses access to this workspace; resources they own stay in it.`}
        confirmLabel="Remove member"
        busy={memberBusy}
        onConfirm={() => {
          if (memberTarget) void submitRemoveMember(memberTarget)
        }}
        onCancel={() => setMemberTarget(null)}
      />
    </div>
  )
}
