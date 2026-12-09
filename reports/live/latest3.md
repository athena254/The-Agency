# Live feature tests — 2026-12-09T22:54:18.842590+00:00

- Mutating: **True** · Total: 51 · Wall: 90605 ms
- Counts: {'PASS': 48, 'NOT-EXPOSED': 1, 'FAIL': 2}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner'}

## Slowest

- LT-15: 41427 ms (PASS)
- LT-16: 33415 ms (PASS)
- LT-34: 8092 ms (PASS)
- LT-35: 4112 ms (PASS)
- LT-42: 2249 ms (PASS)
- LT-24: 634 ms (PASS)
- LT-43: 84 ms (PASS)
- LT-28: 77 ms (PASS)
- LT-37: 47 ms (PASS)
- LT-33: 40 ms (PASS)

## Failures / errors

### LT-45 [RO] e2e /api/agents fixture roster — FAIL (2 ms)
- Target: `GET :8300/api/agents (api_token when loaded, else unauthenticated)`
- Oracle: 200 agents=[ops,coding,research] authenticated; 401 when no token loaded
- Actual: authenticated status=401 ms=2 ids=[]
- Notes: api_token loaded: fixture roster read authenticated (pilot-configured app requires owner bearer; BUG-7).

### LT-48 [RO] Agent population consistency 303/308/11905 — FAIL (0 ms)
- Target: `local agents.toml vs LT-24 vs LT-12 lattice`
- Oracle: toml==pilot; butler-pilot in [0,10]; lattice not inflated >2x
- Actual: agents_toml=303 pilot_agents=303 butler_health=307 lattice_agent_nodes=12049 lattice_nodes=15072 lattice_tasks=3023 edges=0
- Notes: 308 = 303 manifest + 5 default-domain seeds (butler/service.py:256,373 order: defaults before manifest sync). Lattice agent_count counts NODES (lattice/backends/sqlite.py:1494). Dedupe now attempted at the lattice layer (register_agent/create_node keyed by canonical agent_id, lattice/api.py) with restart-stable seed ids (default_agent_blueprint_id), so the count must stop growing across restarts; historical duplicates remain until scripts/dedupe_lattice_agents.py --apply (dry-run by default).

## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-01 | API kernel/registry | RO | PASS | 12 | API health + components |
| LT-02 | API kernel/registry | NEG | PASS | 1 | API root closed by design (503) |
| LT-03 | API kernel/registry | NEG | PASS | 1 | API /api/health closed by design (503) |
| LT-04 | API kernel/registry | NEG | PASS | 5 | Agents list unauthenticated -> peer gate |
| LT-05 | API kernel/registry | NEG | PASS | 2 | Agents list with owner bearer still peer-gated |
| LT-06 | API kernel/registry | NEG | PASS | 3 | Tasks list unauthenticated -> 401 bearer |
| LT-07 | API kernel/registry | RO | PASS | 19 | Tasks list authenticated (owner bearer) |
| LT-08 | API kernel/registry | NEG | PASS | 6 | Unknown task id authenticated -> 404 |
| LT-09 | Memory/AMS (API) | NEG | PASS | 6 | Memory search peer-gated (503) |
| LT-10 | Evidence/audit (API) | NEG | PASS | 5 | Evidence + risk peer-gated (503) |
| LT-11 | API kernel/registry | NEG | PASS | 2 | OpenAPI/docs closed on API server |
| LT-12 | Butler gateway | RO | PASS | 8 | Butler health + lattice counts |
| LT-13 | Butler gateway | NEG | PASS | 2 | Butler agents list unreachable (dead route) |
| LT-14 | Butler gateway | NEG | PASS | 5 | Butler message unauthenticated -> 401 |
| LT-15 | Butler gateway | LLM | PASS | 41427 | Butler converse: exact pong |
| LT-16 | Butler gateway | LLM | PASS | 33415 | Butler converse: arithmetic routing |
| LT-17 | Pilot owner service | RO | PASS | 6 | Pilot page serves HTML shell |
| LT-18 | Mission Control serving | RO | PASS | 4 | Mission Control via pilot port |
| LT-19 | Pilot owner service | RO | PASS | 22 | Pilot healthz/readyz |
| LT-20 | Pilot owner service | NEG | PASS | 4 | Pilot capabilities unauthenticated -> 401 |
| LT-21 | Pilot owner service | RO | PASS | 10 | Pilot capabilities shape + subsystem honesty |
| LT-22 | Pilot owner service | RO | PASS | 5 | Pilot tool-status + spending |
| LT-23 | Pilot owner service | RO | PASS | 2 | Pilot coding-status characterization |
| LT-24 | Agents registry (pilot) | RO | PASS | 634 | Pilot agents manifest list (303 expected) |
| LT-25 | Pilot owner service | RO | PASS | 10 | Pilot threads list shape |
| LT-26 | Pilot owner service | RO | PASS | 9 | Pilot tasks list (limit=5) |
| LT-27 | Pilot owner service | NEG | PASS | 2 | Pilot tasks invalid limits rejected |
| LT-28 | Pilot owner service | NEG | PASS | 77 | Pilot unknown ids -> 404 bundle |
| LT-29 | Pilot owner service | NEG | PASS | 6 | Pilot unknown thread messages -> 404 |
| LT-30 | Security guards (pilot) | NEG | PASS | 3 | Pilot write without CSRF rejected |
| LT-31 | Security guards (pilot) | NEG | PASS | 3 | Pilot malformed JSON write rejected |
| LT-32 | Security guards (pilot) | NEG | PASS | 2 | Pilot oversized body rejected (32KiB cap) |
| LT-33 | Pilot owner service | MUT | PASS | 40 | Pilot create test thread (LT-TEST-*) |
| LT-34 | Pilot calculator journey | LLM | PASS | 8092 | Pilot calculator task end-to-end (17+25=42) |
| LT-35 | Pilot owner service | LLM | PASS | 4112 | Pilot generic chat task (pong) |
| LT-36 | Pilot owner service | RO | PASS | 11 | Pilot calendar range + missing-params 422 |
| LT-37 | Observe (pilot) | RO | PASS | 47 | Pilot observe overview honesty envelope |
| LT-38 | Observe (pilot) | RO | PASS | 11 | Observe agents vs pilot agents consistency |
| LT-39 | Skills/workflows inventories | RO | NOT-EXPOSED | 3 | Pilot inventories blueprints/prompts/workflows |
| LT-40 | Memory/AMS (pilot) | RO | PASS | 7 | Pilot memory health + observe memories |
| LT-41 | Forge (pilot HTTP, RO) | RO | PASS | 4 | Pilot forge status/metrics/jobs/dispatch (RO) |
| LT-42 | Forge (CLI, RO) | RO | PASS | 2249 | Forge CLI status (read-only subprocess) |
| LT-43 | Mission Control serving | RO | PASS | 84 | e2e root serves Mission Control (followed) |
| LT-44 | Mission Control serving | RO | PASS | 3 | e2e /api/health x3 consistency |
| LT-45 | Mission Control serving | RO | FAIL | 2 | e2e /api/agents fixture roster |
| LT-46 | Security guards (pilot) | NEG | PASS | 1 | Pilot /api/agents unauthenticated must be 401 |
| LT-47 | Pilot owner service | RO | PASS | 4 | Pilot /api/health auth + honest status |
| LT-48 | Consistency (agent populations) | RO | FAIL | 0 | Agent population consistency 303/308/11905 |
| LT-49 | Performance timings | RO | PASS | 6 | Health endpoints x3 latency budget |
| LT-50 | Skills/workflows inventories | RO | PASS | 0 | Factory builtin prompts on disk |
| LT-51 | Mission Control serving | RO | PASS | 6 | Mission Control same shell on 8300 and 47110 |
