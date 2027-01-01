"""Run only synthetic, no-network workspace load in disposable SQLite stores."""

import argparse
import asyncio
import json
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter, process_time

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.prototype.work_api import router
from agency.prototype.workspaces_api import COOKIE_NAME, WorkspaceStore, workspaces_error_handler
from agency.work_dispatch import Executor, Throttled, WorkspaceDispatcher
from agency.work_queue import QueueLimits


@dataclass(frozen=True)
class Faults:
    """Opt-in deterministic fault plan.

    ``throttle_every`` refuses every Nth model call (each item at most once, so
    retries always converge); ``slow_users`` sleeps before finishing the model
    call of those user indices; ``revoke_after`` revokes ``revoke_user``'s
    session once it has that many completed model calls; ``restart_after``
    rebuilds the dispatcher (new worker, same durable store) at the first drain
    boundary, once at least that many model calls ran and work remains.
    """

    throttle_every: int = 0
    slow_users: tuple[int, ...] = ()
    slow_seconds: float = 0.1
    revoke_after: int = 0
    revoke_user: int = 0
    restart_after: int = 0


def fault_plan(faults):
    """Accept ``None``, a :class:`Faults` or a plain mapping (CLI JSON)."""
    if faults is None or isinstance(faults, Faults):
        return faults
    data = dict(faults)
    if "slow_users" in data:
        data["slow_users"] = tuple(data["slow_users"])
    return Faults(**data)


async def hold_slot(active, ident, barrier, needed, peak):
    """Count an in-flight call, then drop it if the barrier times out."""
    active.add(ident)
    try:
        if len(active) > len(peak):
            peak.clear()
            peak.update(active)
        if len(active) >= needed:
            barrier.set()
        await asyncio.wait_for(barrier.wait(), 60)
        await asyncio.sleep(0.001)
    finally:
        active.discard(ident)


def first_response_delay(submissions, deliveries):
    """Earliest delivery minus earliest submission, per user.

    This is the wait until the first answer, not the fastest single item.
    """
    first_sub = {}
    first_del = {}
    for (user, _item), when in submissions.items():
        if user not in first_sub or when < first_sub[user]:
            first_sub[user] = when
    for user, _item, when in deliveries:
        if user not in first_del or when < first_del[user]:
            first_del[user] = when
    return {user: (first_del[user] - first_sub[user]).total_seconds() for user in first_sub}


def reconcile_faults(conn, total):
    """Check exactly-once delivery and tally explicit terminal outcomes per item.

    Returns ``(tally, outcomes, outbox, foreign)`` where ``outcomes`` maps
    ``user/item`` to completed / blocked / uncertain / failed, ``outbox`` counts
    rows, delivered rows and undelivered ones, and ``foreign`` counts published
    markers that do not belong to an admitted item.
    """
    rows = conn.execute(
        """SELECT b.human_id,b.request_id,b.state,b.answer,
                  a.status,o.delivered_at,o.payload_json
           FROM work_bindings b
           LEFT JOIN wq_assignments a ON a.task_id=b.task_id AND a.partition=b.partition
           LEFT JOIN wq_outbox o ON o.source=b.task_id
           WHERE b.operation='admit'"""
    ).fetchall()
    terminal = ("completed", "blocked", "uncertain", "failed")
    outcomes = {}
    markers = {}
    for user, rid, binding_state, answer, assignment_state, delivered_at, _payload in rows:
        key = str(user) + "/" + str(rid)
        if delivered_at is None:
            raise AssertionError(("stranded outbox", key))
        state = str(binding_state)
        if state == "cancelled":
            state = "uncertain"
        if state not in terminal:
            state = str(assignment_state)
        if state not in terminal:
            state = "uncertain"
        outcomes[key] = state
        marker = "canary_" + str(user) + "_" + str(rid) + "_end"
        markers[marker] = key
        if answer is not None and answer != marker:
            raise AssertionError(("foreign answer", key, answer))
        if state == "completed" and (binding_state != "completed" or answer != marker):
            raise AssertionError(("lost completion", key, state, answer))
        if state == "blocked" and answer is not None:
            raise AssertionError(("blocked with answer", key))
    assert len(rows) == total, (len(rows), total)

    tally = {key: 0 for key in terminal}
    for state in outcomes.values():
        tally[state] += 1

    published = {}
    foreign = 0
    for (body,) in conn.execute("SELECT body FROM board_posts WHERE body LIKE 'canary_%'"):
        key = markers.get(str(body))
        if key is None:
            foreign += 1
            continue
        published[key] = published.get(key, 0) + 1
    for key, state in outcomes.items():
        if published.get(key, 0) > (2 if state == "completed" else 1):
            raise AssertionError(("duplicate publication", key, published[key]))

    outbox_rows = int(conn.execute("SELECT COUNT(*) FROM wq_outbox").fetchone()[0])
    delivered = int(
        conn.execute("SELECT COUNT(*) FROM wq_outbox WHERE delivered_at IS NOT NULL").fetchone()[0]
    )
    if outbox_rows != total:
        raise AssertionError(("outbox rows", outbox_rows, total))
    return (
        tally,
        outcomes,
        {"rows": outbox_rows, "delivered": delivered, "stranded": outbox_rows - delivered},
        foreign,
    )


