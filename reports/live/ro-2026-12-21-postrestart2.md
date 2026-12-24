# Live feature tests — 2026-12-21T00:40:22.903594+00:00

- Mutating: **False** · Total: 51 · Wall: 4151 ms
- Counts: {'PASS': 45, 'SKIPPED': 5, 'FAIL': 1}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner', 'e2e_token_source': 'src/agency/prototype/e2e_app.py:OWNER_TOKEN', 'e2e_token_loaded': True}

## Slowest

- LT-42: 3406 ms (PASS)
- LT-43: 125 ms (PASS)
- LT-07: 53 ms (PASS)
- LT-37: 50 ms (PASS)
- LT-38: 19 ms (PASS)
- LT-01: 16 ms (PASS)
- LT-13: 16 ms (PASS)
- LT-21: 15 ms (PASS)
- LT-25: 13 ms (PASS)
- LT-19: 11 ms (PASS)

## Failures / errors

### LT-48 [RO] Agent population consistency — FAIL (0 ms)
- Target: `local agents.toml vs LT-24 vs LT-12 lattice`
- Oracle: toml==pilot>0; butler-pilot in [0,10]; 0<lattice<=2x Butler
- Actual: agents_toml=303 pilot_agents=303 butler_health=308 lattice_agent_nodes=13432 lattice_nodes=18016 lattice_tasks=4584 edges=0
- Notes: Butler includes default seeds. Lattice counts persistent agent nodes, including historical identities. Review scripts/dedupe_lattice_agents.py in dry-run mode on a backup before planning any cleanup.

## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-01 | API kernel/registry | RO | PASS | 16 | API health + components |
| LT-02 | API kernel/registry | NEG | PASS | 2 | API root closed by design (503) |
| LT-03 | API kernel/registry | NEG | PASS | 2 | API /api/health closed by design (503) |
| LT-04 | API kernel/registry | NEG | PASS | 4 | Agents list unauthenticated -> peer gate |
| LT-05 | API kernel/registry | NEG | PASS | 3 | Agents list with owner bearer still peer-gated |
| LT-06 | API kernel/registry | NEG | PASS | 3 | Tasks list unauthenticated -> 401 bearer |
| LT-07 | API kernel/registry | RO | PASS | 53 | Tasks list authenticated (owner bearer) |
| LT-08 | API kernel/registry | NEG | PASS | 4 | Unknown task id authenticated -> 404 |
| LT-09 | Memory/AMS (API) | NEG | PASS | 3 | Memory search peer-gated (503) |
| LT-10 | Evidence/audit (API) | NEG | PASS | 3 | Evidence + risk peer-gated (503) |
| LT-11 | API kernel/registry | NEG | PASS | 2 | OpenAPI/docs closed on API server |
| LT-12 | Butler gateway | RO | PASS | 9 | Butler health + lattice counts |
| LT-13 | Butler gateway | RO | PASS | 16 | Butler bearer roster is redacted |
| LT-14 | Butler gateway | NEG | PASS | 3 | Butler message unauthenticated -> 401 |
| LT-15 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: exact pong |
| LT-16 | Butler gateway | LLM | SKIPPED | 0 | Butler converse: arithmetic routing |
| LT-17 | Pilot owner service | RO | PASS | 7 | Pilot page serves HTML shell |
| LT-18 | Mission Control serving | RO | PASS | 6 | Mission Control via pilot port |
| LT-19 | Pilot owner service | RO | PASS | 11 | Pilot healthz/readyz |
| LT-20 | Pilot owner service | NEG | PASS | 3 | Pilot capabilities unauthenticated -> 401 |
| LT-21 | Pilot owner service | RO | PASS | 15 | Pilot capabilities shape + subsystem honesty |
| LT-22 | Pilot owner service | RO | PASS | 6 | Pilot tool-status + spending |
| LT-23 | Pilot owner service | RO | PASS | 3 | Pilot coding-status characterization |
| LT-24 | Agents registry (pilot) | RO | PASS | 9 | Pilot agents manifest list (303 expected) |
| LT-25 | Pilot owner service | RO | PASS | 13 | Pilot threads list shape |
| LT-26 | Pilot owner service | RO | PASS | 10 | Pilot tasks list (limit=5) |
| LT-27 | Pilot owner service | NEG | PASS | 3 | Pilot tasks invalid limits rejected |
| LT-28 | Pilot owner service | NEG | PASS | 9 | Pilot unknown ids -> 404 bundle |
| LT-29 | Pilot owner service | NEG | PASS | 9 | Pilot unknown thread messages -> 404 |
| LT-30 | Security guards (pilot) | NEG | PASS | 3 | Pilot write without CSRF rejected |
| LT-31 | Security guards (pilot) | NEG | PASS | 4 | Pilot malformed JSON write rejected |
| LT-32 | Security guards (pilot) | NEG | PASS | 3 | Pilot oversized body rejected (32KiB cap) |
| LT-33 | Pilot owner service | MUT | SKIPPED | 0 | Pilot create test thread (LT-TEST-*) |
| LT-34 | Pilot calculator journey | LLM | SKIPPED | 0 | Pilot calculator task end-to-end (17+25=42) |
| LT-35 | Pilot owner service | LLM | SKIPPED | 0 | Pilot generic chat task (pong) |
| LT-36 | Pilot owner service | RO | PASS | 4 | Pilot calendar range + missing-params 422 |
| LT-37 | Observe (pilot) | RO | PASS | 50 | Pilot observe overview honesty envelope |
| LT-38 | Observe (pilot) | RO | PASS | 19 | Observe agents vs pilot agents consistency |
| LT-39 | Skills/workflows inventories | RO | PASS | 4 | Pilot inventories blueprints/prompts/workflows |
| LT-40 | Memory/AMS (pilot) | RO | PASS | 8 | Pilot memory health + observe memories |
| LT-41 | Forge (pilot HTTP, RO) | RO | PASS | 6 | Pilot forge status/metrics/jobs/dispatch (RO) |
| LT-42 | Forge (CLI, RO) | RO | PASS | 3406 | Forge CLI status (read-only subprocess) |
| LT-43 | Mission Control serving | RO | PASS | 125 | e2e root serves Mission Control (followed) |
| LT-44 | Mission Control serving | RO | PASS | 7 | e2e /api/health x3 consistency |
| LT-45 | Mission Control serving | RO | PASS | 6 | e2e /api/agents fixture roster |
| LT-46 | Security guards (pilot) | NEG | PASS | 2 | Pilot /api/agents unauthenticated must be 401 |
| LT-47 | Pilot owner service | RO | PASS | 8 | Pilot /api/health auth + honest status |
| LT-48 | Consistency (agent populations) | RO | FAIL | 0 | Agent population consistency |
| LT-49 | Performance timings | RO | PASS | 8 | Health endpoints x3 latency budget |
| LT-50 | Skills/workflows inventories | RO | PASS | 0 | Factory builtin prompts on disk |
| LT-51 | Mission Control serving | RO | PASS | 7 | Mission Control same shell on 8300 and 47110 |
