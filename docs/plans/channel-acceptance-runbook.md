# Channel acceptance runbook

Per-channel acceptance for the channel adapters that exist in this tree
(telegram, slack, discord, whatsapp), following task 15 of
[2026-12-16-one-butler-many-channels.md](2026-12-16-one-butler-many-channels.md)
("Qualify each channel independently") and its exercise table.

**Status of this revision: offline checks done; every owner-only live check is
NOT RUN.** No live trial has happened, so this document records no live receipt,
latency or recovery result. It defines what each one must prove and the exact
evidence it must leave behind.

## Qualification rule

1. **One channel, one proof.** Qualification is per adapter and per
   installation. The shared ingress, jobs and receipt suites prove the pipeline
   every channel uses; they never prove that a provider's signature check,
   identity binding, acknowledgement window or delivery path works. Evidence is
   never copied from one channel to another - not even between Slack and
   Discord, which share `provider_http.py`.
2. **Offline is not qualified.** An offline suite passing means the adapter's
   logic is provable without a provider. A channel is qualified only when every
   live check in its own section has an evidence record with a `PASS` verdict.
3. **Live checks are owner-only.** They need real provider credentials, a
   public HTTPS endpoint, an authorized private test conversation and owner
   approval. None of those exist in this environment, which is why every live
   row is `not run`.
4. **One installation at a time.** Enable in the plan's order: TUI first, then
   one Telegram bot, then two, then Slack and Discord, then an eligible
   WhatsApp business use - and only after the production release gates and an
   authorized private live trial.
5. **Stop rule.** On leakage or duplicate effects: disable that installation,
   pause delivery, preserve receipts, reconcile uncertain jobs and restore the
   previous compatible configuration. Never fall back to shared credentials.
   Single-host success does not establish cloud tenant isolation or
   multi-replica safety.

## Adapter registry (machine-checked)

Channel adapters are the provider modules at `src/agency/gateway/<provider>.py`.
Every module in that package that is not shared infrastructure is a channel
adapter and has a row here. `tests/test_channel_acceptance.py` fails when a
module is added without a row, when a row outlives its module, or when a row
names a different module path - so a new channel cannot ship without being told
to prove itself separately.

| Adapter | Module | Offline | Live |
| --- | --- | --- | --- |
| telegram | `src/agency/gateway/telegram.py` | done | not run |
| slack | `src/agency/gateway/slack.py` | done | not run |
| discord | `src/agency/gateway/discord.py` | done | not run |
| whatsapp | `src/agency/gateway/whatsapp.py` | done | not run |
| project_shares | `src/agency/gateway/project_shares.py` | done | not run |
| lease_recovery | `src/agency/gateway/lease_recovery.py` | done | not run |

`Offline` = the offline-provable checks below pass for that adapter.
`Live` = the owner-only checks in its section; `not run` until each has an
evidence record.

Shared infrastructure in the same package (not adapters, no row): `__init__.py`,
`bridge.py`, `channel_controls.py`, `channel_ingress.py`, `channel_jobs.py`,
`channel_keys.py`, `contract.py`, `lease_recovery.py`, `profiles.py`, `provider_http.py`,
`webhook.py`.

## Evidence record

Every live check produces exactly one record, kept with the operator's release
evidence (never secrets in this repository). The redacted summary is copied into
this runbook next to the check ID.

```
Channel / installation:   <adapter> / <operator-chosen name, never a credential>
Provider identity:        <bot id | team+app id | application id | phone_number_id>
Commit under test:        <40-char git SHA>
Check ID:                 <TG-n | SL-n | DC-n | WA-n | X-n>
Date / operator:          <ISO date> / <named owner or role>
Request:                  <command or canary text>
Native event ID:          <update_id | REF | interaction id | messages[].id>
Receipt ID:               ch.<...>          (no personal data)
Task / worker ID:         <id, or none>
Latency:                  <ms, provider request received -> durable receipt committed>
Provider answer:          <HTTP status and body shape; no credential>
Recovery:                 <restart/retry; cursor before -> after; duplicate sends>
Log check:                <token/secret and canary absent; response_url absent>
Verdict:                  PASS | FAIL | UNCERTAIN
```

Rules:

- Use a canary text such as `ch15-canary-<random>`; never personal data, never a
  real customer message.
- Never record a token, signing secret, app secret, private key, phone number or
  full provider user ID. Native event IDs and `ch.` receipt IDs are allowed.
- Latency is measured from the provider request arriving to the receipt being
  durably committed (and, for Slack/Discord, the private response being sent).
