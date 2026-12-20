# Deployment artifacts

Status: repo-side artifacts repaired; not verified on a Docker host or against the Simular box. This document is the contract for `Dockerfile`, `docker-compose.yml`, the GitHub workflows and the box deployment scripts. It does not authorize deployment.

## What runs

The deployable process is the FastAPI/uvicorn application in `src/agency/api/server.py`:

```
uvicorn agency.api.server:app --host 0.0.0.0 --port 8000
```

* `agency.api.server` is an **ASGI app**, not a module runner. `python -m agency.api.server` creates the app and exits; it must be served by uvicorn.
* The only public route is `GET /v1/health`. Every other `/v1/*` business route is closed with HTTP 503 until peer authority exists (`deny_unverified_authority` middleware in `server.py`).
* The health probe is therefore `GET http://127.0.0.1:8000/v1/health` (not `/health`).
* Storage is SQLite via aiosqlite (`AGENCY_EVIDENCE_DB`, `AGENCY_MEMORY_DB`) plus the Lattice SQLite store (`LATTICE_SQLITE_PATH`). **Redis and PostgreSQL are not used by the runtime** and are deliberately absent from the image and compose file.

## Environment variables

| Variable | Used by | Notes |
|---|---|---|
| `AGENCY_LLM_PROVIDER` | `agency.config.settings` | `openai`, `anthropic`, `ollama`, … |
| `AGENCY_LLM_MODEL` | `agency.config.settings` | model id |
| `AGENCY_LLM_API_KEY` | `agency.config.settings` | required unless provider is keyless (`ollama`) |
| `AGENCY_GOOGLE_API_KEY` (or `GOOGLE_API_KEY` / `GEMINI_API_KEY`) | `agency.llm.config` / `agency.config.keys` | Google Gemini provider; accepts `AIza`/`AQ.` prefixed keys. `AGENCY_LLM_API_KEY` also works. |
| `AGENCY_LLM_BASE_URL` | `agency.config.settings` | custom OpenAI-compatible endpoint |
| `AGENCY_LOG_LEVEL` | `agency.config.settings` | default `INFO` |
| `AGENCY_EVIDENCE_DB` | `api/server.py` | SQLite path; default `:memory:` |
| `AGENCY_MEMORY_DB` | `api/server.py` | SQLite path; default `:memory:` |
| `LATTICE_SQLITE_PATH` | `agency.lattice.config` | Lattice SQLite path (overrides `config/lattice.yaml`) |
| `TELEGRAM_BOT_TOKEN` | `src/telegram_bot.py`, `agency.telegram.config` | **not** `AGENCY_TELEGRAM_BOT_TOKEN` |
| `AGENCY_BETA_MODE` | `agency.telegram.config` | keep `0`; beta model/tool paths stay disabled |
| `TELEGRAM_POLL_DB_PATH` | `src/telegram_bot.py` | persistent poll cursor |
| `TELEGRAM_BETA_BUDGET_DB_PATH` | `src/telegram_bot.py` | required in beta mode |

`AGENCY_CONFIG_PATH` is **not** read by the code; `config/lattice.yaml` is resolved relative to the working directory (`Path("config/lattice.yaml")`). Do not set it.

## Docker image

```bash
docker build -t theagency/api:latest .
docker run --rm -p 8000:8000 \
  -e AGENCY_LLM_PROVIDER=openai \
  -e AGENCY_LLM_API_KEY=... \
  -v "$PWD/data:/app/data" \
  theagency/api:latest
```

The image runs as uid/gid 10001, has a read-only root filesystem expectation (persistent state goes on `/app/data`), and its `HEALTHCHECK` hits `/v1/health`.

## Compose

```bash
docker compose up -d                 # API only
docker compose --profile telegram up -d   # API + optional Telegram bot
```

The Telegram bot is a separate process behind the `telegram` profile. It reads `TELEGRAM_BOT_TOKEN`; compose refuses to start it when that variable is unset. It is not started by default and is not an accidental side effect of an API deploy.

## Box scripts

The Simular box keeps its deployment at `/workspace/deploy_agency.sh` and `/workspace/start_pilot.sh`. The box was unreachable in this pass, so the canonical contract is recorded here and the repo-side references live in `scripts/`:

* `scripts/deploy_agency.sh`: refuses a dirty `src/`+`tests/` tree, builds the image from the current commit, starts only the API service, and waits for `/v1/health` before reporting ready. It requires `AGENCY_LLM_API_KEY` unless the provider is `ollama`, and never prints secret values.
* `scripts/start_pilot.sh`: runs `agency.prototype.pilot_launcher` with an explicit `--data-dir` and `--config`; the launcher verifies ACLs/permissions and never reads `.env`. The first run must be without `--check` so `owner.token` can be created.

