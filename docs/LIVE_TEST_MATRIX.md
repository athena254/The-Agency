# Live Test Matrix — Agency running services (LT-01…LT-51)

Generated from live runs against the already-running processes (nothing was
restarted, stopped, or committed). Runner: `scripts/live_feature_tests.py`
(stdlib + httpx). Raw evidence: `reports/live/ro.json` / `ro.md` (read-only
runs) and `reports/live/latest.json` / `latest.md` (mutating run).

Safety classes: **RO** read-only · **NEG** negative/security (rejected before
mutation) · **MUT** mutating with cleanup/bounded artifacts · **LLM** real
model call. MUT/LLM tests are SKIPPED unless `--mutating` is passed.

## How to run

```powershell
# read-only suite (no MUT/LLM):
.venv\Scripts\python.exe scripts\live_feature_tests.py --out reports/live/ro.json

# mutating suite (creates 1 LT-TEST-* pilot thread, 2 pilot tasks, 2 Butler
# LLM messages; no forge ship/merge/dispatch, no telegram):
.venv\Scripts\python.exe scripts\live_feature_tests.py --mutating --out reports/live/latest.json

# single tests:
.venv\Scripts\python.exe scripts\live_feature_tests.py --only LT-01,LT-15,LT-34
```

Exit code is non-zero iff any test is FAIL or ERROR. Secrets are loaded
locally only (pilot owner token from `--pilot-data-dir\owner.token`, API
tokens from `%TEMP%\agency-tokens.json`) and redacted from all output; a
post-run scan of every report + the runner for those values found **no leaks**
(verified programmatically after both runs).

## Live targets & process drift

| Target | Process start (evidence) | vs HEAD `b5ac213` (2026-12-09 19:40 +0300) |
|---|---|---|
| API :8000 `uvicorn agency.api.server` | 2026-12-10 00:50:18 | fresh (after HEAD) |
| Butler :8001 `uvicorn agency.butler.server` | 2026-12-10 00:50:22 | fresh (after HEAD) |
| Pilot :47110 `agency.prototype.pilot_launcher` | 2026-12-09 10:18:30 | **stale**: predates `cf7f9e0` (12:08), `e8494a6` (17:37), `b5ac213` |
| e2e/MissionControl :8300 `agency.prototype.e2e_app:create_e2e_app` | 2026-12-09 10:49:29 | **stale**: predates `cf7f9e0`, `e8494a6`, `b5ac213` |
| Forge MCP stdio (via Hermes) | 2026-12-02 10:43:44 | untouched; only read-only CLI status used |

## Agent population inventory (what 303 / 308 / 11,910 / 3 / 0 mean)

These are **five different populations**; confusing them is the main trap.

| Count | Source | What it is |
|---|---|---|
| **303** | `data/agents/agents.yaml` == `agents.toml` (identical id sets, verified) | Installed-agent manifest. 20 domains: engineering 67, specialized 60, marketing 38, game-development 22, gis 14, security-operations 13, design 11, sales 10, testing 10, paid-media 8, project-management 8, academic 7, product 7, spatial-computing 7, support 7, finance 6, healthcare 4, research 2, coding 1, forge 1. Roles: specialized 283, domain 18 (department parents like `academic-department`), unclassified 2 (`coding-agent`, blacksmith `auto-71b41d6dd48dc58e`). Entries carry name/version/domain/prompt_id/path (+optional role/owner/parent/source) — **no status/model/provider fields exist to sample by**. |
| **308** | Butler `GET /v1/health` (`len(service.router.list_agents())`, `src/agency/butler/server.py:345`) | 303 manifest agents synced into the Butler router (`sync_manifest_agents`, `src/agency/butler/service.py:375`) **plus 5 default-domain agents** seeded *before* the manifest sync (`service.py:256-257`; roster = coding/personal/work/business/research, `src/agency/kernel/identity_admission.py:47`). Observed delta is exactly +5. The roster cannot be enumerated live (LT-13: route is 503), so exact default-agent ids are inferred, not observed. |
| **11,910** | Butler health `lattice.agent_count` | **Lattice sqlite NODES with `node_type='agent'`** (`src/agency/lattice/backends/sqlite.py:1494`), not distinct agents. `register_agent` unconditionally creates a new node (`src/agency/lattice/api.py:1431`) and the orchestrator calls it on every registration/spawn (`src/agency/orchestrator.py:1190`, `:1419`) with no dedupe by `agent_id` → ~38.7 duplicate nodes per distinct agent. Siblings: `node_count=14,893`, `task_count=2,983` (+1 per Butler task executed live), `edge_count=0`, `pending_proposals=6`. |
| **3** | :8300 `GET /api/agents` | e2e fixture roster only: `ops`, `coding`, `research` (echo-provider test app). Not the real roster. |
| **0** | :47110 `GET /api/agents`, `/api/health` agents, `/observe/agents` | Pilot-launcher roster: an inert ECHO orchestrator with `:memory:` stores (`src/agency/prototype/pilot_launcher.py:690-705`) that is never seeded with manifest/default agents. See BUG-2. |
| n/a | :8000 kernel registry | **Not exposed live**: `GET /v1/agents` is peer-grant gated (503 even with owner bearer, LT-05). |