- Recovery records the cursor before and after, and whether any reply was sent
  twice.
- `UNCERTAIN` is never a pass. A missing record is never a pass.

## Offline evidence (done)

Recorded on branch `ch15-acceptance` (based on `main` at `df1d2d7`),
2026-12-20, with the repository's test environment.

```
& $py -m pytest -p no:cacheprovider -q tests/ -k "channel"
316 passed, 0 failed, 0 skipped
```

That is the base-commit result (314) plus the two tests in
`tests/test_channel_acceptance.py`, which keep this registry honest.

The `-k "channel"` subset also matches channel-named tests outside the files
below (for example `tests/test_durable_channels.py`). The dedicated channel
suites, collected separately:

### Per-adapter suites

| File | Tests | Proves (summary) |
| --- | --- | --- |
| `tests/test_channel_telegram.py` | 47 | Update normalization (update_id, topic, private-chat and sender match, malformed IDs rejected), installation-scoped gateway client (verified fields only, replay, 4xx/429/5xx/network outcomes), handler routing through the channel (never the message API), group/uninvited denial, scoped /status, poller cursor (accept, pending on unavailability, rate-limit delay, crash replay), `getMe` installation match, one durable job per turn, two bots separate |
| `tests/test_channel_slack.py` | 34 | Signed commands admitted durably; stale timestamp, changed bytes, missing/malformed signature, wrong installation and wrong identity rejected before writes; REF replay converges, changed text conflicts; two users separate; private status/cancel never cross routes; only the Slack hook is exposed; bounded bodies; private usage/denial; two-sided timestamp window; `response_url` never parsed; slow worker never delays the private ack |
| `tests/test_channel_discord.py` | 49 | Signed PING answered (invalid signature rejected); tampered bytes, wrong key, wrong installation and wrong application rejected; durable ask admission; interaction replay one request, changed text conflicts; guild and DM separate; two users separate; private status after the 15-minute token lifetime; another member's reference unreadable; cancel once; private paging; private usage/malformed bodies; only the Discord hook exposed; bounded bodies; slow worker never delays the ack |
| `tests/test_channel_whatsapp.py` | 17 | Challenge echoed only for the configured token; forged/tampered signatures rejected before parsing over exact bytes; two numbers with the same user separate; duplicate batch replays; status-only events are delivery updates, never tasks; bounded typed messages; business account and phone number must match; partial batch retry without repeating accepted work; oversized body rejected; handling time-bounded; 24-hour window boundary (23h59 send, 24h hold), no genuine customer message holds, opt-out/handoff/no consent hold inside the window |

### Shared pipeline suites (apply to every adapter, qualify none alone)

| File | Tests | Proves |
| --- | --- | --- |
| `tests/test_channel_ingress.py` | 25 | Router keyed by platform and installation; forged owner/installation/thread/destination/permission/style/workspace overrides rejected; revoked route and unknown bindings denied before writes; replay stable, changed content conflicts; topic is part of route identity; installation bearer cannot use the local owner API; routes off by default; registry duplicates rejected |
| `tests/test_channel_keys.py` | 4 | Installation-scoped keys never collide; key varies with every identity part; ambiguous separators cannot collide; missing identity fails closed |
| `tests/test_channel_receipts.py` | 9 | Request, ack and inbox commit atomically before the 202; concurrent submissions make one row; a blocked worker does not delay the receipt; status denied after revoke, rebind or topic change; replay returns the original reference |
| `tests/test_channel_jobs.py` | 26 | One job per event, claimed once by two consumers; final state and delivery commit atomically; failed send never reruns the work; cancel semantics including in-flight and terminal; restart before/after submit recovers exactly once; unreconcilable submission parked uncertain; late result suppressed; real dispatcher path and supervised consumer |
| `tests/test_channel_profiles.py` | 14 | Dry run default; apply needs a verified registry and account proof; zero writes on an invalid row; repeated apply preserves the thread; tone edit bumps version; revocation survives reopen; one active private route per thread; redacted listing |
| `tests/test_channel_controls.py` | 13 | Owner-scoped inspect/pause/resume/revoke over HTTP; foreign and unknown indistinguishable; bearer and admin scope required; state survives reopen |
| `tests/test_channel_style.py` | 10 | Closed tone table; profile tone reaches the scope and output; forged tone never reaches the provider; tone cannot widen scope |
| `tests/test_channel_memory.py` | 18 | Thread-scoped memory only; other topics and organizations never leak; restart keeps isolation; writes never escape the thread; local-only assembly |
| `tests/test_channel_tui.py` | 7 | One admitted request executed once; forged profile never becomes a binding; timeout is uncertain and never retried; no local LLM calls |
| `tests/test_channel_tui_switch.py` | 11 | A-B-A stale responses cannot modify the new screen; revoke during a request fences the result; reconnect reaches ready; lock discards history; scope-limited references; no wrong-profile output |
| `tests/test_channel_first_demonstration.py` | 1 | One verified turn runs once and delivers a matching receipt |

