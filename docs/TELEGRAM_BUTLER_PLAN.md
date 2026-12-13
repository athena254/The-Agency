# Telegram ↔ Butler — Production Plan

**Status:** Research + plan only. No code changed, no poller started, no Telegram
message sent, no service restarted, nothing committed by this task.
**Date:** 2026-12-10 · **Repo HEAD observed:** `4f65968` (working tree dirty under
`src/` + `tests/` — see §1.8) · **Live probes:** read-only `getMe` / `getWebhookInfo`
only (token loaded in-process from `.env`, never printed).
**Companion docs:** `docs/SPEC_L2_TELEGRAM_BETA.md`, `docs/BETA_GAPS.md` (B-01…B-18),
`docs/CURRENT_STATE.md`, `docs/LIVE_TEST_MATRIX.md` (LT-15/16, BUG-5),
`docs/DEPLOYMENT.md`.

> Convention below: `file:line` evidence is against the working tree at time of
> writing. "Nonbeta" = `AGENCY_BETA_MODE` not true — the mode the supported launcher
> actually runs today (`scripts/run_telegram_bot.py:73` forces `AGENCY_BETA_MODE=0`,
> `docs/DEPLOYMENT.md:32` says keep `0`). "Beta" = opt-in gated mode. The distinction
> matters because **most hardening exists only in beta mode**, which is not the
> deployed mode.

---

## 0. Live probe summary (read-only, this task)

| Probe | Result |
|---|---|
| Telegram bot process running? | **No.** No `python`/process command line matching `telegram`/`run_telegram_bot` (Telegram Desktop client itself is running — unrelated). Running Agency processes: API `:8000`, Butler `:8001`, pilot `:47110`, prototype e2e `:8300`, forge MCP stdio — **no poller**. |
| `getMe` | ok. `id=8682638865`, `is_bot=true`, `first_name="Remex"`, `username="RemexMemorybot"`, `can_join_groups=true`, `can_read_all_group_messages=false` (BotFather privacy mode **on**: in groups the bot only sees commands, @mentions, replies), `supports_inline_queries=false`, `can_connect_to_business=false`, `has_main_web_app=false`. |
| `getWebhookInfo` | ok. `url` **absent** (no webhook set), `pending_update_count=0`, `last_error_date/message` absent, `has_custom_certificate=false`. Consistent with "no poller, nothing queued server-side right now" — **not** proof no update was ever missed (Telegram retains unconfirmed updates ~24h only while a poller confirms them; @UNVERIFIED beyond this instant). |
| Token in `.env` | Present, non-empty (length only checked; value never printed). `AGENCY_BETA_MODE`, `TELEGRAM_ALLOWED_USER_IDS`, `TELEGRAM_WEBHOOK_URL`, `AGENCY_API_TOKENS` are **absent** from `.env` (28 keys total; names only inspected). |
| Canonical launcher preflight | `scripts/run_telegram_bot.py --check` **fails today**: `RuntimeError: src tree 76419ccc… does not match the verified revision` (`scripts/run_telegram_bot.py:50-51`; pin at `:36-37` is stale vs HEAD) and the tree is dirty under `src/`/`tests/` (would fail `:54-55` next). The one supported start command cannot start the bot as-is. |
| `desktop_app` supervision of Telegram | **None.** Zero `telegram` matches in `src/agency/desktop_app.py`; children are API/Butler/Pilot only (`:813-834`), frozen `--serve` targets only `api|butler|pilot` (`:679-712`), `ENV_TEMPLATE` (`:91-125`) and `_PROPAGATED_ENV_KEYS` (`:143-152`) contain no `TELEGRAM_*` at all. Packaged `Agency.exe` cannot run the bot today. |

Transport today (when started): **long-polling**, `getUpdates(timeout=30)`
(`src/telegram_bot.py:262-265`), no webhook (webhook code exists but is unused by the
launcher, which pops `TELEGRAM_WEBHOOK_URL` at `scripts/run_telegram_bot.py:74`; live
`getWebhookInfo` confirms no URL server-side). Deps: **httpx ≥0.27**
(`pyproject.toml:25`) hand-rolled adapter — **no `python-telegram-bot`** anywhere in
`pyproject.toml:15-35`. That is fine and arguably preferable (small surface, existing
token-redaction tests); the plan does not budget a library migration.

---

## 1. Current-state inventory

### 1.1 End-to-end flow (polling path, the live one)

```
Telegram servers
  └─ getUpdates (long-poll 30s)          src/telegram_bot.py:262-265
       └─ TelegramBot._poll_batch        src/telegram_bot.py:259-356
            ├─ _extract_update_id       :49-58   (malformed → skip, warn)
            ├─ dedupe vs _seen/_offset  :291-293 (in-memory only, nonbeta)
            ├─ handler.handle_update    :300     (nonbeta)
            │    └─ TelegramHandler._handle_update  telegram/handler.py:244-437
            │         ├─ deterministic: /proposals|creation-attempt → refusal  :326-333
            │         ├─ /name (profile store)                       :352-361
            │         ├─ /start /help /whoami /status /agents        :362-366 → _system_answer :523-574
            │         ├─ /research → orchestrator research agent     :375-380 → _handle_research :460-496
            │         ├─ thread cmds /new /threads /switch /current  :390-412 (private nonbeta only)
            │         ├─ unknown slash → deterministic reply         :413-417
            │         └─ else → ButlerService.handle_message         :422-427 → _call_butler :439-458
            │              └─ Butler.handle_message_turn  butler/service.py:500-704
            │                   ├─ audit butler.request                :550-556
            │                   ├─ thread commands (if enabled)        :557-563
            │                   ├─ memory recall (thread or sender)    :577-588
            │                   ├─ fast-path keyword route OR route()  :596-605
            │                   │     route(): decision(10s) → LLM(10s) → keyword  :989-1060
            │                   ├─ execute (shielded, 60s deadline)    :625-648
            │                   ├─ persona framing (non-fast only)     :660-671
            │                   ├─ audit butler.handle_message         :673-684
            │                   └─ persist turn to thread/memory       :685-696
            ├─ send reply via adapter.send_message   handler.py:433 (inside handle)
            └─ advance offset ONLY on ok/ignored/rejected  telegram_bot.py:315-340
                 └─ _persist_offset (beta: SQLite; nonbeta: no-op)    :189-206
```

Key structural fact: the bot constructs its **own in-process**
`AgencyOrchestrator` + `ButlerService` (`src/telegram_bot.py:118-120`) — Telegram
traffic does **not** go through the HTTP Butler on `:8001`. LT-15/16 latency
(`docs/LIVE_TEST_MATRIX.md:82-83`, 16019/15983 ms, BUG-5 `:187-195`) was measured on
HTTP `:8001`; the in-process path runs the same `handle_message_turn` code, so the
latency class carries over, but the exact in-process number is **@UNVERIFIED**
(no poller was started in this task, by instruction).