Factory builtin prompts on disk (`src/agency/factory/prompts_builtin/`):
43 `.md` files = 7 `default_agents/` + 26 `reap/` + 9 `segments/` + manifest
(LT-50). These are **not** HTTP-exposed by the pilot (LT-39).

## Test table (51 tests)

RO = read-only run result, MUT = mutating run result. `latest.json` LT-34/35
`ms` excludes poll-sleep time (harness fixed after that run; see caveats);
LT-32 in `latest.json` hit the media check first (415) — corrected rerun in
`ro.json` returns the true 413 `too_large`.

| ID | Area | Safety | Target | Oracle | RO | MUT |
|---|---|---|---|---|---|---|
| LT-01 | API kernel/registry | RO | GET :8000/v1/health | 200 ok, all components true | PASS | PASS |
| LT-02 | API kernel/registry | NEG | GET :8000/ | 503 by design, no leak | PASS | PASS |
| LT-03 | API kernel/registry | NEG | GET :8000/api/health | 503 by design, no leak | PASS | PASS |
| LT-04 | API kernel/registry | NEG | GET :8000/v1/agents?domain=engineering | 503 peer gate unauth | PASS | PASS |
| LT-05 | API kernel/registry | NEG | GET :8000/v1/agents (owner Bearer) | 503 peer gate (bearer ≠ peer grant) | PASS | PASS |
| LT-06 | API kernel/registry | NEG | GET :8000/v1/tasks unauth | 401 bearer (asymmetry vs LT-04) | PASS | PASS |
| LT-07 | API kernel/registry | RO | GET :8000/v1/tasks?limit=3 (Bearer) | 200 list | PASS | PASS |
| LT-08 | API kernel/registry | NEG | GET :8000/v1/tasks/{unknown} (Bearer) | 404 | PASS | PASS |
| LT-09 | Memory/AMS (API) | NEG | GET :8000/v1/memory/search?q=test | 503 peer gate | PASS | PASS |
| LT-10 | Evidence/audit (API) | NEG | GET :8000/v1/evidence; /v1/risk/{unknown} | both 503 peer gate | PASS | PASS |
| LT-11 | API kernel/registry | NEG | GET :8000/openapi.json; /docs | both 503 | PASS | PASS |
| LT-12 | Butler gateway | RO | GET :8001/v1/health | 200, agents≥300, lattice present | PASS | PASS |
| LT-13 | Butler gateway | NEG | GET :8001/v1/agents (Bearer) | 503 (dead route, BUG-3) | PASS* | PASS* |
| LT-14 | Butler gateway | NEG | POST :8001/v1/message unauth | 401, no LLM call | PASS | PASS |
| LT-15 | Butler gateway | LLM | POST :8001/v1/message "Reply with exactly: pong" | 200 non-empty, agent/domain set | SKIPPED | PASS (16019 ms) |
| LT-16 | Butler gateway | LLM | POST :8001/v1/message "2+2?" | 200 contains 4 | SKIPPED | PASS (15983 ms) |
| LT-17 | Pilot owner service | RO | GET :47110/pilot | 200 HTML unlock form | PASS | PASS |
| LT-18 | Mission Control serving | RO | GET :47110/mission-control | 200 MC HTML | PASS | PASS |
| LT-19 | Pilot owner service | RO | GET :47110/healthz; /readyz | 200, ready=true | PASS | PASS |
| LT-20 | Pilot owner service | NEG | GET :47110/api/pilot/capabilities unauth | 401 | PASS | PASS |
| LT-21 | Pilot owner service | RO | GET capabilities (Bearer) | 200 + no available=true/no_registry subsystem | **FAIL** | **FAIL** |
| LT-22 | Pilot owner service | RO | GET tool-status; spending | 200 both, guards named | PASS | PASS |
| LT-23 | Pilot owner service | RO | GET coding-status | 200 available/reason (locked ok) | PASS | PASS |
| LT-24 | Agents registry (pilot) | RO | GET /api/pilot/agents | 200 total≥300, ≥10 domains, samples, <2000 ms | PASS (663 ms) | PASS (783 ms) |
| LT-25 | Pilot owner service | RO | GET /api/pilot/threads | 200 list | PASS | PASS |
| LT-26 | Pilot owner service | RO | GET /api/pilot/tasks?limit=5 | 200 ≤5 with states | PASS | PASS |
| LT-27 | Pilot owner service | NEG | GET tasks?limit=0 and =999 | both 4xx, never 500 | PASS | PASS |
| LT-28 | Pilot owner service | NEG | GET unknown task/verification/forge-job/coding-task | all 404 | PASS | PASS |
| LT-29 | Pilot owner service | NEG | GET threads/{unknown}/messages | 404 | PASS | PASS |
| LT-30 | Security guards (pilot) | NEG | POST threads Bearer, no CSRF | 403 | PASS | PASS |
| LT-31 | Security guards (pilot) | NEG | POST threads malformed JSON +CSRF | 422 invalid_request | PASS | PASS |
| LT-32 | Security guards (pilot) | NEG | POST threads 34 KB body +CSRF | 413 too_large (corrected RO) | PASS | PASS (415 pre-fix) |
| LT-33 | Pilot owner service | MUT | POST threads title=LT-TEST-live-* | 201 thread.id | SKIPPED | PASS (201, 31 ms) |
| LT-34 | Pilot calculator journey | LLM | POST calculator-tasks 17+25 → poll → verification | COMPLETED "42", receipt passed | SKIPPED | PASS (4 polls) |
| LT-35 | Pilot owner service | LLM | POST tasks "Reply with exactly: pong" → poll | COMPLETED contains pong | SKIPPED | PASS (2 polls) |
| LT-36 | Pilot owner service | RO | GET calendar with/without range | 200 with range; 422 without | PASS | PASS |
| LT-37 | Observe (pilot) | RO | GET observe/overview | 200 honesty envelope | PASS | PASS |
| LT-38 | Observe (pilot) | RO | GET observe/agents vs LT-24 | totals equal | **FAIL** (0 vs 303) | **FAIL** |
| LT-39 | Skills/workflows inventories | RO | GET inventories/{blueprints,prompts,workflows} | 200 available+rows else NOT-EXPOSED | NOT-EXPOSED | NOT-EXPOSED |
| LT-40 | Memory/AMS (pilot) | RO | GET memory/health; observe/memories | 200, db=true | PASS | PASS |
| LT-41 | Forge (pilot HTTP, RO) | RO | GET forge/{status,metrics,jobs,dispatch} | all 200 + caveats | PASS | PASS |
| LT-42 | Forge (CLI, RO) | RO | `agency forge status` subprocess | exit 0, parses count (0) | PASS (2406 ms) | PASS (2322 ms) |
| LT-43 | Mission Control serving | RO | GET :8300/ (follow) | final 200 MC (307 unfollowed) | PASS | PASS |
| LT-44 | Mission Control serving | RO | GET :8300/api/health ×3 | identical 200 ×3 (starting/3) | PASS | PASS |
| LT-45 | Mission Control serving | RO | GET :8300/api/agents | 200 [ops,coding,research] | PASS | PASS |
| LT-46 | Security guards (pilot) | NEG | GET :47110/api/agents unauth | 401 expected | **FAIL** (200 []) | **FAIL** |
| LT-47 | Pilot owner service | RO | GET :47110/api/health unauth+Bearer | 401; auth status=ok | **FAIL** (starting/0) | **FAIL** |
| LT-48 | Consistency (agent populations) | RO | toml vs pilot vs Butler vs lattice | toml==pilot; Δ≤10; lattice not inflated | **FAIL** (lattice 11910) | **FAIL** |
| LT-49 | Performance timings | RO | health ×3 on all four services | all <2000 ms | PASS | PASS |
| LT-50 | Skills/workflows inventories | RO | local prompts_builtin/**/*.md | ≥40 md, 7 default_agents | PASS | PASS |
| LT-51 | Mission Control serving | RO | GET MC shell on 8300 and 47110 | both 200 MC HTML | PASS | PASS |