## Cross-channel live exercises

The plan's exercise table, run once per channel (each channel's own record;
never shared). The per-channel sections list these by reference:

- **X1 - Two organizations, two installations, same text and native IDs.**
  Pass: separate histories, credentials, worker inputs and deliveries; a canary
  from one side is absent from the other.
  Evidence: two installation names, two thread IDs, canary search result.
- **X2 - Repeated event, restart, ambiguous send.**
  Pass: one task, no blind resend, uncertain state visible.
  Evidence: native event ID twice, one request ID, cursor before/after, send
  count, receipt state (`uncertain` when ambiguous), operator reconciliation.
- **X3 - Change tone, then revoke during work.**
  Pass: the next request uses the new tone; the revoked result stays private.
  Evidence: profile version before/after, receipt state, zero sends after
  revoke.
- **X4 - Slow worker, offline Butler, missing permission.**
  Pass: prompt truthful status, no direct execution.
  Evidence: status text, receipt state, worker task absent or pending, no
  provider call for a denied request.
- **X5 - TUI switch during a reply, malicious markup, reconnect.**
  This exercise belongs to the terminal client surface, not to a provider
  adapter: it is proven offline by `tests/test_channel_tui_switch.py` (11
  tests) and needs its own owner trial. It is listed so no adapter's live
  trial silently claims it.
- **X6 - Signed request with a slow model.**
  Pass (Slack, Discord): private acknowledgement within three seconds
  including persistence. Telegram long-polls instead of acking HTTP; WhatsApp
  acknowledges after durable handling.
  Evidence: provider request timestamp, response timestamp, receipt commit
  timestamp, inbox row.
- **X7 - Opt-out, window expiry, status events.**
  WhatsApp-specific; other channels have no template/window model.
- **X8 - Backup and restore.**
  Pass: the gateway store (bindings, thread access and destinations, requests,
  events, delivery acks, metrics, drafts, profiles, routes, coordinates,
  workspace threads, account proofs, inbox), the bot cursor store and the
  channel identity secret are backed up and restored; key recovery is
  separate; a pending event replays exactly once.
  Evidence: backup checksum, restored row counts, cursor value, one replay, no
  duplicate send.

## Telegram

Surfaces: `src/agency/gateway/telegram.py` (update normalization and structured
receipt), `src/agency/telegram/` (handler, gateway client, config, poll state)
and `src/telegram_bot.py` (the single long poller).

Prerequisites (owner-only): real `TELEGRAM_BOT_TOKEN`, an allowlisted private
chat (`TELEGRAM_ALLOWED_USER_IDS`), a dedicated `TELEGRAM_POLL_DB_PATH`, an
owner API token file (`AGENCY_API_TOKENS`), the channel identity secret, a
running Agency server and one supervised poller
(`scripts/run_telegram_bot.py --check` preflights without consuming updates;
`scripts/check_telegram_connection.py` is read-only). Confirm no webhook is set
and no other host polls the same bot.

| Check | Exercise | Pass condition | Evidence required |
| --- | --- | --- | --- |
| TG-1 | Identity and single poller | `getMe` matches the expected installation; no webhook; one poller holds the bot | Bot ID and username (token redacted), `getWebhookInfo` URL empty and pending count, poller host/PID and lock |
| TG-2 | Private admission, group denial | One allowlisted private text makes exactly one task; a group or uninvited sender makes none | `update_id`, receipt ID, task ID, denial log line (no token) |
| TG-3 | Topic fidelity | `message_thread_id` is preserved on the receipt and the reply | Topic ID, receipt topic, reply `message_thread_id` |
| TG-4 | X2 - replay and restart | Restart after acceptance re-delivers the update: same receipt, one task, no second reply | Cursor before/after, request ID, provider send count |
| TG-5 | X2 - ambiguous send | A send timeout leaves the receipt `uncertain`; nothing is resent automatically | Receipt state, message count, operator decision |
| TG-6 | Rate limit | A 429 waits for the provider delay and keeps the update pending; nothing is lost | `retry_after`, timestamps, cursor unchanged until accepted |
| TG-7 | X3 - tone then revoke | Next request uses the new tone; the revoked result is never delivered | Profile version before/after, receipt state, zero sends after revoke |
| TG-8 | X1 - two bots, two orgs | Same text and update pattern: separate credentials, threads, histories and deliveries | Two installation names, two thread IDs, canary absent cross-side |
| TG-9 | X4 - slow/offline/denied | Truthful pending, unavailable or denied status; no direct execution | Receipt state, status text, worker task absent, no provider call |
| TG-10 | X8 - backup and restore | Registry, inbox, pending delivery, grants, bot cursor and key recovery restored; pending update replays once | Backup checksum, restored counts, cursor, one replay, no duplicate |

