# LANGUAGE_ARCHITECTURE_REPORT.md (v0, Phase 2 analysis)

Evidence base: `BASELINE.md` inventory of `b372fb8`. No profiling has been run yet, so performance cells below are
explicitly unmeasured. This report recommends per subsystem and never authorizes a migration by itself.

## What actually exists

| Language | Where | Lines | Role |
|---|---|---:|---|
| Python 3.11+ | `src/agency` (553 files), `tests` | 268,389 (.py total; 138,379 in src) | backend runtime, CLI, agents, gateway, Forge, Lattice, memory, security |
| TypeScript/TSX | `gui` | 42,848 | Mission Control frontend (React 19, Vite 8) |
| JavaScript/MJS | `src/agency/prototype/static`, `tests/*.test.mjs` | 5,963 | dependency-free pilot UI + Node UI tests |
| PowerShell / shell | `scripts` | 350 | ops, deployment, smoke helpers |
| Inno Setup (.iss) | `packaging` | 54 | Windows installer |
| YAML/TOML/JSON | config, registries | - | configuration and registries |

No Go, Rust, C or C++ source is tracked on this revision. Any claim that native components exist must be re-proved
from the tree; at `b372fb8` there are none.

## Evaluation

### Python - Butler, orchestrator, agents, gateway, Forge, Lattice, memory, admission, kernel, API, CLI, TUI

- Strengths actually exercised: FastAPI/uvicorn HTTP, SQLAlchemy/aiosqlite persistence, Typer CLI, Textual TUI,
  async concurrency, JSON/YAML registries, cryptography, extensive test suite (8,434 collected).
- Weaknesses: startup import weight, GIL-bound CPU work, large modules (`orchestrator.py` 3,247 lines).
- Recommendation: **KEEP CURRENT LANGUAGE. SIMPLIFY CURRENT IMPLEMENTATION.** No measured bottleneck yet justifies a
  rewrite. The 50x aspiration is pursued first through algorithmic and I/O simplifications, not a language change.

### TypeScript - Mission Control GUI

- Strengths: React 19 + Vite + Tailwind ecosystem, type contracts, Playwright e2e.
- Boundary rule: the GUI must not duplicate backend business logic; it consumes the HTTP contracts.
- Recommendation: **KEEP CURRENT LANGUAGE. SIMPLIFY CURRENT IMPLEMENTATION** (component duplication, dead state).

### Node `.mjs` UI tests and pilot static JS

- Recommendation: **KEEP**. They test the served UI without a toolchain; replacing them would add cost, not remove it.

### Go / Rust / C / C++

- Not present. The only defensible reason to introduce one is a profiled, isolated bottleneck behind a stable
  interface with IPC costs included. **Do not introduce.** Candidate hot paths to profile first:
  memory FTS retrieval, `lattice/backends/sqlite.py`, orchestrator dispatch, gateway request path, Forge pipeline.
- If profiling later proves a bottleneck, prefer a small extension over a service rewrite. Any migration needs the
  eight conditions in the mission brief (problem, evidence, advantage, PoC, IPC cost, packaging, contracts, maintenance).

## Comparison matrix (qualitative; speed/memory not measured)

| Criterion | Python | TypeScript | Go | Rust | C/C++ |
|---|---|---|---|---|---|
| Execution speed | baseline (unmeasured) | N/A backend | would need PoC | would need PoC | would need PoC |
| Concurrency | async, adequate for I/O-bound | browser event loop | strong for services | strong, costly to build | manual, risky |
| Memory use | highest overhead | N/A | lower | lowest | lowest |
| Security | sandbox/policy already implemented in Python | browser sandbox | memory-safe | memory-safe | unsafe by default |
| Development speed | highest for this team/repo | high for UI | medium | low | lowest |
| Integration cost | zero (existing) | zero (existing) | new toolchain, packaging, IPC | new toolchain, packaging, IPC | new toolchain, build gates |
| Deployment complexity | existing Docker/hatch/installer | committed static bundle | new artifact | new artifact | new artifact |
| Maintenance cost | existing team owns it | existing team owns it | new language owner needed | new language owner needed | highest risk |

## Per-subsystem recommendation

| Subsystem | Recommendation |
|---|---|
| Butler, orchestrator, agents, workflows, autonomy | KEEP CURRENT LANGUAGE; SIMPLIFY CURRENT IMPLEMENTATION |
| Gateway, Telegram, bridges, API | KEEP CURRENT LANGUAGE; SIMPLIFY CURRENT IMPLEMENTATION |
| Forge / factory / capability / skills | KEEP CURRENT LANGUAGE; SIMPLIFY CURRENT IMPLEMENTATION |
| Lattice, peers, consensus, lab | KEEP CURRENT LANGUAGE; INVESTIGATE FURTHER after profiling |
| Memory / AMS | KEEP CURRENT LANGUAGE; INVESTIGATE FURTHER after profiling |
| Kernel, admission, security, sandbox | KEEP CURRENT LANGUAGE (security properties take precedence) |
| CLI / TUI | KEEP CURRENT LANGUAGE; SIMPLIFY CURRENT IMPLEMENTATION |
| Mission Control GUI | KEEP TYPESCRIPT; SIMPLIFY CURRENT IMPLEMENTATION |
| Pilot static UI + Node tests | KEEP |
| Scripts / packaging / CI | KEEP (PowerShell, shell, Inno Setup, GitHub Actions) |
| Native components | NONE PRESENT - RETAIN nothing, introduce nothing without evidence |

## Required before any migration is reconsidered

1. `PERF_BASELINE.md` with repeatable measurements of the candidate hot path.
2. An isolated proof of concept behind the existing interface.
3. Benchmarks that include process/IPC and packaging costs.
4. Contract tests proving identical behavior.
5. A named maintainer for the new language.

Until then the answer is: simplify Python and TypeScript, keep the architecture single-language per side.