Before relying on the box, diff its `/workspace/*.sh` against these references and confirm the box uses the same health endpoint and token variable name.

## Exact-revision CI

The gate set is: `ruff check`, `ruff format --check`, strict `mypy src/`, the hermetic `pytest tests/` suite, and `node --test tests/*.test.mjs`.

* `.github/workflows/ci.yml` runs that set on pushes and PRs (Python 3.11/3.12 on Ubuntu/Windows, plus a Node job and the security-test subset).
* `.github/workflows/cd.yml` first runs the same set at a **pinned revision** (the tagged commit, or the SHA supplied to `workflow_dispatch`) on Ubuntu and Windows, and only then builds the wheel/sdist and the container image. The image is labelled with `org.opencontainers.image.revision`.

To certify an arbitrary revision, run `CD` via `workflow_dispatch` with the full SHA in the `revision` input. A tag push certifies the tagged commit automatically.

## Single-host release artifacts

After the gate set passes at the pinned revision, `cd.yml` builds one artifact per target OS: `theagency-<version>-linux.tar.gz` and `theagency-<version>-windows.zip`. `scripts/build_release_artifact.py` creates them from the built wheel:

* `dist/theagency-<version>-py3-none-any.whl`: the installable package.
* `mission-control/`: the packaged console assets extracted from that wheel, proving the artifact ships the built GUI rather than a Node toolchain.
* `start.sh` / `start.cmd`: a thin wrapper that runs the existing `agency.prototype.pilot_launcher` module with the caller's arguments (same contract as `scripts/start_pilot.sh`).
* `README.md`: install, private data directory and owner access route.
* `SHA256SUMS`: covers every other file; the archives are byte-reproducible.

No credentials, runtime databases or provider keys are bundled. These are build artifacts only: `cd.yml` still requires the existing separate release decision before anything is published or tagged. Build one locally from a wheel with:

```bash
python scripts/build_release_artifact.py --wheel dist/theagency-0.3.5-py3-none-any.whl --target linux --out dist/theagency-0.3.5-linux.tar.gz
```

## Forge repository map (ON by default; switch off with `FORGE_REPO_MAP_ENABLED=0`)

An optional, fail-closed repository map can give Blacksmith, workers and reviewers a source-linked view of the Python/TypeScript code around a work order, from a pinned local extractor. It is **ON by default; switch off with `FORGE_REPO_MAP_ENABLED=0`**. An enabled map uses an explicitly supplied absolute extractor, or an absolute `graphify` resolvable on `PATH`; without one, configuration fails closed (no staging, no subprocess and no store access) and Forge runs on its original work orders. The map is advisory: it never changes a gate verdict. Do not treat its output as measured value until the comparative value below has been recorded.

### Enablement configuration

| Variable | Default | Notes |
|---|---|---|
| `FORGE_REPO_MAP_ENABLED` | on (`True`) | Unset/empty or `1`, `true`, `yes`, `on` keeps it on; `0`, `false`, `no`, `off` switch it off. Unknown values fail closed (off). |
| `FORGE_REPO_MAP_EXECUTABLE` | absolute `graphify` from `PATH` if resolvable, else empty | When enabled, an absolute path to an existing extractor is required; an explicit value takes precedence over `PATH`. |
| `FORGE_REPO_MAP_SCHEMA_VERSION` | `1` | Supported graph schema version; positive integer. |
| `FORGE_REPO_MAP_MAX_GRAPH_BYTES` | `8388608` (8 MiB) | Graph byte cap; positive integer. |
| `FORGE_REPO_MAP_TIMEOUT_S` | `30` | Per-extraction wall timeout in seconds; positive integer. |
| `FORGE_REPO_MAP_MAX_WORKERS` | `1` | Worker count; positive integer. One extraction at a time. |

Enabling without an explicit executable falls back to an absolute `graphify` on `PATH`; if neither resolves, or the supplied path is relative or missing, configuration is rejected. Configuration errors are generic and never echo local paths back to callers.

### Pin evidence (qualified artifact)

