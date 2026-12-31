# Running the private Agency stack

From the main checkout in PowerShell, use the installed pilot configuration and owner registry. Never paste a token into the command or logs.

```powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'TheAgency'
$pilot = Join-Path $homeDir 'pilot'
.\scripts\start_stack.ps1 -DataDir $pilot -ConfigPath "$pilot\config.json" -ApiTokensPath "$homeDir\api-tokens.json" -OwnerBoard
```

Use `.\scripts\start_stack.ps1 -Stop` before restarting. Check that the three loopback ports are free, especially when using virtual environment launchers on Windows. The API and Butler use ports 8000 and 8001. Check `/v1/health` on both. Read tasks on 8000 and the agent roster on 8001 with the existing bearer. The core API deliberately closes the roster route. Open [Mission Control](http://127.0.0.1:47110/mission-control/) and use the existing owner pilot login. Check `/api/health` and `/api/pilot/board/topics` with the pilot credential.

The owner board switch enables private topics only. It leaves Forge projection disabled. Workspace dispatch uses the optional worker configuration below. Live capacity and paid qualification remain gated by the [preflight](board-capacity.md).

## Private Butler chat

With `-OwnerBoard` or `AGENCY_BOARD_ENABLED=1`, the Butler HTTP service opens a private gateway ledger beside its thread database. Set `BUTLER_GATEWAY_DB` to choose an absolute path. A configured Forge database still supplies the default ledger directory when present. Enabling the board alone grants no Forge access.

In a private conversation on `POST /v1/message`, try “Hello”, “Research green energy” and “Any updates?” in that order. Butler answers the greeting, submits the research to an agent, then checks the three most recent tracked requests in the same thread. Save the returned request ID for retries. Use the same ID and message to retry a submission and a fresh ID for each new progress check.

The service checks pending work every two seconds in batches of 32. After rechecking access, it posts observed changes in the originating thread. These include work starting, a peer contribution arriving and the final outcome. A fast task can finish between polls. An agent response alone does not verify delivery. The authenticated status endpoint is `GET /v1/requests/{request_id}`.

Simple factual questions can still use synchronous agent replies. Explicit board requests, linked continuations, workspace dispatch, Forge approvals and external channel adapters retain their existing flows. Progress questions cover private gateway work only.

In standard private Telegram chat, Butler handles familiar greetings, thanks, role questions, basic arithmetic and progress checks directly. “Butler · No new assignment” means this message created no agent task. “Thanks Butler, research solar power” still requests work. Unrecognized wording can reach a specialist. Start with “Butler only” to prevent delegation for that message. If Butler cannot answer, it says so. The conversation still appears in your private thread.

For delegated tasks, Telegram shows the agent and task state when the gateway supplies them. A queue receipt confirms submission only. A later report names the worker when a single matching private Workboard reply identifies it. Use the reference to check an uncertain outcome before asking again.

Ask “Who handled that?” for recent assignments in this thread. Butler checks up to three work items and can recover the worker from a completed private reply. A missing identity stays unknown. Delayed Telegram reports check up to four receipts at once with a ten-second limit per read. A failed read remains pending. If delivery is uncertain, use `/status <reference>` to retrieve the result. Resending an assignment can create a second job.

Private chat can answer "How many agents are active?" and "Who is on your team?" from the live router. Registered agents include entries that cannot take new work. Eligibility does not indicate current execution. Assignment counts cover distinct lead agents on open Workboard items in this private conversation. The running count requires a running board state. Use /agents for the full Telegram roster.

The December 30 conversation repair reproduced both missed count questions and 11 other misses in a 15-message baseline. The conversation and Telegram suites passed 311 tests. A follow-up run passed 19 conversation, intake and HTTP gateway checks, including a 19-message private chat test and separate coverage for multiple assignments and thread isolation.

The December 30 stabilization suite passed 521 tests across private conversation, factory agents, runtime prompts, operations, pilot restores, board readiness, queue and dispatcher behavior, provider backoff and Telegram. Supervised subprocesses use UTF-8 output. Temporary Windows file locks no longer terminate the watchdog. Unversioned bootstrap identities skip optional blueprint improvement. Roster eligibility refers to routing only. Online and idle capacity are unverified. Department questions show a bounded sample and the matching count. Progress and cancellation instructions never submit work.

### Optional decision model for private chat

Use the following settings for offline classification on the same machine. Restart Butler after editing the installed checkout's ignored `.env`.

```dotenv
BUTLER_INTAKE_PROVIDER=local
BUTLER_INTAKE_THRESHOLD=0.85
BUTLER_INTAKE_EXAMPLES='{"progress":["where are we at"],"thanks":["much appreciated"]}'
```

Local intake needs no model download, API key or network call. It uses weighted English patterns. The score measures rule strength, not the probability of a correct decision. Weak or tied matches prompt a question. Examples are optional exact matches after normalizing greetings, punctuation and case. Use `{}` to clear them. Categories are `chat`, `thanks`, `role`, `agency`, `forge`, `progress`, `clarify` and `work`. A work example can trigger normal routing, so reserve it for explicit assignments. Conflicting configuration causes clarification on the classification path.

Existing shortcuts run first. Use “Butler only” at the beginning of a private message to prevent handoff. Butler also recognizes common refusals such as “don't research anything” before classification. This leaves existing jobs unchanged. Assigned workers can still use their separately configured services.

`BUTLER_INTAKE_PROVIDER=none` keeps the existing local rules and routing. The separate `BUTLER_DECISION_PROVIDER` setting chooses specialists later. For private board chat, the optional intake model interprets unfamiliar wording after admission and replay checks. Familiar local replies, “Butler only”, commands and explicit board work skip this call. The provider receives the current eligible message and the category definitions. Keep intake off if private messages must stay on this machine. Enabling a remote model may incur provider fees.

Set these values in the installed checkout's ignored `.env` and restart the stack to enable [HAL-X System One](https://api.hal-x.ai/docs/thx-01/). Supply the secret separately in `HALX_API_KEY`.

```dotenv
BUTLER_INTAKE_PROVIDER=systemone
BUTLER_INTAKE_MODEL=thx-01
BUTLER_INTAKE_ENDPOINT=https://api.hal-x.ai/v1/systemone
BUTLER_INTAKE_KEY_ENV=HALX_API_KEY
BUTLER_INTAKE_THRESHOLD=0.85
```

For a compatible service, set its model, endpoint and dedicated key variable. The HAL-X key is restricted to the HAL-X endpoint. Use HTTPS or HTTP on loopback. For Jev, set the provider to `jev`, choose its model and configure the existing TypeSafe SDK credentials. Other APIs can implement `DecisionModel.choose(message, criteria)` in `agency.butler.intake` and register the adapter in `ChatIntake.configured`.

The model chooses a category. Butler supplies the answer or reads authorized progress. A confident work decision continues through normal agent routing. A timeout after two seconds, invalid response, missing configuration for an enabled provider, message over 2,000 characters or low score asks for clarification on that path. The threshold must be above 0.5 and at most 1. The initial 0.85 is provisional. Measure missed work and unintended delegation on a labeled sample before rollout. No decision can grant access, approve a release or issue a tool call.

For changes like “Make it shorter”, Butler links a new agent request to the single matching work item. With multiple recent items, select one with `For <reference>, <change>`. For an active task, Butler requests a stop first. After confirmation, it sends the original brief plus the revision to the same agent. If the stop cannot be confirmed, Butler reports that no revision was submitted. Stopping a worker cannot undo external actions already taken.

Use “Cancel it” for one recent task or “For <reference>, cancel” to specify one. Telegram also supports `/cancel <reference>`. Only a confirmed worker stop yields a cancelled result. A worker that finishes first retains its terminal state.

To involve two specialists, try “Have a product manager and a QA specialist collaborate. Draft a launch plan.” The QA alias resolves to Reality Checker. With two eligible named peers, the orchestrator schedules the contributor first. The lead receives the completed contribution as quoted data. Neither agent receives new delegation privileges.

The standard private Telegram poller uses each allowed sender's own Butler identity. Queued requests survive poller restarts in the profile database. Only the original bot and allowed user can receive the notification. A send with an uncertain outcome is never automatically repeated. Use `/status <reference>` to retrieve the result again. Bare `/status` still reports service health.

## Worker memory

Butler binds worker memory to the authenticated owner, stored workspace and thread. Use the same thread to recall earlier work. Unbound Butler jobs cannot read or publish shared worker memories. Earlier executor-only rows are not imported because the worker ID cannot prove ownership.

## Managed Forge adapters

A repository with `.factory/adapter.yaml`, a pinned policy entry or a managed route requires an approved test recipe. Read-only adoption stays available. Review the complete manifest including build, lint and test commands. Configure the trusted Forge process with `AGENCY_FORGE_APPROVED_ADAPTERS`, a JSON object mapping absolute repository paths to approved lowercase SHA-256 values for the exact manifest bytes. Keep approvals outside the repository. Never approve a digest automatically.

The queue records the digest at admission and checks the file and policy again after claiming the job. A changed, missing, linked or unapproved adapter blocks dispatch. Re-review changes and submit a new request. The digest and test command appear in the work order. The adapter grants no release or deployment rights.


## Optional Butler workspace workers

The installed owner stack loads `butler-workers.json` beside the bearer
registry when started with `-OwnerBoard` and `-ApiTokensPath`. An explicit
`AGENCY_BUTLER_WORKERS` path takes priority. Without either configuration
the gateway runs without workspace dispatch.

Workspace status responses include the coordinator's per-node states and a
`blocker` object naming the failed node and finding. The coordinator, queue and
workspace tables all live in the `database` configured by `butler-workers.json`;
they are not stored in the Pilot data directory. `start_stack.ps1` does not
redirect this worker database to central storage.

On the configured PC run `.venv/Scripts/python.exe scripts/studio.py` and
enter a task. This uses the local owner bearer and a separate workspace
secret in the private installation directory. Reuse the printed request ID
with `--request-id` and identical wording to check the same task.

The installed `studio` profile sets `provider` to `tokenrouter-free` and lists
`deepseek/deepseek-v4.1-flash-1214-free` and
`nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` in order. Model calls
send task text and relevant findings to TokenRouter. Keep sensitive tasks
off this profile. The key comes from the Butler resolver and the existing
environment file. The client only accepts the approved models and fixed
TokenRouter HTTPS endpoint. Timeouts and rate limits can advance the chain.
Ordinary chat without workspace context stays on the existing route.

For local inference omit `provider` or set it to `local`.
The example assumes a trusted, zero-cost, local OpenAI-compatible model
server on port 11434. Replace the example names with one to three installed
models, cheapest first. Do not point this at a proxy to a metered or public
provider. The server receives private task text. The client disables
environment proxies and sends requests to loopback only.

```json
{
  "database": "C:/AgencyData/butler-workers.db",
  "workspace": "studio",
  "port": 11434,
  "models": ["small-local", "backup-local"],
  "check_pages": true,
  "public_queries": {
    "When did the Apollo 11 mission launch?": "Apollo 11 launch date"
  }
}
```

Use a dedicated workspace database with one Butler process. Never share
the running pilot's database. The file must exist before startup. To create
a fresh workspace offline, use the following in the checkout's Python
environment with an existing authorized human bearer identity and a private
data directory. The example creates a new database and refuses to overwrite
one. Store the separate workspace secret in a password manager.

```python
from getpass import getpass
from pathlib import Path
from agency.prototype.workspaces_api import WorkspaceStore

path = Path("C:/AgencyData/butler-workers.db")
human = input("Bearer caller ID > ").strip()
secret = getpass("New workspace secret > ")
if not secret or not human:
    raise ValueError("Missing credentials")
path.touch(exist_ok=False)
store = WorkspaceStore(path)
try:
    store.add_human(human, secret)
    store.add_workspace("studio", "Studio", human)
    store.add_member("studio", human, "Operator")
finally:
    store.close()
```

Use the same bearer and cookie jar for all requests on port 8001.
The bearer needs chat send and task read permissions.

1. POST `/v1/requests/workspaces/session` with JSON fields `human_id`
   and `secret`. The human ID must match the bearer caller ID.
2. POST `/v1/message` with a fresh request ID for each new task.
   Repeat the same body and ID to recover an existing request.

```json
{
  "message": "Draft a launch memo with operations and marketing for 40 buns.",
  "context": {"workspace_id": "studio", "request_id": "memo-001"}
}
```

3. GET the returned `status_link` until the request finishes. A reviewed
   website also provides a preview URL. Page checks need Node and the GUI
   Playwright browser installation.
4. DELETE `/v1/requests/workspaces/session` to sign out after work finishes.
   Revocation stops pending work from using that session.

Only an exact, standalone question in `public_queries` enables external
research for a single worker. The mapped public term is sent to search
providers. Leave the mapping empty to disable this. An empty primary result
can trigger Wikipedia article search and title lookup. A fetched passage
is required for a citation. Search snippets are never accepted as evidence.


## Studio continuations and Telegram polling

Use `.venv/Scripts/python.exe scripts/studio.py --parent REQUEST_ID` for a
new turn on a completed Studio request. Single-worker prompts include up to
32 earlier turns on that branch within a 12,000-character budget, with
per-message clipping. An unrelated request ID starts a separate conversation.
For hosted workers, earlier turns also go to the configured provider.

The supported polling launcher is `.venv/Scripts/python.exe scripts/run_telegram_bot.py`.
Check it first with `--check`. In standard polling mode every allowed Telegram
ID requires a distinct human bearer in Butler's registry with caller ID
`telegram:<numeric id>`. The launcher reads `TELEGRAM_BUTLER_REGISTRY` or
the installed registry in the local TheAgency directory. Both processes must
use the same identities. Restart both after credential changes. Earlier
shared owner history stays with the original owner. The installed owner stack enables Telegram with an empty
`telegram.enabled` file beside the registry. Use `-Telegram` to enable it
explicitly or `-Telegram:$false` to disable it for one launch. Stop any
standalone poller first. The stack runs the same preflight, waits for
Butler health and supervises polling with bounded retries. Check
`logs/stack/telegram.log` for polling startup. The supervisor writes
`logs/stack/state/supervisor-state.json` at shutdown.
The common stop command includes Telegram.

The launcher compares the exact committed source and test trees and rejects
uncommitted edits there. To update the pins, verify the proposed trees first,
record test coverage and then copy `git rev-parse HEAD:src` and
`git rev-parse HEAD:tests` from the tested commit into the launcher. Repeat
the preflight on a clean checkout. Do not derive the pins at launch.

The December 28 bridge rollout at `63e968c` passed 462 Butler and gateway tests and 285 Telegram tests. Live checks confirmed the API, Butler, authenticated pilot and polling process started. A private task returned a queue receipt, moved to running and produced a single result notice. Retrying reused the task. “Make it shorter” produced a linked follow-up under the same Workboard topic.

Two Telegram identities used distinct threads against the live gateway. A cross-user status read was denied. The Telegram handler issued an acknowledgement and a final result to the original sender through a mocked outbound adapter. This check does not establish delivery through Telegram's network.

December 28 verification covered all test files matching `test*telegram*.py`
and the Butler context, HTTP auth, gateway HTTP, board scope, work queue,
memory tools, statistics, research, non-coding scorecard and web tools suites.
504 passed and one optional live board test was skipped. The 100-message
test uses a reopened SQLite database and three synthetic threads. The
[separate live probe](2026-12-28-thread-recall-rerun.json) covers four
turns per thread. Telegram handler checks used live Butler and mocked outbound
delivery. No messages were sent as part of the probe.


## Free ZenLLM rotation

The installed owner stack opts in with an empty `zenllm.enabled` file next
to the API token registry. Keep `ZENLLM_API_KEY` in the ignored local
environment file. Remove the marker and restart to disable rotation.
When enabled, prompts and relevant history for the default free DeepSeek
route may go to ZenLLM and TokenRouter. Keep private material off these
hosted routes.

Each regular model adapter and the Studio worker pool alternate the
initial choice between `deepseek-v4.1-flash-1214:free` and
`hy4.1-flash:free`. A generation can retry the other free model before
using the original TokenRouter route. An invalid ZenLLM credential skips
the second attempt. The sequence restarts on process startup. A single
user turn can involve several model calls. Frozen owner dispatches,
explicit different models and local workers keep their configured route.
The service logs `zenllm.completed` with the selected model and source.

## Butler live validation on 2026-12-28

Tested the local stack at c15fb02c using isolated threads and synthetic requests.
The original active threads were restored.

- A duplicate request returned the same task. Other callers could not read it.
  The original thread received one result. A 58-second task produced a final
  notice, with no automatic intermediate milestone observed.
- A request for joint Product Manager and QA work produced one Product Manager
  task and no recorded child tasks. The response claimed joint authorship.
- A mid-task rename and length change shared the Workboard topic but went to
  a separate research agent. The original response still used the old name.
- Two cancellation calls acknowledged intent. The worker finished anyway.
  The request remained queued across 50 polls over more than two minutes.
- In isolated adapter processes, an unavailable model triggered successful
  backup generation. With ZenLLM exhausted, TokenRouter returned the expected
  marker after two HTTP 429 responses. One normal primary response missed
  the exact marker check.
- Live Telegram getMe and both private getChat calls succeeded. The handler
  test used simulated outbound delivery. Real message delivery remains open.

Regression checks for the December 28 fixes passed 435 Butler tests, 87 gateway, dispatcher and specialist tests, and 285 Telegram tests. The final scope and stop ordering changes in 11e9ce8 were covered by the 87-test run.

### Live retest after the fixes

On December 28, the supervised stack started at `30556d75`. The API, Butler and authenticated pilot returned HTTP 200 and Telegram polling started.

- The Product Manager and Reality Checker received separate tasks. A mid-run edit stopped both original workers and restarted both on the same Workboard item. Both completed. The revised answer used the new product name and two nonempty lines.
- The original thread received one waiting notice, one contribution notice and one final answer. No test items remained pending.
- A separate running worker stopped. Two cancellation calls both returned cancelled.
- Simulated requests under both configured Telegram identities produced different markers. Each identity was denied the other result. The real Telegram sendMessage API acknowledged one test result in each intended private chat. This verified outbound routing. No human-originated Telegram update or read receipt was tested.

The follow-up routing qualification passed 59 tests covering explicit summary domains, coding precedence, eligibility, single routing and private turns. A labeled personal shopping list, work handoff or business update starts a new topic even after code review.