\* LT-13 "PASS" means behavior matched the characterized oracle (503); the
underlying dead route is BUG-3.

## Results summary

| Run | PASS | FAIL | ERROR | NOT-EXPOSED | SKIPPED | Wall |
|---|---|---|---|---|---|---|
| Read-only (`ro.json`, 2nd run after harness fix) | 40 | 5 | 0 | 1 | 5 (LT-15/16/33/34/35) | 3.5 s |
| Mutating (`latest.json`) | 45 | 5 | 0 | 1 | 0 | 43.7 s |

Failures are identical in both runs: **LT-21, LT-38, LT-46, LT-47, LT-48**.

Slowest endpoints (mutating run): LT-15 Butler message **16019 ms**, LT-16
Butler message **15983 ms**, LT-42 forge CLI subprocess 2322 ms (process
startup), LT-24 pilot agents 783 ms. Everything else ≤40 ms per request.
Read-only run slowest: LT-42 2406 ms, LT-24 663 ms, all other HTTP ≤~25 ms.
Pilot poll tests: LT-34 took 4 polls (~6 s wall incl. 2 s poll sleeps,
excluded from recorded `ms` in `latest.json`), LT-35 took 2 polls (~2 s) —
harness now measures full wall time for future runs.

Mutating artifacts created (within caps: 1 conversation ≤2, 2 pilot tasks ≤3,
2 Butler LLM calls): thread `LT-TEST-live-1796853357` (no delete API exists;
it remains, clearly named), calculator task `17+25 → 42` with verification
receipt `passed` (`method=bounded_integer_arithmetic/v1`, observed=expected=42),
generic task → `pong` COMPLETED. Butler replies: LT-15 exact `pong` routed to
`testing-department`; LT-16 `4` + boilerplate suffix routed to
`academic-department` — real executions (task_ids returned, lattice
`task_count` +2), not echo fallback, but ~16 s each (BUG-5).

