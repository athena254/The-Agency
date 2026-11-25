# ACP wire format (Agency server core)

The Agency ACP surface is JSON-RPC 2.0 over stdio: **one JSON object per line**
on stdin, one per line on stdout. There is no socket, no bearer token and no
new network surface (the caller already owns the process). Logs go to stderr so
stdout stays machine-parseable. Entry point: `python -m agency.acp`
(`agency.acp.server.process_stream` for embedders). The `agency` CLI is not
modified: its daemon launcher contains pre-existing `subprocess.Popen`, which
Forge's whole-file changed-path scan flags SEC010 even when untouched.

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `initialize` | optional `protocolVersion`, `clientInfo` | `protocolVersion: 1`, `serverInfo`, `capabilities` |
| `session/new` | `cwd` (string), `mcpServers` (array) | `sessionId` |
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

`initialize` advertises `prompt.text`, `session.new/prompt/cancel` and
`updates.session/update`. Unknown methods return `-32601`; invalid requests
return `-32600`, invalid params `-32602`, malformed JSON `-32700`, and internal
errors `-32603`.

## Bounds and authority

Prompts cap at 24,000 characters across at most 64 chunks; sessions cap at 64.
Prompt text is admitted into the **existing kernel task lifecycle** through
`TaskManager` (`created_by="acp"`): the server never marks a task terminal,
never executes work itself, and never opens a second queue. The default
outcome is tagged `queued_not_executed` and `peer_execution_disabled`; actual
execution stays with the governed dispatcher.

Per `docs/SPEC_KNOWN_PEER_PROTOCOL.md` and
`docs/SPEC_BETA_BOUNDARY_AND_PEER_EXECUTION.md`, no actuation authority,
peer grant, quorum rule or execution authorization is invented here. All
spec-UNDECIDED choices (fault bounds, membership, thresholds, finality) are
left unimplemented rather than guessed. Prompt text is never persisted to a
peer-protocol log; only the derived kernel task id is in the result metadata.

Evidence: `tests/test_acp_server.py`.
