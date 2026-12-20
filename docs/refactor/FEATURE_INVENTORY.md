# FEATURE_INVENTORY.md - first pass

Every existing capability gets a stable ID. This first pass registers the public SURFACES; per-feature rows
(implementation location, config dependencies, tests, dependencies, expected behavior, risk) are completed in Phase 0.5/1
before any production change. Only IMPLEMENTED / DISABLED_BY_DESIGN / DEPRECATED_COMPATIBLE entries are in the
zero-feature-loss acceptance set. PLANNED_NOT_IMPLEMENTED entries are never implementation requirements.

Status vocabulary: `IMPLEMENTED`, `DISABLED_BY_DESIGN`, `DEPRECATED_COMPATIBLE`, `PLANNED_NOT_IMPLEMENTED`, `UNKNOWN`.

| ID | Surface | Source of truth | Count | Status | Risk |
|---|---|---|---:|---|---|
| FI-CLI-000 | `agency` CLI (78 commands, 11 groups) | `src/agency/cli/main.py` | 78 | IMPLEMENTED | high |
| FI-CLI-001 | `forge` CLI | `src/agency/forge/cli.py` | 1 entrypoint | IMPLEMENTED | high |
| FI-API-000 | HTTP routes (133 decorators, 25 files) | `src/agency/api`, `src/agency/prototype` | 133 | IMPLEMENTED; `/v1/*` business routes DISABLED_BY_DESIGN (503) | high |
| FI-CFG-000 | `AGENCY_*` environment variables | `src/agency` | 128 unique | IMPLEMENTED | high |
| FI-BUTLER-000 | Butler gateway, threads, commands | `src/agency/butler` | subsystem | IMPLEMENTED | high |
| FI-ORCH-000 | Orchestrator dispatch/planning/execution | `src/agency/orchestrator.py`, `dispatch.py` | subsystem | IMPLEMENTED | high |
| FI-KERNEL-000 | Kernel policy, audit, state transitions | `src/agency/kernel` | subsystem | IMPLEMENTED | high |
| FI-MEM-000 | AMS memory, FTS, scopes, Markdown projections | `src/agency/memory` | subsystem | IMPLEMENTED | high |
| FI-FORGE-000 | Forge pipeline, blacksmith, strikers, apprentices | `src/agency/forge` | subsystem | IMPLEMENTED | high |
| FI-FACTORY-000 | Agent/skill/workflow/prompt registries | `src/agency/factory`, `skills`, `workflows` | subsystem | IMPLEMENTED | high |
| FI-LATTICE-000 | Lattice coordination + leases | `src/agency/lattice` | subsystem | IMPLEMENTED (single-process SQLite prototype) | high |
| FI-PEER-000 | Peer envelopes, grants, fencing, consensus lab | `src/agency/peers`, `consensus` | subsystem | IMPLEMENTED (protocol foundation) | high |
| FI-GUI-000 | Mission Control (19 route files) | `gui/src` | 19 routes | IMPLEMENTED | medium |
| FI-PILOT-000 | Pilot workspace + launcher + owner HTTP | `src/agency/prototype` | subsystem | IMPLEMENTED (bounded local) | high |
| FI-TELEGRAM-000 | Telegram owner/Butler channels | `src/agency/telegram` | subsystem | IMPLEMENTED (bounded) | high |
| FI-TOOLS-000 | Tool registry, driver, permissions | `src/agency/tools`, `config/tool_permissions.toml` | subsystem | IMPLEMENTED | high |
| FI-LLM-000 | LLM adapters, metering, provider routing | `src/agency/llm` | subsystem | IMPLEMENTED | high |
| FI-GATEWAY-000 | Channel gateway contract and providers | `src/agency/gateway` | subsystem | IMPLEMENTED | high |
| FI-AUTONOMY-000 | Autonomous loop + assignment journal | `src/agency/autonomy` | subsystem | IMPLEMENTED (bounded) | high |
| FI-ADMIT-000 | Admission budgets, identity, receipts | `src/agency/admission` | subsystem | IMPLEMENTED | high |
| FI-SEC-000 | Sandbox, security policies, redaction | `src/agency/security`, `sandbox` specs | subsystem | IMPLEMENTED; beta ingress DISABLED_BY_DESIGN | high |
| FI-OPS-000 | Deployment, packaging, backup/restore | `packaging/`, `ops/`, `scripts/`, `Dockerfile` | subsystem | IMPLEMENTED | medium |
| FI-REG-000 | Agent registry data | `data/agents/agents.yaml`, `agents.toml` | 6,094 lines | IMPLEMENTED | high |
| FI-TEST-000 | Python test suite | `tests/*.py` | 545 files / 8,434 collected | IMPLEMENTED | high |
| FI-TEST-001 | Node UI test suite | `tests/*.test.mjs` | 4 files / 85 tests | IMPLEMENTED | medium |
| FI-TEST-002 | GUI Playwright e2e | `gui/e2e` | suite | IMPLEMENTED | medium |

## Known disabled behavior to preserve

- `/v1/*` business routes return HTTP 503 until peer execution authorization exists (documented in README/CURRENT_STATE).
- Beta model/tool ingress is disabled by policy; `web_fetch` stays policy-disabled for beta even though technical gaps were closed.
- `POST /v1/agents` is deliberately blocked pending peer certificates + explicit owner decision (gap 21(e)).
- `POST /api/chat` is disabled (503) in pilot-configured mode.

## Next step

Expand every surface into individual rows (each CLI command, each route, each env var, each registry entry,
each GUI route) with implementation location, related tests, dependencies, expected behavior and risk.