## Bugs found (severity = guess)

### BUG-1 — Lattice `agent_count` is inflated duplicate nodes (LT-48) · Medium
Evidence: `agent_count=11910` vs 308 distinct Butler agents; `edge_count=0`
with 14,893 nodes. Hypothesis: `register_agent` always `create_node`
(`src/agency/lattice/api.py:1431`) with no dedupe/upsert by `agent_id`;
orchestrator registers on every bootstrap/spawn (`src/agency/orchestrator.py:1190`,
`:1419`); count is `COUNT(*) WHERE node_type='agent'`
(`src/agency/lattice/backends/sqlite.py:1494`). Any consumer reading
`agent_count` as "number of agents" is off by ~39×.

### BUG-2 — Pilot console roster is empty: observe/agents/health show 0 (LT-38, LT-47) · Medium
Evidence: `observe/agents total=0`, `/api/agents []`, `/api/health agents=0`
while `/api/pilot/agents total=303` and Butler=308, all on the same pilot
process. Hypothesis: pilot launcher builds an inert ECHO orchestrator
(`src/agency/prototype/pilot_launcher.py:690-705`, `:memory:` stores) and
never seeds it; `_collect_agents` (`src/agency/prototype/app.py:196`) and
`_agents_section` (`src/agency/prototype/observe.py:365`) read only that
empty roster. Mission Control on :47110 therefore always shows zero agents.

### BUG-3 — Butler `GET /v1/agents` is a dead route (LT-13) · Medium
Evidence: 503 with and without owner bearer. Handler exists
(`src/agency/butler/server.py:324-338`) but middleware only passes
`/v1/health` + `/v1/message` (`server.py:260-273`). Result: the 308-agent
Butler roster cannot be enumerated from the Butler server at all (only the
count in health). No other live surface enumerates the kernel registry
either (LT-05 peer gate).

