# Prototype API inventory for the unified workspace

97 method and path pairs from explicit FastAPI decorators at 7cb971a. Links point to the declaring source. The destination is a design assignment. Presence in source does not guarantee runtime availability or grant access. Excludes fixture routes, static files and separate Agency services. Keep machine credentials outside the browser. See the [implementation plan](../2026-12-16-unified-mission-control.md) for authorization and interaction rules.

| Method | Path | Proposed destination | Handler |
|---|---|---|---|
| POST | `/api/agent-intake/v1/workspaces/{workspace_id}/requests` | Machine only | [agent_intake_api.submit_request](../../../src/agency/prototype/agent_intake_api.py#L978) |
| GET | `/api/agent-intake/v1/workspaces/{workspace_id}/requests/{receipt_id}` | Machine only | [agent_intake_api.read_request](../../../src/agency/prototype/agent_intake_api.py#L999) |
| POST | `/api/agent-intake/v1/workspaces/{workspace_id}/requests/{receipt_id}/cancel` | Machine only | [agent_intake_api.cancel_request](../../../src/agency/prototype/agent_intake_api.py#L1011) |
| GET | `/api/agents` | Session and runtime | [app.list_agents](../../../src/agency/prototype/app.py#L701) |
| POST | `/api/chat` | Prototype only | [app.chat](../../../src/agency/prototype/app.py#L714) |
| GET | `/api/health` | Session and runtime | [app.health](../../../src/agency/prototype/app.py#L681) |
| GET | `/api/pilot/agent-connections` | Settings → Connections | [agent_intake_api.list_agent_connections](../../../src/agency/prototype/agent_intake_api.py#L1136) |
| POST | `/api/pilot/agent-connections` | Settings → Connections | [agent_intake_api.create_agent_connection](../../../src/agency/prototype/agent_intake_api.py#L1143) |
| DELETE | `/api/pilot/agent-connections/{connection_id}` | Settings → Connections | [agent_intake_api.delete_agent_connection](../../../src/agency/prototype/agent_intake_api.py#L1180) |
| PATCH | `/api/pilot/agent-connections/{connection_id}` | Settings → Connections | [agent_intake_api.patch_agent_connection](../../../src/agency/prototype/agent_intake_api.py#L1158) |
| GET | `/api/pilot/agents` | People → Agents | [pilot.agents](../../../src/agency/prototype/pilot.py#L313) |
| GET | `/api/pilot/agents/{agent_id}/capabilities` | People → Agents | [agent_capabilities_api.agent_capabilities](../../../src/agency/prototype/agent_capabilities_api.py#L933) |
| POST | `/api/pilot/calculator-tasks` | Work → Conversation and receipt | [pilot.submit_calculator](../../../src/agency/prototype/pilot.py#L514) |
| GET | `/api/pilot/calendar` | Work → Schedule | [calendar_api.calendar](../../../src/agency/prototype/calendar_api.py#L272) |
| POST | `/api/pilot/calendar/events` | Work → Schedule | [calendar_api.create_event](../../../src/agency/prototype/calendar_api.py#L444) |
| DELETE | `/api/pilot/calendar/events/{event_id}` | Work → Schedule | [calendar_api.delete_event](../../../src/agency/prototype/calendar_api.py#L510) |
| PATCH | `/api/pilot/calendar/events/{event_id}` | Work → Schedule | [calendar_api.patch_event](../../../src/agency/prototype/calendar_api.py#L449) |
| GET | `/api/pilot/capabilities` | Session and access | [pilot.capabilities](../../../src/agency/prototype/pilot.py#L257) |
| GET | `/api/pilot/channels/threads` | Conversation → Channels | [channels_api.list_channel_threads](../../../src/agency/prototype/channels_api.py#L664) |
| GET | `/api/pilot/channels/threads/{shared_thread_id}/messages` | Conversation → Channels | [channels_api.channel_messages](../../../src/agency/prototype/channels_api.py#L731) |
| POST | `/api/pilot/channels/threads/{shared_thread_id}/relay` | Conversation → Channels | [channels_api.channel_relay](../../../src/agency/prototype/channels_api.py#L755) |
| GET | `/api/pilot/coding-status` | Build → Sandbox | [pilot.coding_status](../../../src/agency/prototype/pilot.py#L527) |
| POST | `/api/pilot/coding-tasks` | Build → Sandbox | [pilot.submit_coding](../../../src/agency/prototype/pilot.py#L541) |
| GET | `/api/pilot/coding-tasks/{task_id}` | Build → Sandbox | [pilot.coding_receipt](../../../src/agency/prototype/pilot.py#L554) |
| GET | `/api/pilot/forge/dispatch` | Build → Jobs | [forge_api.forge_dispatch](../../../src/agency/prototype/forge_api.py#L521) |
| POST | `/api/pilot/forge/dispatch` | Build → Jobs | [forge_api.dispatch_forge](../../../src/agency/prototype/forge_api.py#L501) |
| GET | `/api/pilot/forge/evidence/{evidence_id}` | Build → Review and delivery | [forge_records_api.forge_evidence](../../../src/agency/prototype/forge_records_api.py#L666) |
| GET | `/api/pilot/forge/jobs` | Build → Review and delivery | [forge_records_api.list_forge_jobs](../../../src/agency/prototype/forge_records_api.py#L583) |
| POST | `/api/pilot/forge/jobs` | Build → Jobs | [forge_api.submit_job](../../../src/agency/prototype/forge_api.py#L473) |
| GET | `/api/pilot/forge/jobs/{job_id}` | Build → Jobs | [forge_api.forge_job](../../../src/agency/prototype/forge_api.py#L464) |
| GET | `/api/pilot/forge/jobs/{job_id}/approval` | Build → Review and delivery | [forge_records_api.forge_approval](../../../src/agency/prototype/forge_records_api.py#L648) |
| GET | `/api/pilot/forge/jobs/{job_id}/attempts/{attempt}` | Build → Review and delivery | [forge_records_api.forge_attempt](../../../src/agency/prototype/forge_records_api.py#L595) |
| GET | `/api/pilot/forge/jobs/{job_id}/attempts/{attempt}/repository-map` | Build → Review and delivery | [forge_records_api.forge_repository_map](../../../src/agency/prototype/forge_records_api.py#L612) |
| GET | `/api/pilot/forge/jobs/{job_id}/delivery` | Build → Review and delivery | [forge_records_api.forge_delivery](../../../src/agency/prototype/forge_records_api.py#L657) |
| GET | `/api/pilot/forge/metrics` | Build → Jobs | [forge_api.forge_metrics](../../../src/agency/prototype/forge_api.py#L457) |
| GET | `/api/pilot/forge/status` | Build → Jobs | [forge_api.forge_status](../../../src/agency/prototype/forge_api.py#L450) |
| GET | `/api/pilot/incoming` | Work → Incoming | [agent_intake_api.list_incoming](../../../src/agency/prototype/agent_intake_api.py#L1047) |
| POST | `/api/pilot/incoming/{receipt_id}/decision` | Work → Incoming | [agent_intake_api.decide_incoming](../../../src/agency/prototype/agent_intake_api.py#L1087) |
| GET | `/api/pilot/inventories/blueprints` | Library → Registry | [inventories_api.blueprints](../../../src/agency/prototype/inventories_api.py#L213) |
| GET | `/api/pilot/inventories/prompts` | Library → Registry | [inventories_api.prompts](../../../src/agency/prototype/inventories_api.py#L219) |
| GET | `/api/pilot/inventories/workflows` | Library → Registry | [inventories_api.workflows](../../../src/agency/prototype/inventories_api.py#L225) |
| POST | `/api/pilot/memory/exports` | Library → Memory | [memory_api.export_bundle](../../../src/agency/prototype/memory_api.py#L482) |
| GET | `/api/pilot/memory/health` | Library → Memory | [memory_api.health](../../../src/agency/prototype/memory_api.py#L495) |
| POST | `/api/pilot/memory/imports/apply` | Library → Memory | [memory_api.import_apply](../../../src/agency/prototype/memory_api.py#L463) |
| POST | `/api/pilot/memory/imports/preview` | Library → Memory | [memory_api.import_preview](../../../src/agency/prototype/memory_api.py#L450) |
| POST | `/api/pilot/memory/proposals` | Library → Memory | [memory_api.propose](../../../src/agency/prototype/memory_api.py#L372) |
| GET | `/api/pilot/memory/records/{record_id}` | Library → Memory | [memory_api.get_record](../../../src/agency/prototype/memory_api.py#L308) |
| POST | `/api/pilot/memory/records/{record_id}/approve` | Library → Memory | [memory_api.approve](../../../src/agency/prototype/memory_api.py#L394) |
| GET | `/api/pilot/memory/records/{record_id}/markdown` | Library → Memory | [memory_api.download_markdown](../../../src/agency/prototype/memory_api.py#L322) |
| POST | `/api/pilot/memory/records/{record_id}/revise` | Library → Memory | [memory_api.revise](../../../src/agency/prototype/memory_api.py#L409) |
| POST | `/api/pilot/memory/records/{record_id}/withdraw` | Library → Memory | [memory_api.withdraw](../../../src/agency/prototype/memory_api.py#L430) |
| POST | `/api/pilot/memory/search` | Library → Memory | [memory_api.search](../../../src/agency/prototype/memory_api.py#L288) |
| GET | `/api/pilot/observe/agents` | System → Diagnostics | [observe.agents](../../../src/agency/prototype/observe.py#L785) |
| GET | `/api/pilot/observe/audit` | System → Diagnostics | [observe.audit](../../../src/agency/prototype/observe.py#L820) |
| GET | `/api/pilot/observe/evidence` | System → Diagnostics | [observe.evidence](../../../src/agency/prototype/observe.py#L810) |
| GET | `/api/pilot/observe/memories` | System → Diagnostics | [observe.memories](../../../src/agency/prototype/observe.py#L799) |
| GET | `/api/pilot/observe/overview` | System → Diagnostics | [observe.overview](../../../src/agency/prototype/observe.py#L854) |
| GET | `/api/pilot/observe/owner` | System → Diagnostics | [observe.owner](../../../src/agency/prototype/observe.py#L827) |
| GET | `/api/pilot/observe/runtime` | System → Diagnostics | [observe.runtime](../../../src/agency/prototype/observe.py#L779) |
| GET | `/api/pilot/observe/skills` | System → Diagnostics | [observe.skills](../../../src/agency/prototype/observe.py#L840) |
| GET | `/api/pilot/observe/status` | System → Diagnostics | [observe.status](../../../src/agency/prototype/observe.py#L772) |
| GET | `/api/pilot/observe/tasks` | System → Diagnostics | [observe.tasks](../../../src/agency/prototype/observe.py#L792) |
| GET | `/api/pilot/observe/tools` | System → Diagnostics | [observe.tools](../../../src/agency/prototype/observe.py#L847) |
| GET | `/api/pilot/planning-items` | Work → Plans | [planning_api.list_items](../../../src/agency/prototype/planning_api.py#L387) |
| POST | `/api/pilot/planning-items` | Work → Plans | [planning_api.create_item](../../../src/agency/prototype/planning_api.py#L436) |
| GET | `/api/pilot/planning-items/{item_id}` | Work → Plans | [planning_api.get_item](../../../src/agency/prototype/planning_api.py#L498) |
| PATCH | `/api/pilot/planning-items/{item_id}` | Work → Plans | [planning_api.patch_item](../../../src/agency/prototype/planning_api.py#L515) |
| GET | `/api/pilot/spending` | Usage | [pilot.spending](../../../src/agency/prototype/pilot.py#L350) |
| GET | `/api/pilot/tasks` | Work → Conversation and receipt | [pilot.tasks](../../../src/agency/prototype/pilot.py#L503) |
| POST | `/api/pilot/tasks` | Work → Conversation and receipt | [pilot.submit](../../../src/agency/prototype/pilot.py#L440) |
| GET | `/api/pilot/tasks/{task_id}` | Work → Conversation and receipt | [pilot.task](../../../src/agency/prototype/pilot.py#L566) |
| POST | `/api/pilot/tasks/{task_id}/cancel` | Work → Conversation and receipt | [pilot.cancel](../../../src/agency/prototype/pilot.py#L573) |
| GET | `/api/pilot/tasks/{task_id}/verification` | Work → Conversation and receipt | [pilot.verification](../../../src/agency/prototype/pilot.py#L560) |
| GET | `/api/pilot/threads` | Work → Conversation and receipt | [pilot.threads](../../../src/agency/prototype/pilot.py#L356) |
| POST | `/api/pilot/threads` | Work → Conversation and receipt | [pilot.create_thread](../../../src/agency/prototype/pilot.py#L375) |
| GET | `/api/pilot/threads/{thread_id}/messages` | Work → Conversation and receipt | [pilot.messages](../../../src/agency/prototype/pilot.py#L417) |
| GET | `/api/pilot/threads/{thread_id}/runs` | Work → Conversation and receipt | [pilot.list_runs](../../../src/agency/prototype/pilot.py#L601) |
| POST | `/api/pilot/threads/{thread_id}/runs` | Work → Conversation and receipt | [pilot.start_run](../../../src/agency/prototype/pilot.py#L587) |
| GET | `/api/pilot/threads/{thread_id}/runs/{run_id}` | Work → Conversation and receipt | [pilot.read_run](../../../src/agency/prototype/pilot.py#L620) |
| POST | `/api/pilot/threads/{thread_id}/runs/{run_id}/cancel` | Work → Conversation and receipt | [pilot.cancel_run](../../../src/agency/prototype/pilot.py#L639) |
| GET | `/api/pilot/tool-status` | System → Tools | [pilot.tool_status](../../../src/agency/prototype/pilot.py#L343) |
| GET | `/api/session` | Session and runtime | [app.session](../../../src/agency/prototype/app.py#L708) |
| GET | `/api/workspaces` | Workspace → Access | [workspaces_api.list_workspaces](../../../src/agency/prototype/workspaces_api.py#L1165) |
| DELETE | `/api/workspaces/session` | Workspace → Access | [workspaces_api.delete_session](../../../src/agency/prototype/workspaces_api.py#L1149) |
| POST | `/api/workspaces/session` | Workspace → Access | [workspaces_api.create_session](../../../src/agency/prototype/workspaces_api.py#L1118) |
| GET | `/api/workspaces/{workspace_id}` | Workspace → Access | [workspaces_api.get_workspace](../../../src/agency/prototype/workspaces_api.py#L1194) |
| GET | `/api/workspaces/{workspace_id}/context` | Workspace → Access | [workspaces_api.workspace_context](../../../src/agency/prototype/workspaces_api.py#L1336) |
| DELETE | `/api/workspaces/{workspace_id}/members` | Workspace → Access | [workspaces_api.remove_member](../../../src/agency/prototype/workspaces_api.py#L1235) |
| GET | `/api/workspaces/{workspace_id}/members` | Workspace → Access | [workspaces_api.list_members](../../../src/agency/prototype/workspaces_api.py#L1203) |
| POST | `/api/workspaces/{workspace_id}/members` | Workspace → Access | [workspaces_api.add_member](../../../src/agency/prototype/workspaces_api.py#L1215) |
| GET | `/api/workspaces/{workspace_id}/resources` | Workspace → Access | [workspaces_api.list_resources](../../../src/agency/prototype/workspaces_api.py#L1356) |
| GET | `/api/workspaces/{workspace_id}/resources/{kind}/{resource_id}` | Workspace → Access | [workspaces_api.get_resource](../../../src/agency/prototype/workspaces_api.py#L1391) |
| GET | `/api/workspaces/{workspace_id}/shares` | Workspace → Access | [workspaces_api.list_shares](../../../src/agency/prototype/workspaces_api.py#L1254) |
| POST | `/api/workspaces/{workspace_id}/shares` | Workspace → Access | [workspaces_api.create_share](../../../src/agency/prototype/workspaces_api.py#L1271) |
| POST | `/v1/governance/ballot` | Decisions → Governance | [app.governance_ballot](../../../src/agency/prototype/app.py#L791) |
| GET | `/v1/governance/proposals` | Decisions → Governance | [app.governance_proposals](../../../src/agency/prototype/app.py#L782) |
| GET | `/v1/governance/proposals/{proposal_id}/decision` | Decisions → Governance | [app.governance_decision](../../../src/agency/prototype/app.py#L786) |
