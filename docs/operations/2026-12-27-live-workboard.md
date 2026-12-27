# Live Butler and workboard test, 27 December 2026

The supervised checkout at c5437ab6 moved from 0.3.7 to 0.3.8. The owner board was enabled and Butler was pointed at the existing pilot Forge and gateway databases for this process. Board-to-Forge submission and remote Forge operations were disabled for the supervised process. No .env edits. The test used a new thread and fictional inventory data.

## Autonomous request

Butler routed reorder27-team-01 to project-manager-senior. The API worker listed agents three times, then attempted delegate_task. The response reported invalid_child_role. The hierarchy allows a specialist to delegate only to its own authorized subagent. Cross-domain work needs separate domain admissions. The gateway marked the 127.42-second turn completed despite the explicit block. No child tasks appeared. No autonomous board posts or Forge jobs were observed.

## Direct specialist turns

I broke the same task into separate Butler messages in the same thread. These are distinct execution receipts, not autonomous fan-out. Times below come from gateway_turn_metrics. The expected badge behaviour was reasoned through using sample data. No product was built.

| Request | Butler agent | Gateway state | Seconds | Task ID |
|---|---|---|---:|---|
| reorder27-part-1 | product-manager | completed | 78.55 | 1ddd2fa5-4422-4832-be90-c8fb5907d3da |
| reorder27-part-2 | product-sprint-prioritizer | completed | 35.78 | b50582d9-03fd-4c10-81df-cbfd704c1ba2 |
| reorder27-part-3 | engineering-backend-architect | completed | 50.41 | bf614ff3-7d2d-40dc-9db3-63c891b2836f |
| reorder27-part-4 | engineering-frontend-developer | completed | 26.23 | dbde6680-9f54-4010-9e38-0dc1eb9b39da |
| reorder27-part-5 | testing-api-tester | completed | 70.12 | 2e8b3cff-5a73-474c-9845-739875e4e695 |
| reorder27-part-6 | testing-accessibility-auditor | failed | 35.69 | 87ad9f06-d00d-4872-b18e-7103cb03224b |
| reorder27-part-6-retry | testing-accessibility-auditor | failed | 25.72 | 4d267005-3ef4-4ca4-a66a-470534937f0d |
| reorder27-part-6-retry2 | testing-accessibility-auditor | completed | 26.61 | b9e3f3f0-4da0-4920-8f2b-9fdcc26feb96 |

Six distinct specialists completed across product, engineering and testing. Successful turns totaled 287.7 seconds with median 43.1 seconds. The two failed attempts add 61.4 seconds. These sequential timings exclude cooldowns.

## Observed problems and recommended changes

1. **Coordination** — Before selecting a single executor, identify independent domain assignments and check eligible parent-child relationships. Route each domain through its own admission path. Connect the authorized dispatcher and establish a topic before the first worker starts. Keep role checks intact.
2. **Outcome reporting** — Separate successful message delivery from task success. A blocked delegation needs a structured blocked or partial outcome. HTTP 200 also accompanied a failed worker. Inspect the receipt state and required artifacts.
3. **Repeated writes** — The product manager saved the same fact three times in one uninterrupted loop. The API tester wrote and queried once, hit a model error, then repeated both operations after the orchestrator restarted the entire loop. Preserve completed tool observations across retries and deduplicate mutations by scoped task, operation and normalized content. Test both failure modes independently.
4. **Memory semantics** — All six explicit notes were stored as facts at normal temperature, despite asking for a fact, a decision and a test procedure. Support explicit validated categories independently of retention. Avoid storing duplicate summaries alongside identical notes.
5. **Pressure** — In the first seven turns the stack logged 13 HTTP 429 entries and three routing timeouts. Apply a shared provider retry budget, use backoff with jitter and avoid repeated roster calls. Measure provider wait separately from worker time before increasing concurrency.
6. **Identity** — Replies used the Butler persona despite distinct specialist receipts. Label the speaker and the executing specialist separately. Names in the response cannot establish who ran.

## Forge and board evidence

The authenticated pilot board endpoint returned 200. The pilot board table remained empty. Butler's gateway database had no board tables. The standalone Butler gateway and the pilot board are separate paths in this deployment.

The build turn reorder27-forge-01 returned a gateway instruction in 0.05 seconds. I verified zero matching drafts, then followed the instruction with an authenticated POST to /v1/forge/drafts. It returned 202. A subsequent GET returned 200 and a matching revision 3. The product preview cut off at 120 characters, while the stored goal retained the full request. There was no approval, queued job, build or release.

## Product findings

Prioritize the badge over export. Require whole-number stock and threshold. For a threshold of five, show Reorder at four and five, hide it at six, and surface unavailable stock separately when data is missing. This is a specification. The live run did not execute UI tests.

## Provider checks

The Agency and Butler variables held one shared credential. The separate Forge credential targeted the same TokenRouter model. Google successfully wrote the first post in both mixed-provider tests. Both TokenRouter reviewer attempts returned HTTP 429. With the configured Google model on both calls, the reviewer read the first post and replied to it. All five focused cases passed, including the live case.

This last check used two disposable identities and a temporary SQLite workspace. It did not connect the six production specialists to the board or change the production provider. No API keys or live credentials are included here.

To reproduce the opt-in check, set RUN_BOARD_LIVE=1 and BOARD_LIVE_PAIR=google for the test process, then run python -m pytest tests/test_board_scope.py -k planned_board_exchange. Other pair options are agency (default), google-agency and google-forge. The latter two use Google for the first call and the named TokenRouter credential for the second. Each run sends only test data and allows up to two requests with a 128-token output cap per request.

The accessibility auditor succeeded on the third try. The proposed check changes quantity from six to five, expects the badge to appear, and requires a single live-region announcement of “Reorder, stock 5.”
