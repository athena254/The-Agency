# Live feature tests — 2026-12-09T21:57:26.454192+00:00

- Mutating: **False** · Total: 51 · Wall: 3459 ms
- Counts: {'PASS': 40, 'SKIPPED': 5, 'FAIL': 5, 'NOT-EXPOSED': 1}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner'}

## Slowest

- LT-42: 2406 ms (PASS)
- LT-24: 663 ms (PASS)
- LT-19: 21 ms (PASS)
- LT-07: 20 ms (PASS)
- LT-37: 15 ms (PASS)
- LT-01: 12 ms (PASS)
- LT-43: 10 ms (PASS)
- LT-21: 8 ms (FAIL)
- LT-25: 8 ms (PASS)
- LT-26: 8 ms (PASS)

## Failures / errors

### LT-21 [RO] Pilot capabilities shape + subsystem honesty — FAIL (8 ms)
- Target: `GET :47110/api/pilot/capabilities (Bearer)`
- Oracle: 200, tools include calculator; no subsystem claims available=true with a no_/unavailable reason
- Actual: status=200 ms=8 tools=['calculator', 'utc_time', 'web_search'] inconsistent_subsystems=['agents'] subsystems={'butler': {'available': True, 'reason': 'owner_pilot'}, 'channels': {'available': False, 'reason': 'no_verified_channel_owner_mapping'}, 'agents': {'available': True, 'reason': 'no_registry'}, 'blueprints': {'available': False, 'reason': 'blueprints_registry_unavailable'}, 'prompts': {'available': False, 'reason': 'prompts_registry_unavailable'}, 'tools': {'available': True, 'reason': 'owner_tool_policy'}, 'skills': {'available': False, 'reason': 'owner_skill_read_unavailable'}, 'workflows': {'available': False, 'reason': 'workflows_registry_unavailable'}, 'tasks': {'available': True, 'reason': 'owner_admission'}, 'autonomy_loop': {'available': False, 'reason': 'owner_loop_read_unavailable'}, 'memory': {'available': True, 'reason': 'agency_memory_service'}, 'evidence': {'availabl...[truncated]
- Notes: 

### LT-38 [RO] Observe agents vs pilot agents consistency — FAIL (2 ms)
- Target: `GET /api/pilot/observe/agents vs LT-24 total`
- Oracle: totals equal
- Actual: observe_total=0 pilot_agents_total=303 status=200 ms=2
- Notes: Observe reads inert pilot orchestrator (pilot_launcher.py:701 ECHO/:memory:) not the manifest.

### LT-46 [NEG] Pilot /api/agents unauthenticated must be 401 — FAIL (3 ms)
- Target: `GET :47110/api/agents (no bearer)`
- Oracle: 401 unauthorized
- Actual: unauth status=200 ms=3 body={"agents":[]}
- Notes: GET /api/agents is exempt from owner auth when configured (prototype/app.py:465); body is empty list here, severity low but boundary inconsistent.

### LT-47 [RO] Pilot /api/health auth + honest status — FAIL (2 ms)
- Target: `GET :47110/api/health unauth + Bearer`
- Oracle: unauth 401; auth 200 status=ok
- Actual: unauth=401 auth=200 auth_status=starting agents=0 ms=2
- Notes: Current code trusts pilot_started (prototype/app.py:520, fixed cf7f9e0 2026-12-09 12:08; pilot started 10:18 -> stale-process drift until restart).

### LT-48 [RO] Agent population consistency 303/308/11905 — FAIL (0 ms)
- Target: `local agents.toml vs LT-24 vs LT-12 lattice`
- Oracle: toml==pilot; butler-pilot in [0,10]; lattice not inflated >2x
- Actual: agents_toml=303 pilot_agents=303 butler_health=308 lattice_agent_nodes=11910 lattice_nodes=14893 lattice_tasks=2983 edges=0
- Notes: 308 = 303 manifest + 5 default-domain seeds (butler/service.py:256,373 order: defaults before manifest sync). Lattice agent_count counts NODES (lattice/backends/sqlite.py:1494); register_agent always create_node with no dedupe (lattice/api.py:1431) -> inflated duplicates.

## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-01 | API kernel/registry | RO | PASS | 12 | API health + components |
| LT-02 | API kernel/registry | NEG | PASS | 1 | API root closed by design (503) |
| LT-03 | API kernel/registry | NEG | PASS | 1 | API /api/health closed by design (503) |
| LT-04 | API kernel/registry | NEG | PASS | 2 | Agents list unauthenticated -> peer gate |
| LT-05 | API kernel/registry | NEG | PASS | 7 | Agents list with owner bearer still peer-gated |
| LT-06 | API kernel/registry | NEG | PASS | 3 | Tasks list unauthenticated -> 401 bearer |
| LT-07 | API kernel/registry | RO | PASS | 20 | Tasks list authenticated (owner bearer) |
| LT-08 | API kernel/registry | NEG | PASS | 3 | Unknown task id authenticated -> 404 |
| LT-09 | Memory/AMS (API) | NEG | PASS | 4 | Memory search peer-gated (503) |
| LT-10 | Evidence/audit (API) | NEG | PASS | 2 | Evidence + risk peer-gated (503) |
| LT-11 | API kernel/registry | NEG | PASS | 1 | OpenAPI/docs closed on API server |
| LT-12 | Butler gateway | RO | PASS | 7 | Butler health + lattice counts |
| LT-13 | Butler gateway | NEG | PASS | 1 | Butler agents list unreachable (dead route) |
| LT-14 | Butler gateway | NEG | PASS | 2 | Butler message unauthenticated -> 401 |
| LT-15 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: exact pong |
| LT-16 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: arithmetic routing |
| LT-17 | Pilot owner service | RO | PASS | 5 | Pilot page serves HTML shell |
| LT-18 | Mission Control serving | RO | PASS | 3 | Mission Control via pilot port |
| LT-19 | Pilot owner service | RO | PASS | 21 | Pilot healthz/readyz |
| LT-20 | Pilot owner service | NEG | PASS | 2 | Pilot capabilities unauthenticated -> 401 |
| LT-21 | Pilot owner service | RO | FAIL | 8 | Pilot capabilities shape + subsystem honesty |
| LT-22 | Pilot owner service | RO | PASS | 5 | Pilot tool-status + spending |
| LT-23 | Pilot owner service | RO | PASS | 2 | Pilot coding-status characterization |
| LT-24 | Agents registry (pilot) | RO | PASS | 663 | Pilot agents manifest list (303 expected) |
| LT-25 | Pilot owner service | RO | PASS | 8 | Pilot threads list shape |
| LT-26 | Pilot owner service | RO | PASS | 8 | Pilot tasks list (limit=5) |
| LT-27 | Pilot owner service | NEG | PASS | 2 | Pilot tasks invalid limits rejected |
| LT-28 | Pilot owner service | NEG | PASS | 5 | Pilot unknown ids -> 404 bundle |
| LT-29 | Pilot owner service | NEG | PASS | 7 | Pilot unknown thread messages -> 404 |
| LT-30 | Security guards (pilot) | NEG | PASS | 2 | Pilot write without CSRF rejected |
| LT-31 | Security guards (pilot) | NEG | PASS | 2 | Pilot malformed JSON write rejected |
| LT-32 | Security guards (pilot) | NEG | PASS | 2 | Pilot oversized body rejected (32KiB cap) |
| LT-33 | Pilot owner service | MUT | SKIPPED | 0 | Pilot create test thread (LT-TEST-*) |
| LT-34 | Pilot calculator journey | LLM | SKIPPED | 0 | Pilot calculator task end-to-end (17+25=42) |
| LT-35 | Pilot owner service | LLM | SKIPPED | 0 | Pilot generic chat task (pong) |
| LT-36 | Pilot owner service | RO | PASS | 3 | Pilot calendar range + missing-params 422 |
| LT-37 | Observe (pilot) | RO | PASS | 15 | Pilot observe overview honesty envelope |
| LT-38 | Observe (pilot) | RO | FAIL | 2 | Observe agents vs pilot agents consistency |
| LT-39 | Skills/workflows inventories | RO | NOT-EXPOSED | 3 | Pilot inventories blueprints/prompts/workflows |
| LT-40 | Memory/AMS (pilot) | RO | PASS | 5 | Pilot memory health + observe memories |
| LT-41 | Forge (pilot HTTP, RO) | RO | PASS | 3 | Pilot forge status/metrics/jobs/dispatch (RO) |
| LT-42 | Forge (CLI, RO) | RO | PASS | 2406 | Forge CLI status (read-only subprocess) |
| LT-43 | Mission Control serving | RO | PASS | 10 | e2e root serves Mission Control (followed) |
| LT-44 | Mission Control serving | RO | PASS | 5 | e2e /api/health x3 consistency |
| LT-45 | Mission Control serving | RO | PASS | 3 | e2e /api/agents fixture roster |
| LT-46 | Security guards (pilot) | NEG | FAIL | 3 | Pilot /api/agents unauthenticated must be 401 |
| LT-47 | Pilot owner service | RO | FAIL | 2 | Pilot /api/health auth + honest status |
| LT-48 | Consistency (agent populations) | RO | FAIL | 0 | Agent population consistency 303/308/11905 |
| LT-49 | Performance timings | RO | PASS | 6 | Health endpoints x3 latency budget |
| LT-50 | Skills/workflows inventories | RO | PASS | 0 | Factory builtin prompts on disk |
| LT-51 | Mission Control serving | RO | PASS | 6 | Mission Control same shell on 8300 and 47110 |