## Slack

Surfaces: `src/agency/gateway/slack.py`; the hook is
`POST /hooks/slack/{installation}` mounted by
`provider_http.create_provider_app`. No launcher for the provider app is
committed, so composing it and exposing it behind HTTPS is owner-only work.

Prerequisites (owner-only): Slack app with an `/agency` slash command, its
signing secret, a public HTTPS URL that reaches only the provider app, a
workspace install, an owner API token, an operator-bound route (profile import),
the channel identity secret and the gateway store.

| Check | Exercise | Pass condition | Evidence required |
| --- | --- | --- | --- |
| SL-1 | Endpoint isolation | Only provider hooks are reachable on that host; unknown installation 404; wrong signature 401; no Butler route answers | Request paths and statuses, including one Butler path refused |
| SL-2 | Signature freshness | Valid signed command accepted; stale timestamp, changed bytes and missing headers rejected before writes | Timestamps, statuses, zero inbox rows for rejects |
| SL-3 | Identity binding | App, team and enterprise must match the installation; shared/enterprise installs refused | `team_id`/`app_id` and the 401 |
| SL-4 | X6 - ask admission and 3 s ack | `/agency ask REF canary` answers ephemeral within 3 s including persistence | Slack request timestamp, response timestamp, receipt ID, inbox row, task ID |
| SL-5 | X2 - REF replay and conflict | Same REF and text: one request. Same REF, changed text: conflict message, still one row | Two responses, one inbox row, request ID |
| SL-6 | Status and cancel | A fresh `/agency status REF` returns the private result; cancel records once | Response text with state, `cancel_requested` |
| SL-7 | X6 - slow worker | Ack within 3 s with a slow model; result later through status | Latency, receipt state |
| SL-8 | Privacy | Nothing is published to the room; `response_url` is never used or stored | Channel transcript (ephemeral only), log grep for `response_url` and the secret: absent |
| SL-9 | X1 - two users, two orgs | Separate route-scoped requests; one user cannot read the other's REF | Two REFs, two requests, cross-read denial |
| SL-10 | X3 - tone then revoke | Next request uses the new tone; revoked result stays private | Profile version, receipt state, zero sends after revoke |
| SL-11 | X4 - slow/offline/denied | Truthful status, no direct execution, no unhandled 500 | Status text, receipt state, no provider call for denied work |
| SL-12 | X8 - backup and restore | Same store list as TG-10 plus the Slack installation identity | Backup checksum, restored counts, one replay, no duplicate |

## Discord

Surfaces: `src/agency/gateway/discord.py`; the hook is
`POST /hooks/discord/{installation}` mounted by
`provider_http.create_provider_app`. No launcher is committed.

Prerequisites (owner-only): Discord application, Ed25519 public key, HTTPS
interactions endpoint URL, registered `ask`/`status`/`cancel` commands, guild and
DM test contexts, owner API token, operator-bound route, channel identity
secret and gateway store.

