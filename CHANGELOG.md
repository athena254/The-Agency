# Changelog

## 0.3.8 — 2026-12-26

Release cut from consolidated `main` (worktree consolidation recorded in
`docs/plans/2026-12-24-worktree-consolidation.md`; next-release plan in
`docs/plans/2026-12-24-next-release-plan.md`). Full CI green on the release
revision (23/23 jobs: Ruff, strict mypy, security scan, Node UI tests,
Python shards 1–4 on 3.11/3.12 × Windows/Ubuntu, Mission Control browser
suite on desktop and mobile).

- Consolidation: batch4, board/task2, forge qualification/improvement/audit
  and kiss-yagni branches merged with post-merge reconciliation (strict mypy
  cleared across the consolidated tree); `honcho-ai` pinned at 2.11.0 with
  `uv.lock` synced; Python 3.13 slim base qualified without Docker.
- CI correctness: piped CLI output stays plain under `FORCE_COLOR`/
  `GITHUB_ACTIONS` (Typer snapshots `FORCE_TERMINAL` at import); CI and CD
  shard-1 legs install Playwright so the C06 browser journey runs instead of
  failing on a missing checkout; discussion-board transient-lock retry test
  aligned with the bounded retry window.
- Mission Control: mobile Threads conversation fits above the Butler pill
  (transcript floor, single-row composer controls, compact destination
  caption, page caption hidden while a thread is open on mobile); control
  inventory now covers the Board surface (nav entry, Discussions links,
  board controls and `GET /api/pilot/board/topics`).
- Memory search: lexical tokenization no longer prefix-matches digit chunks
  of alphanumeric runs (an ID-like query token could match an unrelated
  record containing the same digit chunk); exact-ID search unchanged.
- Known remaining (owner-gated, unchanged by this release): cross-owner
  memory isolation and provider credential rotation (P0s in `gaps.md`),
  live identity qualification (0/300 verified executable), Forge X03 and
  board 06–08 live pieces, plus the 0.3.7 owner-gated list (peer PKI and
  21e enablement, FM-2 baseline population, FGA-6 rollout, R-6 enforcement,
  A3 rung, B-6 adapters).

## 0.3.7 — 2026-12-15

Release cut from `main` after the finishing lanes for every remaining
`gaps.md` cluster (master plan Waves 0–6 implemented to the extent not
owner-gated; see "Known remaining" in 0.3.6 plus below).

- Forge/Autonomy: FA-5 production wiring (`make_blacksmith_ops`, per-job
  identity, per-rung promotion ledger with A2 helpers; gate unconditional for
  apprentice standard/code after wiring); FGA-5A child-env scrubbing (repo
  `.env` never mutates the parent process, release credentials denylisted);
  SG-2 raw-decode scaffold extractor, SG-3/SG-5 bounded empty-strike retry
  with structured `strike_count`, FM-1 gate-join settling visibility;
  durable scheduler (unique occurrences, CAS claims, typed targets only);
  FA-6 linear splitter with dependency-gated dispatch; §20 bounded parallel
  dispatch behind `autonomy_max_parallel` (default 1) with umbrella parent
  as container. FGA-4 GateReceipts, FGA-2 effect intents, FGA-6 rollout and
  R-6 approval grants remain design/shadow-stage (below).
- Kernel/factory: claimed-RUNNING lease fence at store, manager and PATCH;
  H-2 governor wiring (approve+recover+classify, governed Butler seeding)
  and classify metadata preservation; C-3 capability-index TTL rebuild.
- Capability: C-1 governed bundles (lifecycle, rollback revalidation);
  C-2 workflow registry wiring with pinned dispatch + startup reconcile;
  `agent_team` remains explicitly reserved-unimplemented.
- Security: FM-2 baseline custody guard schema v3 (outside-root only,
  criticals never baselinable) — populating the baseline remains an owner
  adjudication step; §18b fencing intent log with startup reconciliation
  (orphans UNCERTAIN, never auto-replayed); Butler single LLM resolver +
  startup self-check (`BUTLER_LLM_STARTUP_CHECK=fail|warn|off`, default
  warn); 21e Stage-0 shadow verification (still 503, never bearer-opened);
  R-6 approval-grant store in shadow-logging mode (default off).
- Butler/HTTP: single turn deadline budget with failure receipts carrying
  task id + sanitized provider class/status (LE-8/LE-11); structured
  provider status threaded executor→orchestrator→Butler (LE-11b); deterministic
  thread commands + thread/request receipts on HTTP (LE-9/LE-7); canonical
  domain routing with name-score margin and fast-path audit reasons
  (LE-10/LE-2); bearer-scoped redacted `GET /v1/agents` roster (LE-12);
  machine-intake pilot-middleware exemption; narrow `/v1/governance` proxy.
- Identity: durable SQLite workspace/channel stores, principal-scoped thread
  active pointer with legacy compat, Butler gateway wiring + HTTP
  `admit_turn` admission + persistent forge drafts (bearer-verified
  self-binding; gateway activates only when forge_db is configured).
- Frontend revamp: Mission Control matched to backend — approval/delivery
  envelopes, inventories page, forge submit authorization fields, run-detail
  panel, shared modal/tabs/field primitives, route focus + titles, token
  discipline (40px controls, type tokens), human sign-in + members/resources,
  channel threads + relay composer, AA contrast tokens, zero arbitrary text
  sizes; static bundle rebuilt from merged sources.
- Known remaining (owner-gated, unchanged by this release): peer PKI and
  21e Stage 1/2 enablement (quorum ratification D1), FM-2 baseline population
  (D3), FGA-6 live rollout exercise + staging target (D8), R-6 enforcement
  flip (D8), A3 rung (D8), B-6 multi-channel adapters beyond Telegram (D5).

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
