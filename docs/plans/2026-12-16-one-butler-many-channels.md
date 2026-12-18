# One Butler, many channels — implementation plan

**Goal** — Let one person configure the Agency terminal UI, a personal Telegram bot, a second work bot, a Slack workspace, a Discord bot and an eligible WhatsApp business number. Each keeps its own conversation and communication style. All delegate to the same Agency specialists.

**Architecture** — Verify the provider and installation, resolve the person and conversation on the server, then send a durable request through Butler. The assigned specialist receives a bounded style preference and authorized context. Deliver the unchanged result only to the verified audience.

**Stack** — Existing Python, FastAPI, SQLite, httpx, cryptography and pytest. Start on a single private host. This is an implementation handoff based on main `7cb971a`, 16 December 2026. No live channel is approved by this plan.

## Start here

**Review at `16fb805`** — Start with 01. The gateway already resolves principals by platform, account and installation in `src/agency/gateway/contract.py`. Reuse that binding. The planned `channel_keys.py` and `test_channel_keys.py` are absent. Prove that the same update replayed on one bot keeps its key while another bot gets a different key. Existing Telegram gateway and cancellation support leaves the two-bot isolation trial in 09 open.

Give a smaller coding agent **one numbered task per session**. Begin with 01. Read [the production plan](2026-12-16-production-readiness.md), [AGENTS.md](../../AGENTS.md) and [known gaps](../../gaps.md). Work from the repository root. Use temporary databases, fake credentials, fake clocks and mock transports. Keep new entry points off by default. Never start a bot, send a message, change verified tree hashes, or use the owner's data during implementation.

**First demonstration** — Two simulated Telegram bots receive the same user's “What did I tell you?” The personal bot remembers a dentist appointment and replies warmly. The work bot knows only the sprint deadline and answers in short bullets. Both use the same Butler and specialist. Open agency tui with a third, technical profile. Verify it knows neither private fact and can switch between two authorized terminal profiles without leaking history. Restart, repeat and inspect the actual model inputs and destinations. Changing the work tone must preserve the work history. Revoking the work binding must block a pending work reply. Stop after task 09 for review.

| Example profile | Authorized conversation | Style | Default memory |
|---|---|---|---|
| Terminal | Authenticated Agency TUI session, chosen profile | concise | Dedicated terminal thread |
| Personal | Telegram bot A, private chat | warm | This conversation |
| Work | Telegram bot B, private chat | concise | This conversation |
| Engineering | Slack app and team, approved channel, invoking user | concise | Private command history per user |
| Creative | Discord app, approved guild and channel, invoking user | playful | Private command history per user |
| Customer support | WhatsApp business number and verified customer | professional | That customer's conversation |

These are editable examples. Users may give two bots on the same provider different profiles. Changing tone never grants an action, changes a budget, switches an organization or reveals another conversation. Start with text and read-only tasks. No ambient room ingestion, public answers, unrestricted tools, payments, external sends on a user's behalf or autonomous actions.

## Research that affects the design

Paths and lines below refer to the baseline. Locate symbols again if main changes.

