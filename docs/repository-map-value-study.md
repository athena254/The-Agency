# Forge repository map: comparative value study

Status: **mechanical measurements recorded; the comparative work-order study and the
release proof are not run.** This document records plan section 6 of
[2026-11-29-forge-repository-map.md](plans/2026-11-29-forge-repository-map.md) honestly:
what was measured, with which commands, and what remains unmeasured.

**Code follow-up 2026-12-31.** Study findings 4.1–4.4 are closed: same-attempt
rebuilds preserve the ready map, summaries rank exact matches before path order
(including punctuated work-order prose), publication prunes old snapshots, and
summary reads honour the configured graph cap. The comparative work-order study
and real release proof remain open. The plan's opt-in requirement still conflicts
with the deliberate default-on implementation; that deviation needs an explicit
owner decision. The stale orchestration docstring was corrected.

* Date: 2026-12-20
* Revision measured: branch `fm-value-study` at `df1d2d7` plus this slice's study script only
  (no production code changed).
* Environment: Windows (`win32`), Python 3.12.15 (the main checkout's `.venv`), ripgrep 16.0.0.
* No model calls were made. All numbers come from local commands.

## 1. How to reproduce

```powershell
$py = "C:\Users\PC\The-Agency\.venv\Scripts\python.exe"
$env:PYTHONPATH = "<worktree>\src"
$env:PYTHON_DOTENV_DISABLED = '1'
& $py scripts/repository_map_value_study.py --repeats 3 --grep-repeats 5 --query-repeats 50 --out repo-map-value-study.json
```

The script stages tracked files through the production `stage_snapshot`, builds a
Graphify-shaped graph, normalizes it with the production `normalize_graph`, publishes it
through the production `RepositoryMapJobs` + `RepositoryMapStore`, and compares map
queries (the production `repository_map_view.project`) with ripgrep over the same staged
tree. It writes the report incrementally after each phase.

### Extractor caveat (important)

The pinned Graphify extractor is **not installed on this host** (`graphify` is not on
`PATH`, and the extractor venv referenced by `tests/test_forge_repository_map_qualification.py`
is absent). A local AST stand-in (`ast-standin-1` in the script) therefore produced the
graph: Python definitions and calls via `ast`, TypeScript declarations and relative
imports via regex. It shares the pinned payload schema (`graph`, `nodes`, `links`,
`source_location`), so everything downstream is the real Forge code path.

It is **not** Graphify: node/edge quality, Tree-sitter coverage, exclusions and real
extraction speed are unmeasured. Numbers below describe the Forge pipeline and the
economics of a symbol index, not Graphify's quality.

## 2. Measured results (plan 6.1)

All values are from one recorded run of the command above. The host is
shared and heavily loaded, so wall times vary; CPU times are given where the script
measured them. Grep values are medians of 5 runs, map warm values medians of 50 runs.

### 2.1 Build cost - one base map of this repository

| Step | Wall | CPU | Output |
|---|---|---|---|
| `git ls-files` (production `tracked_paths_for`) | 71 ms | - | 1,691 files, 28,162,172 B (26.86 MiB) |
| staging (production `stage_snapshot`) | 33,949 ms | 14,844 ms | 1,686 files, 26,692,477 B (25.46 MiB) |
| extraction (stand-in) | 62,763 ms | 62,594 ms | 22,246 nodes, 32,650 edges |
| normalization (production `normalize_graph`) | 8,947 ms (median of 3) | 8,937 ms | 6,542,003 B normalized |
| production pipeline, first request (`RepositoryMapJobs` + store + summary) | 51,068 ms | 32,625 ms | published, snapshot `c3c7e159...` |
| production pipeline, second request (same attempt) | 36,902 ms | 17,906 ms | **failed**, `storage_failed` |

* Raw graph: 6,332,436 B (6.04 MiB), accepted by the default 8 MiB cap. Graph file on
  disk: 6,332,436 B; map metadata DB: 24,576 B. Peak traced allocation
  (extraction + normalization): 89.9 MB.
* The pipeline request reuses the already-extracted payload in this harness. Without
  that cache a production attempt pays staging + extraction + normalization, i.e.
  roughly 106 s wall here (34 + 63 + 9). Both maps are built per attempt: the base over
  the whole tracked tree, the candidate over `report.changed_paths` only, so the
  candidate is much cheaper (the 3-file measurement in 2.4 is the closest bound).
* Engineering cost of the feature (commit `628f5a6`, 26 files, 5,104 insertions /
  199 deletions): 1,961 production Python lines, 681 GUI TypeScript/TSX lines, 2,136
  Python test lines plus 265 Playwright spec lines, 50 documentation lines and the
  rebuilt bundle.

### 2.2 Query cost - map vs plain grep over the same staged tree

Map = the production `repository_map_view.project(graph, query=symbol)` result
(substring over label/path/kind, capped at 40 nodes / 96 edges), serialized as JSON.
Grep = ripgrep over the identical staged tree. "Files before def" = distinct files a
reader must inspect in the grep output before reaching the first definition line.
Cold map cost (parse the 6.5 MB normalized document + one query) is 504.7 ms; warm cost
is the per-query `µs` below.

| Symbol | Map: results / exact / tokens / µs | grep -w: lines / files / tokens / ms | Files before def | grep def: lines / tokens / ms |
|---|---|---|---|---|
| normalize_graph | 1 / 1 / 61 / 381 | 39 / 8 / 1,871 / 144 | 7 | 1 / 39 / 211 |
| stage_snapshot | 2 / 1 / 118 / 383 | 20 / 5 / 1,011 / 134 | 0 | 1 / 40 / 208 |
| RepositoryMapJobs | 1 / 1 / 61 / 386 | 13 / 4 / 605 / 133 | 2 | 1 / 41 / 208 |
| load_config | 8 / 3 / 414 / 391 | 92 / 24 / 4,440 / 124 | 10 | 3 / 149 / 200 |
| RepositoryMapStore | 2 / 1 / 112 / 386 | 50 / 8 / 2,522 / 135 | 2 | 1 / 41 / 228 |
| ThreadStore | 1 / 1 / 62 / 394 | 243 / 56 / 13,119 / 123 | 8 | 2 / 87 / 191 |
| BetaBudgetStore | 1 / 1 / 63 / 375 | 153 / 39 / 9,950 / 127 | 6 | 3 / 138 / 247 |
| render_work_order | 1 / 1 / 60 / 393 | 32 / 12 / 1,646 / 135 | 9 | 1 / 54 / 197 |
| extract_raw | 1 / 1 / 62 / 377 | 20 / 5 / 1,026 / 134 | 4 | 1 / 40 / 207 |
| project | 40 / 3 / 2,486 / 388 | 259 / 115 / 18,462 / 136 | 61 | 3 / 142 / 227 |
| ForgeRepositoryMapPanel | 40 / 1 / 1,969 / 379 | 3 / 2 / 141 / 132 | 1 | 1 / 46 / 205 |
| OwnerPilotStore | 1 / 1 / 62 / 384 | 125 / 39 / 7,815 / 126 | 34 | 1 / 41 / 215 |

Aggregates over the 12 queries:

| Metric | Map | grep -w | grep definition |
|---|---|---|---|
| Median per-query time | 0.385 ms warm / 504.7 ms cold | 133.3 ms | 208.0 ms |
| Total output tokens (cl100k) | 5,530 | 62,608 | 858 |
| Total rows returned | 99 nodes | 1,049 lines | 17 lines |
| Queries that found the symbol | 12 / 12 (16 exact hits) | 12 / 12 | 12 / 12 |

### 2.3 Footprint and limits

| Resource | Measured | Default limit | Headroom |
|---|---|---|---|
| Tracked files staged | 1,686 | 2,000 (`MAX_TRACKED_FILES`, staging `DEFAULT_MAX_FILES`) | 16% |
| Staged bytes | 26,692,477 B (25.46 MiB) | 33,554,432 B (32 MiB) | 20% |
| Graph bytes | 6,332,436 B (6.04 MiB, stand-in) | 8,388,608 B (8 MiB) | 24% |
| Persisted per snapshot | 6.33 MB graph file + one SQLite row | no retention exists | grows per attempt |

### 2.4 Small repository

`src/agency/ops` (3 files, 40,870 B): staging 77.7 ms, extraction 53.9 ms, normalization
3.0 ms - build 134.6 ms; one grep over the same tree: 27.0 ms. For a single lookup grep
wins even here; the map only catches up after ~5 queries, and it still needs an
extractor, a store and configuration.

## 3. When the map loses

* **Small repos and few queries.** At 3 files the map costs 134.6 ms before the first
  query, grep 27 ms per query. On the full repo the build (~106 s wall, ~86 s CPU) only
  pays off after roughly 800 naive grep queries (106 s / 133 ms) or ~510 targeted ones -
  far more lookups than one work order performs.
* **One-off lookups of a known name.** Targeted grep costs 39-149 tokens; the map costs
  60-2,486 tokens (it is cheaper on only 2 of 12 symbols: ThreadStore and
  BetaBudgetStore). Grep needs no build, no extractor and no storage.
* **Generic names.** `ForgeRepositoryMapPanel` is 3 grep lines (141 tokens) but 40 map
  results (1,969 tokens): the query matches every symbol in a file whose *path*
  contains the needle, the cap truncates, and results are ordered by canonical path
  order rather than exact-match rank. `project` is similar (2,486 tokens, 3 exact hits
  among 40 results, truncated).
* **Non-code questions.** The graph has code nodes only. This repo tracks 270 Markdown
  files, 48 JSON and 11 YAML files that grep searches and the map never sees.
* **Stale trees.** The map is bound to one attempt's snapshot; edits after it was built
  are not reflected, and a rebuild for the same attempt can lose the map (see 4.1).

## 4. Omissions and findings

### 4.1 A rebuild for the same attempt can downgrade a ready map — CLOSED 2026-12-31

Measured twice: the second pipeline request for the same job/attempt returned
`status=failed, reason=storage_failed`. Reproduced directly against the store: the
idempotency fingerprint includes `created_at`, which differs on every rebuild, so the
second publish is refused with `idempotency key fingerprint conflict`; the job layer
then calls `set_status(failed)` (`repository_map_store.py:47` allows `ready -> failed`),
after which `get()` returns `None` although the graph file is intact. A retry of the
same attempt therefore re-extracts (wasted work) and can hide a previously good map.

### 4.2 The injected worker summary is not relevance-ranked — CLOSED 2026-12-31

`RepositoryMapJobs.summary` takes the first 8 normalized nodes in canonical path order
(`repository_map_jobs.py:361`). On this repo all 8 nodes in the measured summary came
from `gui/e2e/a11y.spec.ts` (480 chars, 206 tokens), unrelated to any typical work
order. The summary is added to every rendered work order (`work_order.py:106`) whether
or not the worker queries the map.

### 4.3 No retention — CLOSED 2026-12-31

Graph files are named by idempotency key and never pruned (`repository_map_store.py` has
no delete path). Each published base or candidate snapshot keeps its graph bytes
indefinitely; on this repo that is 6.33 MB per snapshot with the stand-in extractor.

### 4.4 The read path ignores a raised graph cap — CLOSED 2026-12-31

`summary()` re-normalizes stored bytes without the configured cap
(`repository_map_jobs.py:351`). When the study published a 15.7 MB graph under a 64 MiB
cap, the summary came back empty (0 chars); with a 6.33 MB graph under the default cap it
returns 480 chars. An operator who raises `FORGE_REPO_MAP_MAX_GRAPH_BYTES` gets a map
that the worker summary can never read.

### 4.5 Stand-in omissions

The AST stand-in does not model runtime wiring (dynamic imports, `getattr` dispatch,
entry points), decorators, JSX usage, or attribute calls beyond the method name; call
edges are kept only when the callee is unique or in the same file, so edge counts are a
lower bound. Graphify's own omissions on this repo are unknown. A graph can miss
runtime behavior in any case; source inspection and real tests stay the verification.

## 5. Opt-in question (plan 6.2)

**Current behavior.** The plan says "Keep the feature opt-in for the first rollout"
(`docs/plans/2026-11-29-forge-repository-map.md:57`), but the feature ships **ON by
default**:

* `src/agency/forge/repository_map_config.py:46` - `enabled: bool = True`.
* `src/agency/forge/repository_map_config.py:96` - an unset or empty
  `FORGE_REPO_MAP_ENABLED` means enabled.
* `docs/DEPLOYMENT.md:94` - "ON by default; switch off with `FORGE_REPO_MAP_ENABLED=0`".
* The default is pinned by tests, so the deviation is deliberate, not an accident:
  `tests/test_forge_repository_map.py:176`
  (`test_default_config_is_enabled_with_a_resolvable_executable`) and
  `tests/test_owner_pilot_forge_api.py:183`
  (`test_repository_map_app_state_follows_default_and_explicit_opt_out` asserts
  `forge_repository_map_enabled is True` with the variable unset).
* The original study found a contradictory orchestration docstring claiming the
  feature was a no-op unless explicitly enabled. That docstring was corrected on
  2026-12-31; the default-on policy deviation remains open below.

**2026-12-31:** the orchestration docstring now describes default-on behavior with
explicit opt-out. The policy deviation itself remains open for owner confirmation;
this follow-up did not change the default.

**What ON costs when an extractor is present.** See section 2 above: every Forge attempt
stages the tree, extracts, normalizes, stores and injects the summary, base and candidate,
by default. When no extractor is resolvable the cost is one failed config load per
attempt (fail-closed, no staging, no subprocess); `src/agency/prototype/app.py:586-588`
reports the map disabled at startup.

**What ON buys.** Mechanical query speed and bounded, structured output once the graph
exists (section 2.2), plus an interactive Mission Control panel. No work-order comparison
exists yet, so no effect on Blacksmith's file finding or worker source lookups has been
demonstrated.

**Recommendation: keep the rollout opt-in - make unset mean OFF** until a real
comparative work-order run exists:

1. The plan mandates it, and the only recorded value evidence is mechanical (this
   document); DEPLOYMENT.md itself says not to treat the output as measured value until
   the comparison is recorded (`docs/DEPLOYMENT.md:96,143`).
2. Default-on silently activates whenever `graphify` is on `PATH` - for any reason, in
   any environment - and then charges every attempt the measured build cost. Storage
   is now bounded by the retention fix in 4.3, but the per-attempt extraction cost remains.
3. The original replay and ranking failure modes motivated an opt-in period. Those code
   defects are now closed, but the comparative work-order value study is still absent.

If the default stays ON, the remaining honest change is to record the deviation and its
owner in DEPLOYMENT.md. The orchestration docstring and configured graph cap are fixed.

## 6. Release proof (plan 6.3) - NOT RUN

Plan 6.3 requires one real Forge attempt with a correct base and candidate map, owner
access after restart and worktree cleanup, workers receiving only allowed map context,
and unchanged gate and release decisions.

**Not run. No real Forge attempt evidence exists.** The inventory audit recorded the
same gap (`plans/plan-inventory-2026-12-17/audit.md:90-98`: "no recorded real-attempt
evidence; the qualification test is env-gated"). On this host the pinned extractor is
absent, and this slice was explicitly barred from model calls, so a real attempt could not
be produced or observed. The study exercises the same publish/read/summary code paths
with an injected extractor, but that is not release proof: no worker, no dispatch, no
restart, no worktree cleanup.

Evidence that would close it: one Forge job on a representative repo, run with the
pinned extractor, whose attempt shows `base` and `candidate` snapshots with matching
source digests; a read of the map through the owner API after a service restart and
worktree removal; a work order whose map block contains only allowlisted paths; and
unchanged gate/release records for the same job.

## 7. What this study does not establish

* Whether the map helps Blacksmith find files or helps a worker need fewer source
  lookups - that needs identical work orders with and without map context (plan 6.1,
  first half), which this slice was not allowed to run (no model calls).
* Graphify's own speed, node/edge quality or omissions on this repository - the
  extractor is not installed on this host.
* Release proof (plan 6.3) - no real Forge attempt exists.
* The egress-control claim from DEPLOYMENT.md - not exercised here.
* Memory beyond Python allocations (the 89.9 MB is `tracemalloc`, not process RSS).