* `graphifyy` `0.9.123`; wheel SHA-256 `91d8602f7f6a9d17f53cabd928c5ebf37e334071d542466283684584b5b70b9d`.
* Extracted with Python `3.12.15`; graph schema version `1`.
* License: wheel expression `Apache-2.0`, with `LICENSE`, `LICENSE-MIT` and `NOTICE` in the wheel; `Requires-Python` `>=3.11.5,<3.15`. The extractor's Python floor is higher than Agency's main floor, hence the separate extractor environment.
* Gate B passed on this pin (27 qualification assertions across two real extractions).

### Verified extractor command facts

* argv: `graphify extract <snapshot> --code-only --max-workers 1 --out <scratch>`, writing `<scratch>/graphify-out/graph.json`; only `graph.json` is read.
* env: `GRAPHIFY_BACKEND=none`, `GRAPHIFY_VIZ_NODE_LIMIT=0`, `GRAPHIFY_MAX_GRAPH_BYTES=8388608`.
* `--backend none` is **not** accepted by the pinned CLI (choices: `gemini|kimi|claude|openai|deepseek|ollama`): use the env var plus `--code-only`.
* `--exclude` does not exist in the pinned extract help; exclusions come from staged tracked files and `.graphifyignore`.
* `--no-cluster` omits provenance metadata (`graph.schema_version` / `graphify_version`) and is not used; normal extraction with `GRAPHIFY_VIZ_NODE_LIMIT=0` supplies metadata and generates no HTML.

### Scope and limits

* Initial scope is Python and TypeScript, code-only local analysis.
* One extraction at a time; 30-second timeout; 8 MiB graph cap.
* Browser responses are capped at 40 nodes and 96 edges (query <=120 chars, neighborhood depth <=3); work-order context summaries are capped at 800 characters. Static relationships are clues, not verified impact: existing gates keep their authority.
* Mission Control offers an optional interactive graph view. It uses pinned `d3-force@3.0.1` (ISC) for layout only; Agency renders its own SVG. The list/detail view remains the keyboard and screen-reader path, and the graph is available on mobile.

### Retention

Graph snapshots are retained per job with a bounded window: the eight most recent snapshots of each job (`MAX_SNAPSHOTS_PER_JOB` in `src/agency/forge/repository_map_store.py`) stay on disk, and older snapshots are pruned when a new one is published. Any snapshot a current map still points at is always kept (at most one per kind), so the active base and candidate map of the current attempt are never pruned. Each retained graph is capped by `FORGE_REPO_MAP_MAX_GRAPH_BYTES`, and pruning happens on publication only - there is no separate retention timer or manual purge command. Evidence references to a pruned snapshot remain valid as identifiers but no longer resolve to graph bytes.

### Egress and isolation

The extractor runs on a staged, approved tracked-file snapshot with credentials stripped and non-loopback sockets blocked. On the qualification host, operator-created Windows Firewall deny-egress rules were **ineffective** (an outbound probe still succeeded); the verifiable denial came from a `sitecustomize.py` socket guard in the disposable extractor venv (connects to `1.1.1.1:443` and `8.8.8.8:53` raise `OSError`; loopback stays available for multiprocessing). **Never run the extractor without a verified egress control.**

### Rollback

Set `FORGE_REPO_MAP_ENABLED=0` (or `false`, `no`, `off`) to switch the map off; an unknown value also fails closed. Forge continues with its original work orders and reports `unavailable` / `disabled` reasons where a map would appear. Existing evidence references remain valid; no stored evidence is rewritten.

### Value qualification — not yet measured

Comparative value has **not** been measured. Before enabling on a real repository, run several identical work orders with and without map context and record files found, source lookups needed, index/query time, footprint and omissions. A graph can miss runtime wiring and language-specific behavior; verify with source inspection and real tests.

## Verified in this pass

* `bash -n` passes on both scripts.
* YAML parses for both workflows and the compose file.
* The Node UI tests pass locally (`node --test tests/*.test.mjs`, 79 tests).
* The health endpoint, module runner and env-var names above were read from the source.
* The lockfile was refreshed for this branch (`uv lock`): `theagency` 0.2.1 with `textual>=0.86.0` and the `forge` script, and the unused `pytest-textual-snapshot` dev dependency dropped. `uv lock --check` and `uv export --frozen --extra dev` both exit 0.

## Not verified in this pass

* `docker build` / `docker compose up`: Docker is not installed on this host.
* The Simular box scripts and any live container start.
* The GitHub workflows themselves (no runner available here); action versions were chosen from the versions already used in this repository.

### Native owner launcher and probes

The platform build also provides `theagency-owner` on Linux and
`theagency-owner.exe` on Windows. Both take the same `--config` and `--data-dir`
arguments as the Python launcher.