async def run(root, users, items, agents, slots, *, faults=None):
    plan = fault_plan(faults)
    started = perf_counter()
    cpu = process_time()
    total = users * items
    if min(users, items, slots) < 1 or agents < total:
        raise ValueError("one distinct synthetic identity required per assignment")
    store = WorkspaceStore(root / "workspace.db")
    entered = set()
    active = set()
    peak = set()
    barrier = asyncio.Event()
    times = {"read": [], "write": [], "queue": [], "model": []}
    submitted = {}
    submitted_at = {}
    waits = {}
    intervals = {}
    tokens = {}
    revoked = set()
    served = {}
    throttled = set()
    calls = 0
    restarts = 0
    user_index = {f"user{i}": i for i in range(users)}
    needed = min(total, slots)
    if plan and plan.revoke_after and plan.revoke_user in range(users):
        # A revoked user's remainder may never enter: do not hold the overlap
        # barrier to its 60 s timeout waiting for identities that cannot run.
        needed = max(1, min(needed, total - max(0, items - plan.revoke_after)))

    def resolve(b):
        nonlocal calls
        ident = (b.human_id, b.request_id)
        marker = "canary_" + b.human_id + "_" + b.request_id + "_end"
        index = user_index.get(b.human_id, -1)

        async def model(message, evidence):
            nonlocal calls
            calls += 1
            if (
                plan
                and plan.throttle_every
                and calls % plan.throttle_every == 0
                and ident not in throttled
            ):
                # Each item is refused at most once, so a retry always converges.
                throttled.add(ident)
                raise Throttled()
            start = perf_counter()
            waits[ident] = start - submitted[ident]
            times["queue"].append(waits[ident])
            assert ident not in entered and marker in evidence and evidence.count("canary_") == 1
            entered.add(ident)
            await hold_slot(active, ident, barrier, needed, peak)
            if plan and index in plan.slow_users:
                await asyncio.sleep(plan.slow_seconds)
            intervals[ident] = (start, perf_counter())
            times["model"].append(intervals[ident][1] - start)
            if plan and plan.revoke_after and index == plan.revoke_user:
                served[b.human_id] = served.get(b.human_id, 0) + 1
                if served[b.human_id] == plan.revoke_after:
                    store.revoke_session(tokens[b.human_id])
                    revoked.add(b.human_id)
            return json.dumps({"board_post": {"parent_seq": 1, "kind": "finding", "body": marker}})

        return Executor("-".join(ident), model, "fake", 0)

    def build_pool():
        return WorkspaceDispatcher(
            store, resolve, QueueLimits(global_slots=slots, per_user_slots=items)
        )

    pool = build_pool()
    app = FastAPI()
    app.state.workspaces_store = store
    app.state.board_enabled = True
    app.state.human_work_queue = pool
    app.add_exception_handler(PilotError, workspaces_error_handler)
    app.include_router(router)
    jobs = []
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1/api/workspaces/test/"
        ) as client:

            async def api(path, h, body=None):
                start = perf_counter()
                res = (
                    await client.post(path, headers=h, json=body)
                    if body
                    else await client.get(path, headers=h)
                )
                times["write" if body else "read"].append(perf_counter() - start)
                res.raise_for_status()
                return res.json()

            for i in range(users):
                uid = f"user{i}"
                store.add_human(uid, "synthetic-local-secret", uid)
                if not i:
                    store.add_workspace("test", "Test", uid)
                store.add_member("test", uid, "Operator")
                session = store.open_session(uid)
                tokens[uid] = session.token
                h = {
                    "Origin": "http://127.0.0.1",
                    "Cookie": f"{COOKIE_NAME}={session.token}",
                }
                for j in range(items):
                    rid = f"item{j}"
                    submitted[uid, rid] = perf_counter()
                    submitted_at[uid, rid] = datetime.now(UTC)
                    binding = await api(
                        "work", h, {"request_id": rid, "message": "Explain this result"}
                    )
                    marker = f"canary_{uid}_{rid}_end"
                    topic = await api(
                        "board/topics",
                        h,
                        {
                            "request_id": rid,
                            "work_id": binding["work_id"],
                            "thread_id": binding["thread_id"],
                            "title": "Same question",
                            "body": marker,
                        },
                    )
                    jobs.append((uid, h, rid, marker, topic["topic_id"]))
            await pool.drain()
            counts = pool.queue.counts()
            retired = (0, 0)
            if (
                plan
                and plan.restart_after
                and counts.get("pending")
                and calls >= plan.restart_after
            ):
                # Restart mid-run: a fresh dispatcher over the same durable store.
                retired = (pool.read_timeouts, pool.provider_throttles)
                pool = build_pool()
                restarts = 1
            for delay in (2, 4):
                if not counts.get("pending"):
                    break
                await asyncio.sleep(delay)
                await pool.drain()
                counts = pool.queue.counts()
            import sqlite3
            from contextlib import closing

            with closing(sqlite3.connect(store.db_path)) as c:
                retries = c.execute("SELECT SUM(attempts-1) FROM wq_assignments").fetchone()[0]
                delivery = c.execute("""SELECT b.human_id,b.request_id,o.delivered_at,b.created_at
                 FROM work_bindings b JOIN wq_outbox o ON o.partition=b.partition AND o.task_id=b.task_id""").fetchall()

                assert len(delivery) == total and len({(u, r) for u, r, _, _ in delivery}) == total
                delays = first_response_delay(
                    submitted_at,
                    (
                        (user, rid, datetime.fromisoformat(end))
                        for user, rid, end, _begin in delivery
                    ),
                )
                assert len(delays) == users
                times["first_response"] = list(delays.values())
                errors = c.execute(
                    "SELECT json_extract(payload_json,'$.failure_type'),COUNT(*) FROM wq_outbox WHERE json_extract(payload_json,'$.state')='failed' GROUP BY 1"
                ).fetchall()
                tally = outcomes = outbox = foreign = None
                if plan:
                    tally, outcomes, outbox, foreign = reconcile_faults(c, total)
            if plan:
                if (
                    sum(tally.values()) != total
                    or len(peak) < needed
                    or tally["completed"] > len(entered)
                ):
                    raise AssertionError((tally, len(peak), needed, len(entered), retries, errors))
            elif (
                counts.get("completed") != total
                or len(entered) != total
                or len(peak) != min(total, slots)
            ):
                raise AssertionError((counts, len(entered), len(peak), retries, errors))
            for uid, h, rid, marker, tid in jobs:
                if plan and (outcomes[uid + "/" + rid] != "completed" or uid in revoked):
                    continue
                result = await api("work/" + rid, h)
                assert result["answer"] == marker
                detail = await api("board/topics/" + tid, h)
                assert [p["body"] for p in detail["posts"]] == [marker, marker]
            for i in range(users):
                h = jobs[i * items][1]
                if users > 1 and not (plan and f"user{i}" in revoked):
                    assert not (
                        await api("board/topics?q=canary_user" + str((i + 1) % users) + "_", h)
                    )["topics"]

            def percentiles(vals):
                return [
                    round(1000 * sorted(vals)[int((len(vals) - 1) * q)], 2)
                    for q in (0.5, 0.95, 0.99)
                ]

            assert max(intervals[k][0] for k in peak) <= min(intervals[k][1] for k in peak)
            report = {
                "provider": "synthetic",
                "elapsed_seconds": round(perf_counter() - started, 2),
                "process_cpu_seconds": round(process_time() - cpu, 2),
                "cost": 0,
                # Revoked assignments can emit a failed event but end blocked.
                "failures": tally["failed"] if plan else sum(count for _, count in errors),
                "failed_outbox_events": sum(count for _, count in errors),
                "per_user_queue_ms": {
                    u: percentiles([w for (user, _), w in waits.items() if u == user])
                    for u in delays
                },
                "read_timeouts": retired[0] + pool.read_timeouts,
                "provider_throttles": retired[1] + pool.provider_throttles,
                "retries": retries,
                "completed": tally["completed"] if plan else total,
                "peak": len(peak),
                "users": len({i for i, _ in peak}),
                "milliseconds_p50_p95_p99": {k: percentiles(v) for k, v in times.items()},
            }
            if plan:
                per_user_model = {
                    u: percentiles([e - s for (user, _), (s, e) in intervals.items() if user == u])
                    for u in (f"user{i}" for i in range(users))
                    if any(user == u for user, _ in intervals)
                }
                report.update(
                    {
                        "faults": {
                            "throttle_every": plan.throttle_every,
                            "slow_users": list(plan.slow_users),
                            "slow_seconds": plan.slow_seconds,
                            "revoke_after": plan.revoke_after,
                            "revoke_user": plan.revoke_user,
                            "restart_after": plan.restart_after,
                        },
                        "terminal_outcomes": tally,
                        "item_outcomes": outcomes,
                        "outbox": outbox,
                        "foreign_markers": foreign,
                        "restarts": restarts,
                        "per_user_model_ms": per_user_model,
                    }
                )
            return report
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["fake"], required=True)
    for key in ("users", "items-per-user", "agents", "slots", "rounds"):
        parser.add_argument("--" + key, type=int, required=True)
    parser.add_argument("--faults", action="store_true", help="run the canned fault scenario")
    parser.add_argument("--fault-plan", help="fault plan as JSON, e.g. '{\"throttle_every\": 5}'")
    a = parser.parse_args()
    faults = None
    if a.fault_plan:
        faults = json.loads(a.fault_plan)
    elif a.faults:
        faults = Faults(
            throttle_every=1,
            slow_users=(0, 1),
            slow_seconds=0.05,
            revoke_after=2,
            revoke_user=0,
            restart_after=1,
        )
    for _ in range(a.rounds):
        with tempfile.TemporaryDirectory() as tmp:
            print(
                json.dumps(
                    asyncio.run(
                        run(Path(tmp), a.users, a.items_per_user, a.agents, a.slots, faults=faults)
                    )
                ),
                flush=True,
            )
