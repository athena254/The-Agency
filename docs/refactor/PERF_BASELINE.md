# PERF_BASELINE.md (Phase 4)

Performance baseline for the KISS/YAGNI refactor. Analysis and harness only:
no production code was changed, nothing was deleted and nothing was committed.

- Branch: `refactor/kiss-yagni`, head `a7c6b8c`
- Worktree: `C:/Users/PC/The-Agency-worktrees/kiss-yagni`
- Harness: `scripts/bench.py` (stdlib only), wired into `scripts/verify.sh --bench`
- Captured: 2026-12-21

## Environment

| Item | Value |
|---|---|
| Host | `DESKTOP-083Q3R6` - Windows 10 Pro 10.0.19045, shared desktop host |
| CPU / RAM | Intel Core i5-3437U @ 1.90 GHz (2 cores / 4 threads), 7.9 GB |
| Interpreter | Python 3.12.15 (CPython, MSC v.1944) - canonical checkout venv `C:/Users/PC/The-Agency/.venv/Scripts/python.exe`, used read-only |
| Node / npm | Node v26.13.0, npm 11.20.0 |
| Source resolution | `PYTHONPATH=src` from this worktree; the harness refuses to run unless `agency` resolves under the worktree |

**Load caveat.** This is a slow shared host (the full pytest suite takes 52-101 minutes).
Absolute numbers are load-sensitive; the same target can move by tens of percent between
runs. Every number below is a median/p95 over repeated trials with warmups, but it is only
a baseline for *relative* comparison on this host under similar load.

That caveat is not hypothetical: a repeat run of the same set minutes later gave
`dispatch` 267.97 ms and `sqlite` 115.19 ms (within ~2% of the table below), but
`cli-startup` import 2,652.17 ms and `memory-retrieval` 43.11 ms (15-70% higher).
The dispatch/SQLite medians are tight; the CLI and memory medians are not.

## Methodology

- 2 warmup runs per metric, then 7 measured trials (`--warmups 2 --trials 7`), except
  `gui-build` (one run - it is seconds-scale).
- Reported per metric: **median** (`statistics.median`), **p95** (linear-interpolated,
  numpy-style), **min**, **max**, all in milliseconds.
- With 7 samples the p95 sits between the 6th and 7th value: treat it as an
  upper-tail indicator (close to max), not a stable tail estimate.
- Hermetic: temp SQLite databases, `:memory:` stores, echo LLM, stubbed orchestrator,
  no network, no live model. The developer `.env` is disabled (`PYTHON_DOTENV_DISABLED=1`)
  and every Agency database path points into a throwaway temp directory.
- Sub-millisecond targets (`tool-execution`, `serialization`) are above the
  `perf_counter` resolution but below scheduling noise; their medians are indicative
  only.

Reproduce:

```bash
export AGENCY_PYTHON='C:/Users/PC/The-Agency/.venv/Scripts/python.exe'
./scripts/verify.sh --bench                    # all quick targets
./scripts/verify.sh --bench --only sqlite      # one target
./scripts/verify.sh --bench --json out.json    # machine-readable results
./scripts/verify.sh --bench --list             # target list
```

## Measured results (2026-12-21, head `a7c6b8c`)

| Target | Metric | n | Median (ms) | p95 (ms) | Min (ms) | Max (ms) |
|---|---|---:|---:|---:|---:|---:|
| cli-startup | import + typer assembly | 7 | 2,313.34 | 2,620.77 | 2,084.96 | 2,625.11 |
| cli-startup | `agency --help` end-to-end | 7 | 2,955.06 | 3,551.22 | 2,795.46 | 3,625.87 |
| butler-message | handle_message_turn | 7 | 3.88 | 4.64 | 3.86 | 4.84 |
| dispatch | submit + wait (trivial task) | 7 | 263.99 | 277.80 | 256.59 | 278.16 |
| tool-execution | ToolDriver.run (1 tool turn) | 7 | 0.18 | 0.19 | 0.17 | 0.19 |
| memory-retrieval | store 20 + search | 7 | 25.72 | 29.28 | 23.50 | 30.43 |
| sqlite | open + admit + event + read | 7 | 116.69 | 119.19 | 113.14 | 119.66 |
| serialization | ForgeJobRequest dump + validate | 7 | 0.04 | 0.04 | 0.03 | 0.04 |
| gui-build | `npm --prefix gui run build` | 1 | 9,656.79 | - | - | - |

