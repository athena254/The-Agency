# CHARACTERIZATION_MAP.md - Feature ID -> implementation -> tests -> gaps

Phase 1 safety net for the KISS/YAGNI refactor. Baseline: `b372fb8` (tag `baseline-pre-refactor`),
worktree `C:/Users/PC/The-Agency-worktrees/kiss-yagni`. Evidence is file/test counts gathered from
this tree; no production code was changed to produce it.

Priority vocabulary:

- **P0 - critical and untested**: a user-facing contract with no characterization test; a minimal
  test was added in this phase.
- **P1 - important, not added**: a real gap, but the test needs a live stack, heavy fixtures or a
  missing harness; documented here instead of invented.
- **P2 - covered**: existing tests already pin the contract; no action.

## Summary

| Priority | Count | Feature IDs |
|---|---:|---|
| P0 (test added) | 2 | FI-CLI-000, FI-CFG-000 |
| P1 (documented gap) | 5 | FI-API-000, FI-ORCH-000 (dispatch), FI-LATTICE-000, FI-GUI-000, FI-OPS-000 |
| P2 (covered) | 20 | FI-CLI-001, FI-BUTLER-000, FI-KERNEL-000, FI-MEM-000, FI-FORGE-000, FI-FACTORY-000, FI-PEER-000, FI-PILOT-000, FI-TELEGRAM-000, FI-TOOLS-000, FI-LLM-000, FI-GATEWAY-000, FI-AUTONOMY-000, FI-ADMIT-000, FI-SEC-000, FI-REG-000, FI-TEST-000/001/002 |

## Per-feature map

