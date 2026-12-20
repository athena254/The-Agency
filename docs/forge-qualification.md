# Forge qualification — what the offline record measures

This is the honest coding-quality measurement record for Forge runs. It
separates what a deterministic, offline run can prove from what it cannot, and
it never turns a unit-test count into a quality claim.

The only measurement source is
`agency.forge.collaboration.measure_worker_quality(report, ...)`. It consumes a
completed `ExternalAgentReport` (and, when supplied, the `HandoffEnvelope`
chain that carried the work) and returns one frozen `QualityMeasurement`. It
never asks the worker for a score: `QualityMeasurement` has no score field,
`source` is always `"artifacts"`, and a worker's own summary (for example a
printed "QUALITY SCORE: 5/5") is ignored. Do not invent a score anywhere; quote
the measurement instead.

## What is measured

Every field below comes from an artifact Forge observed, not from the worker's
own prose.

| Measurement field | Real artifact | Meaning |
|---|---|---|
| `worker_gate` | `ExternalAgentReport.gate` | The run's overall gate (`PASS` / `FAIL`). |
| `changed_paths` | The observed diff in the isolated worktree (`git status` / numstat against `base_commit`) | Which files the worker actually changed. Paths only, bounded at 256. |
| `tests_gate` | `TestReport.gate` | The executed test gate (`PASS`, `FAIL`, `TIMEOUT`, `SKIP`, `ERROR`), or `NOT_RUN` when no tests ran. |
| `tests_returncode` | `TestReport.returncode` | The test process exit code, or `None` when no tests ran. |
| `tests_command` | `TestReport.command` | The exact command that was executed, verbatim. |
| `review_gate` | `ReviewReport.gate` | The review gate, or `NOT_RUN` when review was not run. |
| `base_commit` | `git rev-parse HEAD` in the worktree before the worker started | The commit the run was based on. It is not a commit of the produced patch: the runner does not commit the worker's changes. |
| `evidence` | Report IDs and handoff task IDs | `external_agent_report:<report_id>`, `test_report:<test report_id>` (when tests ran) and `handoff:<task_id>` per message. |
| `handoff_task_ids` | `HandoffEnvelope.task_id` for each message | Provenance of the relay, recorded as given, never inferred. |
| `provider` / `model` | `ExternalAgentReport.worker_provider`, `model_applied or model` | What the report says executed the worker; blank when it did not report one. |
| `duration_s` | Sum of `PhaseTiming.duration_s` | Time attributed to the run's phases, not end-to-end wall time. |
| `first_pass_ok` | Derived: `worker_gate == "PASS" and tests_gate == "PASS"` | A boolean about one run, not a pass rate or a score. |

Attribution is part of the measurement and is fail-closed: blank `task_id`,
`worker` or `reviewer` is refused, a worker may not review its own release, and
a supplied handoff chain must be a valid exchange whose last hop goes from the
worker to the reviewer. The final recipient never appears earlier in the relay,
so a worker cannot approve its own release.

## What is not measured

`QualityMeasurement.untested` defaults to `UNTESTED_OFFLINE`. These fields are
reported as untested instead of guessed:

| Field | Why an offline run cannot establish it |
|---|---|
| `repetitions` | One run is one sample. The report carries no repeat set, so there is no honest repetition count. |
| `pass_counts` | A pass count without repetitions would be invented; one result is not a rate. |
| `rework` | The report records one attempt. Counting rework needs the attempt/lease history and a judgement of what counts as rework. |
| `cost` | `ExternalAgentReport.token_usage.cost_usd` is optional and absent for unmetered or local workers; tokens are never converted into money here. |
| `human_interventions` | No human acts in the offline loop, and interventions are not recorded as artifacts. |

Other untested cases, each for the same reason — no artifact proves them:

- **Live worker/model evaluation.** These tests invoke no coding model: the
  worker is a local Python script and no provider or review model is called
  (`review_gate` is `NOT_RUN` in the offline run). Judging a real model's patch
  needs configured credentials, a live provider and independent acceptance
  tests, and is not deterministic. This record makes no model calls.
- **Independent acceptance tests.** The executed test gate runs the
  repository's own tests. The measurement records the command verbatim but
  cannot prove those tests are independent of the patch.
- **Task-class benchmarks.** The five classes in the F08 bullet — bug fix, new
  feature, multi-file refactor, failing-test repair and a small application —
  are not benchmarked offline. Only a one-file bug fix in a disposable fixture
  is exercised; the other four are untested.
- **Provider/model comparison.** One measurement carries the provider and model
  of one report. No model-to-model comparison is made.
- **Review quality.** Only the review gate string is recorded; the reviewer's
  reasoning is not measured.
- **Wall-clock latency.** `duration_s` sums phase timings; it excludes queueing
  and time outside measured phases.

A measurement is not a release decision: `first_pass_ok` does not mean the
patch is correct or shippable, and Forge never auto-merges or authorizes
release.

## How to reproduce the offline measurement

The measurement is exercised by two tests in `tests/test_forge_external_agent.py`:

- `test_collaboration_measures_quality_from_artifacts_not_a_self_report`
- `test_collaboration_records_failed_worker_and_refuses_self_review`

Each creates a disposable git repository with a buggy `calc.py`, runs a local
Python script as the worker (no model), executes the repository test through
the real test gate, builds a handoff chain, and calls `measure_worker_quality`.
The first asserts the measurement equals the artifacts (changed path, test
gate, exit code, handoff IDs, evidence) and that the worker's printed score
never appears; the second asserts a failing worker is recorded as failing and
that self-review and a misdirected last hop are refused.

From the repository root (PowerShell):

```powershell
$py = "C:\Users\PC\The-Agency\.venv\Scripts\python.exe"
$env:PYTHONPATH = "<worktree>\src"
$env:PYTHON_DOTENV_DISABLED = '1'
$env:LOCALAPPDATA = Join-Path $env:TEMP 'wt-f08q'
$env:LATTICE_SQLITE_PATH = Join-Path $env:LOCALAPPDATA 'lattice.db'
$env:AGENCY_API_TOKENS = ''
& $py -m pytest -p no:cacheprovider -q tests/test_forge_external_agent.py -k collaboration
```

The command must exit 0. The surrounding suite is run with:

```powershell
& $py -m pytest -p no:cacheprovider -q tests/test_forge_ecc_provenance.py tests/test_forge_external_agent.py
```

To read a measurement from a saved report instead of running a worker, load the
report and call the same function:

```python
from agency.forge.collaboration import measure_worker_quality
from agency.forge.external_agent import ExternalAgentReport

report = ExternalAgentReport.model_validate_json(
    open("report.json", encoding="utf-8").read()
)
measurement = measure_worker_quality(
    report, task_id="F08", worker="striker", reviewer="forge-reviewer"
)
print(measurement.model_dump_json(indent=2))
```

## Drift guard

`tests/test_forge_external_agent.py::test_qualification_doc_names_every_untested_field`
reads this file and asserts it exists and names every member of
`UNTESTED_OFFLINE` plus `measure_worker_quality`. Adding a field to the tuple
without documenting it here fails that test, so this record cannot silently
drift from the code.