`gui-build` was also 20,243.85 ms in an earlier run in the same session (cold
`tsc`/Vite caches): 9.7-20.2 s is the honest range, not a stable number.

## What each target measures - and does not measure

| Target | Measures | Does NOT measure |
|---|---|---|
| cli-startup `import` | In-process `import agency.cli.main` + `typer.main.get_command(app)` (the child process reports its own `perf_counter`; interpreter startup excluded) | Interpreter start, installed console-script wrappers, the frozen/PyInstaller app, command execution |
| cli-startup `help-e2e` | Wall time of `python -c "from agency.cli.main import main; main()" --help` including interpreter startup | A real terminal, TUI launch, any command beyond `--help` |
| butler-message | One `handle_message_turn` (validate -> route -> submit -> wait -> compose) with a stub orchestrator and patched audit/persistence/recall | Real dispatch inside the Butler, memory retrieval, persistence, channel adapters, LLM latency (service construction excluded) |
| dispatch | `submit_task` + `wait_task_result` for a trivial echo task through the started orchestrator and its queue consumer | Orchestrator startup (~200 ms), planner/specialist routing on real work, concurrency, LLM latency (setup excluded) |
| tool-execution | One `ToolDriver.run` turn: LLM tool call -> fake tool -> final answer | Real tools, HTTP, sandboxing, multi-iteration budgets, provider latency |
| memory-retrieval | Open `:memory:` store, initialize schema, store 20 items, `search(agent_id, limit=10)`, close | Embeddings/vector search (no embedder), large corpora, concurrent writers, on-disk I/O |
| sqlite | Open a fresh temp `GatewayStore` (schema init), `admit_request`, `get_request`, `append_event`, `events_since`, close | Realistic table sizes, WAL contention, multi-threaded access, query plans under load |
| serialization | `ForgeJobRequest.model_dump_json()` + `model_validate_json()` round-trip | Other models, HTTP encoding, very large payloads |
| gui-build | One `npm --prefix gui run build` (`tsc -b && vite build`); the tracked mission-control bundle is restored with `git checkout` afterwards | GUI runtime/browser performance, bundle size, Playwright e2e (cannot run on this host, see `SKIPPED.md`) |

## NOT MEASURED

| Item | Reason |
|---|---|
| Forge pipeline (end-to-end job) | Needs a live coding-agent worker and provider calls; not hermetic, not deterministic, and no network is allowed here. |
| Sandbox execution | Needs an OS/Docker sandbox backend; numbers would describe the host's process spawn, not a reproducible workload. |
| GUI runtime load / browser performance | The committed Playwright config starts ~28 servers and cannot run on this host (`SKIPPED.md`). Only the build was measured. |
| Installed / frozen app startup | No packaging build of the desktop app was run in this phase; `cli-startup` covers the source-tree CLI import only. |
| Memory footprint / CPU totals | The harness measures wall time of isolated operations, not process RSS or sustained throughput. |

## What these numbers can and cannot support

**Can support:**
- Relative comparisons on this host: did a refactor make CLI import, dispatch,
  Butler turns, memory retrieval or SQLite access slower/faster? Re-run the same
  target on both heads and compare medians.
- Spotting order-of-magnitude regressions: CLI import is seconds, dispatch is
  hundreds of ms, Butler turns and micro operations are ms or below.
- Confirming that a refactor is performance-neutral when medians stay inside the
  observed spread.

**Cannot support:**
- Absolute latency SLAs or claims like "the CLI starts in 2 s" - this host is slow
  and shared.
- Cross-machine or cross-OS comparisons.
- Tail-latency claims: with 7 trials the p95 is an upper-bound indicator, not a
  measured tail.
- GUI build time as a single number (9.7-20.2 s observed), or anything about GUI
  runtime.
- Forge, sandbox, LLM/provider or concurrency performance - not measured.
- Any statement that a change is *faster* from a single run: always repeat and
  compare medians.
