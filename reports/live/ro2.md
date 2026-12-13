# Live feature tests — 2026-12-09T22:27:36.655508+00:00

- Mutating: **False** · Total: 51 · Wall: 5924 ms
- Counts: {'PASS': 39, 'FAIL': 6, 'SKIPPED': 5, 'NOT-EXPOSED': 1}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner'}

## Slowest

- LT-42: 3889 ms (PASS)
- LT-24: 1196 ms (PASS)
- LT-37: 73 ms (PASS)
- LT-01: 40 ms (PASS)
- LT-38: 36 ms (PASS)
- LT-19: 32 ms (PASS)
- LT-28: 31 ms (PASS)
- LT-36: 25 ms (PASS)
- LT-40: 24 ms (PASS)
- LT-04: 17 ms (PASS)

## Failures / errors

### LT-06 [NEG] Tasks list unauthenticated -> 401 bearer — FAIL (6 ms)
- Target: `GET :8000/v1/tasks`
- Oracle: 401 invalid/missing bearer
- Actual: status=503 ms=6 body={"detail":"Peer authorization is unavailable."}
- Notes: Inconsistent with LT-04 (503): tasks use bearer principal_dependency (routers/tasks.py:207), agents use peer grant.

### LT-07 [RO] Tasks list authenticated (owner bearer) — FAIL (3 ms)
- Target: `GET :8000/v1/tasks?limit=3 (Bearer)`
- Oracle: 200 JSON list of task objects
- Actual: status=503 ms=3 is_list=False count_returned=- 
- Notes: 

### LT-08 [NEG] Unknown task id authenticated -> 404 — FAIL (5 ms)
- Target: `GET :8000/v1/tasks/{unknown} (Bearer)`
- Oracle: 404 unknown task
- Actual: status=503 ms=5 body={"detail":"Peer authorization is unavailable."}
- Notes: 

### LT-14 [NEG] Butler message unauthenticated -> 401 — FAIL (3 ms)
- Target: `POST :8001/v1/message (no bearer)`
- Oracle: 401 invalid/missing bearer (intake_dependency)
- Actual: unauth status=503 ms=3 body={"detail":"Peer authorization is unavailable."} (no LLM call made by rejected request)
- Notes: 

### LT-45 [RO] e2e /api/agents fixture roster — FAIL (4 ms)
- Target: `GET :8300/api/agents`
- Oracle: 200 agents=[ops,coding,research] (e2e fixture, prototype/app.py:532)
- Actual: status=401 ms=4 ids=[]
- Notes: 

### LT-48 [RO] Agent population consistency 303/308/11905 — FAIL (0 ms)
- Target: `local agents.toml vs LT-24 vs LT-12 lattice`
- Oracle: toml==pilot; butler-pilot in [0,10]; lattice not inflated >2x
- Actual: agents_toml=303 pilot_agents=303 butler_health=308 lattice_agent_nodes=12015 lattice_nodes=15009 lattice_tasks=2994 edges=0
- Notes: 308 = 303 manifest + 5 default-domain seeds (butler/service.py:256,373 order: defaults before manifest sync). Lattice agent_count counts NODES (lattice/backends/sqlite.py:1494); register_agent always create_node with no dedupe (lattice/api.py:1431) -> inflated duplicates.

## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-01 | API kernel/registry | RO | PASS | 40 | API health + components |
| LT-02 | API kernel/registry | NEG | PASS | 3 | API root closed by design (503) |
| LT-03 | API kernel/registry | NEG | PASS | 3 | API /api/health closed by design (503) |
| LT-04 | API kernel/registry | NEG | PASS | 17 | Agents list unauthenticated -> peer gate |
| LT-05 | API kernel/registry | NEG | PASS | 3 | Agents list with owner bearer still peer-gated |
| LT-06 | API kernel/registry | NEG | FAIL | 6 | Tasks list unauthenticated -> 401 bearer |
| LT-07 | API kernel/registry | RO | FAIL | 3 | Tasks list authenticated (owner bearer) |
| LT-08 | API kernel/registry | NEG | FAIL | 5 | Unknown task id authenticated -> 404 |
| LT-09 | Memory/AMS (API) | NEG | PASS | 7 | Memory search peer-gated (503) |
| LT-10 | Evidence/audit (API) | NEG | PASS | 6 | Evidence + risk peer-gated (503) |
| LT-11 | API kernel/registry | NEG | PASS | 2 | OpenAPI/docs closed on API server |
| LT-12 | Butler gateway | RO | PASS | 10 | Butler health + lattice counts |
| LT-13 | Butler gateway | NEG | PASS | 3 | Butler agents list unreachable (dead route) |
| LT-14 | Butler gateway | NEG | FAIL | 3 | Butler message unauthenticated -> 401 |
| LT-15 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: exact pong |
| LT-16 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: arithmetic routing |
| LT-17 | Pilot owner service | RO | PASS | 9 | Pilot page serves HTML shell |
| LT-18 | Mission Control serving | RO | PASS | 7 | Mission Control via pilot port |
| LT-19 | Pilot owner service | RO | PASS | 32 | Pilot healthz/readyz |
| LT-20 | Pilot owner service | NEG | PASS | 6 | Pilot capabilities unauthenticated -> 401 |
| LT-21 | Pilot owner service | RO | PASS | 13 | Pilot capabilities shape + subsystem honesty |
| LT-22 | Pilot owner service | RO | PASS | 11 | Pilot tool-status + spending |
| LT-23 | Pilot owner service | RO | PASS | 5 | Pilot coding-status characterization |
| LT-24 | Agents registry (pilot) | RO | PASS | 1196 | Pilot agents manifest list (303 expected) |
| LT-25 | Pilot owner service | RO | PASS | 12 | Pilot threads list shape |
| LT-26 | Pilot owner service | RO | PASS | 14 | Pilot tasks list (limit=5) |
| LT-27 | Pilot owner service | NEG | PASS | 4 | Pilot tasks invalid limits rejected |
| LT-28 | Pilot owner service | NEG | PASS | 31 | Pilot unknown ids -> 404 bundle |
| LT-29 | Pilot owner service | NEG | PASS | 10 | Pilot unknown thread messages -> 404 |
| LT-30 | Security guards (pilot) | NEG | PASS | 4 | Pilot write without CSRF rejected |
| LT-31 | Security guards (pilot) | NEG | PASS | 6 | Pilot malformed JSON write rejected |
| LT-32 | Security guards (pilot) | NEG | PASS | 5 | Pilot oversized body rejected (32KiB cap) |
| LT-33 | Pilot owner service | MUT | SKIPPED | 0 | Pilot create test thread (LT-TEST-*) |
| LT-34 | Pilot calculator journey | LLM | SKIPPED | 0 | Pilot calculator task end-to-end (17+25=42) |
| LT-35 | Pilot owner service | LLM | SKIPPED | 0 | Pilot generic chat task (pong) |
| LT-36 | Pilot owner service | RO | PASS | 25 | Pilot calendar range + missing-params 422 |
| LT-37 | Observe (pilot) | RO | PASS | 73 | Pilot observe overview honesty envelope |
| LT-38 | Observe (pilot) | RO | PASS | 36 | Observe agents vs pilot agents consistency |
| LT-39 | Skills/workflows inventories | RO | NOT-EXPOSED | 9 | Pilot inventories blueprints/prompts/workflows |
| LT-40 | Memory/AMS (pilot) | RO | PASS | 24 | Pilot memory health + observe memories |
| LT-41 | Forge (pilot HTTP, RO) | RO | PASS | 9 | Pilot forge status/metrics/jobs/dispatch (RO) |
| LT-42 | Forge (CLI, RO) | RO | PASS | 3889 | Forge CLI status (read-only subprocess) |
| LT-43 | Mission Control serving | RO | PASS | 16 | e2e root serves Mission Control (followed) |
| LT-44 | Mission Control serving | RO | PASS | 6 | e2e /api/health x3 consistency |
| LT-45 | Mission Control serving | RO | FAIL | 4 | e2e /api/agents fixture roster |
| LT-46 | Security guards (pilot) | NEG | PASS | 2 | Pilot /api/agents unauthenticated must be 401 |
| LT-47 | Pilot owner service | RO | PASS | 11 | Pilot /api/health auth + honest status |
| LT-48 | Consistency (agent populations) | RO | FAIL | 0 | Agent population consistency 303/308/11905 |
| LT-49 | Performance timings | RO | PASS | 11 | Health endpoints x3 latency budget |
| LT-50 | Skills/workflows inventories | RO | PASS | 0 | Factory builtin prompts on disk |
| LT-51 | Mission Control serving | RO | PASS | 9 | Mission Control same shell on 8300 and 47110 |
