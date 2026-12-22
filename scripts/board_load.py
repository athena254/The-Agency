"""Run only synthetic, no-network workspace load in disposable SQLite stores."""

import argparse
import asyncio
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter, process_time

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.prototype.work_api import router
from agency.prototype.workspaces_api import COOKIE_NAME, WorkspaceStore, workspaces_error_handler
from agency.work_dispatch import Executor, WorkspaceDispatcher
from agency.work_queue import QueueLimits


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


async def run(root, users, items, agents, slots):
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

    def resolve(b):
        ident = (b.human_id, b.request_id)
        marker = "canary_" + b.human_id + "_" + b.request_id + "_end"

        async def model(message, evidence):
            start = perf_counter()
            waits[ident] = start - submitted[ident]
            times["queue"].append(waits[ident])
            assert ident not in entered and marker in evidence and evidence.count("canary_") == 1
            entered.add(ident)
            await hold_slot(active, ident, barrier, min(total, slots), peak)
            intervals[ident] = (start, perf_counter())
            times["model"].append(intervals[ident][1] - start)
            return json.dumps({"board_post": {"parent_seq": 1, "kind": "finding", "body": marker}})

        return Executor("-".join(ident), model, "fake", 0)

    pool = WorkspaceDispatcher(
        store, resolve, QueueLimits(global_slots=slots, per_user_slots=items)
    )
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
                h = {
                    "Origin": "http://127.0.0.1",
                    "Cookie": f"{COOKIE_NAME}={store.open_session(uid).token}",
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
                    jobs.append((h, rid, marker, topic["topic_id"]))
            await pool.drain()
            counts = pool.queue.counts()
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
            if (
                counts.get("completed") != total
                or len(entered) != total
                or len(peak) != min(total, slots)
            ):
                raise AssertionError((counts, len(entered), len(peak), retries, errors))
            for h, rid, marker, tid in jobs:
                result = await api("work/" + rid, h)
                assert result["answer"] == marker
                detail = await api("board/topics/" + tid, h)
                assert [p["body"] for p in detail["posts"]] == [marker, marker]
            for i in range(users):
                h = jobs[i * items][0]
                if users > 1:
                    assert not (
                        await api("board/topics?q=canary_user" + str((i + 1) % users) + "_", h)
                    )["topics"]

            def percentiles(vals):
                return [
                    round(1000 * sorted(vals)[int((len(vals) - 1) * q)], 2)
                    for q in (0.5, 0.95, 0.99)
                ]

            assert max(intervals[k][0] for k in peak) <= min(intervals[k][1] for k in peak)
            return {
                "provider": "synthetic",
                "elapsed_seconds": round(perf_counter() - started, 2),
                "process_cpu_seconds": round(process_time() - cpu, 2),
                "cost": 0,
                "failures": len(errors),
                "per_user_queue_ms": {
                    u: percentiles([w for (user, _), w in waits.items() if u == user])
                    for u in delays
                },
                "read_timeouts": pool.read_timeouts,
                "provider_throttles": pool.provider_throttles,
                "retries": retries,
                "completed": total,
                "peak": len(peak),
                "users": len({i for i, _ in peak}),
                "milliseconds_p50_p95_p99": {k: percentiles(v) for k, v in times.items()},
            }
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["fake"], required=True)
    for key in ("users", "items-per-user", "agents", "slots", "rounds"):
        parser.add_argument("--" + key, type=int, required=True)
    a = parser.parse_args()
    for _ in range(a.rounds):
        with tempfile.TemporaryDirectory() as tmp:
            print(
                json.dumps(
                    asyncio.run(run(Path(tmp), a.users, a.items_per_user, a.agents, a.slots))
                ),
                flush=True,
            )