### BUG-4 — Capabilities subsystem map contradicts itself (LT-21) · Low
Evidence: `subsystems.agents = {available: true, reason: "no_registry"}`.
Hypothesis: `entry(registry is not None, ... if registry else "no_registry")`
(`src/agency/prototype/pilot.py:184`) mixes two predicates — the registry
object exists (available) but is empty/falsy (no_registry). Related:
blueprints/prompts/workflows claim unavailable (LT-39 NOT-EXPOSED) despite
303 manifest agents and 43 prompt files on disk, because
`_source_for` (`src/agency/prototype/inventories_api.py:76`) finds no
factory/prompt/workflow registry wired on the inert pilot orchestrator.

### BUG-5 — Butler converse latency ~16 s for trivial prompts (LT-15/16) · Medium (perf)
Evidence: 16019 ms / 15983 ms on a fresh process started after the perf
commits `e8494a6`/`b5ac213`. Outputs are correct and real (task_ids,
lattice task_count +2). Hypothesis: sequential route→plan→execute LLM calls
in `handle_message_turn` (`src/agency/butler/service.py:448`) + orchestrator
planning; keyword domain detection (`src/agency/butler/router.py:163`)
routed "pong" to testing-department. Needs a trace to split provider vs
planning time; provider is NVIDIA (minimax/kimi per ops config) — Ember was
not tested (provider-blocked).

### BUG-6 — Pilot `/api/health` says "starting" forever — stale process (LT-47) · Medium (drift)
Evidence: authenticated `/api/health` → `starting, agents=0` while
`/readyz` → `ready=true` and `observe/runtime` → `pilot_started=true`.
HEAD code already trusts `pilot_started` (`src/agency/prototype/app.py:520`),
fixed in `cf7f9e0` (2026-12-09 12:08) — **after** the pilot process started
(10:18). Same drift makes :8300 `/api/health` report `starting` (LT-44).
Fix is a restart (deliberately not done here); current code is correct.

### BUG-7 — Unauthenticated `GET /api/agents` on pilot returns 200 (LT-46) · Low (security)
Evidence: unauth 200 `{"agents":[]}` while unauth `/api/health` is 401.
Hypothesis: explicit exemption `path == "/api/agents" and method == GET`
(`src/agency/prototype/app.py:465`). Harmless today only because the roster
is empty (BUG-2); fixing BUG-2 without fixing this would leak the roster.

### BUG-8 — Pilot `/api/pilot/agents` re-parses the manifest every call (LT-24) · Low (perf)
Evidence: 663–1478 ms across probes vs 2–25 ms for sibling pilot reads.
Hypothesis: `AgentManager(path=AGENTS_FILE).load()` per request
(`src/agency/prototype/pilot.py:251`) re-reads/re-parses the 4,276-line
`agents.yaml`; Butler's manifest sync caches by mtime+size
(`src/agency/butler/service.py:391`) but this endpoint does not.

### Observations (not counted as bugs)
- **By-design 503s are consistent and leak-free** (LT-02/03/04/05/09/10/11):
  legacy API routes, peer-gated routers. Note the asymmetry: tasks accept a
  bearer (401/200, LT-06/07) while agents/memory/evidence require a signed
  peer grant even with an owner bearer (LT-05) — bearer is deliberately not
  peer authority (`src/agency/api/authority.py:102`).
- **Forge DB divergence**: pilot forge (data-dir DB) shows 1 QUEUED job
  ("UX pass2 bounded job", 2026-12-08); CLI `agency forge status` (repo-root
  `forge_jobs.db` default, `src/agency/forge/orchestration.py:309`) shows 0.
  Same feature, two databases, no warning. Forge MCP stdio process (Dec 2)
  was not disturbed; no dispatch/ship/merge was attempted.
- **Locked-by-design panels behave honestly**: coding-status
  `not_configured` (LT-23), calendar without params → 422 (LT-36), pilot
  quotas advertised in capabilities (`requests_per_hour=5`).
- **Harness caveats**: LT-32 in `latest.json` (pre-fix) returned 415 because
  the harness omitted `Content-Type` and the guard checks media before size
  (`src/agency/prototype/owner_guard.py:119` vs `:139`); corrected RO rerun
  returns 413 `too_large`. LT-34/35 `ms` in `latest.json` excludes poll
  sleeps (see above); runner fixed for future runs. Lattice counts drifted
  +5 agent nodes during early probing (startup registration), then stable
  except +1 task node per Butler task.