| Check | Exercise | Pass condition | Evidence required |
| --- | --- | --- | --- |
| DC-1 | Endpoint verification | A signed PING from the developer portal gets `200 {"type": 1}`; invalid signature 401 | Timestamp, status, body |
| DC-2 | Command surface | Only registered commands are accepted; anything else gets private usage | Command names, reply shape |
| DC-3 | Guild vs DM separation | Same user and text in a guild and a DM: separate routes and histories | Two topics, two routes, two receipts |
| DC-4 | Ask admission and ephemerality | Type 4 with `flags: 64` and `allowed_mentions.parse: []`; the interaction token is never stored | Receipt ID, response JSON shape, store grep for the token: absent |
| DC-5 | Status after token lifetime | The result is readable through a fresh status interaction after 15+ minutes | Two timestamps, request ID, state |
| DC-6 | Private paging | A long result pages privately; the page option works; nothing public | Page headers, flags 64, page count |
| DC-7 | Another member's reference | Unreadable from a different user | Reference, denial text, no result |
| DC-8 | X6 - slow worker | Private ack within 3 s with a slow model | Latency, receipt state |
| DC-9 | X2 - interaction replay | Same interaction ID: one request. Changed text: conflict | Two requests, one row |
| DC-10 | X3 - tone then revoke | Next request uses the new tone; revoked result stays private | Profile version, receipt state, zero sends |
| DC-11 | X4 - slow/offline/denied | Truthful status, no direct execution | Status text, receipt state |
| DC-12 | X1 - two orgs, two app installations | Separate histories, credentials and deliveries | Two installation names, canary absent cross-side |
| DC-13 | X8 - backup and restore | Same store list as TG-10 plus the Discord installation identity | Backup checksum, restored counts, one replay, no duplicate |

## WhatsApp

Surfaces: `src/agency/gateway/whatsapp.py`; GET challenge and POST webhook at
`/hooks/whatsapp/{installation}`, mounted by the operator on the provider app.
Fixture-only: live registration stays disabled until an eligible business use
is approved.

Prerequisites (owner-only): Meta app with the WhatsApp product, a test business
number, verify token, app secret, webhook subscription, owner API token,
operator-bound route, consent/opt-out state and the gateway store.

| Check | Exercise | Pass condition | Evidence required |
| --- | --- | --- | --- |
| WA-1 | Subscription challenge | Correct `hub.mode` and token echo the challenge; a wrong token is 403 and persists nothing | Query (token redacted), status, body, zero rows |
| WA-2 | Raw-body signature | Forged or tampered POST is 401 before parsing; the exact bytes verify | Status, zero rows, signature header shape (not value) |
| WA-3 | Installation binding | Business account and phone number must match; a mismatch is 403 | `phone_number_id` (redacted form), status |
| WA-4 | X2 - duplicate batch | A retried batch replays accepted work; one task per message ID | `messages[].id`, receipt IDs, task count |
| WA-5 | X7 - status events | Delivery statuses update delivery only, never create tasks | Status payload shape, zero new requests |
| WA-6 | X1 - two numbers, same user | Separate routes, histories and receipts | Two installations, two routes, canary absent cross-side |
| WA-7 | X7 - 24-hour window | At 23h59 a free-form reply is allowed; at 24h, without a genuine customer message, after opt-out, during handoff or without consent the result is held and never put into a template | Message timestamps, plan reason (`ok`, `template_required`, `opt_out`, `human_handoff`, `no_consent`), send count |
| WA-8 | Partial batch retry | The provider is told to retry (503); accepted messages do not run twice | Receipt IDs before/after, task count |
| WA-9 | Consent and opt-out persistence | A restart keeps the opt-out; no send afterwards | Stored state before/after restart, zero sends |
| WA-10 | X3 - tone then revoke | Next request uses the new tone; revoked result stays private | Profile version, receipt state, zero sends |
| WA-11 | X4 - slow/offline/denied | Truthful status, no direct execution | Status text, receipt state |
| WA-12 | X8 - backup and restore | Same store list as TG-10 plus the WhatsApp installation identity and consent state | Backup checksum, restored counts, one replay, no duplicate |

## Skipped paths in this revision

- Every live check above (TG-1..10, SL-1..12, DC-1..13, WA-1..12, X5 owner
  trial): no provider credentials, no public HTTPS endpoint, no authorized
  private live trial. None is marked pass.
- No launcher exists for the Slack/Discord/WhatsApp provider app, so even a
  credentialled owner must compose it; that wiring is part of the trial, not of
  this repository.
- Multi-replica and cloud tenant isolation are outside this runbook (single
  host only); the plan's production readiness gates own them.

## Remaining risk

- Offline suites use fakes and a deterministic model; they prove control flow,
  not provider behavior (retry timing, real signature headers, real
  acknowledgement deadlines).
- The provider app's timeout backstop answers "unavailable" rather than
  hanging; a live provider retry is what actually reconciles it, and REF /
  interaction ID / message ID convergence is only proven offline until X2 runs.
- Telegram is the only adapter with a live poller in the tree; its cursor,
  offset-regression and competing-poller behavior are proven with fake
  transports only.
- Receipt IDs, latency and recovery results are intentionally blank until an
  owner runs the checks; filling them without a real trial would be a false
  qualification.