The loopback `/healthz` endpoint reports HTTP liveness. `/readyz` returns 503
until Mission Control, the required stores, and provider configuration are
available. The launcher keeps owner planning items and calendar events in
`planning-calendar.db` inside the private data directory. A separate live task
verifies provider connectivity.

## Pilot state backup & restore

`scripts/backup_pilot_state.py` (standard library only; no services are
launched) takes consistent SQLite backups of the pilot data directory and
restores them into an isolated directory with verification. This covers the
SQLite state only: `owner.token`, the owner config file, workspace/coding
fixture files and the sibling `memory/markdown` root are **not** copied —
protect and transport those separately, and never put provider keys in a
backup. Stop the pilot process before backup or restore.

### Inventory

Derived from `agency.prototype.pilot_launcher` (`_REQUIRED_STORE_FILES` and
the remaining `.db` names in `_RUNTIME_NAMES`); all paths are inside the
launcher `--data-dir`:

| DB | Purpose | Required at backup |
|---|---|---|
| `pilot.db` | Owner pilot store (`OwnerPilotStore`) and Butler threads/messages (`ThreadStore` opens the same file) | yes |
| `quota.db` | Beta budget/quota store (`BetaBudgetStore`) | yes |
| `audit.db` | Beta audit log (`BetaAuditLog`) | yes |
| `planning-calendar.db` | Owner planning/calendar data (`OwnerDataStore`) | yes |
| `spend.db` | Spending ledger; only opened when spending is configured | no |
| `memory.db` | Memory-tools store; only used when memory tools are enabled | no |
| `forge_jobs.db` | Forge job database passed to the app | no |
| `butler_gateway.db` | Butler gateway store, sibling of `forge_jobs.db` | no |
| `workspaces.db` | Workspace inventory, sibling of `forge_jobs.db` | no |
| `channel_bindings.db` | Channel bindings, sibling of `forge_jobs.db` | no |
| `factory.db` | Agent factory inventory (degrades if unavailable) | no |
| `prompts.db` | Prompt registry (degrades if unavailable) | no |
| `workflows.db` | Workflow registry (degrades if unavailable) | no |

Decision: a missing **required** database fails the backup before anything
is written. A missing **optional** database is not an error; it is recorded
in the manifest as `absent` and is not created by restore.

### Backup

```powershell
# PowerShell example (stop the pilot first); --out is the backup dir itself
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
python scripts/backup_pilot_state.py --data-dir <data-dir> --out "C:\backups\pilot-$stamp"
```

```bash
python scripts/backup_pilot_state.py --data-dir <data-dir> --out /backups/pilot-<stamp>
```

* Each database is copied with the SQLite online backup API
  (`Connection.backup`) from a read-only connection, so committed WAL
  content is captured without copying `-wal`/`-shm` sidecars.
* `manifest.json` in the backup dir records, per inventoried DB: name,
  required flag, `backed_up`/`absent`, size, SHA-256, per-table row counts,
  integrity-check result and UTC creation time. Row values and secrets are
  never printed or written to the manifest — hashes only.
* The backup dir must not exist non-empty unless `--force` is given, and
  must never be inside the data dir (or vice versa). Backup output is never
  written into the source dir. A failed backup writes no manifest, so a
  backup without `manifest.json` must never be trusted.

### Restore rehearsal

```bash
python scripts/backup_pilot_state.py --restore <backup-dir> --target <empty-isolated-dir>
```

1. Stop the pilot. Pick a new, empty isolated target dir; restore refuses a
   non-empty target unconditionally.
2. Restore verifies, before copying, that every `backed_up` file's SHA-256
   matches the manifest, then after copying verifies SHA-256,
   `PRAGMA integrity_check` and per-table row counts against the manifest.
   Any mismatch fails the restore.
3. Inspect the restored dir before any cutover: reopen the real stores
   against it (for example `ThreadStore` on the restored `pilot.db`) and
   confirm thread/message and other counts match the manifest. Treat the
   rehearsal dir as throwaway; do not point the live launcher at it as part
   of the rehearsal.
4. File-level restore does not reconcile workflow/owner recovery state.
   After a real cutover, follow `docs/SPEC_LOCAL_RECOVERY_V1.md` and the
   offline owner-recovery procedure with the server stopped.
5. Rollback = restore the previous **verified** backup into an isolated dir,
   verify it the same way, swap it in while the pilot is stopped, and only
   then restart. Rehearse rollback with a compatible snapshot before any
   migration.