Webhook path (`src/agency/telegram/server.py`, unused by launcher): FastAPI
`POST /telegram/webhook` (`:58-76`) → secret check → `handler.handle_update(body)`.
`create_app` builds a handler **without a Butler** (`:28-31`), so webhook chat falls
back to `DemoAgent` and `/research`/`/agents` answer "Butler not running."
Known gap B-12 (`docs/BETA_GAPS.md:20`).

Beta polling path (exists, not the deployed mode): `_handle_polled_update`
(`handler.py:174-238`) requires the in-process polling marker object (`:180-188` —
JSON can never forge provenance), durable budget reservation keyed
`(bot_id=sha256(token), update_id)` *before* any reply (`:209-220`,
`budget_store.py`), model paths hard-disabled (`:226-228`, `:282-288`), deterministic
commands only. `BetaRateLimiter` (`rate_limit.py`) is **standalone and not wired**
into the handler (exported at `telegram/__init__.py:6`).

### 1.2 Transport, offset, dedupe

| Aspect | Beta | Nonbeta (today's deployed mode) |
|---|---|---|
| Long-poll | `getUpdates(timeout=30)`, read-timeout padded `timeout+15` (`adapter.py:141-148`) | same |
| Offset storage | SQLite `telegram_poll_state` at operator path, **refuses to start without it** (`telegram_bot.py:137-150`, `_open_poll_db :161-187`) | **None.** `_open_poll_db` only called in beta (`:137`); `_persist_offset` no-ops when `_poll_conn is None` (`:196-197`); `_offset`/`_seen` are memory-only (`:132-133`) |
| Commit timing | After handler returns (reply already sent) → at-least-once; crash between send and commit ⇒ duplicate reply (documented `:192-194`) | Same timing, but commit is to RAM only ⇒ **restart replays** every not-yet-confirmed update Telegram still holds |
| Advancing statuses | `ok|ignored|rejected` (`:39`, `:316`); `error`/exception ⇒ backoff, offset kept, redelivery (`:301-354`) | same |
| Dedupe | Durable budget ledger: duplicate `(update_id)` → `BETA_REPLAY` notice, no re-execution (`handler.py:213-215`, `budget_store.py:260-265`); 48h retention (`budget_store.py:27`) | In-memory `_seen` set capped 1000 (`telegram_bot.py:45`, `:335-340`) — lost on restart |
| Competing poller (409) | Detected (`_is_poll_conflict :61-68`), logged safe, **poller stops** (`:267-275`, `:369-370`) — correct: never fight invisibly | same |
| Malformed update_id | Skipped with warning, not advanced (`:288-290`) — if a batch were *only* malformed, offset never moves and the same batch redelivers every loop (**@UNVERIFIED** spin risk) | same |
| Backoff | `min(2^min(failures,5), 30s)` (`:256-257`), applied on transport + handler + persist failures; reset on success (`:355`). **No `Retry-After` parsing** (error body discarded, §2) | same |

### 1.3 Auth model — the critical asymmetry

- **Beta:** fail-closed. Nonempty positive-int `TELEGRAM_ALLOWED_USER_IDS` required
  at config construction (`config.py:95-105`, parser `:39-51`); private chat only,
  `chat.id == from.id`, length cap — all *before* any side effect
  (`handler.py:143-168`); rejected senders get **no reply at all** (tests pin this,
  `test_beta_telegram_admission.py:187`).
- **Nonbeta (deployed):** `allowed_user_ids` is enforced **nowhere** — single use is
  `handler.py:161` inside `_beta_rejection_reason`. Nonbeta checks only an optional
  `allowed_chat_ids` list (`handler.py:303-304`), default empty ⇒ allow-all.
  `config.py:106-112` even defaults the nonbeta allowlist to empty and ignores the
  env var. ** anyone who finds `@RemexMemorybot` can chat, burn LLM budget, write
  memory, and run `/research`** (web tool loop, `handler.py:368-380`). `getMe`
  `can_join_groups=true` widens this to groups (privacy mode limits *visibility*,
  not who can mention it).
- Sender identity otherwise sound: stable numeric `telegram:{user_id}` scope
  (`handler.py:297`), bool/non-int/≤0 IDs rejected (`:295-296`), usernames never
  authority. Group scope `telegram:chat:{chat_id}:user:{user_id}` (`:310`) keeps
  group histories separate from private; thread commands private-only (`:390-412`,
  `:54`); `commands_enabled` only for private nonbeta (`:426`). Decay note:
  `OwnerAuthenticator.authenticate_telegram` exists but is **not wired to any
  ingress** (`docs/CURRENT_STATE.md:131`) — handler's numeric check *is* the auth.
- Legacy HTTP posture (for contrast, not on the Telegram path): Butler/API deny
  unverified authority with 503 (`butler/server.py:255-283`); authed API routes
  503 unless `AGENCY_API_TOKENS` points at a token file (`api/auth.py:12-13,43`).
  Telegram-in-process bypasses both — by design today, but it means Telegram
  hardening cannot lean on the HTTP gate story.

### 1.4 Commands, media, scope binding

- Deterministic, no-model: `/start /help /whoami /status /agents /name`
  (`handler.py:362-366,352-361,523-574`), `/proposals|/propose-agent*` →
  creation-disabled (`:326-329`), plain-English creation regex → same refusal
  (`:59-65,:330-333`). Thread: `/new /threads /switch /current` via Butler
  `commands_enabled` private-only (`:390-412`). Unknown slash → deterministic text,
  never LLM (`:413-417`, `_KNOWN_NONBETA_COMMANDS :36-53`). Menu registered at
  startup via `setMyCommands`, mode-filtered (`telegram_bot.py:74-86,:152-159,:221-226`;
  failure cosmetic-only). **Hardcoded bot username** `_THIS_BOT_USERNAME=
  "remexmemorybot"` (`handler.py:31`) drives `@suffix` normalization (`:75-117`) —
  correct today, brittle if the bot account ever changes.
- `/research <topic>`: bypasses Butler routing, calls orchestrator research agent
  directly (`:460-496`), honest timeout/failed mapping (`:484-487`), reply via
  `_send_long` (3800-char chunks, `:498-501`).
- Media/other update types: **none.** Only `update.message.text` is read
  (`handler.py:256,293`); photo/document/voice/sticker/callback_query/
  edited_message/channel_post all fall to `ignored` (`:289-300`) with **zero user
  feedback**. (Telegram alone sends text ≤4096 chars, so the missing length check
  in nonbeta is mostly benign; Butler truncates at 8000 anyway,
  `butler/service.py:530-536`.)
- Scope/thread binding: private ⇒ `telegram:{id}` + profile display name;
  group ⇒ `telegram:chat:{cid}:user:{uid}`, no profile name ("Remex"), no thread
  commands, no persisted active-thread (`handler.py:306-319`, `service.py:568-571`).
  Cross-channel (browser↔Telegram same thread) is a known unimplemented gap
  (`gaps.md` MC-7) — out of scope here except as UX expectation-setting.

### 1.5 Budget / metering / audit gates

- **Beta:** durable SQLite quota — 5 req/hr, 20/day per invited user, hard ceilings
  (`budget_store.py:42-68`), reserve→run→finish with unforgeable capability
  (`:547-595`), fail-closed on any DB/clock error (`:32-33`), WAL + `synchronous=FULL`
  (`:164-166`). Model-call ledger exists (`reserve_model_call :563-576`) but beta
  model paths are disabled before dispatch, so it is dormant on this path.
- **Nonbeta:** no request budget, no `BetaRateLimiter` wiring, no per-user cap of
  any kind at the Telegram layer. Downstream model metering exists in the
  orchestrator/ToolDriver seam per `docs/BETA_GAPS.md:3,64` — whether *this*
  in-process legacy path is metered end-to-end is **@UNVERIFIED** in this pass and
  must be confirmed before any multi-user exposure (B-07 remains "model budget
  wiring open" for the beta invite path, `BETA_GAPS.md:15`).
- **Audit:** Butler appends `butler.request` before routing/dispatch
  (`service.py:550`) and `butler.handle_message` after (`:673`), lengths/durations
  only — no message content in audit evidence. `ButlerAuditError` ⇒ handler returns
  the "audit unavailable" notice **but still sends it** (`handler.py:455-457`,
  `:435-436` marks rejected so offset advances — user informed, turn not retried).
  Note the notice is sent *before* the non-ack is known to the poller: send happens
  at `:433`, status checked at `:435`. Acceptable, but ordering should be pinned
  by a test (§5).

### 1.6 Error / timeout behavior (the latency problem)

Telegram-relevant timers today:

| Timer | Value | Where |
|---|---|---|
| Long-poll server wait / HTTP read | 30s / ≥45s | `telegram_bot.py:264`; `adapter.py:144-147` |
| Bot API client timeout (send etc.) | 30s | `config.py:114`; `adapter.py:68-71` |
| Butler routing (decision), then LLM routing | 10s **each, sequential** | `butler/config.py:59-63`; `service.py:1010-1011,1043-1045` |
| Butler execution deadline (waiter only; task keeps running) | 60s | `butler/config.py:56-58`; `service.py:630-644` |
| Persona framing | another model call, **no explicit deadline found** (@UNVERIFIED bound) | `service.py:660-671` |
| Telegram handler deadline | **none** | — |
| `/research` orchestrator timeout | mapped honestly if set (`handler.py:485`) | value orchestrator-side, @UNVERIFIED |

Consequences: worst-case user-visible silence ≈ 10+10s routing + 60s execution
(+ persona) ≈ **80s+ with no typing indicator, no ack, no progress message**
(`sendChatAction` appears nowhere in `src/agency/telegram/`). Live HTTP Butler
already measures ~16s for "Reply with exactly: pong" / "2+2?" (LT-15/16) despite
the unit-proven fast path (`service.py:590-605,962-982` — fast path requires
keyword domain or greeting/exact patterns, and is disabled when a decision model
is configured, `:972`). BUG-5 hypothesis (sequential route→plan→execute) stands
(`LIVE_TEST_MATRIX.md:187-195`); whether the fast path engages for typical
Telegram one-liners in the *in-process* config is @UNVERIFIED.
Sequential batch processing (`telegram_bot.py:286-354` `for update in updates`)
means one 60s turn head-of-line-blocks every later update in the batch — including
a second user's `/status`.

Failure taxonomy that does exist and is good: 409 stops the poller; transport
errors back off exponentially; handler exceptions keep offset (redelivery);
persist failures back off without advancing (beta). What is missing: 429
`Retry-After` honoured (adapter `_checked_data` discards the body,
`adapter.py:31-44` — deliberately, for token safety; status is preserved, tests
`test_telegram_error_privacy.py:44-68`), send-path retry with plain-text fallback
(§2, G-4), and any deadline propagating from poller→handler→Butler.

### 1.7 Supervision / deployment today

- **Manual only.** Supported start: `scripts/run_telegram_bot.py` (verified-tree pin
  + clean-tree gate + forces beta=0/no-webhook, `:45-78`) — currently **cannot
  start** (§0). Direct `python src/telegram_bot.py` works around the pin (that's
  presumably how it has run historically) but is unsupported by its own docstring.
- **Docker:** `docker-compose.yml` `telegram-bot` profile exists
  (`--profile telegram`, token required via `${TELEGRAM_BOT_TOKEN:?…}`,
  beta=0, poll/budget DBs on `agency_data`, `command: ["python","-m","telegram_bot"]`,
  restart unless-stopped). Whether `-m telegram_bot` resolves in the image and the
  glued multi-line env actually parses is **@UNVERIFIED** (no Docker host probed).
- **Desktop app:** not supervised (§0). The desktop supervisor health-gates children
  over HTTP (`desktop_app.py:867-899`) and requires an API key up front (`:783-799`);
  a poller child has no HTTP health surface to gate on and no `TELEGRAM_BOT_TOKEN`
  in its env template/propagation. Packaged-app dependency discovered recently also
  applies organizationally: **authed API/Butler HTTP routes 503 unless
  `AGENCY_API_TOKENS` is set** (`api/auth.py:12`, `butler/server.py:244-283`); the
  template doesn't mention it (`desktop_app.py:91-125`), so a fresh packaged install
  silently serves 503s on authed routes. Telegram-in-process is unaffected (it never
  calls HTTP), which makes the failure mode *more* confusing, not less: bot works,
  API says 503.
- Graceful shutdown: `TelegramBot.stop()` closes poll DB → handler → budget →
  Butler → orchestrator (`telegram_bot.py:238-254`), but `main()` (`:373-392`)
  catches only `KeyboardInterrupt` around `start()`; Windows SIGTERM/console events
  handled by the supervisor (`desktop_app.py:507-518,636-671`) would hit a telegram
  child with no registered handler (@UNVERIFIED frozen-build behaviour), and an
  in-flight 30s long-poll delays stop until the batch returns.

### 1.8 Observability today

structlog events: `telegram_bot_starting/stopping/stopped`,
`telegram_commands_registered`, `telegram_polling_started`,
`telegram_poll_transient/conflict/handler_error/not_advanced/persist_retry/
duplicate_skipped/malformed_update` (`telegram_bot.py:210-370`), name errors log
exception *class only* (`handler.py:517-519`). Token safety in adapter errors is
real and tested (`adapter.py:31-52`; `test_telegram_error_privacy.py`).
Missing: any metrics/counters (updates received/acked/retried, send failures,
Butler latency histogram), offset-lag or last-successful-poll timestamp, a
`/telegram/health`-style endpoint in the *polling* process (webhook app has a
static `{"status":"ok"}` at `telegram/server.py:54-56` — always-ok, useless as a
liveness signal, and not present in the poller at all), and structured
correlation (update_id is logged in some events, logged by `str(e)` at
`telegram_bot.py:366` — adapter sanitization makes token leak unlikely, but the
pattern is one careless exception away from a leak).

### 1.9 Existing tests (9 files, 94 test functions — counted this pass)

| File | Tests | Covers (verified by reading names + spot-reads) |
|---|---|---|
| `test_beta_telegram_admission.py` | 31 | Beta allowlist parsing/fail-closed config, private-only preflight with zero side effects, trusted-polling marker, creation/unsupported refusals, nonbeta legacy unchanged |
| `test_beta_telegram_polling.py` | 17 | Offset advance-only-on-terminal, durable cursor restart, failed-send retry, duplicate replay skip, 409 stop, menu filtering, malformed IDs, nonbeta advance-after-success, backoff bound, beta persist fail-closed |
| `test_beta_telegram_delivery.py` | 8 | Hot-loop regressions: exception/nonterminal/persist-failure ⇒ bounded backoff, offset untouched, eventual resume |
| `test_telegram_handler.py` | 12 | Stable numeric sender scope (101 vs 202; username-only rejected), creation-intent parser corpus |
| `test_telegram.py` | 12 | Config defaults, message splitting, DemoAgent (incl. LLM-failure honesty) |
| `test_telegram_error_privacy.py` | 3 (param'd) | Rejected payloads generic; 401/409/429 status preserved w/o token/body; long-poll read timeout > wait |
| `test_telegram_webhook_boundary.py` | 4 | No secret ⇒ 503; secret checked before body read (403); malformed/disconnect ⇒ 400 |
| `test_telegram_lifespan.py` | 5 | Handler close on every exit, primary-error preservation, profile rollback |
| `test_gateway_telegram_adapter.py` | 2 | Platform-neutral gateway normalization + structured receipt w/o credentials (separate `gateway/telegram.py` stack, **not** the live poller path) |

Hermeticity: suite pins Telegram/Agency settings and isolates DB paths
(`docs/CURRENT_STATE.md:103`). Transport is mocked at adapter/handler level
(`AsyncMock` send, fake `get_updates`); there is no full
`httpx.MockTransport` *sequence* test driving `TelegramBot._poll_batch` end-to-end,
and no test touches a real socket. Gaps in §5.

---

## 2. Gap analysis vs production bar

Severity: **C**ritical (exploitable / data-loss / cannot-ship), **H**igh,
**M**edium, **L**ow. Every row carries evidence.

### Correctness

| # | Sev | Gap | Evidence |
|---|---|---|---|
| G-1 | **C** | Nonbeta has **no sender allowlist** — open relay to LLM/tools/memory/`/research` for anyone who finds the bot username | `handler.py:161` (beta-only); nonbeta path `:289-437` checks only optional `allowed_chat_ids`; launcher forces nonbeta `scripts/run_telegram_bot.py:73`; `getMe can_join_groups=true` (§0) |
| G-2 | **H** | Nonbeta offset is volatile ⇒ restart replays unconfirmed updates: duplicate Butler turns, memory writes, model spend; duplicate replies | `telegram_bot.py:132-133,137-150,189-197` (durable path beta-gated; `_persist_offset` no-ops nonbeta) |
| G-3 | **H** | Send-failure-after-execution replays execution: Butler turn + memory persist **before** `send_message` (`handler.py:422-433`); send exception ⇒ poller keeps offset ⇒ whole turn re-executes, model re-billed, memory duplicated. Beta's ledger prevents re-execution (`handler.py:213-215`) but beta model path is disabled, so the protection covers only deterministic replies today | `handler.py:419-437`; `telegram_bot.py:301-314` |
| G-4 | **H** | Markdown poison pill: default `parse_mode="Markdown"` (legacy) on all sends; LLM/user text with `_`, `*`, `[`, backticks ⇒ Telegram 400 "can't parse entities" ⇒ exception ⇒ offset never advances ⇒ **same update retries forever**, head-of-line blocking the bot. No plain-text fallback; `_split_message` can split mid-entity (`adapter.py:178-195`) | `telegram/config.py:115`; `adapter.py:115-116,108-125`; `handler.py:498-501` |
| G-5 | M | Malformed-update batches may never advance offset (skip-without-advance) ⇒ potential hot redelivery loop | `telegram_bot.py:288-290` (spin behaviour @UNVERIFIED) |
| G-6 | M | Webhook path duplicates on Telegram retry (no update_id dedupe) and serves DemoAgent without Butler; response body is `str(result)` repr, not JSON | `telegram/server.py:28-31,75-76`; B-12 `BETA_GAPS.md:20` |
| G-7 | M | Hardcoded `_THIS_BOT_USERNAME` (`handler.py:31`) — bot-account rotation silently breaks `@suffix` command normalization | `handler.py:75-117` |
| G-8 | L | `allowed_chat_ids` untyped (tests pass strings `["123"]`, `test_telegram_handler.py` fixture) — config contract fuzz | `config.py:93` |

### Security

| # | Sev | Gap | Evidence |
|---|---|---|---|
| G-9 | **C** | (Same as G-1, stated as security property:) *unauthenticated remote model/tool/memory access* — `commands_enabled` thread mutation is private-gated (`handler.py:393,426`), but ordinary chat + `/research` web tool loop are not identity-gated at all in nonbeta. Prompt-injection surface is therefore internet-facing, with memory writes (`service.py:695-696`) persisting attacker text into per-sender scope. Cross-user isolation holds (numeric scope), owner-scope theft does not — but spend/abuse/content-poisoning of one's own new scope is unbounded | `handler.py:375-380,419-429` |
| G-10 | H | No rate limiting in nonbeta (stand-alone `BetaRateLimiter` unwired; durable budget beta-only) ⇒ single-identity cost exhaustion trivially | `rate_limit.py:1-26` scope note itself; `handler.py` (no limiter call) |
| G-11 | H | Token hygiene otherwise good (redaction tested, hashed `bot_id` not token `telegram_bot.py:117`, budget store rejects token-shaped ids `budget_store.py:86-89`) **but**: plaintext `.env` is the only store, no rotation runbook, no startup `getMe` identity assertion (wrong-bot token ⇒ poll transient-loop at 30s cap forever instead of fail-fast exit; `telegram_bot.start :208-236` never calls `getMe`), ambient `load_dotenv()` at import (`config.py:12`) makes tests/tools inherit secrets unintentionally | `scripts/run_telegram_bot.py:61-63`; `adapter.py:79-86` (get_me exists, unused at startup) |
| G-12 | M | Webhook: secret handling is correct (unset⇒503, `compare_digest`, pre-body, `server.py:60-67`) but no body-size cap, no `allowed_updates` pinning on `set_webhook` (`adapter.py:160-169`), no update-id dedupe (G-6). Acceptable only because webhook is currently unused | `adapter.py:160-176` |
| G-13 | M | Log-redaction regression risk: `logger.error(..., error=str(e))` patterns (`telegram_bot.py:226,366`) rely entirely on adapter sanitization; one future exception embedding a URL/body leaks. (Profile path does it right: class-only, `handler.py:518-519`) | §1.8 |
| G-14 | M | Group ingress: any group member can @mention-trigger chat/`/research` spend in nonbeta (privacy mode limits visibility, not cost); group turns persist to memory per `chat:user` | `handler.py:307-312,419-429`; §0 `can_read_all_group_messages=false` |
| G-15 | L | `OwnerAuthenticator.authenticate_telegram` unwired — two divergent identity stories (handler numeric check vs authenticator) invite future bypass inconsistency | `CURRENT_STATE.md:131` |

### Reliability / UX

| # | Sev | Gap | Evidence |
|---|---|---|---|
| G-16 | **H** | 16–80s silence on ordinary turns; no `sendChatAction` typing, no ack, no progress; sequential batch ⇒ slow turn blocks queued updates incl. deterministic `/status`. Butler itself knows how to say "still working" on deadline (`service.py:641-644`) but only *after* 60s | `LIVE_TEST_MATRIX.md:82-83,187-195`; `butler/config.py:56-63`; `telegram_bot.py:286-354`; zero `sendChatAction` in telegram/ |
| G-17 | H | 429s: status preserved but `Retry-After` (in discarded body) never honoured; backoff is generic exponential — both poll and send paths can hammer a rate-limiting Telegram/model | `adapter.py:31-52`; `telegram_bot.py:256-257,276-285` |
| G-18 | M | Media/edited/callback updates silently ignored — user sends a photo/document, hears nothing, concludes bot is dead | `handler.py:289-300` |
| G-19 | M | No edit-in-place / progress for `/research` (multi-minute tool loop ⇒ single late dump, chunked at 3800) | `handler.py:376-380,460-496` |
| G-20 | M | Reply splitting exists (`adapter.py:105-127`, 0.5s inter-chunk) but with parse_mode on, chunks can break entities (G-4); tail chunk silently returned/discarded semantics (`results[-1]`) hides partial-send failure mid-sequence — exception on chunk 2 of 3 leaves chunk 1 sent + full retry ⇒ duplicated prefix | `adapter.py:106-127` |
| G-21 | L | Command discoverability good (menu + `/help` honest per mode `handler.py:553-573`) but menu registers *before* first successful poll and failure is cosmetic-only — stale menu possible after token swap | `telegram_bot.py:221-226` |

### Operability

| # | Sev | Gap | Evidence |
|---|---|---|---|
| G-22 | **C** (operability) | **Cannot start via the supported launcher today** (stale tree pin + dirty tree) and **not supervised** by `desktop_app` at all — the packaged app (`Agency.exe`) has no Telegram child, no token in template/propagation, no health gate that fits a poller. Production story today = "run a python file by hand and hope" | §0; `scripts/run_telegram_bot.py:36-37,50-55`; `desktop_app.py:91-152,679-712,813-834` |
| G-23 | H | No liveness/readiness for the poller: supervisor (current or future) can only check process-alive; a wedged poll loop (G-4/G-5) looks healthy. Webhook `/telegram/health` is static-ok and absent from poller | `telegram/server.py:54-56`; `desktop_app.py:496-504` (`_wait_healthy` HTTP-only) |
| G-24 | H | Config fail-fast is asymmetric: beta is exemplary (allowlist, poll DB, budget DB all refuse empty — `config.py:95-105`, `telegram_bot.py:110-150`) while nonbeta accepts empty token/allowlist and discovers it as an infinite transient loop (G-11). Packaged install additionally lacks `AGENCY_API_TOKENS` provisioning ⇒ authed HTTP 503s unexplained to the user sitting next to a working bot | `telegram_bot.py:373-380` (token check only in `main`, not `TelegramBot`); `api/auth.py:12`; `desktop_app.py:91-125` |
| G-25 | M | No metrics: pending-update lag, retry counts, send-failure rate, Butler latency — operator has logs only; SLO/alert thresholds in `SPEC_L2` ("operator sees health and repeated failures") unmet for the poller | §1.8 |
| G-26 | M | Shutdown: SIGTERM/console handling unregistered in poller; stop blocked by in-flight long-poll (≤45s read cap); Windows Job Object (`desktop_app.py:551-633`) would hard-kill a future child mid-batch without offset commit (safe due at-least-once, but dup replies) | `telegram_bot.py:373-392`; `adapter.py:144-147` |
| G-27 | M | Three processes (API/Butler HTTP + in-process bot orchestrator) share default SQLite paths (@UNVERIFIED defaults) — WAL/full-sync in budget store mitigates its own file, but orchestrator/tasks DB contention across two orchestrators is unexamined in this pass | `telegram_bot.py:118-120` |
| G-28 | L | `docker-compose` telegram service unverified on a Docker host (module path, env glue) | §1.7 |

**Top 5 by severity:** G-1/G-9 (open nonbeta ingress) → G-22 (cannot start/supervise)
→ G-2 (volatile offset replay) → G-4 (Markdown poison pill) → G-16 (latency
silence/head-of-line), with G-3 (re-execution on send failure) a close sixth —
G-3 and G-2 are the same root (no durable idempotency outside beta).

---

## 3. Phased implementation plan

Effort: **S** ≤½ day, **M** 1–2 days, **L** 3–5 days (incl. tests). "Decision?"
flags owner input (§4).

### Transport decision (explicit): long-polling for the home Windows install

**Keep long-polling as the only supported transport for the packaged/home install.**
Justification: a home Windows app has no public URL, no TLS terminus, and sits
behind NAT — a webhook would require tunnel/reverse-proxy exposure of a box that
also holds LLM keys and agent runtimes, for zero latency benefit at this scale
(long-poll 30s already returns immediately on update). Polling is outbound-only,
needs no inbound port, no certificate, and the existing 409-conflict handling
already gives single-poller discipline. Webhook stays code-complete behind
`TELEGRAM_WEBHOOK_URL` (secret mandatory, `server.py:60-67`) as an optional
deployment for a VPS-hosted instance later — gated on fixing G-6 (dedupe +
Butler-wired app) first. No new dependency: continue with httpx adapter.

### P0 — must-fix before calling it production (security + correctness)

| # | Change | Files/functions | Eff | Risk | Test evidence required | Decision? |
|---|---|---|---|---|---|---|
| P0-1 | **Owner-gate nonbeta ingress.** Enforce `TELEGRAM_ALLOWED_USER_IDS` in *all* modes: if set, reject non-listed senders silently (no reply, mirroring beta `test_beta_telegram_admission.py:187`); if unset in nonbeta, refuse to start when `AGENCY_REQUIRE_TELEGRAM_ALLOWLIST=1` (packaged default) — dev escape hatch explicit, never silent. Reuse `_beta_rejection_reason` core minus beta-only bits; keep group rule: groups admitted only if sender allowlisted **and** chat allowlisted | `telegram/config.py:93-112` (parse allowlist regardless of mode), `telegram/handler.py:143-168` (extract shared preflight), `src/telegram_bot.py:88-114` (fail-fast) | M | Med — behaviour change for any current informal users; mitigated by silent-reject + startup log of count (never IDs… IDs are not secret; count only) | New tests: nonbeta unlisted ⇒ zero Butler calls/zero sends; listed passes; empty+require-flag ⇒ startup refuse; group listed/unlisted matrix. Existing beta suite green | **Yes (§4 D1)** |
| P0-2 | **Durable poll offset for all modes.** Drop beta-only gate: nonbeta requires `TELEGRAM_POLL_DB_PATH` (packaged default `<home>/data/telegram_poll.db`, dev default `data/telegram_poll.db`); `_persist_offset` always durable (WAL). Keep at-least-once semantics + docs (no exactly-once claim, cf. `SPEC_L2` alternatives) | `src/telegram_bot.py:137-150,189-206` | S–M | Low — beta path already proven; risk is path resolution in packaged home (`desktop_app` data dir) | Restart-replay test in nonbeta (mirror `test_beta_telegram_polling.py:128`); persist-failure backoff test already exists for delivery slice | No |
| P0-3 | **Plain-text fallback on parse failure.** Send with `parse_mode=None` by default for Butler/research output (Markdown only for handler-authored templates); on Bot API 400 parse-entities, resend chunk as plain text once, then advance. Splitting must respect chunk boundaries (split plain first, entity-split only template strings) | `telegram/config.py:115` (default `None`), `telegram/adapter.py:97-127,178-195`, `handler.py:498-501` | M | Low–Med — visual change (no bold in LLM replies); acceptable, terminal-safe | MockTransport: 400-entities ⇒ plain resend same chunk, offset advances; entity-laden fixture corpus; long-reply split test | No |
| P0-4 | **Startup identity fail-fast.** `getMe` at start: 401/403 ⇒ exit non-zero with sanitized error; log `bot_id/username/can_join_groups` (public facts); assert configured username suffix matches `_THIS_BOT_USERNAME` or derive it from `getMe` (kills G-7 hardcode) | `src/telegram_bot.py:208-236`, `telegram/handler.py:31` → inject username | S | Low | MockTransport 401 ⇒ refuse-start; username mismatch ⇒ refuse/warn per config | No |
| P0-5 | **429 honouring.** Parse `parameters.retry_after` from error body *status-preservingly* (extract int only, never log body) in `_checked_data`; poller + send path sleep `max(backoff, retry_after)` capped e.g. 120s; surface counter log | `telegram/adapter.py:31-52`, `src/telegram_bot.py:256-285` | S | Low | MockTransport 429+retry_after fixtures (poll + send); assert no body/token in logs (extend error-privacy suite) | No |
| P0-6 | **Unstick malformed batches.** If a batch yields zero extracted IDs, advance offset past `max(update_id)` seen raw (or `getUpdates` with `offset=max_seen+1` confirm) after logging; cap consecutive all-malformed batches then stop-with-error | `src/telegram_bot.py:286-295` | S | Low | All-malformed batch test ⇒ offset advances once, no spin | No |
| P0-7 | **Launcher pin + supervisor wiring (desktop_app).** (a) Re-pin/retire `VERIFIED_*_TREE` (`run_telegram_bot.py:36-37`) — replace tree-pin with revision+clean-tree check recorded at release time, or document re-pin procedure; must pass `--check` on a clean tree. (b) Add `telegram` child to `desktop_app`: `--telegram-service` opt-in flag (default **off** for packaged v1? see D4), `ENV_TEMPLATE` gains `TELEGRAM_BOT_TOKEN=` + `TELEGRAM_ALLOWED_USER_IDS=` (empty⇒child refuses start, supervisor surfaces log), `_PROPAGATED_ENV_KEYS` + child env carry them, `_serve_target` gains `telegram`, health = process-alive + log-file freshness heartbeat (P1-3 provides the file) since no HTTP surface; Job Object assignment reuses existing plumbing. (c) Same pass: provision `AGENCY_API_TOKENS` — supervisor generates a token file under `<home>` (ACL-private like pilot dir, `desktop_app.py:385-426` pattern) on first run if unset, and propagates the *path*, so packaged authed routes stop 503ing silently (G-24) | `scripts/run_telegram_bot.py`, `desktop_app.py:91-152,433-482,679-712,720-899` | L | Med–High — supervisor is frozen-entry sensitive; keep telegram child strictly opt-in so existing 3-service behaviour is byte-identical when flag off | Supervisor smoke (§5): flag off ⇒ unchanged; flag on + no token ⇒ clean refuse w/ instructions, other services unaffected; flag on + synthetic token (MockTransport bot? **no network in test** — use `--check`/dry-run mode) ⇒ spawn/stop, no orphan, pid file, ports unchanged; token-file generation idempotent, never logged | **Yes (§4 D4)** |
| P0-8 | **Send-failure idempotency (nonbeta).** Persist a minimal processed-update ledger for nonbeta reusing `BetaBudgetStore` schema in `completed-only` mode (reserve before Butler, finish after Butler *and* after send-ack; replay ⇒ resend cached reply? No — cache reply text is content storage; SPEC/BETA posture stores no prompts/replies in ledger (`budget_store.py:3-5`). Compromise: ledger marks `EXECUTED` after Butler returns; on replay after send-failure, send a fixed "previous reply could not be delivered; please resend" notice instead of re-executing. Deterministic commands exempt (idempotent by construction) | `telegram/handler.py:419-437`, `telegram/budget_store.py` (reuse), `src/telegram_bot.py:294-300` | M | Med — touches hot path; beta path is the reference implementation | Send-failure-then-replay test: Butler called exactly once; second delivery gets notice, offset advances | No (design fixed by no-content-in-ledger rule) |

### P1 — reliability / UX

| # | Change | Files/functions | Eff | Risk | Test evidence | Decision? |
|---|---|---|---|---|---|---|
| P1-1 | **Typing indicator + ack.** On admitted private chat (non-deterministic path), `sendChatAction(typing)` immediately, refresh every ~7s while Butler runs (`asyncio.wait_for` loop); stop on reply. Never for rejected/group-ambient traffic | `telegram/adapter.py` new method, `handler.py:419-433` | S | Low | MockTransport asserts typing before/after; no typing for denied | No |
| P1-2 | **Per-update concurrency.** Process updates as bounded tasks (semaphore ~4, per-chat ordering preserved) so one 60s turn can't block another chat's `/status`; offset advances per-update as each completes (persist `max` contiguous? simpler: persist next-offset only when in-order prefix completes — small reorder buffer) | `src/telegram_bot.py:286-356` | M | Med — ordering/persist complexity; keep beta sequential (ledger semantics) | Two-user interleaving test: fast `/status` answers while slow chat pending; restart mid-flight ⇒ no loss beyond at-least-once dup window | No |
| P1-3 | **Poller heartbeat/health file.** Bot writes `<home>/data/telegram_health.json` every successful poll cycle {ts, offset, pending_batch, last_error_class}; supervisor `_wait_healthy` gains file-freshness mode for telegram; expose same data to `/status` command ("last poll 3s ago, offset N") | `src/telegram_bot.py:358-370`, `desktop_app.py:496-504`, `handler.py:531-544` | S–M | Low | Stale-heartbeat supervisor test; `/status` content test | No |
| P1-4 | **Handler deadline budget.** Propagate remaining budget: poller→handler (e.g. 90s hard) → Butler `handle_message_turn` already 60s waiter (`service.py:630`); on deadline send the existing honest "still working; task X; do not resend" text (`service.py:641-644`) instead of silence — mostly wiring + persona-call timeout (bound it, `config.py` add `persona_timeout`) | `handler.py:439-458`, `butler/service.py:660-671`, `butler/config.py:56-90` | M | Med — persona timeout changes framing behaviour | Slow-Butler mock ⇒ user gets deadline text < handler budget; fast path unaffected | No |
| P1-5 | **Media/unsupported feedback.** Non-text updates ⇒ one polite deterministic reply ("I can only read text / commands here right now") rate-limited per chat; edited_message ⇒ ignore silently (documented) | `handler.py:289-300` | S | Low | Photo/voice fixtures ⇒ single notice, no Butler call | **Yes (§4 D3)** — on/off |
| P1-6 | **Research progress.** `/research`: send "started" message, edit it on completion (fallback: new message if edit fails — message may be >24h? edits allowed only within window; handle 400 gracefully); chunked appendix as now | `handler.py:460-501`, `adapter.py` new `edit_message_text` | M | Low | MockTransport edit success/400-fallback | No |
| P1-7 | **Metrics counters.** In-process counters → heartbeat file + `/status`: received, acked, retried, deduped, send_failures, 429s, 409, Butler latency last/avg. No new deps | `src/telegram_bot.py`, `handler.py` | S | Low | Counter assertions in polling tests | No |
| P1-8 | **Graceful shutdown.** Register SIGINT/SIGTERM→`stop()` in poller `main`; cancel in-flight long-poll via client close; supervisor stop path already sends CTRL_C (`desktop_app.py:514-516`) — verify python child translates (test on Windows) | `src/telegram_bot.py:373-392` | S | Low | Stop-during-poll test: exits <5s, offset intact, no orphan | No |

### P2 — polish / world-class extras

| # | Change | Eff | Notes |
|---|---|---|---|
| P2-1 | Webhook hardening parity (only if webhook ever enabled): update-id dedupe ledger, body-size cap (e.g. 64KiB ⇒ 413), `allowed_updates` pin, Butler-wired `create_app` lifecycle test (closes B-12 proper), JSON responses | M | Files: `telegram/server.py`, `adapter.py:160-176`. Decision D5. |
| P2-2 | `/status` rich surface: poller heartbeat, offset lag, last 409/transient class, fast-path hit-rate (from Butler audit `fast_direct` evidence `service.py:613-617`) | S | Helps diagnose LT-15-class issues from the chat itself |
| P2-3 | Token rotation runbook + `--check`-style doctor script (`getMe`/`getWebhookInfo`/menu diff, sanitized) — extends `scripts/live_probe_runbook.py` pattern; BotFather revoke steps documented, old-token drain = stop poller → revoke → set new → start (409 discipline) | S | Docs + script, no runtime change |
| P2-4 | Group UX hardening if groups enabled (D2): per-chat rate budget, mention-required enforcement note (privacy mode already), group `/status` scope-safe (no profile names) | M | Depends D2/D3 |
| P2-5 | Inline keyboards for thread switching (`/threads` → buttons) — BotFather supports callbacks; requires callback_query handling + dedupe | L | Defer until P1-5 media/callback path exists |
| P2-6 | Structured correlation: `update_id` bound into structlog context for handler→Butler turn; Butler audit evidence gains `transport=telegram`, `update_id` (metadata only) | S | Privacy-safe (IDs/lengths only, matches existing audit posture) |
| P2-7 | Load/soak: scripted MockTransport replay of 10k synthetic updates incl. fault injection (429 storms, 400 storms, slow Butler) asserting no offset regression/wedge — extends `quality_soak.py` pattern | M | Gate for "production" claim |

---

## 4. Decision points for the owner

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | **Who may talk to the bot?** | (a) Owner-only allowlist (one numeric ID) (b) Small invite list (beta machinery, budget caps 5/hr·20/day `budget_store.py:46-47`) (c) Open (today's nonbeta reality) | **(a) now, (b) later.** P0-1 ships (a) with the data model for (b) (`frozenset` allowlist). (c) is not shippable: unbounded LLM/tool spend + memory poisoning (G-9). Multi-user also needs per-user budget wiring (P0-8 ledger generalizes) and the B-04/B-07 tool/metering closure — not a config flip. |
| D2 | **Groups on/off?** | (a) Private-only (reject group updates silently) (b) Groups with allowlisted senders (current scope model) | **(a) for v1 packaged**, (b) only behind D1(b). Groups multiply injection surface (any member's text enters memory scope) for little owner value; privacy-mode already limits visibility, but cost/abuse remains. Code path for (b) stays. |
| D3 | **Media inputs?** | (a) Text-only (today) + deterministic "text only" notice (P1-5) (b) Documents/photos → Butler documents path (`butler/documents.py` exists) | **(a) v1**, (b) as follow-up slice with its own size/type/virus posture review. Media into memory/tools is a new attack class, not a flag flip. |
| D4 | **Packaged supervisor default?** | (a) Telegram child opt-in (`Agency.exe --telegram-service`) (b) Default-on when token present | **(a)**. Default-off keeps the proven 3-service packaged behaviour identical; token presence alone shouldn't start spending LLM budget. First-run wizard prompts for token+owner ID when flag used (mirror API-key prompt `desktop_app.py:784-799`). |
| D5 | **Webhook ever?** | (a) Polling-only forever (home) (b) Webhook for hosted deployment | **(a) now**; revisit only for a hosted/VPS edition with P2-1 done. No home tunnelling. |
| D6 | **Latency budget expectation** | Accept ~16s turns (LT-15) with typing indicator (P1-1), or block release on BUG-5 root-cause? | Ship P1-1/P1-4 (honest progress + deadline text) and track BUG-5 separately — Telegram UX tolerates 15s with typing, not 15s of silence. Do **not** mark Telegram "production" on latency claims until in-process timing is measured (P2-2 gives the instrument). |

---

## 5. Verification protocol (implementation round — owner-performed steps marked 👤)

**Hard rule (unchanged):** the implementing agent never sends a Telegram message,
never starts a poller against the live token during automated tests, and never
prints the token. Live checks are owner-performed or read-only-API-performed.

### 5.1 Unit/integration tests to add (all hermetic, MockTransport/AsyncMock)

1. Nonbeta allowlist matrix (P0-1): unlisted private ⇒ handler `rejected`, Butler
   mock `assert_not_awaited`, adapter send `assert_not_awaited`; listed ⇒ ok;
   group variants; `AGENCY_REQUIRE_TELEGRAM_ALLOWLIST` startup refusal.
2. Nonbeta durable offset (P0-2): bot restart with same poll DB ⇒ no re-handling
   (mirror `test_beta_telegram_polling.py:128,237` for nonbeta); persist-failure ⇒
   backoff + no advance.
3. Markdown fallback (P0-3): MockTransport returning 400 entities on first send ⇒
   exactly one plain resend, result ok, offset advances; corpus of hostile strings
   (`___`, `*a [b](c)`, unmatched backticks, 5000-char mixed) all eventually deliver.
4. Startup identity (P0-4): 401 `getMe` ⇒ `start()` raises/exits sanitized; wrong
   username ⇒ refused; token-shaped strings absent from all captured logs
   (reuse `_LogCapture` pattern from polling suite).
5. 429 handling (P0-5): poll 429 with `retry_after=7` ⇒ sleep ≥7 recorded, offset
   unchanged, next poll succeeds; send 429 ⇒ same, reply eventually delivered once.
6. Malformed batch (P0-6) and send-failure-replay (P0-8): Butler awaited exactly
   once across redelivery; notice-or-cached behaviour pinned.
7. Typing/deadline (P1-1/P1-4): typing started for slow Butler, stopped on reply;
   slow Butler ⇒ deadline text within budget; fast-path turn ⇒ no typing churn.
8. Concurrency (P1-2, if taken): interleaved slow/fast chats; ordering per chat.
9. Supervisor (P0-7): flag-off byte-identical service list; flag-on without token
   ⇒ refuses telegram child only, supervisor log explains, exits cleanly;
   `AGENCY_API_TOKENS` file auto-provisioned once, ACL-private, path propagated
   (assert env key present in child env, value never in log); telegram child
   spawn→stop leaves no orphan python, pid file removed, `getWebhookInfo`
   untouched (no test may call mutating Bot API methods).
10. Full-sequence transport test (new): `httpx.MockTransport` script driving real
    `TelegramBot._poll_batch` through [ok, 500, ok-same, 409] ⇒ offsets/dedupe/
    stop semantics end-to-end at the HTTP layer (today only adapter-level).

### 5.2 Supervisor smoke (implemented round, local, no live token use)

- `run_telegram_bot.py --check` passes on clean tree (P0-7a) — or replacement
  doctor `--check` passes.
- Packaged/dev supervisor flag-off: API/Butler/Pilot healthy exactly as today.
- Flag-on with **synthetic** token ⇒ child starts, fails identity check fast
  (P0-4), supervisor reports child failure without killing siblings; no retry storm.
- Flag-on with real token: **owner-supervised only** (§5.3) — agent does not run it.

### 5.3 Live check sequence (owner-performed steps 👤; agent may do read-only probes before/after)

1. 👤 Owner confirms no other poller exists (only owner's machine/BotFather session);
   note current `pending_update_count=0` baseline.
2. Agent (read-only): `getMe` + `getWebhookInfo` snapshot (ids/flags/pending only).
3. 👤 Owner starts bot via chosen launcher; owner sends `/start` from owner's phone
   (the allowlisted ID). Expect: greeting with command list ≤ few seconds
   (deterministic path), typing indicator absent/exempt is fine.
4. 👤 Owner sends `/status`, `/whoami`, `/agents` — expect live values, no LLM wait.
5. 👤 Owner sends a trivial chat ("2+2?") — expect typing indicator (P1-1), reply
   well under 60s; record wall time. Honest failure text acceptable; silence >90s is a stop-the-line bug.
6. 👤 Owner sends `/new Probe`, `/current`, a chat turn, `/threads` — expect
   private thread behaviour; then (if D2(a)) sends a group message mentioning the
   bot — expect silence (private-only) .
7. 👤 Owner sends a photo — expect polite text-only notice (P1-5), not silence.
8. 👤 Owner asks a non-owner (second account) to send `/start` — expect **silence**
   (D1 allowlist) — the single most important live assertion.
9. 👤 Owner stops the bot mid-poll (Ctrl+C / supervisor stop) — expect clean exit
   <10s, no orphan process; restarts it — expect **no duplicate replies** to
   pre-restart messages (P0-2), and any message sent while stopped delivered once.
10. Agent (read-only): `getWebhookInfo` again (still no URL, pending drains to 0),
    `getMe` unchanged; review sanitized logs for token/body leakage; verify
    heartbeat file freshness (P1-3).
11. Rollback drill 👤: stop bot, restore prior poll DB snapshot, start prior
    revision/launcher — expect service resumes without replay storm. (Snapshot
    taken before step 3.)

---

## 6. Effort / risk summary + recommended first slice

| Phase | Items | Effort | Residual risk after |
|---|---|---|---|
| P0 | P0-1…P0-8 | ~1.5–2.5 wks elapsed (supervisor P0-7 dominates) | Open-ingress, replay, poison-pill, unstartable-launcher all closed; still manual-latency UX limits |
| P1 | P1-1…P1-8 | ~1 wk | Typing/deadline/concurrency/health make slow Butler tolerable & observable |
| P2 | P2-1…P2-7 | backlog, pick per demand | Webhook parity only if hosted edition happens |

**Recommended first slice (one-passable by a follow-up implementation subagent):**

> **"Owner-gate + durable cursor + plain-text fallback" (P0-1 + P0-2 + P0-3)** —
> touches `telegram/config.py`, `telegram/handler.py`, `telegram/adapter.py`,
> `src/telegram_bot.py` and 3 existing test files (+1 new test file), effort **M**,
> no supervisor/packaging changes, no new deps, no transport change. It closes the
> three customer-visible catastrophes — *anyone can use the bot* (G-1/G-9),
> *restart replays/duplicates* (G-2, partially G-3 for deterministic paths), and
> *one malformed-markdown reply wedges the bot forever* (G-4) — using machinery
> that already exists and is already tested in beta mode. Drop-dead minimum if
> time-boxed to a single item: **P0-1 alone** (the allowlist), shipped with its
> test matrix; P0-2/P0-3 follow immediately in the same branch ideally.

Second slice: P0-4 + P0-5 + P0-6 + P0-8 (startup/429/unstick/idempotency, all S/M,
same files). Third slice: P0-7 supervisor+launcher+`AGENCY_API_TOKENS` provisioning
(own review, frozen-entry care). Then P1 in order P1-1 → P1-3 → P1-4 → P1-2.

### Explicitly not verified in this pass (flagged, not assumed)

- Exact in-process Butler latency for Telegram turns (LT-15/16 was HTTP `:8001`).
- Whether nonbeta legacy path is fully metered by the downstream
  MeteredModel/ToolDriver seam (B-07 wording covers beta invite path).
- Orchestrator/tasks DB default paths and cross-process contention (API `:8000` +
  Butler `:8001` + in-process bot orchestrator).
- Docker `telegram-bot` service actually running (`python -m telegram_bot` in image).
- Current server-side command menu (`getMyCommands` not probed — read-only but out
  of the assigned probe set), BotFather settings beyond `getMe` flags, and any
  second poller in other environments (409 would surface it only once we poll).
- Persona-framing call deadline; `/research` orchestrator timeout value.
- Whether `OwnerAuthenticator.authenticate_telegram` should replace the handler
  numeric check long-term (G-15) — design decision deferred, P0-1 must not fork identity semantics further.