| Existing behavior | Implementation consequence |
|---|---|
| [GatewayRouter](../../src/agency/gateway/__init__.py#L56) stores one adapter per platform and can send immediately. [TelegramAdapter](../../src/agency/gateway/telegram.py#L33) can substitute “unknown”. | Keep the message types. Key configured adapters by installation too. Reject incomplete identities. Separate normalization from sending. |
| [Telegram client](../../src/agency/telegram/gateway_client.py#L42) can choose the first chat token and [posts to /v1/message](../../src/agency/telegram/gateway_client.py#L151). [Butler server](../../src/agency/butler/server.py#L298) selects an active thread and grants local access. | Give every connector its own credential. Keep the local endpoint separate. Never grant rights during message intake. |
| [Gateway contract](../../src/agency/gateway/contract.py#L35) already knows all four messaging platforms. Account bindings include installation, but grants, destinations and globally unique request IDs use narrower keys. [Bridge](../../src/agency/gateway/bridge.py#L186) awaits the whole turn. | Reuse the store and authorize methods. Namespace identifiers, persist origin and split acceptance from work. A platform string alone proves nothing. |
| [Pilot directory](../../src/agency/prototype/channels_api.py#L67) lists browser and Telegram and has its own sharing model. | Keep it as a view. Do not create a second independent source of permissions or turn on shared history by adding names to a list. |
| [Context assembly](../../src/agency/butler/service.py#L907) can fall back to sender recall. [ThreadContextEngine](../../src/agency/butler/context.py#L121) supports local-only assembly. [Butler](../../src/agency/butler/service.py#L883) still handles Forge turns and [can execute inline](../../src/agency/butler/service.py#L2068). | Force scoped history. Disable shortcuts for channel turns. Route only through the dispatcher. Keep the existing verbatim result path. |

The [Agency TUI entry](../../src/agency/cli/main.py#L2717) uses [AgencyApp](../../src/agency/tui/agency_app.py#L11). [BaseTUI.chat](../../src/agency/tui/base.py#L113) calls [Brain.ask](../../src/agency/tui/brain.py#L17) directly. It also shares code with Forge. Give AgencyApp its own Butler client. Preserve the separate Forge operator UI.

### Provider decisions and primary sources

* **Telegram** — Keep the existing private long poller. A higher offset confirms prior updates. Persist first and never mix polling and webhooks for one bot. Use bot ID from getMe, update_id, sender, chat and topic when present. [Bot API getUpdates](https://core.telegram.org/bots/api#getupdates), [Message](https://core.telegram.org/bots/api#message), [sendMessage](https://core.telegram.org/bots/api#sendmessage).
* **Slack** — Begin with explicit slash commands. Verify the signed raw body and timestamp. Slack needs an acknowledgement within three seconds. Its slash command payload has no documented Events API event_id. Use a caller reference for safe retries. [Signed requests](https://docs.slack.dev/authentication/verifying-requests-from-slack/), [slash commands](https://docs.slack.dev/interactivity/implementing-slash-commands/).
* **Discord** — Begin with HTTP interactions. Verify Ed25519 before responding even to PING. Initial response is due within three seconds. Interaction tokens last 15 minutes. Use ephemeral replies and a fresh status interaction for long work. [Interactions overview](https://docs.discord.com/developers/interactions/overview), [response types and deadlines](https://docs.discord.com/developers/interactions/receiving-and-responding).
* **WhatsApp** — Use the official Cloud API. Verify the raw signature, process batches and distinguish incoming messages from delivery reports. The customer service window resets with user messages. Outside 24 hours only approved templates are allowed. V1 holds the result. [Meta signature example](https://github.com/fbsamples/whatsapp-api-examples/blob/main/signature-validation-with-webhooks-payloads/app.py), [payload examples](https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks/components), [messaging policy](https://business.whatsapp.com/policy). Eligibility for a general AI assistant is **unconfirmed**. Before live use verify the specific business, market and workflow against [current terms](https://www.whatsapp.com/legal/business-solution-terms). Keep this connector fixture-only until confirmed.

## Implementation contract

Use one owner namespace per organization and person in this first release. Provision a distinct internal owner ID for each pair. Never reuse the owner's local login as a connector. Cloud tenancy needs separate qualification. External agents such as Codex, Claude Code and Hermes later get independent service principals, structured output and separate scopes. They cannot impersonate a human profile.

1. A trusted operator registers the installation and links an independently verified provider account to a person. Require proof of control in a private provider exchange and authenticated owner confirmation before enabling self-service. No automatic linking by display name, email or phone match.
2. Bind exactly one profile to an approved route. Route key = organization, provider, installation, provider account, conversation, topic or explicit root. Installation means a particular bot, workspace installation or business number. Include guild or team in the installation namespace where relevant. A missing or ambiguous match denies access.
3. Persist the mapping to a dedicated internal thread, workspace and permitted destination. Reuse the same thread across restarts. Never substitute the current active thread. Bind destination to installation, conversation, topic and audience. Treat a user-visible reference as a lookup key only.
4. Keep the profile small. Use versioned tone presets, a purpose label, workspace and an allowed specialist list. Resolve current authority separately on every operation. Freeze tone at acceptance. If owner, route, audience or workspace changes, revoke the old route, invalidate pending delivery and create a fresh thread.
5. Keep raw provider IDs in protected routing storage only as needed for delivery. Use opaque namespaced IDs in gateway records. Never log tokens, callback URLs, raw payloads, text or account identifiers. Record opaque request ID, route version, outcome, duration and sanitized failure reason.

Example **operator-only** fixture for task 02. Use synthetic IDs. Store secrets outside the profile.

```json
{
  "profiles": [
    {"id":"home","tone":"warm","purpose":"Personal","workspace":"private","agents":["research"]},
    {"id":"office","tone":"concise","purpose":"Work","workspace":"team","agents":["research"]}
  ],
  "routes": [
    {"org":"o1","provider":"telegram","installation":"botA","account":"42","chat":"42","topic":"root","profile":"home","owner":"o1.p1","thread":"th1"},
    {"org":"o1","provider":"telegram","installation":"botB","account":"42","chat":"42","topic":"root","profile":"office","owner":"o1.p1","thread":"th2"}
  ]
}
```

## Work loop for every task

Run the following from PowerShell. Each numbered task depends on the preceding one through 09, including 07A and 07B before Telegram. Tasks 10–12 can each start after 09. Complete 13–15 in order after the relevant adapters pass. All paths in the task list are relative to the repository. **G** means `src/agency/gateway/` and **B** means `src/agency/butler/`. A test filename always lives in `tests/`.

1. Create the named test file or add one test case. Start with the first assertion listed. Use one case per cycle.
2. Run the command below with the task's filename. Confirm a failure for the intended missing behavior. A broken environment does not count.
3. Make the smallest change described. Re-run the same command. Require zero failures. Repeat for every listed case.
4. Run the regression block at the end. Record commands, counts and remaining failures. Review `git diff --check` and `git status --short`. If commits are authorized, stage only that task's paths and commit it separately. Stop if a permission boundary is unclear or a previously passing test fails.

```powershell
$py = '.\.venv\Scripts\python.exe'
$case = 'tests/test_channel_keys.py'
& $py -m pytest -q $case -x --tb=short
```

### 01 — Give each installation a stable namespace

Create **G**`channel_keys.py` and `test_channel_keys.py`. Begin with this test.

```python
from agency.gateway.channel_keys import channel_key

def test_installations_do_not_collide():
    def key(bot):
        return channel_key(b"fixture", "request", "o1", "telegram", bot, "42", "42", "root", "7")
    assert key("A") == key("A")
    assert key("A") != key("B")
    assert len(key("A")) <= 128
```

Minimal implementation for this test and ambiguous separator cases follows.

```python
import hashlib
import hmac
import json

def channel_key(secret: bytes, kind: str, *parts: str) -> str:
    if not secret or not parts or any(
        not isinstance(p, str) or not p.strip() for p in (kind, *parts)
    ):
        raise ValueError("missing channel identity")
    data = json.dumps([kind, *parts], separators=(",", ":")).encode()
    return "ch." + hmac.new(secret, data, hashlib.sha256).hexdigest()
```

Use a persistent dedicated secret in production. Fail closed if unavailable. Back it up separately. Test changes in organization, topic, account and key kind. Do not include text or profile version in the retry key. Compare a separate content fingerprint on replay.

### 02 — Configure profiles and bindings offline

Create **G**`profiles.py`, `scripts/configure_channel_profiles.py` and `test_channel_profiles.py`. Extend **G**`contract.py` with additive tables in the existing gateway database. Use strict Pydantic models with extra fields forbidden. Validate the example above. Restrict tone to warm, concise, playful or professional. Require known providers, nonempty approved agents and existing owned threads in the selected workspace.

* Add `channel_profiles(org, id, version, tone, purpose, workspace, agents_json)` keyed by org, id and version. Add `channel_routes(route_key PK, org, profile_id, version, owner, thread, destination, active, generation)`. Store verified delivery coordinates in a protected lookup keyed by destination. Enforce one active private route per thread. Reject duplicate routes in one import.
* Implement operator-only validate, apply, list-redacted and revoke operations. Dry run by default. Require an existing verified installation registry and approved account proof for apply. Seed those directly in fixtures. Validate all rows before one transaction. Reuse bind_account, grant_thread_access and allow_destination with opaque installation-scoped account and destination keys. Never auto-grant from inbound payloads.
* Test an invalid second row leaves zero writes, repeated apply preserves the thread, a tone edit increments version, foreign workspace fails, revocation survives reopening SQLite. Preserve legacy records. Do not edit the pilot directory yet.

### 03 — Preserve installation identity at ingress

Modify **G**`__init__.py`, **G**`telegram.py`, **B**`server.py` and create **G**`channel_ingress.py`, `test_channel_ingress.py`.

* Register by (platform, installation). Preserve old single-adapter calls when unambiguous. Reject duplicate registrations and ambiguous platform-only sends. Reject missing IDs instead of substituting unknown.
* Add private `POST /v1/channel/requests` and `GET /v1/channel/requests/{ref}`. Authenticate a dedicated installation credential with no access to local owner APIs. A trusted connector supplies verified account, chat, topic, provider event ID and text. Derive installation and org from credentials. Never accept owner, permissions, callback, style, workspace, thread, raw context or destination overrides. Public provider webhooks authenticate separately before calling this same intake function.
* Resolve the exact route, current principal, thread and destination. Deny inactive, ambiguous or unknown bindings before writes. Test two bot credentials, same sender and event, swapped credentials, forged fields, revoked route and legacy local API behavior. The server must never call the local self-binding handler for a channel.

### 04 — Return a receipt before starting work

Modify **G**`contract.py`, **G**`bridge.py`, **G**`channel_ingress.py`. Create `test_channel_receipts.py`. Keep existing synchronous admit_turn callers working.

* Extract common authorization and persistence from admit_turn. In one SQLite transaction create the request, acknowledgement and a unique inbox row keyed by request ID. Store route key, generation, profile version, event key, protected task text, deadline and state. A failure rolls back all three. Do not call the existing replay branch to start a queued task.
* Compute the request key from the verified route and provider event. Same key and fingerprint returns the original reference. Changed content returns conflict. Return HTTP 202 with opaque ref and state only after commit. Status checks must re-resolve the installation, sender and original conversation, including topic. Return indistinguishable missing/foreign errors. Filter every status, event, artifact and acknowledgement path, including legacy lookups.
* Test two concurrent submissions create one row, injected crash before commit leaves none, blocked worker does not delay the receipt, and a second bot owned by the same person cannot read it.

### 05 — Run once through the dispatcher

Create **G**`channel_jobs.py` and `test_channel_jobs.py`. Modify **G**`bridge.py`, **B**`server.py` and **B**`service.py`. Run one supervised consumer in the private Butler application lifespan. Use an atomic conditional claim, never a fire-and-forget HTTP background task.

* Move queued → claimed → submitted → completed, failed or uncertain. Recheck route and allowed specialist before dispatch. Persist a stable task key before submission. Look up that key on restart. If the dispatcher cannot reconcile a possible submission, park as uncertain for operator review. Never blindly submit twice.
* Channel turns disable thread commands, inline Forge and direct execute_task. Missing dispatcher or eligible specialist returns unavailable. Check the assigned agent and task when accepting a result. Save final state and pending delivery atomically. Never retry work because sending failed.
* Add scoped cancellation before claim. For running work record cancellation requested, suppress delivery and report cancelled only after worker confirmation. Test two consumers, restart before and after submit, revoked access, late result and failed send. Assert zero model or tool calls in adapters.

### 06 — Isolate history and memory

Modify **B**`service.py`, **B**`context.py` and **G**`bridge.py`. Create `test_channel_memory.py`.

* Pass a typed server-only scope argument. Require a bound thread and enforce local_only=True during assembly. If the engine is absent, use empty history or return unavailable. Disable sender-global recall, implicit active threads, cross-thread summaries, shared personalization and memory writes outside this scope. Check specialist-side retrieval, caches and tools too. Disable any path whose isolation cannot be demonstrated.
* Seed distinct canaries in home history, work summary and global memory. Capture assembled context and final provider payload. Only the current thread's canary may appear. Repeat across topics, two users in one room, two organizations, after restart and on engine timeout. Test writes in reverse. No fallback to broader memory.

### 07 — Make the specialist use the chosen style

Modify **G**`profiles.py`, **B**`service.py` and `src/agency/orchestrator.py`. Create `test_channel_style.py`. Trace the selected research path to its actual provider call. Start at the instruction construction near orchestrator.py line 2815. If another path builds that prompt, locate it with `rg -n 'memory_context|system_prompt' src/agency` and record the path in the handoff.

* Map warm to “Use friendly, plain language”, concise to “Lead with the answer and use short bullets”, playful to “Use a light, conversational tone” and professional to “Use formal, direct language”. Add only the approved sentence to trusted worker instructions. Keep conversation text quoted as untrusted input. Do not pass arbitrary profile prompts or widen strict execution schemas to arbitrary keys.
* Test a spy at the final provider boundary sees the chosen sentence, including after queued execution. Check forged tone fields fail. The worker's exact Unicode output, code, links and artifacts survive. Butler may format protocol receipts and escape transport syntax. It must never run a rewriting model. Mark untested specialist paths unsupported.

### 07A — Make agency tui a Butler client first

Follow the [unified terminal plan](2026-12-17-unified-agency-forge-tui.md) for the shell and launchers. T03–T05 implement the terminal work in 07A–07B. Preserve legacy Forge behavior during this phase. Only T13 switches the default after acceptance.

Modify `src/agency/cli/main.py`, `src/agency/tui/agency_app.py`, `src/agency/tui/base.py` and **B**`server.py`. Create `src/agency/tui/butler_client.py` and `test_channel_tui.py`. This is the first interactive checkpoint and needs no messaging account.

1. Test an ordinary line in AgencyApp with a mocked Butler transport. Patch Brain.ask, Brain.stream and local LLM construction to raise if called. Expect one accepted request, a visible reference, then the specialist result. Make Brain lazy for Forge or inject the chat backend. Override AgencyApp's message and status paths. Do not change Forge behavior.
2. Add a separate Butler URL setting using BUTLER_SERVER_URL, default http://127.0.0.1:8001 on loopback. Retain the existing API setting for separately authorized administration. Require secure transport remotely. Use an individual signed-in user credential from protected configuration. Never put tokens in arguments, history or output. The TUI is an untrusted human client. It must never hold an adapter credential or assert a sender.
3. Add authenticated `GET /v1/tui/profiles` and `POST /v1/tui/requests` with corresponding scoped status and cancellation routes. Resolve user, organization and approved terminal binding from authenticated identity. Accept only the selected authorized profile handle, random client request ID and text for a new ask. Delegate to the same intake and job code as 03–05. Reuse the request ID on transport retry. Do not let a generic local token select a different owner.
4. Add `agency tui --profile work`. With no selection show only permitted terminal profiles. If no match, expired session or Butler unavailable, show a clear signed-out or unavailable state. Never fall back to a local model. Reject --yolo and --model for Agency chat before setting process environment. Hide or deny /yolo and /model. Keep any legacy direct mode out of the normal Agency TUI.
5. Under Textual's headless test runner, check timeout, reconnect, duplicate submission, missing token and forged profile. Confirm zero direct model invocations. Run `& $py -m pytest -q tests/test_tui.py tests/test_forge_tui_build.py tests/test_channel_tui.py`.

### 07B — Switch terminal context without leaking results

Modify the same TUI client and AgencyApp. Add `test_channel_tui_switch.py`.

* Show organization, profile, workspace, tone and connection status in the header. Implement /profiles, /use work, /status REF and /cancel REF. Keep /status without a reference for connection health. Use scoped server data for /memory, /agents, /tasks and /evidence or disable those commands. Do not call owner-wide endpoints from a scoped session.
* Use a background Textual worker so typing continues. On switching, clear rendered transcript, input, suggestions and cached results. Cancel old view subscriptions, not the work. Tag responses with a local view generation. Discard stale responses even after switching away and back. Reauthorize before reloading from the server. Render untrusted text literally without markup or terminal escape execution.
* Test home → work during a slow home task. No home text or notification preview appears in work. Switch back and fetch the existing result once. Test two terminal sessions, revocation while connected, /clear without server deletion and restart. A terminal profile named work may reuse the Slack tone. Shared history still requires task 14.

### 08 — Connect the existing Telegram poller

Modify `src/telegram_bot.py`, `src/agency/telegram/handler.py`, `src/agency/telegram/gateway_client.py` and **G**`telegram.py`. Create `test_channel_telegram.py`.

* Run one configured poller per verified bot ID with its own credential, lock, cursor and claims database. Verify getMe against the expected installation. Never select the first available chat token. Keep private-chat and matching allowlist checks before parsing or typing. Reject groups, sender mismatch and unsupported updates safely.
* Carry update_id and topic through the private channel endpoint. Commit durable acceptance or an explicit terminal rejection before advancing the cursor. A crash after acceptance reuses the receipt. Never discard pending updates. Handle 429 with provider delay and stop on poller conflict.
* Return a short reference for long jobs. Route /status and /cancel through scoped operations. Poll for completed replies from that installation only. Reauthorize immediately before each send. Preserve topic and original reply target. Persist chunk index and returned message ID. On ambiguous send timeout mark uncertain, never resend automatically. Test long Unicode, partial delivery, wrong bot, cursor replay, restart and unavailable Butler.

### 09 — Prove the first demonstration

Create `tests/test_one_butler_two_bots.py`. Run two fake pollers and the headless Agency TUI through the actual HTTP app, SQLite store, consumer and dispatcher with a deterministic recording provider. Mock only network boundaries. Run the demonstration at the top of this plan. Verify one Butler instance, distinct threads for both bots and each terminal profile, one task per distinct event and no wrong-destination sends. Change tone while a job is queued. Existing work uses the original tone, new work uses the edit. Revoke before delivery and assert no send. Check logs for canaries and credentials. Stop here if any assertion fails.

### 10 — Slack commands

Create **G**`slack.py`, **G**`provider_http.py` and `test_channel_slack.py`. Expose only the dedicated provider HTTP app behind HTTPS, never the whole Butler server. Use bounded request bodies and timeouts. Mount `POST /hooks/slack/{installation}`. The path selects a candidate verification key only.

* Check X-Slack-Request-Timestamp within five minutes. Compare X-Slack-Signature with v0= plus HMAC-SHA256 over v0, timestamp and raw body joined by colons, using constant-time comparison. Parse form data only after verification. Match app, team, enterprise where applicable, channel and user. Reject unsupported shared installations.
* Support `/agency ask REF text`, `/agency status REF` and `/agency cancel REF`. Scope REF to route. Use a keyed digest of the signed payload for exact replay detection and REF for resubmission. Changed text under the same REF conflicts. Reply HTTP 200 with response_type ephemeral within three seconds. Acceptance requires durable commit. Otherwise say unavailable. Never save response_url or publish to the room.
* Test valid signed fixtures, stale clock, changed bytes, repeated REF with new trigger, different team, two users and a slow worker. Status returns the private result in a fresh command. Do not create a separate public delivery job.

### 11 — Discord interactions

Create **G**`discord.py` and `test_channel_discord.py`. Reuse **G**`provider_http.py` from 10 or create the same dedicated app if doing this first. Mount `POST /hooks/discord/{installation}`.

* Verify X-Signature-Ed25519 over X-Signature-Timestamp bytes followed by raw body with the configured application public key. Reject invalid signatures with 401. Answer verified type 1 PING with type 1. Accept only registered ask, status and cancel commands. Bind application, guild or DM, channel, invoking member.user.id or DM user.id and interaction ID. Reject unknown contexts.
* Within three seconds respond with type 4 and data.flags 64. Return a receipt or unavailable. Retrieve results via a fresh private status interaction. Do not persist interaction tokens. Suppress mentions and paginate long results privately. Test signed PING, invalid signature, replay, guild and DM separation, another member's reference and completion after 15 minutes.

### 12 — WhatsApp business support fixtures

Create **G**`whatsapp.py` and `test_channel_whatsapp.py`. Reuse **G**`provider_http.py`. Keep live registration disabled.

* Separate GET challenge verification from POST signature verification. Check subscription mode and configured verify token before echoing challenge. Compare X-Hub-Signature-256 to sha256= plus HMAC-SHA256 of the exact POST bytes with the app secret. Parse only after verification.
* Iterate all entries, changes and messages. Bind configured app, business account, metadata.phone_number_id and messages[].from. Use messages[].id for deduplication. Treat status events only as delivery updates. Acknowledge a batch after durable handling. Retry a partially failed batch without repeating accepted work.
* Check consent, opt-out, escalation and time since the most recent genuine customer message before each send. Hold at 24 hours and later. Never put free-form results into a template. Test two numbers with the same user, forged signature, duplicate batch, status-only event, 23h59m, 24h, opt-out and a human handoff.

### 13 — Offer owner controls

Modify `src/agency/prototype/channels_api.py`, `src/agency/tui/agency_app.py` and `src/agency/tui/butler_client.py`. Create `test_channel_controls.py`. Keep operator setup from 02 available.

* Show a redacted list of the user's authorized installations and profiles in the pilot directory and /profiles. Add /tone warm for the current terminal profile and /disconnect with confirmation. For other channels provide an owner-only edit in the authenticated management surface. Recheck edit rights on the server. Show a preview of audience, memory and workspace before applying. Keep the registry authoritative.
* Require verified proof for linking. Issue a short-lived single-use challenge bound to installation, account and signed-in owner. Confirm privately on both sides. Audit creation, edits and revocation. Test expired, reused and swapped codes, unauthorized edits, concurrent version conflict and immediate denial after disconnect. Keep organization-admin rights distinct from ordinary profile editing.

### 14 — Optional handoff between channels

Create **G**`project_shares.py` and `test_channel_project_share.py`. Modify **B**`context.py` and `src/agency/tui/agency_app.py`. Start with explicit snapshots. Do not merge transcripts.

* Example flow in the TUI — select a project note, preview the exact excerpt and target profile, confirm once and open the target thread. Store a grant with source item version, target route, organization, project, approver, expiry and revocation. Check both sides' permissions on every read and before delivery. Keep private source notes out of destination summaries and permanent recall. Make clear that already delivered text cannot be recalled.
* Test a Telegram project brief available to the authorized TUI and Discord profiles, unrelated private notes absent, cross-organization denial, expired grant and revocation during work. Never relay a reply to the source channel by default. Leave global personal memory disabled.

### 15 — Qualify each channel independently

Create `tests/test_channel_acceptance.py` and `docs/channel-runbook.md`. Record commit, test counts, skipped paths, receipt IDs without personal data, latency and recovery results. Add the registry, inbox, outbox, grants, bot cursors and separate key recovery to backup and restore exercises.

| Exercise | Pass condition |
|---|---|
| Same text and native IDs across two organizations, bots and topics | Separate histories, credentials, worker inputs and deliveries |
| Repeated update, restart and ambiguous send | One task, no blind resend, uncertain state visible |
| Change tone and then revoke during work | Next request uses new tone, revoked result stays private |
| Slow worker, offline Butler and missing permission | Prompt truthful status, no direct execution |
| TUI switch during a reply, malicious markup, reconnect | No wrong-profile output or terminal control effects |
| Signed Slack and Discord requests with slow model | Private acknowledgement within three seconds including persistence |
| WhatsApp opt-out, window expiry and status events | No unauthorized message or accidental task |

Enable one installation at a time only after the [production release gates](2026-12-16-production-readiness.md) and an authorized private live trial. Test the TUI first, then one Telegram bot, then two, then Slack and Discord, then an eligible WhatsApp business use. On leakage or duplicate effects disable that installation, pause delivery, preserve receipts, reconcile uncertain jobs and restore the previous compatible configuration. Never fall back to shared credentials. Single-host success does not establish cloud tenant isolation or multi-replica safety.

## Regression block and handoff

Run against a disposable test configuration. Include each existing test listed below and every new file created so far. Require exit code zero after each command. Inspect skips. The full production matrix remains mandatory for release.

```powershell
$py = '.\.venv\Scripts\python.exe'
$baseline = @(
  'tests/test_gateway_contract.py', 'tests/test_gateway_bridge.py',
  'tests/test_gateway_router.py', 'tests/test_gateway_telegram_adapter.py',
  'tests/test_butler_gateway_boundary.py', 'tests/test_butler_gateway_http.py',
  'tests/test_telegram_gateway_plan1c.py', 'tests/test_durable_channels.py',
  'tests/test_ui_spec_channels.py', 'tests/test_butler_thread_transport.py',
  'tests/test_tui.py', 'tests/test_forge_tui_build.py'
)
$added = @(Get-ChildItem tests -File | Where-Object {
  $_.Name -like 'test_channel_*.py' -or $_.Name -eq 'test_one_butler_two_bots.py'
} | Select-Object -ExpandProperty FullName)
& $py -m pytest -q @baseline @added --tb=short
if ($LASTEXITCODE -ne 0) { throw 'Regression suite failed' }
& .\.venv\Scripts\ruff.exe check src/ tests/
if ($LASTEXITCODE -ne 0) { throw 'Lint failed' }
& .\.venv\Scripts\ruff.exe format --check src/ tests/
if ($LASTEXITCODE -ne 0) { throw 'Format failed' }
git diff --check
```

**Copy into the coding agent**

> Read docs/plans/2026-12-16-one-butler-many-channels.md. Implement task 01 only, using the work loop. Use fake data. No live providers or service restarts. Show the failing test, minimal change, passing tests, regression result and changed paths. State what is still unverified. Stop before 02. For each later session substitute the next task number, including 07A and 07B.

