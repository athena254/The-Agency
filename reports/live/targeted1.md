# Live feature tests — 2026-12-09T23:19:39.815711+00:00

- Mutating: **True** · Total: 4 · Wall: 34527 ms
- Counts: {'PASS': 3, 'FAIL': 1}
- Secrets loaded (values never printed): {'pilot_token_loaded': True, 'api_token_loaded': True, 'api_token_role': 'owner', 'e2e_token_source': 'src/agency/prototype/e2e_app.py:OWNER_TOKEN', 'e2e_token_loaded': True}

## Slowest

- LT-16: 34352 ms (PASS)
- LT-15: 134 ms (PASS)
- LT-45: 5 ms (PASS)
- LT-48: 0 ms (FAIL)

## Failures / errors

### LT-48 [RO] Agent population consistency 303/308/11905 — FAIL (0 ms)
- Target: `local agents.toml vs LT-24 vs LT-12 lattice`
- Oracle: toml==pilot; butler-pilot in [0,10]; lattice not inflated >2x
- Actual: agents_toml=303 pilot_agents=-1 butler_health=307 lattice_agent_nodes=12086 lattice_nodes=15150 lattice_tasks=3064 edges=0
- Notes: 308 = 303 manifest + 5 default-domain seeds (butler/service.py:256,373 order: defaults before manifest sync). Lattice agent_count counts NODES (lattice/backends/sqlite.py:1494). Dedupe now attempted at the lattice layer (register_agent/create_node keyed by canonical agent_id, lattice/api.py) with restart-stable seed ids (default_agent_blueprint_id), so the count must stop growing across restarts; historical duplicates remain until scripts/dedupe_lattice_agents.py --apply (dry-run by default).

## All results

| ID | Area | Safety | Status | ms | Title |
|---|---|---|---|---|---|
| LT-15 | Butler gateway | LLM | PASS | 134 | Butler converse: exact pong |
| LT-16 | Butler gateway | LLM | PASS | 34352 | Butler converse: arithmetic routing |
| LT-45 | Mission Control serving | RO | PASS | 5 | e2e /api/agents fixture roster |
| LT-48 | Consistency (agent populations) | RO | FAIL | 0 | Agent population consistency 303/308/11905 |
