# <img src="gui/public/agency.svg" width="44" height="44" align="absmiddle" alt=""> The Agency | Self-hosted AI agents

[Quick start](#quick-start) | [Releases](https://github.com/athena254/The-Agency/releases) | [Changelog](CHANGELOG.md) | [Open gaps](gaps.md)

The Agency is an open-source platform for running a team of AI agents on
your own machine. Give Butler a brief and set a budget. Follow the work in
Mission Control, open a website preview or review a code patch, and decide
when to ship.

## From a brief to a working website

In a [December 31 live run](gaps.md#website-live-2026-12-31), one request
to Butler came back with a reviewed five-page website. The owner could
open each page in Studio and follow the links between pages before
publishing anything.

For code changes, Forge works in an isolated checkout and gives you a patch
with the results of its tests and review. In a separate website build,
Forge finished on the first attempt in under three minutes. We applied
the patch to a fresh checkout and all five acceptance tests passed.
Connecting the two workflows through Butler is still in progress.

## Working with the team

- **Pick up where you left off.** Butler saves conversations and tasks.
  [Agent memory](#agent-memory) keeps private context scoped to its owner.
- **Check the work.** Open Mission Control in a browser to inspect tasks
  and evidence. For a code change, [run the preview](#forge-runtime-checks-and-previews)
  and compare the result with the brief.
- **Decide what agents can do.** Set [tool permissions](#agent-tool-permissions)
  for each role. Forge needs human approval to merge or release changes.

## Is The Agency a good fit for my project?

### Can I use local models with Ollama?

Yes. Connect [Ollama](https://ollama.com/) or an OpenAI-compatible endpoint.
The application runs on your machine. If you choose a hosted model, requests
go to that provider. [Local memory search](#agent-memory) works without an
embedding service.

### What can I check before merging an AI-generated code change?

Forge records its inspections, static security scan, isolated test results
and review in SQLite. You can inspect the patch and see which checks ran.
For supported projects, [runtime checks](#forge-runtime-checks-and-previews)
also open a page in Chromium or start a FastAPI app on loopback.

### How many agents are available?

The January 1, 2027 pilot inventory listed 303 entries across 20 domains.
A catalog entry describes a role. To run a task, an agent still needs an
approved prompt or blueprint, permissions and a working model. Check
[Workboard readiness](gaps.md#active-work) before planning a workload.

## Quick start

Python 3.11 or newer.

```bash
git clone https://github.com/athena254/The-Agency.git
cd The-Agency
pip install -e ".[dev,preview]"
cp -n .env.example .env
agency --help
```

In PowerShell, replace the `cp` line with `if (!(Test-Path .env)) { Copy-Item .env.example .env }`
to preserve any existing configuration.

The LLM backend can be a local Ollama or any OpenAI-compatible endpoint. Set
`AGENCY_LLM_PROVIDER`, `AGENCY_LLM_MODEL` and the matching key in `.env`. Keep
keys in `.env` only. Do not put them in code, logs, or commits.

```bash
agency start                              # API server on http://127.0.0.1:8000
agency tui                                # terminal UI
forge                                     # Forge spec intake
python -m agency.prototype.pilot_launcher # single-owner pilot + console
```

`agency agent list` and `agency task list` need the server running. The pilot
launcher binds loopback only and creates its own owner token. Container
artifacts and box deployment are covered in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

Tests and gates (the same commands CI runs):

```bash
python -m pytest tests/ -q
ruff check src/ tests/
ruff format --check src/ tests/
python -m mypy src/
node --test tests/*.test.mjs
```

## Running a private pilot

The single-owner pilot stores threads, tasks and receipts locally. It limits
attempts and includes three read-only tools (`calculator`, `utc_time` and
`web_search`). Choose the lightweight pilot workspace or Mission Control.
The repository includes the built React console, so you can try it without
installing Node. The terminal interfaces are `agency tui` and `forge`.

The Agency also includes versioned registries for agents, skills and
workflows, plus a bounded autonomous loop. [The mission](MISSION.md)
explains how the team should handle work across different domains.

### Deployment status

This is a pre-production pilot. Daily use and shared deployments still
need [qualification](gaps.md). The isolation and security controls have
not had an independent audit. Beta model and tool ingress stays disabled.
Legacy HTTP business routes return 503 until peer execution is authorized.
See [current implementation and test evidence](docs/CURRENT_STATE.md).

Each installation runs on one machine only, including production. The
[approved design](docs/SPEC_SINGLE_HOST_LATTICE_MILESTONE.md) divides
authority among four local validators on loopback. Many agents can share
those validators. If the machine stops, the whole installation stops.
See the [owner decisions](docs/OWNER_DECISIONS_D01_D05.md) for the rules
and the [migration plan](docs/plans/2026-12-29-lattice-decentralization.md)
for what remains before live work follows them.

## Forge runtime checks and previews

Install browser support in the same environment that runs Forge.

~~~sh
python -m pip install -e ".[preview]"
python -m playwright install chromium --only-shell
~~~

The Forge TUI and MCP `forge_build` check supported apps after the pipeline passes.
The build result reports `runtime_gate`, `runtime_kind`, `runtime_issue`, and
`preview_path`. A `SKIP` means Forge did not run a startup check.

- A changed `index.html` or a JS/CSS change beside a root `index.html` triggers
  a Chromium check. Forge serves local assets from a temporary copy, blocks
  external requests, checks for content and script errors, and saves a PNG
  beside the candidate patch. Missing browser support blocks delivery.
- For a changed root `app.py`, `main.py` or `server.py` containing `FastAPI`,
  Forge launches `app` with Uvicorn on loopback and checks `/openapi.json`.
  The static page takes precedence when both entry points change.
- With tests enabled, actionable test, review or runtime failures can trigger
  a fresh build with feedback. The total budget is three attempts. Security
  failures and missing browser support do not trigger code repair.

Use trusted projects or a disposable host. Temporary copies and separate
processes protect the checkout but do not sandbox application code. Startup
checks complement functional tests. A preview is a screenshot, and the
candidate patch still requires owner approval.

## Maintaining The Agency with Forge

Run these from the project root using the development environment.

~~~powershell
python -m agency.forge.agency_maintenance check
python -m agency.forge.agency_maintenance check --area butler
python -m agency.forge.agency_maintenance build
~~~

The installed command is `agency-maintain`. The default check starts the
orchestrator with temporary state and exercises specialist dispatch in a copied
checkout. Select `butler`, `gateway`, `agents` or `forge` to add focused tests.
The build command uses uv to produce a local wheel in `recovered/wheels`.
It does not publish or replace a running installation.

For repairs, use a clean checkout and provide the exact files that should change.
For example, a Butler knowledge fix could use the following command.

~~~powershell
python -m agency.forge.agency_maintenance repair --area butler --task "Fix the reported knowledge selection defect and add a regression test" --expect-file src/agency/butler/knowledge.py --expect-file tests/test_butler_knowledge.py
~~~

Repair uses the existing build pipeline with the selected tests, tests associated
with affected components and changed test modules. Review the resulting patch
and run the full project checks before release.

Direct and staged Forge builds can switch from OpenCode to the installed Codex
CLI on a quota error or timeout before any files change. The alternate worker
receives the assignment and its own worktree. The default is `codex-cli` when
available. Set the process variable `AGENCY_FORGE_WORKER_FALLBACKS` to an ordered
comma-separated list of OpenCode model IDs and/or `codex-cli`. An empty value
disables switching. Up to two alternatives share the three build attempts with
repairs. The staged planner has its own three attempts. Check `worker_model`
and `failover_reasons` on the build result.

## Agent memory

AMS runs inside The Agency. From the project root, use these commands with
the virtual environment active. Local search requires a runtime agent ID.

```powershell
agency memory status
agency memory search "meeting" --local --agent-id "<runtime-id>" --limit 5
```

The API borrows its orchestrator's store. Butler and the CLI resolve the
same database using AGENCY_MEMORY_DB, then AGENCY_MEMORY_DB_PATH, then
`data/memory.db`. An explicit constructor path takes precedence.
Agent tools bind reads and writes to the executing identity. Butler chat
and thread history use separate scopes. SQLite holds the authoritative
records. File-backed agent writes also process pending Markdown copies
under `memory_markdown` beside the database. Treat that directory and
backups as private. Full-text retrieval works without an embedding model.

Use `agency.memory.MemoryStore` or `build_memory_backend` for AMS.
The older `item_store` module remains for compatibility with historical
databases. Its rows are not assigned to current runtime identities.

## Shared capability management

Use [the capability guide](docs/CAPABILITY_MANAGER.md) to search, create,
revise and evaluate agent blueprints, leased subagents, skills, workflows
and Forge tools from one local command group.

## Agent tool permissions

Edit [config/tool_permissions.toml](config/tool_permissions.toml) on the host.
The orchestrator reads it when an agent starts a task and before every tool
call. A new grant takes effect on the next task. A revoke also blocks later
calls in a running task. Calls already underway can finish. An invalid or
missing policy file blocks tool calls until the file is restored.

Every registered, non-revoked agent using the orchestrator tool loop gets
`read_file`, `write_file`, `edit_file` and `shell`. These four are fixed. For other
tools the defaults and active blueprint requirements apply, plus global
and per-agent grants. Any matching revoke takes precedence. A grant only
works if the service registers the tool. Treat `sandbox_exec` separately.
The process backend can access host files outside the workspace.

For example, to revoke web fetching for one agent, append this section
using its runtime ID. Remove the name from the revoke list to restore it.

```toml
[agents."replace-with-runtime-id"]
grant = []
revoke = ["web_fetch"]
```

Workspace files persist under `workspace/agents/<SHA-256 of runtime ID>/`.
Use relative paths and UTF-8 text up to 1024 KiB per file by default (configurable
via `AGENCY_WORKSPACE_LIMIT_BYTES`, `workspace_file_limit_bytes`, or
`read_file` line ranges) with a 32 MiB per-agent workspace quota (configurable
via `AGENCY_WORKSPACE_QUOTA_BYTES` or `workspace_quota_bytes`). The restricted
shell handles one pure-Python command per call (`pwd`, `ls`, `find`, `stat`,
`cat`, `head`, `tail`, `wc`, `grep [-i]`, `mkdir`, `touch`, `cp`, `mv`, `rm [-r]`,
`rmdir`, `echo`, `echo text > file`, and `echo text >> file`). It cannot run
host programs. Use a trusted workspace parent directory. The pilot, beta
channels, fast direct replies and dedicated Forge builds keep their own
execution limits.

## Repository layout

```text
src/agency/   the package: butler, orchestrator, kernel, lattice, forge, memory, ...
tests/        Python and Node test suites
docs/         specs, status and guides; docs/README.md is the index
gui/          Mission Control console source (React + Vite)
scripts/      smoke tests, deployment helpers, bot launchers
config/       lattice configuration
ops/          owner trial bridges
```

## Where to read next

- [Current state](docs/CURRENT_STATE.md): what exists and what was verified.
- [Target design](docs/SOURCE_CONSOLIDATED_BRIEF.md) and the
  [code-backed gap matrix](docs/SPEC_AGENCY_CORE_RECONCILIATION.md): where the
  system is going and what is missing.
- [Architecture](docs/ARCHITECTURE.md), [deployment](docs/DEPLOYMENT.md),
  [roadmap](docs/ROADMAP.md), [known issues](docs/KNOWN_ISSUES.md).
- [docs/archive/](docs/archive/README.md): historical handoffs, research and
  verification records retained for provenance.

## Boundaries

ATHENA is a separate peer platform. It is not an Agency component, and no
Agency core capability depends on it. The
[Athena-global-skills](https://github.com/athena254/Athena-global-skills) repo
is a source of patterns. The Agency does not depend on it, and nothing is
auto-imported from it. Other projects are used over HTTP. They are never
vendored. Forge's reviewer is Agency-native. The spec set lives in
`docs/SPEC_*.md`. Forge treats those paths as protected. Changing them requires
explicit human approval.

## License

MIT
