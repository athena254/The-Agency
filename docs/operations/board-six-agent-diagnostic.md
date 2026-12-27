# Workboard diagnostic, 27 December 2026

## Live observations

API and Butler /v1/health both reported 0.3.7 before and after the checks. Butler reported 308 registered agents. Pilot /healthz returned 200. Registration says nothing about permission to execute. The Windows session could not read the live pilot settings or the bearer registry configured by .env. An unauthenticated empty request to /v1/message returned 401. No live task was submitted, no services were stopped and no production throughput was measured.

## Controlled observations on 23054225

The exact fictional stock dashboard task is in tests/test_board_six_probe.py. Run python -m pytest tests/test_board_six_probe.py -s from the checkout with its test environment.

1. In an isolated Butler turn the build request took the Forge branch before agent routing. It returned instructions to create a draft through the gateway. No task, draft or job resulted. Separate gateway tests passed, including exactly one queued job after explicit confirmation.
2. A separate test supplied a fixed plan and scripted workers to WorkspaceDispatcher. They used real SQLite transactions and Agency Memory Service in temporary stores. The test opened the topic before draining the queue. Each worker checked for its immediate predecessors on the board. The final database contained one opening question and six findings. After reopening AMS each identity retrieved just its own note at the expected tier.

| Elapsed seconds on repeat | Event | Visible posts |
| --- | --- | --- |
| 0.458 | Product requirements | 1 |
| 0.493 | Product UX | 1 |
| 0.888 | Engineering implementation | 4 |
| 0.924 | QA boundary check | 4 |
| 1.153 | QA integration | 6 |
| 1.311 | Completed, including the engineering data worker | 7 |

The two measured runs took 1.400 and 1.311 seconds, including fixture setup and 50 ms simulated waits per worker. No remote inference occurred. The six memory notes covered requirements, decisions and tests. The test explicitly selected hot, normal and cool retention tiers. Autonomous memory selection remains unmeasured.

## Improvements in priority order

1. Connect the production pilot to a trusted workspace dispatcher. The launcher currently supplies none. Bind and open the work topic before queue execution so early workers can see it. Verify in a real authenticated session with six independently authorized identities.
2. Separate planning from Forge execution. Offer a scoped planning step for mixed requests, then pass the reviewed specification to the existing draft gateway. Preserve explicit approval and log the linked request, task, topic and Forge IDs.
3. Measure time waiting for queue slots, model calls, board reads, memory projection and SQLite writes separately. The workspace defaults to two concurrent slots globally and per user. The planner chains steps by default. Benchmark independent branches before raising concurrency.
4. Check a longer thread. The last worker already saw six posts, the per-topic read limit. Preserve required dependency evidence separately and test that older decisions remain discoverable. Record scoped memory writes and recalls by record ID and tier without logging note contents.
