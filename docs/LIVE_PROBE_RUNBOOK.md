# Live user-probe runbook

`scripts/live_probe_runbook.py` makes a live user probe executable when the
operator has provisioned real credentials, and fails closed with a named reason
when they are absent. It never invents a caller, a token, a decision or a
successful probe. The default run is a dry run: read-only HTTP probes only, no
message is sent. Only `--execute` permits one live message.

## Prerequisites (read from the environment, never from a file in the repo)

| Variable | Purpose |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Real bot token; required even for dry-run so the operator knows whether a live send is possible. Never printed or written to evidence. |
| `AGENCY_API_TOKENS` | Path to the owner-provisioned token JSON file. A token with `tasks:read` scope is selected from it; no principal is fabricated. |
| `AGENCY_AGENT_REQUEST_APPROVER` | Explicit attestation/approval identity. The built-in `factory-improvement` fallback is intentionally not accepted as proof. |
| `AGENCY_GENESIS_PATH` | Path to the strict, owner-pinned genesis. Its validated digest is recorded in evidence. |

Optional configuration:

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENCY_LIVE_PROBE_BASE_URL` | `http://127.0.0.1:8000` | Local server; only http loopback hosts are accepted. |
| `AGENCY_LIVE_PROBE_PROPOSAL_ID` | `live-probe-decision` | Decision-snapshot probe target. Set it to a real decision id to probe an admitted snapshot. |
| `AGENCY_LIVE_PROBE_CHAT_ID` | unset | Required only with `--execute`: the real chat id that receives one probe message. |

Set real values in your shell or `.env` yourself. Do not paste secrets into
this document, the evidence file or a chat message.

## Exact operator commands

From `C:\Users\PC\The-Agency-worktrees\beta-ready`:

1. Start the local Agency API on loopback (separate terminal). For example:

```
.venv/Scripts/python.exe -m uvicorn agency.api.server:app --host 127.0.0.1 --port 8000
```

2. Export the real credentials in that same shell (placeholders only):

```
export TELEGRAM_BOT_TOKEN='<real bot token>'
export AGENCY_API_TOKENS='<absolute path to owner token JSON file>'
export AGENCY_AGENT_REQUEST_APPROVER='<named human approver>'
export AGENCY_GENESIS_PATH='<absolute path to pinned genesis.json>'
export AGENCY_LIVE_PROBE_BASE_URL='http://127.0.0.1:8000'
export AGENCY_LIVE_PROBE_PROPOSAL_ID='<real decision id, if one exists>'
```

3. Dry run (default): four read-only probes, no message sent. Evidence is
   printed to stdout and, with `--out`, written to the given path:

```
.venv/Scripts/python.exe scripts/live_probe_runbook.py --out D:/agency-evidence/live-probe/dry-run.json
```

4. Explicit live user round-trip (sends exactly one Telegram message to the
   configured chat id, after the read-only probes). Do this only with owner
   approval and a real chat id:

```
export AGENCY_LIVE_PROBE_CHAT_ID='<real chat id>'
.venv/Scripts/python.exe scripts/live_probe_runbook.py --execute --out D:/agency-evidence/live-probe/execute.json
```

Without `--execute`, any send attempt is refused with `PermissionError`; the
evidence records `send.skipped = true`.

## What is probed

A fixed, bounded sequence of four GETs, one request each, five-second timeout,
64 KiB response cap, no retries:

1. `health` — `GET /v1/health`, unauthenticated; expects `200`.
2. `auth_rejection` — `GET /v1/tasks` with no credential; expects `401` or
   `503`. This proves fail-closed behaviour.
3. `admitted_read` — `GET /v1/tasks` with the real bearer token from the
   operator's token file; expects `200`.
4. `decision_snapshot` — `GET /v1/governance/proposals/{id}/decision` with the
   same real token; records the actual status and digest. The current server
   requires a signed grant on this route, so an honest `401`/`403`/`503` is
   recorded as observed; it is never relabelled as an admitted snapshot.

## Evidence format

Top level: `schema` (`agency.live_probe_runbook/1`), `status`
(`BLOCKED`/`PASS`/`FAIL`), `started_at`, `finished_at`, `missing`, `reason`,
`prerequisites`, `probes`, `send`, and `report_digest`. Each probe record has
`name`, `method`, `path`, `status`, `body_bytes`, `timestamp`, `digest`
(SHA-256 of canonical `{status, body}`), `ok` and `reason`. Raw response bodies,
tokens, bot tokens and exception strings are never written to evidence; only
presence flags and digests are.

Exit codes: `0` = all probes passed; `1` = a probe or the explicit live send
failed; `2` = blocked before any network call, with `reason` listing every
missing/invalid prerequisite.

Verification already run in this worktree (no live credentials):

```
.venv/Scripts/pytest.exe tests/test_live_probe_runbook.py -q
.venv/Scripts/ruff.exe check scripts/live_probe_runbook.py tests/test_live_probe_runbook.py
.venv/Scripts/ruff.exe format --check scripts/live_probe_runbook.py tests/test_live_probe_runbook.py
```

## Limits

Single-host loopback only. No independent-host, quorum or finality claim; no
`POST /v1/agents` enablement. A dry-run against a locally generated stub is not
live user evidence. Real evidence exists only after an operator with real
credentials runs the commands above and keeps the resulting JSON.
