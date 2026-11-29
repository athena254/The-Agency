import { pilotRequest } from '../stores/auth'

export type AgentCapabilitySectionKey =
  | 'personalization'
  | 'behavior_tools'
  | 'memory'
  | 'subagents'
  | 'plugins'
  | 'mcp_servers'
  | 'skills'
  | 'commands'
  | 'hooks'

export interface AgentCapabilityRow {
  label: string
  value: string | null | undefined
  source: string | null | undefined
  available_action?: string | null
  unavailable_reason?: string | null
}

export interface AgentCapabilitySectionView {
  available: boolean
  reason?: string | null
  rows: AgentCapabilityRow[]
}

export interface AgentWorkspaceScope {
  mode: 'owner' | 'workspace'
  workspace_id?: string | null
  available: boolean
  reason?: string | null
}

export interface AgentCapabilityState {
  available: boolean
  reason: string
}

export interface AgentCapabilitiesResponse {
  agent_id: string
  workspace_id?: string | null
  agent_version?: string | null
  sections: Partial<Record<AgentCapabilitySectionKey, AgentCapabilitySectionView>> | null
  available_actions?: string[]
  workspace_scope?: AgentWorkspaceScope | null
  agent_capabilities?: AgentCapabilityState | null
}

export const AGENT_CAPABILITY_SECTIONS: {
  key: AgentCapabilitySectionKey
  label: string
  note: string
}[] = [
  {
    key: 'personalization',
    label: 'Personalization',
    note: 'Display preferences are personal to the operator; shared agent behavior appears under Behavior & tools.',
  },
  {
    key: 'behavior_tools',
    label: 'Behavior & tools',
    note: 'A tool in the workspace catalog is not necessarily a tool this agent can use.',
  },
  {
    key: 'memory',
    label: 'Memory',
    note: 'Only scopes the operator can access independently are shown; recall is not invoked from here.',
  },
  {
    key: 'subagents',
    label: 'Subagents',
    note: 'Delegation targets and limits are server-reported; an external requester needs its own eligible worker identity.',
  },
  {
    key: 'plugins',
    label: 'Plugins',
    note: 'Provisioned extensions are listed without their caller credentials; assignment to this agent is reported per row.',
  },
  {
    key: 'mcp_servers',
    label: 'MCP servers',
    note: 'Configured, reachable and allowed are separate states; server configuration and secrets stay with the installer.',
  },
  {
    key: 'skills',
    label: 'Skills',
    note: 'Imported, approved and effective are separate states; the registry itself lives in Skills.',
  },
  {
    key: 'commands',
    label: 'Commands',
    note: 'Commands are described for review only; execution goes through the normal Butler route.',
  },
  {
    key: 'hooks',
    label: 'Hooks',
    note: 'Built-in controls are not configurable hooks; no hook is run by opening this section.',
  },
]

export function fetchAgentCapabilities(
  csrf: string | null,
  agentId: string,
  workspaceId?: string | null,
): Promise<AgentCapabilitiesResponse> {
  const workspace = workspaceId ? `?workspace=${encodeURIComponent(workspaceId)}` : ''
  return pilotRequest<AgentCapabilitiesResponse>(
    `/api/pilot/agents/${encodeURIComponent(agentId)}/capabilities${workspace}`,
    { csrf },
  )
}

export function readCapabilitySection(
  payload: AgentCapabilitiesResponse | undefined,
  key: AgentCapabilitySectionKey,
): AgentCapabilitySectionView {
  const raw = payload?.sections?.[key]
  if (!raw || typeof raw !== 'object') {
    return {
      available: false,
      reason: 'This section is not reported by the connected server.',
      rows: [],
    }
  }
  const sourceRows: unknown[] = Array.isArray(raw.rows) ? (raw.rows as unknown[]) : []
  const rows: AgentCapabilityRow[] = sourceRows
    .filter((row): row is Record<string, unknown> => Boolean(row) && typeof row === 'object')
    .filter((row) => typeof row.label === 'string' && Boolean(row.label.trim()))
    .map((row) => ({
      label: String(row.label),
      value: typeof row.value === 'string' ? row.value : null,
      source: typeof row.source === 'string' ? row.source : null,
      available_action: typeof row.available_action === 'string' ? row.available_action : null,
      unavailable_reason:
        typeof row.unavailable_reason === 'string' ? row.unavailable_reason : null,
    }))
  return {
    available: raw.available === true,
    reason: typeof raw.reason === 'string' ? raw.reason : null,
    rows,
  }
}
