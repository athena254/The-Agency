# Manage capabilities locally

Run these commands from the Agency root with the virtual environment active.
The local CLI uses the native Factory, skill, workflow and prompt stores.
It respects AGENCY_FACTORY_DB, AGENCY_SKILL_DB_PATH, AGENCY_WORKFLOWS_DB and
AGENCY_PROMPTS_DB. It does not start a dispatcher.

```powershell
agency capability search --text brief
agency capability create brief.json
agency capability evaluate skill brief 1.0.0
agency capability evolve brief-v2.json
```

Search includes drafts and unverified entries. The catalog covers Factory
blueprints, including subagents, and native registry entries. An agent prompt
in agents.toml alone does not create a runtime identity. Evaluation checks
the dependency graph and lifecycle. A failed evaluation returns exit code 1.
It cannot measure task quality. Compare the old and new versions on the same
representative tasks before promotion.

## Create and evolve

Each command accepts one complete JSON specification. For evolution retain
the ID and kind, supply a higher numeric triplet version, and provide all
fields including any pins you intend to retain. Old versions remain available.
Native approvals, publication and activation still apply. Existing agents
keep their pinned skill and workflow versions until revised.

A skill starts as a draft. The implementation is the name of an operation.

```json
{"kind":"skill","id":"brief","version":"1.0.0","spec":{"name":"Brief","description":"Summarize a document","implementation":"summarize","provenance":"local"}}
```

The workflow registry validates dependencies and stores an immutable definition.
Registration does not install the step operations or establish execution authority.

```json
{"kind":"workflow","id":"digest","version":"1.0.0","spec":{"steps":[{"step_id":"first","operation":"summarize"},{"step_id":"second","operation":"check","depends_on":["first"]}]}}
```

Agent creation stores a Factory draft. Use the actual owner ID. Pins must
exist. Publication is checked by the native Factory before activation.

```json
{"kind":"agent","id":"editor","version":"1.0.0","spec":{"name":"Editor","owner_id":"owner","domain":"general","role":"domain","skill_refs":[["brief","1.0.0"]],"workflow_refs":[["digest","1.0.0"]]}}
```

A specialized agent uses kind `agent`, role `specialized`, and the active
domain blueprint ID as `parent_id`. A subagent uses kind `subagent` and an
active specialized parent. Set a real future deadline and task IDs.

```json
{"kind":"subagent","id":"proofreader","version":"1.0.0","spec":{"name":"Proofreader","owner_id":"owner","parent_id":"active-specialist","task_binding":{"task_id":"child","parent_task_id":"parent","deadline":"2026-12-22T10:00:00Z","budget":2}}}
```

## Build and tune a shared tool

Use trusted Python only. Review both source and tests before passing
`--approve`. Forge runs tests in a subprocess and loads passing tools in
the Agency process with its OS permissions. Protect the host and catalog
from untrusted writers. The host process backend for `sandbox_exec` can
modify these files. Revoke it in the central policy for untrusted agents.

```powershell
forge build-tool shared_double tool.py test_tool.py --approve
forge shared-tools
forge tune-tool shared_double revised.py revised_test.py --approve
```

The unified commands `agency capability create double.json --approve`
and `agency capability evolve revised.json --approve` use the same publisher.
Forge assigns an integer revision automatically. The native tool adapter
projects the active revision as version 1.0.0 with a changing artifact digest.

```json
{"kind":"tool","id":"shared_double","spec":{"code":"def run(args, ctx):\n    return args['value'] * 2\n","tests":"from tool import run\ndef test_double():\n    assert run({'value': 3}, None) == 6\n"}}
```

The owner catalog at `config/forge_tools.sqlite3` stores passing revisions,
tests, digests and report IDs. A failed build leaves the active version
unchanged. To restore an earlier implementation, submit its source and tests
as another revision. The catalog is local to this installation. Share the same
catalog path between queue consumers. The reserved `shared_` prefix keeps
these names separate from builtins.

New shared tools are granted to registered orchestrator agents on their next
task. An update to an already granted name can take effect on the next call.
To withdraw a tool, add its name to the global or per-agent revoke list in
[tool_permissions.toml](../config/tool_permissions.toml). A revoke overrides
any grant for that tool. The owner pilot and dedicated Forge execution routes
retain their separate constraints.
