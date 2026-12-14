# Changelog

## 0.3.6 — 2026-12-15

Release cut from `main` after the Wave 1 + Wave 2 and remaining-work lane merges (`gaps.md` reconciled 2026-12-14).

- Kernel: lease-generation CAS fencing threaded from dispatcher claim through orchestrator terminal writes; orchestrator claims stamp leases; legacy default-agent classification at startup, singleton activation and active-parent resolution proven (gap 19, H-2/H-3/H-4).
- Forge: apprentice-exception striker fallback (bounded once; policy refusals never fall back); intake scope derived server-side code-first with no wire docs-downgrade; caller contracts recomputed server-side (forged digests rejected) and assignment-policy refusals surface before the contract gate (FGA-3); internal apprentice tool-budget metering enforced pre-call (22.5); contract-bound substep checkpoints with verified replay across restarts (FM-1); atomic apprentice promotion cutover with ledger eligibility reader (FA-5, A1; A2/A3 remain open); salvage scoped to declared paths (SG-9).
- Security scan baseline (FM-2 mechanism): occurrence-aware fingerprints (content hash, golden-vector pinned), schema v2 fail-closed loading, and audit/reviewer consumers that honor baseline state. Populating the approved baseline is an owner adjudication step and is not included.
- Pilot/Butler: actual executor backend-bound and recorded on direct, group and collaboration turns, surfaced in run summaries (MC-P0); Butler forge-draft intent (chat → draft → explicit confirm → exactly one job) wired into the composed app with owner-checked ledger appends (B-3).
- CLI/hygiene: UTF-8-safe forge console output (SG-4); SG-10 capacity-saturation markers covered by tests; `ruff format` debt cleared (17 files, AST-identical).
- Verification: combined post-merge focused suites for all merged lanes pass; `ruff check` and `ruff format --check` pass. Pre-existing failures unchanged and not introduced by this release (owner-pilot-forge-api fixture errors from a stale `run_external_agent` monkeypatch binding).
- Known remaining, deliberately not in this release: peer PKI and `POST /v1/agents` enablement (owner decisions, 18/21e), FM-2 baseline population, live rollout/rollback and multi-day soak qualification (FGA-6/R-2), cross-channel adapters beyond Telegram (B-6), skill-bundle/workflow lifecycle completion (C-1/C-2).

## 0.3.5 — 2026-11-29

Release cut from `release/0.3.5-packaging`.

- Persisted owner planning records and calendar events across restarts.
- Mission Control repository-map navigation and effective capability evidence.
- Governed capability manifests, worker assignment binding, and optional PAK catalogs.
- Private owner launcher liveness and readiness endpoints.
- Linux and Windows release archives, plus native owner launchers built from the same revision.

## 0.3.0 — 2026-11-24

Release cut from `main` at `74c24a5` after the branch/worktree consolidation.

### Included
- Forge fleet failover, patient review, a cross-family fallback judge, resurrection of UNCERTAIN jobs, and striker-first fleet ordering (`4b34459`, `2f6fdfd`, `a1915eb`, `b8c131f`, `5a374b7`, `e02aa30`, `74c24a5`). The fallback judge uses Hermes when the primary reviewer is down. It fails closed when both fail.
- Striker/apprentice naming taxonomy, Blacksmith forge-orchestrator prompt pinning, global agent rules (KISS/YAGNI/modular/research-plan-execute), and token-guarded tool contracts (landed on main before this release).
- Optional fail-closed TLS termination on the owner pilot launcher, local test-only CA generator, and second-provider live qualification (`0fe1d0c`, `4810b82`, `5d328fa`, `182faec`).
- Stash reconciliation: `tests/test_llm_model_selection.py` (six tests for cron/serious model selection and review-gate provider wiring) is the only unmerged artifact from the preserved WIP, and it is now part of the suite.
- All four stashes and all non-merged remote tips were preserved, with no loss, through `preserve/*` tags, `recovered/agency-20261123-preservation.bundle`, patch/archive exports, and `recovered/pre-consolidation/.zcode/`.
- CI and CD static-check jobs now use Python 3.12. This matches `mypy`'s configured `python_version = "3.12"` and the dev environment floor. It fixes the 3.11 `openai`/`anthropic` import-not-found failures, which had broken every recent pipeline.
- CI/CD test jobs now run in 4 shards (307 test modules, split 77/77/77/76 per shard). No Ubuntu runner approaches the 50-minute communication-loss limit seen on unsharded full-suite runs.
- Ubuntu jobs are pinned to `ubuntu-24.04`. On `ubuntu-latest` (26.04), several jobs passed all 1309 tests and smoke in ~3 min, then hung ~42 min in the runner's post-job orphan-process cleanup before losing communication.

### Included after final decision
- Forge MCP server surface (`feat/forge-mcp` @ `31bac81`, merged in `c442429`): stdlib JSON-RPC MCP tools served over stdio and token-guarded HTTP, `agency forge mcp` CLI, plus reviewer/LLM-gate hardening and its tests. A point-in-time snapshot is retained at `preserve/inflight-mcp-20261124`.

### Preserved but not included
- The release does not include stale planning snapshots, scratchpad scripts, runtime logs, and SQLite artifacts from the WIP stashes. They are retained in the preservation bundle only.

### Verification
- `ruff check src/ tests/`, `ruff format --check src/ tests/`, `mypy src/`: pass.
- `node --test tests/*.test.mjs`: pass.
- Isolated run of `tests/test_llm_model_selection.py`: 6 passed.
- The release verification notes record the full suite and CI/CD workflow status.