### Operations notes

* **Limits/budget visibility:** check `GET /api/pilot/capabilities`
  (`subsystems.provider_usage` reports `owner_spending_read`) and
  `GET /api/pilot/spending` on the running pilot instead of reading the
  databases directly.
* **Pause:** there is no in-app pause control; pausing intake means stopping
  the pilot process. For a clean supervised pause use
  `scripts/start_stack.ps1 -Stop` (see the monitoring section below).
* **Logs:** the launcher writes to its stdout/stderr. Redirect them wherever
  the operator/supervisor chooses and rotate there; `pilot*.log` files under
  a session temp directory are not a documented production log path and
  must not be relied on as one. The supervised runner rotates per-service
  logs by size and UTC date.
* **Alerting:** backup age, stuck jobs and service reachability are checked
  by `scripts/ops_status.py` (see the monitoring section below); provider
  failures surface through those checks and the service logs. The manifest
  `created_at` remains the record an operator can check manually.

## Monitoring, supervised startup and recovery (private pilot)

Operator surface for production-readiness §3: a read-only health snapshot
with alerts, supervised startup with a pause control, and a recovery
checklist. Both tools are standard-library only and use loopback addresses.

### Health snapshot: `scripts/ops_status.py`

Read-only: SQLite files are opened with `mode=ro` and HTTP probes are GETs.
The script adds the checkout's `src` to `sys.path` itself:

```powershell
# Human table (default) with the pilot data dir and backup root
python scripts/ops_status.py --data-dir <data-dir> --backup-dir <backup-root>

# Machine-readable JSON for a scheduler or dashboard
python scripts/ops_status.py --data-dir <data-dir> --backup-dir <backup-root> --json

# Also POST the summary to an alert webhook when not healthy
python scripts/ops_status.py --data-dir <data-dir> --backup-dir <backup-root> --alert-webhook https://alerts.example/hook
```

Exit codes: `0` healthy, `1` warning, `2` critical.

| Check | Source | Semantics |
|---|---|---|
| `service.api` | `http://127.0.0.1:8000/v1/health` (`--api-url`) | critical unless HTTP 200 |
| `service.butler` | `http://127.0.0.1:8001/v1/health` (`--butler-url`) | critical unless HTTP 200 |
| `service.pilot` | `http://127.0.0.1:47110/healthz` (`--pilot-url`) | critical unless HTTP 200 |
| `quota` | `<data-dir>/quota.db` (`requests`, `model_attempts`) | trailing 1h/24h counts; warning at 80 % of a cap, critical at 100 % |
| `stuck` | `<data-dir>/pilot.db` (`pilot_requests`) | critical when an ADMITTED/RUNNING row is older than `--stuck-minutes` (default 15) |
| `threads` | `<data-dir>/pilot.db` | informational thread/message/workspace counts |
| `settlement` | `<data-dir>/pilot.db` (`pilot_requests`), `<data-dir>/butler_gateway.db` (`gateway_requests`) | read-only operator summary: outstanding work, uncertain outcomes, blocked items and the 5 most recent settlements per store. A missing/unreadable store is reported unavailable with its reason and contributes no zero counts. Critical when `pilot.db` is unavailable, warning when uncertain or blocked items exist, otherwise ok. |
| `disk` | data dir drive (or cwd) | critical below `--min-free-gb` (default 1 GiB), warning below 2× |
| `backup` | newest `manifest.json` under `--backup-dir` | warning past `--max-backup-age-hours` (default 24), critical at 2× or when no manifest exists |
| `log` | `--log-file` (optional) | warning past `--max-log-age-minutes` (default 60), critical at 2× |

Unset inputs (`--data-dir`, `--backup-dir`, `--log-file`) skip their checks
(`skipped`), never fail them.

Quota caps default to the documented `PilotLimits`/`BudgetLimits` values
(5 requests/hour, 20/day, 40 model calls/hour, 160/day). When
`--token-file` (or `AGENCY_OWNER_TOKEN_FILE`) points at the pilot
`owner.token`, the live caps come from `GET /api/pilot/capabilities` with a
bearer header instead; if that is unreachable the defaults are used and an
`auth.token` warning is reported. The token is never printed, stored in the
snapshot, or included in alerts.

The webhook payload is the secret-free summary: `status`, `exit_code`,
`generated_at`, and `checks` entries reduced to `name`, `status` and
`detail` for the warning/critical checks only.

#### Scheduled runs (Windows Task Scheduler)

Not registered by this repo; adapt the paths and register deliberately:

