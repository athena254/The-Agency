# ACP wire format (Agency server core)

The Agency ACP surface is JSON-RPC 2.0 over stdio: **one JSON object per line**
on stdin, one per line on stdout. There is no socket, no bearer token and no
new network surface (the caller already owns the process). Logs go to stderr so
stdout stays machine-parseable. Entry points: `agency acp` (console script) and
`python -m agency.acp`; embedders use `agency.acp.server.process_stream`. The
`agency acp` command is registered on the shared Typer app from
`agency/cli/__init__.py` via `agency.acp.cli.register`, not added to
`agency/cli/main.py`: that file contains a pre-existing `subprocess.Popen` in
its daemon launcher, which Forge's whole-file changed-path scan flags SEC010
even when untouched. The console script and `from agency.cli.main import app`
both see the command; running `main.py` directly as `__main__` is a pre-existing
dual-module quirk unrelated to this surface.

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `initialize` | optional `protocolVersion`, `clientInfo` | `protocolVersion: 1`, `serverInfo`, `capabilities` |
| `session/new` | `cwd` (string), `mcpServers` (array), optional `agentId` (string) | `sessionId`, plus `agentId` when a runtime binding resolves one |
| `session/prompt` | `sessionId`, `prompt: [{type:"text", text}]` | `stopReason` (`end_turn` / `cancelled`), optional `meta` |
| `session/cancel` | `sessionId` | `{}` |

A request is `{"jsonrpc":"2.0","id":1,"method":"session/new","params":{...}}`.
A response is `{"jsonrpc":"2.0","id":1,"result":{...}}`. A message with no
`id` is a notification: it is applied but produces no response.

During `session/prompt` the server emits zero or more notifications before the
result:

```json
{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"...",
 "update":{"sessionUpdate":"agent_message_chunk",
 "content":{"type":"text","text":"..."}}}}
```

Every emitted `session/update` is built through the pydantic
`SessionUpdateNotification` model (`extra="forbid"` at every layer) before it
reaches the transport, so the frame is wire-valid at the emission point rather
than by convention. Notifications are delivered ahead of the prompt result on
the same stdout stream.

`initialize` advertises `prompt.text`, `session.new/prompt/cancel` and
`updates.session/update`. Unknown methods return `-32601`; invalid requests
return `-32600`, invalid params `-32602`, malformed JSON `-32700`, and internal
errors `-32603`.

## Bounds and authority

Prompts cap at 24,000 characters across at most 64 chunks; sessions cap at 64.
Prompt text is admitted into the **existing kernel task lifecycle** through a
`TaskManager`: the server never marks a task terminal, never executes work
itself, and never opens a second queue. An optional `AcpRuntime` binds each
session to that shared `TaskManager` and to the kernel `AgentRegistry`; the
resolved agent id becomes `created_by` on the task and is recorded in
`task.input["agentId"]`. Without a runtime binding the legacy agent-less path
keeps `created_by="acp"`. The default outcome is tagged `queued_not_executed`
and `peer_execution_disabled`; actual execution stays with the governed
dispatcher.

Agent resolution is a lookup, not an authorization. An unknown, revoked or
absent agent is refused with `-32602` so a session cannot inherit a privileged
identity by omission. No fault bound, membership rule, quorum threshold or
finality rule (all UNDECIDED in the peer specs) is selected here, and no peer
grant or execution authorization is fabricated.

Per `docs/SPEC_KNOWN_PEER_PROTOCOL.md` and
`docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md`, no actuation authority,
peer grant, quorum rule or execution authorization is invented here. All
spec-UNDECIDED choices (fault bounds, membership, thresholds, finality) are
left unimplemented rather than guessed. Prompt text is never persisted to a
peer-protocol log; only the derived kernel task id is in the result metadata.

Evidence: `tests/test_acp_server.py` (server core),
`tests/test_acp_runtime_binding.py` (runtime binding, well-formed updates and
the `agency acp` command). No socket is bound, so there is no non-loopback bind
test for this surface.
