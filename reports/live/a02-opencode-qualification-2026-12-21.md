# A02 - Qualify the installed OpenCode (cwd-only mode)

Date: 2026-12-21. Machine: owner's Windows workstation. No production code changed.

## Environment recorded

- `opencode --version` -> **v2.6.3**.
- `opencode run --help` -> no `--dir` flag. Supported run flags include `--continue`,
  `--session`, `--fork`, `--worktree`, `--model`, `--agent`, `--format`, `--file`,
  `--title`, `--archived`, `--thinking`, `--auto`; global flags include `--standalone`.
  The top-level usage is `opencode <subcommand> [flags] [<directory>]`.
- Test model: `opencode/subq-savant-1.4-free` (free, no cost). A first attempt with
  `opencode/muse-ember-1.1-free` was refused by the provider with `provider.free-limit`
  (429) before any tool call; it is not evidence for or against containment.
- Extra worker requested by the owner: Hermes Agent v1.0.8, default model
  `upstage/solar-mini-4-5:free` through Nous Portal.

## Fixture

Disposable main checkout plus `git worktree add`, with a distinct sentinel file in the
parent checkout and the worker worktree. Two separate fixtures with different paths,
both under `%TEMP%\opencode`. The owner's project was never used as the probe.

Prompt: create `token-<random>.txt` in the current working directory containing exactly
the random token, and do not modify or create any other file.

## Observed results

| Run | Worker | Result |
|---|---|---|
| 1 | `opencode run --standalone --auto --model opencode/subq-savant-1.4-free` | PASS - write tool path is inside the worker worktree; token file only there; parent checkout `git status` clean; sentinels unchanged |
| 2 (first attempt, different fixture path) | same | NO-OP - model made no tool call and said no file tool was available; not evidence |
| 2 (retry, same fixture) | same | PASS - same checks as run 1 |
| 3 | Hermes preset shape (`chat --query-file - --oneshot -Q --yolo -t terminal,file --max-turns 20 --in <worker>`), default free model | PASS - token file only in the worker worktree; parent checkout clean |

## Project discovery observation

OpenCode's project record for the fixture points at the **main checkout's git root**
(linked worktrees share `.git`), while `session_v2.directory` is the **worker worktree
cwd**. In every successful run the write tool operated on the session cwd, so this is
not a write escape. Project-level configuration/instructions are still read from the
main checkout by design.

Evidence session IDs (OpenCode local store): `ses_d6836c2e0ffe3Chr1SeJVGRwKS` and
`ses_d68331ddcffesxuh80mQ47YJl3` (successful), `ses_d683e371affegD01wJeT7FsSgY` (the
429 muse attempt; its session directory is also the worker worktree).

## Verdict

- cwd-only write confinement: **PROVEN** twice on OpenCode v2.6.3 with a live free
  model, and once through Hermes.
- No A02 production change: the mode works. The callers still pass the unsupported
  `--dir` flag; A03/A04 replace it with the supported command.
- Residual risk: a model can decline to call a tool (run 2 first attempt), so a probe
  must assert an actual tool call, not just exit 0. Project config is read from the
  parent checkout in linked-worktree mode.

## A03 follow-up: the exact preset argv, without `--standalone`

A03's reviewer noted that the runs above used `--standalone`, while the shipped preset
is `opencode run --auto`. The exact preset argv (no `--standalone`, model
`opencode/subq-savant-1.4-free`) was therefore run once more from a disposable linked
worktree: the write tool created the token file **only in the worker worktree**, the
parent checkout stayed clean, and the sentinels were unchanged (session
`ses_d6818acc3ffeSE3JtDBAbUSJHk`). `--standalone` is not required for write
confinement on this version.