| ID | Implementation | Existing test evidence | Missing characterization | Priority / decision |
|---|---|---|---|---|
| FI-CLI-000 | `src/agency/cli/main.py` (78 commands, 11 groups) | 33 test files import `agency.cli`; subcommand suites `test_butler_cli_stop.py`, `test_api_tls.py`, `test_agency_forge_config.py`, `test_agp_runtime_binding.py`, forge CLI suites; 54 files assert `exit_code` | The top-level surface itself was unpinned: no test asserted `--help` exit 0, group reachability, or misuse exit codes | **P0 - ADDED** `tests/test_cli_surface_characterization.py` (3 tests): `--help` exits 0 and lists all 13 top-level commands/groups; no args exits 2 with help; unknown command exits 2 |
| FI-CLI-001 | `src/agency/forge/cli.py` (`forge` console script) | `test_forge_metrics_seed.py`, `test_tui_entrypoints.py`, `test_tui_journeys.py`, `test_tui.py` import `agency.forge.cli` | None material | P2 |
| FI-API-000 | 133 route decorators in 25 files (`src/agency/api`, `src/agency/prototype`) | 33 test files import `agency.api`, 48 import `agency.prototype`; disabled 503 state pinned directly: `/v1/agents` `test_butler.py:286`, `test_http_grant_gate.py:69`; `/v1/governance/proposals` `test_governance_http_boundary.py:59`; `POST /v1/agents` `test_intake_grant_auth.py`; `/v1/channel/installations` `test_channel_controls.py:515` | No single route-inventory test asserting that every `/v1/*` business route defaults to 503 (and that `/api/pilot` routes do not). Would need the full app fixture + owner/CSRF setup | P1 - documented |
| FI-CFG-000 | `src/agency/config/settings.py` (`AgencySettings`, `resolve_env_file`, `mask_secret`) | `tests/test_llm_config.py` (9 tests, LLM key/URL resolution); `test_memory_factory_default.py` references the settings module | No test covered settings precedence (real env > `.env` > defaults), empty-string-as-unset, or `.env` file resolution order; zero tests referenced `AGENCY_ENV_FILE` | **P0 - ADDED** `tests/test_config_precedence_characterization.py` (2 tests): env wins over `.env`, `.env` fills unset keys, `KEY=` falls back to the default; explicit arg > `AGENCY_ENV_FILE` > nearest `.env` walking up > `./.env` |
| FI-BUTLER-000 | `src/agency/butler` | 75 test files import `agency.butler`; channel jobs/threads/gateway boundary suites | None material | P2 |
| FI-ORCH-000 | `src/agency/orchestrator.py` (3,247 lines), `src/agency/dispatch.py` | 89 test files import `agency.orchestrator`; only 1 references `agency.dispatch` directly | Dispatch has thin direct coverage (it is exercised through the orchestrator) | P1 - documented |
| FI-KERNEL-000 | `src/agency/kernel` | 132 test files reference the kernel namespace (identity, policy, audit) | None material | P2 |
| FI-MEM-000 | `src/agency/memory` | 28 test files; `test_memory_scope.py` (9 tests) pins per-principal isolation; `test_ams_runtime.py` pins recall isolation and persistence across restart; Memory Smith suites | None material | P2 |
| FI-FORGE-000 | `src/agency/forge` | 142 test files reference `agency.forge` | None material | P2 |
| FI-FACTORY-000 | `src/agency/factory` | 66 test files reference `agency.factory` | None material | P2 |
| FI-LATTICE-000 | `src/agency/lattice` (SQLite prototype backend, 1,421 lines) | 27 test files reference `agency.lattice` + `tests/test_lattice/` (models, api, governance, integration, eligible quorum) | No reopen/restart durability test found for the SQLite backend (the repo-wide `reopen` search hits only approval grants, assignment journal, agent factory) | P1 - documented |
| FI-PEER-000 | `src/agency/peers`, `src/agency/consensus` | 53 test files reference peers, 36 consensus; `test_peer_resource_staging_acceptance.py` (14 tests) pins foreign/tampered/expired grants refused with no effect | None material | P2 |
| FI-GUI-000 | `gui/src` (19 routes) | Playwright: 37 specs; Node UI unit tests: 85 pass / 0 fail (`node --test tests/*.test.mjs`) | Browser e2e cannot run reliably on this shared host (the committed config starts ~28 servers; gaps.md records repeated memory/disk failures). `verify.sh` enumerates the config and gates the real run behind `AGENCY_E2E=1` | P1 - environmental |
| FI-PILOT-000 | `src/agency/prototype` | 48 test files reference `agency.prototype`; `test_caller_auth.py`, `test_owner_pilot_api.py`, `test_prototype_app.py` cover app/auth contracts | None material | P2 |
| FI-TELEGRAM-000 | `src/agency/telegram` | Channel suites (`test_channel_telegram.py`, `test_channel_ingress.py`, `test_beta_telegram_polling.py`, ...) | None material | P2 |
| FI-TOOLS-000 | `src/agency/tools`, `config/tool_permissions.toml` | 51 test files; `test_tool_allowlist_enforcement.py` (16 tests) pins deny-before-execution, audited denial, allowlisted execution, fail-closed unknown agent; `test_owner_tools.py`, `test_beta_tool_boundary.py`, `test_tool_policy_blocker_b04_b14.py` | None material | P2 |
| FI-LLM-000 | `src/agency/llm` | 48 test files reference `agency.llm`; `test_llm_config.py` pins key/URL resolution | None material | P2 |
| FI-GATEWAY-000 | `src/agency/gateway` | 25 test files reference `agency.gateway` (leases, channels, boundary) | None material | P2 |
| FI-AUTONOMY-000 | `src/agency/autonomy` | 29 test files reference `agency.autonomy` | None material | P2 |
| FI-ADMIT-000 | `src/agency/admission` | 59 test files reference `agency.admission` | None material | P2 |
| FI-SEC-000 | `src/agency/security` | 9 test files: `test_security_sandbox.py` (14), `test_tools_sandbox.py` (6), `test_sandbox_process.py` (9), `test_workspace_permissions.py` (3), `test_security_{red,purple,blue}.py`; beta ingress 503 pinned | None material | P2 |
| FI-OPS-000 | `packaging/`, `ops/`, `scripts/`, `Dockerfile` | Only 2 test files import `agency.ops`. `verify.sh --full` adds a cheap packaging check (`uv build --wheel`). PyInstaller + Inno Setup (`packaging/Agency.spec`, `AgencySetup.iss`) were not run: heavy Windows-only build | Full installer build remains unverified | P1 - documented |
| FI-REG-000 | `data/agents/agents.yaml`, `agents.toml` | 85 test files reference `agency.agents`; registry loading/lookup covered there | None material | P2 |
| FI-TEST-000 | `tests/*.py` (545 files, 8,434 collected) | The suite itself; full baseline run recorded in `STATE.md`/`PROGRESS.md` | - | P2 |
| FI-TEST-001 | `tests/*.test.mjs` (4 files, 85 tests) | `node --test` -> 85 pass / 0 fail | - | P2 |
| FI-TEST-002 | `gui/e2e` (37 specs) | Playwright config parses and enumerates; full run gated (see FI-GUI-000) | - | P1 - environmental |

## Critical-flow coverage checklist (the brief's priority list)

| Flow | Status | Evidence |
|---|---|---|
| CLI help/exit codes | **added** | `test_cli_surface_characterization.py` |
| API contracts | covered (route-level) | 33 + 48 API/prototype test files |
| Config precedence | **added** | `test_config_precedence_characterization.py` |
| Disabled states (503) | covered | 5 direct 503 pins across butler/governance/grant/channel suites |
| Persistence/restart | covered except Lattice | `test_ams_runtime.py` (restart), `test_assignment_journal.py` (reopen), `test_approval_grants_shadow.py` (reopen); Lattice gap is P1 |
| Memory isolation | covered | `test_memory_scope.py` (9), `test_ams_runtime.py` restart isolation, unified-library e2e |
| Tool authorization | covered | `test_tool_allowlist_enforcement.py` (16) + owner/beta boundary suites |
| Sandbox restrictions | covered | `test_security_sandbox.py` (14), `test_tools_sandbox.py` (6), `test_sandbox_process.py` (9), `test_workspace_permissions.py` (3) |

## Proof for the added tests

Run on the unmodified baseline (production code untouched), with the isolated test configuration:

```
PYTHONPATH=src pytest tests/test_cli_surface_characterization.py tests/test_config_precedence_characterization.py -q
-> 5 passed in 4.55s
```

`scripts/verify.sh --changed tests/test_cli_surface_characterization.py`
-> changed-ruff-check PASS, changed-ruff-format PASS, changed-pytest PASS (3 passed).