```powershell
$repo = 'C:\path\to\the-agency'
$python = Join-Path $repo '.venv\Scripts\python.exe'
$inner = "`$env:PYTHONPATH='$repo\src'; & '$python' '$repo\scripts\ops_status.py'" +
    " --data-dir C:\pilot-data --backup-dir D:\backups\pilot" +
    " --alert-webhook https://alerts.example/hook"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -Command `"$inner`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration ([TimeSpan]::MaxValue)
Register-ScheduledTask -TaskName 'AgencyPilotOpsStatus' -Action $action -Trigger $trigger -WhatIf
```

Drop `-WhatIf` to register; run the task under the same low-privilege
identity as the stack.

### Supervised startup and pause control: `scripts/start_stack.ps1`

Starts the three loopback services (API :8000, Butler :8001, Pilot :47110)
under `python -m agency.ops.supervisor`:

```powershell
# Start in the foreground (Ctrl+C also stops the stack)
.\scripts\start_stack.ps1 -DataDir <data-dir> -ConfigPath <data-dir>\owner.json

# Pause / clean shutdown from another terminal
.\scripts\start_stack.ps1 -Stop
```

* Refuses any `-BindHost` that is not loopback (`127.0.0.1`, `::1`,
  `localhost`).
* A service that exits unexpectedly is restarted with exponential backoff
  (1 s doubling to 30 s) up to `-MaxRestarts` (default 5). After that it is
  marked failed while the other services keep running, and the supervisor
  exits `1`; a clean pause exits `0`.
* Each service's merged stdout/stderr goes to `<LogDir>\<service>.log`,
  rotated by size (`-MaxLogMB`, default 10) and UTC date, keeping
  `-MaxLogFiles` (default 7) rotated files.
* `-Stop` writes the stop marker and waits (`-StopWaitSeconds`, default 30)
  while the supervisor terminates children gracefully (10 s grace, then
  kill). If the supervisor itself is hung, close the window or kill it.
* Defaults: `LogDir` = `%LOCALAPPDATA%\TheAgency\logs\stack`, `StateDir` =
  `<LogDir>\state`. The restart/rotation/pause logic lives in
  `src/agency/ops/supervisor.py` and is unit-tested; the PS1 wrapper only
  validates, writes the JSON service spec and forwards.
* The supervisor does not health-check services; verify a started stack
  with `scripts/ops_status.py`.

### Recovery checklist

Ordered steps after an alert, a crash or a failed restart. Stop the stack
first (`.\scripts\start_stack.ps1 -Stop`) unless it is already down.

1. **Capture evidence before changing anything:** run
   `python scripts/ops_status.py --data-dir <data-dir> --backup-dir <backup-root> --json`,
   save the output, keep the stack logs (`<LogDir>`), and note the last
   known good revision.
2. **Diagnose from the snapshot:** `service.*` critical → read that
   service log for the bind/port/provider error; `stuck` critical → inspect
   `pilot_requests` state and the logs before touching rows; `quota`
   critical → confirm real use versus stuck RUNNING rows, and never delete
   quota rows to "fix" it; `settlement` critical/warning → read the named
   store's outstanding/uncertain/blocked rows and reconcile them through the
   supported lifecycle, never by editing rows; `disk` critical → free space
   before retrying; `backup` critical → take a fresh backup now (step 3).
3. **Take a consistent backup of current state** (stack stopped):
   `python scripts/backup_pilot_state.py --data-dir <data-dir> --out <new-backup-dir>`.
   A backup without `manifest.json` is not a backup.
4. **Verify the last known good backup** by rehearsing a restore into an
   empty isolated dir:
   `python scripts/backup_pilot_state.py --restore <verified-backup> --target <isolated-dir>`.
   Reopen the restored stores and compare thread/message counts with the
   manifest before any cutover.
5. **Roll back only after the rehearsal passes:** swap the verified backup
   in while the stack is stopped, then follow
   [SPEC_LOCAL_RECOVERY_V1](SPEC_LOCAL_RECOVERY_V1.md) for workflow/owner
   recovery state (file-level restore does not reconcile it) and the
   offline owner-recovery procedure.
6. **Restart supervised and re-verify:**
   `.\scripts\start_stack.ps1 -DataDir <data-dir> -ConfigPath <data-dir>\owner.json`,
   then `python scripts/ops_status.py ...` until it exits `0`.
7. **Record what happened** (alert, evidence, backup used, outcome) and
   update this checklist if a step was wrong or missing.
