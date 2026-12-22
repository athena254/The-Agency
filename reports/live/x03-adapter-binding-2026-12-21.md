# X03 - Bind the approved adapter: evidence and wiring decision

Date: 2026-12-21. Worktree `forge-a01` (branch `forge-a01`, base `ccbb254`).
No production change was made: the card's own step 2 requires stopping when the
managed-build discriminator is not real, and it is not.

## 1. Adapter cases (load_adapter / validate_adapter)

Every required case already exists in `tests/test_ideal_adapter_manifest.py`; no test was added
(do not duplicate):

| Case | Existing test |
|---|---|
| missing file -> FileNotFoundError | `test_load_missing_file_raises` |
| malformed YAML -> ValueError | `test_load_malformed_yaml_raises_value_error` |
| extra field rejected | `test_validate_rejects_invalid_data_naming_field` (`{"bogus": "x"}` -> names `bogus`) |
| valid manifest | `test_validate_accepts_full_dict`, `test_round_trip_preserves_all_fields` |
| overwrite refusal / validate-before-write | `test_write_refuses_overwrite_by_default`, `test_write_honours_overwrite`, `test_write_validates_before_writing` |

## 2. Managed-build discriminator: none exists

- `.factory/adapter.yaml` is written by `forge adopt --write` and read only by `forge adopt`
  itself (`cli/main.py:2317`). Nothing in `orchestration.py`, `mcp_server.py`, the dispatcher or
  the admission path reads it.
- `grep "adapter"` in `orchestration.py` returns no hits; `grep "managed"` returns none.
- Existing fields that could be pressed into service, and why they do not fit:
  - `ForgeJob.route` (default `"standard"`): nothing sets a managed value; using it would need
    a new route convention plus CLI/HTTP changes to ever be set.
  - `ForgeJob.language` (default `""`): names a language at most, not whether a repo is managed.
  - `ForgeJob.scope` (`"docs"`/`"code"`): an acceptance-authorization field, unrelated.
  - `ForgeJob.contract_sha256` / `WorkOrder.contract_sha256`: the authorized acceptance
    contract; reusing it for an adapter digest would corrupt its meaning.
  - `ForgeJob.artifact_sha256`: the worker's post-dispatch artifact digest (set by the verdict),
    not a pre-dispatch adapter identity.
- The only real on-disk signal is "`.factory/adapter.yaml` exists". Defining managed builds from
  it would be a new convention, not a discovered one, and a strict block could not be completed:
  there is no owner command-policy surface to validate `build_command`/`test_command`/
  `lint_command` against, and no job/order field to carry an adapter digest for stale checks.

**Wiring decision: DESIGN BLOCKER - no dispatch wiring.** Recommended minimal design for a
future card: managed := `.factory/adapter.yaml` present; add one `adapter_sha256` field to
`ForgeJob` (and mirror it in the rendered `WorkOrder`); block at dispatch when the adapter is
invalid or its digest differs from the one captured at submit; define the command-policy check
before consuming adapter commands. Read-only adoption stays usable meanwhile.

## 3. Stale-adapter invalidation: evidence

Probe: a repo with a valid `.factory/adapter.yaml` was submitted as a striker job, the adapter
was then changed (`test_command` edited), and `dispatch_next()` ran with a capturing runner.

- Job fields at submit that could carry adapter identity: `route="standard"`, `language=""`,
  `scope="docs"`, `model=""`, `contract_sha256=""`, `artifact_sha256=""`, `report_id=""`.
- After changing the adapter, `contract_sha256`, `model` and `route` are unchanged, and the
  worker launched with the unchanged default `["opencode","run","--auto","--model",
  "opencode/muse-ember-1.1-free"]`.
- The rendered work order's only "adapter"/"`.factory`" mentions are generic prose (the
  protected-paths list and the KISS rule), not an identity or digest.
- `artifact_sha256` differs only because it is the post-run worker artifact, not an adapter
  identity.

Conclusion: a changed adapter cannot invalidate an order today because no adapter identity is
captured anywhere. This is the same missing field as in section 2.

## 4. v1 adapter and deployment policy

- `AdapterManifest` v1 stays exactly `version`, `build_command`, `test_command`, `lint_command`,
  `protected_paths`, `skill_profile`. No `deploy_command` was added.
- Deployment resolves through trusted environment policy, not the adapter:
  `agency/forge/deployment.py` (`plan_deployment`: canonical `staging -> smoke -> canary -> prod`
  step order, dry-run default, non-human approvers refused, artifact digest bound to the
  verification report) driven by the `forge deploy --target` CLI (`cli/main.py:2105`), with
  remote operations additionally gated by `AGENCY_FORGE_ENABLE_REMOTE_OPS` in `mcp_server.py`.
  A managed adapter never supplies the deployment target.

## 5. Read-only adoption

Dry-run adoption is unchanged and usable without any adapter: `test_adopt_dry_run_writes_nothing`,
`test_adopt_write_creates_loadable_manifest`, `test_adopt_refuses_to_overwrite_an_adapter`,
`test_adopt_missing_repo_fails_closed` in `tests/test_ideal_adopt_cli.py` all pass.

## 6. Commands

- `& $py -m pytest -q tests/test_ideal_adapter_manifest.py tests/test_ideal_adopt_cli.py` ->
  **13 passed**.
- No Python file changed, so no ruff/mypy run was required; `git diff --check` is clean.
