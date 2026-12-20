# ORCHESTRATION_PLAN.md

One implementation batch at a time. Read-only analysis may run in parallel. The orchestrator (this session) owns
integration, verification and commits. Every delegated task has an explicit scope, exclusions, expected outcome,
required tests, acceptance criteria, and an analysis-only vs implementation flag.

## Agent roster actually available in this environment

Specialists usable through the subagent tool include: `architect`, `planner`, `code-reviewer`, `security-reviewer`,
`tdd-guide`, `refactor-cleaner`, `python-reviewer`, `database-reviewer`, `build-error-resolver`, `e2e-runner`,
`doc-updater`, plus domain agents (Backend Architect, Database Reliability Engineer, Performance-capable
Optimization Architect, SRE, Privacy Engineer, Payments Engineer, etc.). If a named specialist is unavailable,
its responsibility is reassigned or handled by the orchestrator.

## Dependency graph

```
Phase 0 discovery/baseline (DONE this session)
   └─> Phase 1 safety net (scripts/verify.sh + characterization mapping)
          ├─> Phase 2 language report review (v0 DONE; needs owner sign-off)
          ├─> Phase 3 waste report
          └─> Phase 4 perf baseline
                 └─> WAVE A safe deletion
                        └─> WAVE B deduplication
                               └─> WAVE C simplification
                                      └─> WAVE D performance
                                             └─> WAVE E security hardening
                                                    └─> Phase 8/9 final report + PR
```

## Phase 0 - Discovery and baseline (this session)

- DONE: repo state, docs reconciliation, stack inventory, architecture map, size metrics, baseline tag,
  branch/worktree isolation, language report v0, feature-surface inventory.
- PENDING: full pytest baseline, mypy, GUI build/e2e, exact-SHA CI status, packaging check.

## Phase 1 - Safety net

- Agent `tdd-guide` (analysis-only): map Feature ID -> implementation -> existing tests -> missing characterization tests,
  prioritizing CLI help/exit codes, API contracts, config precedence, disabled states (503), persistence/restart,
  memory isolation, tool authorization, sandbox restrictions.
- Orchestrator: write `scripts/verify.sh` with `--fast`, `--full`, `--changed`, `--bench`, discovering the real commands
  (pytest, ruff check/format, mypy, node --test, GUI build, Playwright, packaging, LOC report). Fail closed on required checks.
- Gate: full verification green on unmodified baseline (or documented pre-existing failures).

## Phase 2 - Language and architecture

- Agent `architect` (analysis-only, when needed): review `LANGUAGE_ARCHITECTURE_REPORT.md`, challenge KEEP decisions.
- v0 recommendation: keep Python backend and TypeScript GUI; no Go/Rust/C/C++ introduction without profiling.

## Phase 3 - Waste report

- Agents `refactor-cleaner` + `architect` (analysis-only): dead code (vulture/ruff/knip), duplication (jscpd),
  YAGNI/KISS, repo bloat. Every candidate gets evidence, estimated lines, risk, confidence, removal strategy,
  regression tests, and approval requirement. Ranked by removable LOC x confidence / risk.

## Phase 4 - Performance baseline

- Agent: optimization/architect specialist (analysis-only): startup, Butler message path, dispatch, tool execution,
  memory retrieval, SQLite queries, serialization, frontend load, Forge pipeline, sandbox. Median and p95 over repeated trials.

## Waves A-E (implementation, sequential)

| Wave | Scope | Lead | Independent review | Gate |
|---|---|---|---|---|
| A | proven dead code, unused deps/assets | refactor-cleaner | code-reviewer | `verify.sh --changed` per module |
| B | genuine duplication | refactor-cleaner | code-reviewer | both original call paths tested |
| C | unnecessary abstraction/complexity | architect proposes, refactor-cleaner implements | code-reviewer | behavior identical |
| D | ranked bottlenecks only | optimization specialist | code-reviewer | same benchmark workload, measured delta |
| E | security/permission/audit hardening | security-reviewer | code-reviewer | full verification + diff review |

## Mandatory per-change loop

PLAN -> IMPLEMENT -> TEST -> BUILD -> MEASURE -> REVIEW -> VERIFY -> COMMIT -> UPDATE STATE.

Commit format: `refactor(<module>): <description> (-N lines)` with N = actual net production LOC reduction,
or the real net change when tests/infrastructure are added.

## Hard constraints

- Protected paths unchanged without human approval: `docs/SPEC_*.md`, secrets, CI config, migrations, `infra/`.
- Never touch the dirty canonical checkout or other agents' worktrees.
- Never claim unverified tests or savings. Never merge/deploy the final PR.
