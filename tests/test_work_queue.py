"""Tests for Task 10b (fair durable scheduling) and Task 10c (fan-out/join coordinator)."""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agency.admission.models import PilotError
from agency.board_scope import WorkBindingStore, WorkScope
from agency.prototype.board_store import connect_sqlite
from agency.work_coordinator import (
    WorkCoordinator,
    WorkNode,
    classify_request,
    team_blocker,
)
from agency.work_queue import (
    ClaimedAssignment,
    QueueLimits,
    WorkAssignment,
    WorkQueue,
)


def _scope(user: str, work: str = "w1", ws: str = "ws-1") -> WorkScope:
    return WorkScope(
        realm="human", workspace_id=ws, human_id=user, thread_id=f"thr-{user}", work_id=work
    )


def test_noisy_user(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    q = WorkQueue(
        db,
        limits=QueueLimits(
            global_slots=300,
            per_user_slots=6,
            per_agent_slots=1,
            pending_per_user=1500,
            pending_global=5000,
        ),
    )
    q.initialize()

    # Queue 1,000 jobs for noisy user-0 BEFORE 1 job each for 49 other users.
    noisy = _scope("user-0")
    q.enqueue_many(
        [
            WorkAssignment(
                task_id=f"noisy-{i:04d}",
                scope=noisy,
                agent_id=f"agent-noisy-{i:04d}",
                provider_pool="default",
                payload={"idx": i},
            )
            for i in range(1000)
        ]
    )
    for u in range(1, 50):
        q.enqueue(
            WorkAssignment(
                task_id=f"fair-{u:02d}",
                scope=_scope(f"user-{u}"),
                agent_id=f"agent-fair-{u:02d}",
                provider_pool="default",
                payload={"u": u},
            )
        )

    # First 50 claims must serve ALL 50 distinct users (one per user per round).
    claimed = []
    for _ in range(50):
        item = q.claim_next(worker_id="worker-1")
        assert item is not None
        claimed.append(item)
    served_users = {item.scope.human_id for item in claimed}
    assert len(served_users) == 50

    # Unscoped worker with empty worker_id cannot claim human work.
    with pytest.raises(PilotError):
        q.claim_next(worker_id="")

    # Next claim starts round 2 and can serve user-0 again.
    nxt = q.claim_next(worker_id="worker-1")
    assert nxt is not None


def test_limits_across_workers(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    limits = QueueLimits(
        global_slots=4,
        per_user_slots=2,
        per_agent_slots=1,
        provider_slots={"pool-a": 2},
        user_budget_limit=5.0,
        forge_sandbox_slots=1,
        pending_per_user=100,
        pending_global=500,
    )
    q1 = WorkQueue(db, limits=limits)
    q2 = WorkQueue(db, limits=limits)
    q1.initialize()

    # Alice has 4 jobs: 2 share agent-x (per-agent cap 1), 1 exceeds budget later.
    alice = _scope("alice")
    bob = _scope("bob")
    carol = _scope("carol")

    q1.enqueue(
        WorkAssignment(
            task_id="a1",
            scope=alice,
            agent_id="agent-x",
            provider_pool="pool-a",
            cost_reservation=3.0,
        )
    )
    q1.enqueue(
        WorkAssignment(
            task_id="a2",
            scope=alice,
            agent_id="agent-x",
            provider_pool="pool-a",
            cost_reservation=1.0,
        )
    )  # same agent blocked
    q1.enqueue(
        WorkAssignment(
            task_id="a3",
            scope=alice,
            agent_id="agent-y",
            provider_pool="pool-a",
            cost_reservation=3.0,
        )
    )  # over budget
    q1.enqueue(
        WorkAssignment(
            task_id="b1",
            scope=bob,
            agent_id="agent-b",
            provider_pool="pool-a",
            cost_reservation=1.0,
        )
    )
    q1.enqueue(
        WorkAssignment(
            task_id="c1",
            scope=carol,
            agent_id="agent-c",
            provider_pool="pool-b",
            cost_reservation=1.0,
        )
    )
    q1.enqueue(
        WorkAssignment(
            task_id="f1",
            scope=bob,
            agent_id="agent-f1",
            provider_pool="pool-b",
            requires_forge_sandbox=True,
        )
    )
    q1.enqueue(
        WorkAssignment(
            task_id="f2",
            scope=carol,
            agent_id="agent-f2",
            provider_pool="pool-b",
            requires_forge_sandbox=True,
        )
    )

    # Race two independent dispatcher handles concurrently.
    def drain(worker: WorkQueue, wid: str) -> list[str]:
        got: list[str] = []
        for _ in range(10):
            c = worker.claim_next(worker_id=wid)
            if c is None:
                break
            got.append(c.task_id)
        return got

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        r1 = pool.submit(drain, q1, "disp-1")
        r2 = pool.submit(drain, q2, "disp-2")
        all_claimed = r1.result() + r2.result()

    # No duplicate claims across processes.
    assert len(all_claimed) == len(set(all_claimed))
    # Global cap respected (<= 4).
    assert len(all_claimed) <= 4
    # Same agent never claimed twice simultaneously.
    assert not ("a1" in all_claimed and "a2" in all_claimed)
    # Alice's budget-exhausted task a3 does not block bob/carol.
    assert "a3" not in all_claimed
    # Forge sandbox cap 1 respected.
    assert not ("f1" in all_claimed and "f2" in all_claimed)


def test_restart_no_duplicate(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    q = WorkQueue(db, lease_seconds=1)
    q.initialize()
    s = _scope("alice", "w-restart")
    q.enqueue(
        WorkAssignment(
            task_id="t-1",
            scope=s,
            agent_id="agent-1",
            provider_pool="default",
            cost_reservation=2.0,
        )
    )

    claimed = q.claim_next(worker_id="w-old")
    assert claimed is not None
    assert claimed.lease_gen == 1

    # Simulate crash recovery after lease expiry.
    q.expire_lease_for_test("t-1")
    recovered = q.recover_expired_leases()
    assert recovered == 1

    # Re-open fresh queue handle (simulating restart).
    q2 = WorkQueue(db, lease_seconds=30)
    reclaimed = q2.claim_next(worker_id="w-new")
    assert reclaimed is not None
    assert reclaimed.task_id == "t-1"
    assert reclaimed.lease_gen == 2

    # Late old worker cannot complete, overwrite, post outbox, or charge twice.
    ok_old = q2.complete_fenced(
        task_id="t-1",
        lease_owner="w-old",
        lease_gen=1,
        result={"finding": "stale"},
        outbox_source="src-stale",
        outbox_payload={"text": "stale"},
    )
    assert ok_old is False

    # Current worker commits completion + outbox atomically.
    ok_new = q2.complete_fenced(
        task_id="t-1",
        lease_owner="w-new",
        lease_gen=2,
        result={"finding": "fresh"},
        outbox_source="src-t1",
        outbox_payload={"text": "fresh"},
    )
    assert ok_new is True

    # Outbox exists exactly once and replay/ack is idempotent.
    pending = q2.pending_outbox()
    assert len(pending) == 1
    assert pending[0]["source"] == "src-t1"
    assert pending[0]["payload"]["text"] == "fresh"
    q2.ack_outbox("src-t1")
    assert q2.pending_outbox() == []

    # Second completion with same lease is a no-op (no duplicate outbox or double release).
    assert (
        q2.complete_fenced(
            task_id="t-1",
            lease_owner="w-new",
            lease_gen=2,
            result={"finding": "dup"},
            outbox_source="src-t1",
            outbox_payload={"text": "dup"},
        )
        is False
    )

    # Attempt-scoped isolated path helper never collides across users/attempts.
    p1 = q2.isolated_root(tmp_path / "roots", claimed)
    p2 = q2.isolated_root(tmp_path / "roots", reclaimed)
    assert p1 != p2
    assert p1.is_relative_to(tmp_path / "roots")


@pytest.mark.asyncio
async def test_independent_then_dependent(tmp_path: Path) -> None:
    db = tmp_path / "coord.db"
    q = WorkQueue(db, limits=QueueLimits(global_slots=10, per_user_slots=6, per_agent_slots=1))
    q.initialize()
    coord = WorkCoordinator(q)
    coord.initialize()
    s = _scope("alice", "w-dag")

    # Reject cyclic dependency DAGs.
    with pytest.raises(PilotError):
        coord.submit_dag(
            s,
            request_id="dag-cycle",
            nodes=[
                WorkNode(node_id="a", agent_id="agent-a", goal="A", depends_on=("b",)),
                WorkNode(node_id="b", agent_id="agent-b", goal="B", depends_on=("a",)),
            ],
        )

    # Valid fan-out (A, B independent) -> join (C depends on A and B).
    dag_id, replayed = coord.submit_dag(
        s,
        request_id="dag-1",
        nodes=[
            WorkNode(node_id="a", agent_id="agent-a", goal="Check db"),
            WorkNode(node_id="b", agent_id="agent-b", goal="Check api"),
            WorkNode(node_id="c", agent_id="agent-c", goal="Synthesize", depends_on=("a", "b")),
        ],
    )
    assert replayed is False
    # Exact replay returns same dag_id.
    dag_id2, replayed2 = coord.submit_dag(
        s,
        request_id="dag-1",
        nodes=[
            WorkNode(node_id="a", agent_id="agent-a", goal="Check db"),
            WorkNode(node_id="b", agent_id="agent-b", goal="Check api"),
            WorkNode(node_id="c", agent_id="agent-c", goal="Synthesize", depends_on=("a", "b")),
        ],
    )
    assert replayed2 is True and dag_id2 == dag_id

    # Both A and B must start at barrier before either completes; C is NOT queued yet.
    c1 = q.claim_next(worker_id="w1")
    c2 = q.claim_next(worker_id="w2")
    assert {c1.payload["node_id"], c2.payload["node_id"]} == {"a", "b"}
    assert q.claim_next(worker_id="w3") is None  # C cannot start yet

    barrier = threading.Barrier(2, timeout=5)

    def run_node(item: object, text: str) -> None:
        barrier.wait()
        coord.settle_node(
            item,
            status="completed",
            finding=text,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_node, c1, f"finding-from-{c1.payload['node_id']}")
        f2 = pool.submit(run_node, c2, f"finding-from-{c2.payload['node_id']}")
        f1.result()
        f2.result()

    # Now C is ready and carries both attributed findings.
    c3 = q.claim_next(worker_id="w3")
    assert c3 is not None and c3.payload["node_id"] == "c"
    dep_findings = c3.payload["dependency_findings"]
    assert dep_findings["a"]["finding"] == "finding-from-a"
    assert dep_findings["b"]["finding"] == "finding-from-b"
    coord.settle_node(c3, status="completed", finding="combined synthesis")
    assert coord.dag_status(s.partition, dag_id)["state"] == "completed"

    # Failure propagation: if B fails, C is blocked with partial evidence.
    dag_fail, _ = coord.submit_dag(
        s,
        request_id="dag-fail",
        nodes=[
            WorkNode(node_id="a", agent_id="agent-a", goal="Check db"),
            WorkNode(node_id="b", agent_id="agent-b", goal="Check api"),
            WorkNode(node_id="c", agent_id="agent-c", goal="Synthesize", depends_on=("a", "b")),
        ],
    )
    x1 = q.claim_next(worker_id="w1")
    x2 = q.claim_next(worker_id="w2")
    assert x1 is not None and x2 is not None
    for x in (x1, x2):
        if x.payload["node_id"] == "a":
            coord.settle_node(x, status="completed", finding="a-ok")
        else:
            coord.settle_node(x, status="failed", finding="b-boom")
    assert q.claim_next(worker_id="w3") is None
    st = coord.dag_status(s.partition, dag_fail)
    assert st["state"] == "blocked"
    assert st["nodes"]["a"]["finding"] == "a-ok"
    assert st["nodes"]["c"]["state"] == "blocked"

    # Cancel test.
    dag_cancel, _ = coord.submit_dag(
        s,
        request_id="dag-cancel",
        nodes=[WorkNode(node_id="a", agent_id="agent-a", goal="slow")],
    )
    assert coord.cancel_dag(s.partition, dag_cancel) is True
    assert coord.dag_status(s.partition, dag_cancel)["state"] == "cancelled"

    # Classification helper sanity.
    assert (
        classify_request("Follow these directions in order and calculate the distance.")
        == "direct_answer"
    )
    assert classify_request("Where is my order?") == "retrieval"
    assert classify_request("Track order #123") == "retrieval"
    assert classify_request("What is 2+2?") == "direct_answer"
    assert classify_request("Did my retry work?") == "retrieval"
    assert classify_request("Investigate the failing retry and compare API logs") == "admitted_work"


def test_cancel_while_running_is_fenced(tmp_path: Path) -> None:
    db = tmp_path / "cancel.db"
    q = WorkQueue(db)
    q.initialize()
    s = _scope("alice", "w-cancel")
    q.enqueue(WorkAssignment("t-1", s, "agent-1", cost_reservation=2.0))
    claimed = q.claim_next(worker_id="w1")
    assert claimed is not None
    assert q.cancel_task(s.partition, "t-1") is True
    # A late worker under the old lease can neither settle nor publish.
    assert (
        q.complete_fenced(
            task_id="t-1",
            lease_owner=claimed.lease_owner,
            lease_gen=claimed.lease_gen,
            result={"finding": "late"},
            outbox_source="src-t1",
            outbox_payload={"text": "late"},
        )
        is False
    )
    assert q.counts() == {"cancelled": 1}
    assert q.pending_outbox() == []
    # Cancellation never charges the reservation.
    with closing(connect_sqlite(db)) as conn:
        spent = conn.execute("SELECT COALESCE(SUM(spent_budget), 0) FROM wq_users").fetchone()[0]
    assert spent == 0

    # A queued DAG node cancelled while running still reaches one terminal state.
    coord = WorkCoordinator(q)
    coord.initialize()
    dag_id, _ = coord.submit_dag(
        s,
        request_id="dag-running",
        nodes=[
            WorkNode(node_id="a", agent_id="agent-a", goal="slow"),
            WorkNode(node_id="b", agent_id="agent-b", goal="next", depends_on=("a",)),
        ],
    )
    running = q.claim_next(worker_id="w2")
    assert running is not None and running.payload["node_id"] == "a"
    assert q.cancel_task(s.partition, running.task_id) is True
    # The late settlement is fenced and the DAG still reaches one terminal state.
    assert coord.settle_node(running, status="completed", finding="late") is False
    status = coord.dag_status(s.partition, dag_id)
    assert status["state"] == "cancelled"
    assert {node["state"] for node in status["nodes"].values()} == {"cancelled"}
    assert q.claim_next(worker_id="w3") is None

    # A cancelled non-DAG binding is terminalized, not left queued/running.
    bindings = WorkBindingStore(db)
    bindings.initialize()
    base = WorkScope.base(realm="human", workspace_id="ws-1", human_id="alice")
    binding, _ = bindings.admit(base, request_id="req-bind", thread_id="thr-alice", message="do it")
    assert bindings.link_task(base.partition, "req-bind", "t-bind").task_id == "t-bind"
    q.enqueue(WorkAssignment("t-bind", binding.scope(), "agent-b"))
    bound = q.claim_next(worker_id="w4")
    assert bound is not None
    assert q.cancel_task(base.partition, "t-bind") is True
    terminal = bindings.get(base.partition, "req-bind")
    assert terminal is not None and terminal.state == "cancelled"


def test_three_level_failure_chain(tmp_path: Path) -> None:
    db = tmp_path / "chain.db"
    q = WorkQueue(db)
    q.initialize()
    coord = WorkCoordinator(q)
    coord.initialize()
    s = _scope("alice", "w-chain")
    dag_id, _ = coord.submit_dag(
        s,
        request_id="dag-chain",
        nodes=[
            WorkNode("a", "agent-a", "root"),
            WorkNode("b", "agent-b", "middle", depends_on=("a",)),
            WorkNode("c", "agent-c", "deep", depends_on=("b",)),
            WorkNode("d", "agent-d", "leaf", depends_on=("c",)),
        ],
    )
    root = q.claim_next(worker_id="w1")
    assert root is not None and root.payload["node_id"] == "a"
    assert coord.settle_node(root, status="failed", finding="root-boom") is True

    status = coord.dag_status(s.partition, dag_id)
    assert status["state"] == "blocked"
    assert status["nodes"]["a"]["state"] == "failed"
    assert {nid: status["nodes"][nid]["state"] for nid in ("b", "c", "d")} == {
        "b": "blocked",
        "c": "blocked",
        "d": "blocked",
    }
    # One terminal DAG state and no descendant is claimable.
    assert q.counts() == {"failed": 1}
    assert q.claim_next(worker_id="w2") is None


def test_deadline_expiry_before_downstream_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": datetime.now(UTC)}
    monkeypatch.setattr("agency.work_coordinator._now_iso", lambda: clock["now"].isoformat())

    db = tmp_path / "deadline.db"
    q = WorkQueue(db)
    q.initialize()
    coord = WorkCoordinator(q)
    coord.initialize()
    s = _scope("alice", "w-deadline")
    dag_id, _ = coord.submit_dag(
        s,
        request_id="dag-deadline",
        nodes=[
            WorkNode(node_id="a", agent_id="agent-a", goal="first"),
            WorkNode(node_id="b", agent_id="agent-b", goal="next", depends_on=("a",)),
        ],
        deadline_iso=(clock["now"] + timedelta(seconds=10)).isoformat(),
    )
    first = q.claim_next(worker_id="w1")
    assert first is not None and first.payload["node_id"] == "a"
    assert coord.settle_node(first, status="completed", finding="ok") is True

    clock["now"] += timedelta(seconds=11)
    # The expired DAG is retired before the ready successor can be claimed.
    assert coord.claim_next(worker_id="w2") is None
    assert coord.dag_status(s.partition, dag_id)["state"] == "cancelled"
    assert q.claim_next(worker_id="w3") is None


def test_expired_result_and_blocked_prefix(tmp_path):
    q = WorkQueue(tmp_path / "q.db", limits=QueueLimits(global_slots=3, per_user_slots=3))
    q.initialize()
    q.enqueue_many(
        [WorkAssignment(str(i), _scope("alice"), "busy") for i in range(18)]
        + [WorkAssignment("last", _scope("alice"), "free")]
    )
    a = q.claim_next(worker_id="worker")
    assert q.claim_next(worker_id="other").task_id == "last"
    q.expire_lease_for_test(a.task_id)
    assert not q.complete_fenced(
        task_id=a.task_id, lease_owner=a.lease_owner, lease_gen=a.lease_gen
    )


def test_join_limits_and_deadline(tmp_path):
    q = WorkQueue(tmp_path / "q.db")
    q.initialize()
    c = WorkCoordinator(q)
    c.initialize()
    nodes = [
        WorkNode("a", "one", "start"),
        WorkNode("b", "two", "finish", ("a",), provider_pool="restricted", cost_reservation=3),
    ]
    with pytest.raises(PilotError):
        c.submit_dag(
            _scope("alice"), request_id="old", nodes=nodes, deadline_iso="2001-01-01T00:00:00+00:00"
        )
    c.submit_dag(_scope("alice"), request_id="r", nodes=nodes)
    assert c.settle_node(q.claim_next(worker_id="x"), status="completed", finding="ok")
    b = q.claim_next(worker_id="y")
    assert (b.provider_pool, b.cost_reservation) == ("restricted", 3)


# --- Budget accounting at settlement -----------------------------------------


def _spent(db: Path) -> float:
    with closing(connect_sqlite(db)) as conn:
        row = conn.execute("SELECT COALESCE(SUM(spent_budget), 0) FROM wq_users").fetchone()
    return float(row[0])


def _running(tmp_path: Path, cost: float = 2.0) -> tuple[WorkQueue, ClaimedAssignment, Path]:
    db = tmp_path / "queue.db"
    q = WorkQueue(db)
    q.initialize()
    q.enqueue(WorkAssignment("t-1", _scope("alice"), "agent-1", cost_reservation=cost))
    claimed = q.claim_next(worker_id="w1")
    assert claimed is not None
    return q, claimed, db


def _settle(q: WorkQueue, claimed: ClaimedAssignment, status: str) -> bool:
    return q.complete_fenced(
        task_id=claimed.task_id,
        lease_owner=claimed.lease_owner,
        lease_gen=claimed.lease_gen,
        status=status,
    )


def test_failed_settlement_charges_reservation(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert _settle(q, claimed, "failed") is True
    assert _spent(db) == pytest.approx(2.0)


def test_uncertain_settlement_charges_reservation(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert _settle(q, claimed, "uncertain") is True
    assert _spent(db) == pytest.approx(2.0)


def test_completed_settlement_charges_reservation_once(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert _settle(q, claimed, "completed") is True
    assert _spent(db) == pytest.approx(2.0)


def test_requeue_releases_reservation_without_charge(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert (
        q.requeue_with_backoff(
            task_id=claimed.task_id,
            lease_owner=claimed.lease_owner,
            lease_gen=claimed.lease_gen,
            delay_seconds=0,
        )
        is True
    )
    assert _spent(db) == 0.0


@pytest.mark.parametrize(
    ("running_cost", "pending_cost", "expect_claim"),
    [
        pytest.param(6.0, 6.0, False, id="combined-reservations-over-limit"),
        pytest.param(4.0, 4.0, True, id="combined-reservations-within-limit"),
    ],
)
def test_pending_backoff_reservation_counts_toward_budget(
    tmp_path: Path, running_cost: float, pending_cost: float, expect_claim: bool
) -> None:
    """Every non-terminal reservation counts, not only running ones.

    A retried task sitting in pending/backoff still holds its reservation
    until it settles, so a partition whose running + pending reservations
    exceed ``user_budget_limit`` must refuse the next claim even though a
    running-only snapshot would admit it.
    """
    db = tmp_path / "budget.db"
    generous = QueueLimits(
        global_slots=4, per_user_slots=4, per_agent_slots=4, user_budget_limit=100.0
    )
    setup = WorkQueue(db, limits=generous)
    setup.initialize()
    s = _scope("alice", "w-budget")

    setup.enqueue(WorkAssignment("run-1", s, "agent-run", cost_reservation=running_cost))
    running = setup.claim_next(worker_id="w1")
    assert running is not None and running.task_id == "run-1"

    setup.enqueue(WorkAssignment("retry-1", s, "agent-retry", cost_reservation=pending_cost))
    retried = setup.claim_next(worker_id="w2")
    assert retried is not None and retried.task_id == "retry-1"
    assert setup.requeue_with_backoff(
        task_id="retry-1",
        lease_owner=retried.lease_owner,
        lease_gen=retried.lease_gen,
        delay_seconds=60,
    )
    setup.enqueue(WorkAssignment("next-1", s, "agent-next"))

    tight = QueueLimits(global_slots=4, per_user_slots=4, per_agent_slots=4, user_budget_limit=10.0)
    claimed = WorkQueue(db, limits=tight).claim_next(worker_id="w3")
    if expect_claim:
        assert claimed is not None and claimed.task_id == "next-1"
    else:
        assert claimed is None


def test_cancelled_settlement_releases_reservation(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert _settle(q, claimed, "cancelled") is True
    assert _spent(db) == 0.0


def test_replayed_settlement_never_charges_twice(tmp_path: Path) -> None:
    q, claimed, db = _running(tmp_path)
    assert _settle(q, claimed, "completed") is True
    assert _settle(q, claimed, "failed") is False
    assert _spent(db) == pytest.approx(2.0)


def test_fresh_schema_rejects_unknown_status(tmp_path: Path) -> None:
    db = tmp_path / "queue.db"
    WorkQueue(db).initialize()
    with closing(connect_sqlite(db)) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO wq_assignments (task_id, partition, realm, workspace_id, human_id, "
            "thread_id, work_id, agent_id, enqueue_seq, status, created_at, updated_at) "
            "VALUES ('t-bad','p','human','ws','alice','thr','w','agent-1',1,'bogus',"
            "'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')"
        )


# --- Fail-closed decoding of stored status and outbox state ------------------
#
# The CHECK constraint only protects newly created databases. A row inherited
# from an older database (or written by direct SQL) can still hold a status or
# outbox state this code does not understand; decoding must fail closed.

_KNOWN_ASSIGNMENT_STATUSES = [
    "pending",
    "running",
    "completed",
    "failed",
    "cancelled",
    "uncertain",
]
_KNOWN_OUTBOX_STATES = ["completed", "failed", "cancelled", "uncertain", "blocked"]


def _queue_with_status(tmp_path: Path, status: str) -> WorkQueue:
    db = tmp_path / "queue.db"
    q = WorkQueue(db)
    q.initialize()
    q.enqueue(WorkAssignment("t-1", _scope("alice"), "agent-1"))
    # Bypass the schema CHECK exactly like a database created before it existed.
    with closing(connect_sqlite(db)) as conn:
        conn.execute("PRAGMA ignore_check_constraints=ON")
        conn.execute("UPDATE wq_assignments SET status=? WHERE task_id='t-1'", (status,))
    return q


@pytest.mark.parametrize("status", _KNOWN_ASSIGNMENT_STATUSES)
def test_every_known_assignment_status_decodes(tmp_path: Path, status: str) -> None:
    q = _queue_with_status(tmp_path, status)
    assert q.counts() == {status: 1}


@pytest.mark.parametrize("status", ["", "bogus", "PENDING", "leased"])
def test_unknown_assignment_status_fails_closed(tmp_path: Path, status: str) -> None:
    q = _queue_with_status(tmp_path, status)
    with pytest.raises(PilotError) as exc_info:
        q.counts()
    assert exc_info.value.code == "store"
    # Never claimable...
    assert q.claim_next(worker_id="w1") is None
    # ...and never settleable: no terminal decision, no charge, no outbox.
    with pytest.raises(PilotError) as exc_info:
        q.complete_fenced(task_id="t-1", lease_owner="w1", lease_gen=1)
    assert exc_info.value.code == "store"
    assert _spent(Path(q.db_path)) == 0.0


def test_claimed_assignment_decoder_rejects_unknown_status(tmp_path: Path) -> None:
    from agency.work_queue import _row_to_claimed

    q = _queue_with_status(tmp_path, "pending")
    with closing(connect_sqlite(q.db_path)) as conn:
        row = dict(conn.execute("SELECT * FROM wq_assignments WHERE task_id='t-1'").fetchone())
    row["status"] = "legacy-unknown"
    with pytest.raises(PilotError) as exc_info:
        _row_to_claimed(row)
    assert exc_info.value.code == "store"


def _insert_outbox(db: Path, payload_json: str) -> None:
    with closing(connect_sqlite(db)) as conn:
        conn.execute(
            "INSERT INTO wq_outbox(source, partition, work_id, task_id, payload_json, "
            "delivered_at, created_at) VALUES ('src-1','p','w','t-1',?,NULL,"
            "'2026-01-01T00:00:00+00:00')",
            (payload_json,),
        )


@pytest.mark.parametrize("state", _KNOWN_OUTBOX_STATES)
def test_every_known_outbox_state_decodes(tmp_path: Path, state: str) -> None:
    db = tmp_path / "queue.db"
    q = WorkQueue(db)
    q.initialize()
    _insert_outbox(db, json.dumps({"state": state, "answer": "ok"}))
    events = q.pending_outbox()
    assert len(events) == 1
    assert events[0]["payload"] == {"state": state, "answer": "ok"}


@pytest.mark.parametrize(
    "payload_json",
    [
        '{"state": "legacy-unknown"}',
        '{"state": null}',
        "[]",
        "not-json",
    ],
)
def test_unknown_outbox_state_fails_closed(tmp_path: Path, payload_json: str) -> None:
    db = tmp_path / "queue.db"
    q = WorkQueue(db)
    q.initialize()
    _insert_outbox(db, payload_json)
    with pytest.raises(PilotError) as exc_info:
        q.pending_outbox()
    assert exc_info.value.code == "store"


def test_team_failure_answer_preserves_blocker_reason(tmp_path: Path) -> None:
    db = tmp_path / "team.db"
    q = WorkQueue(db)
    q.initialize()
    coord = WorkCoordinator(q)
    coord.initialize()
    bindings = WorkBindingStore(db)
    bindings.initialize()
    binding, _ = bindings.admit(
        _scope("alice"), request_id="team-request", thread_id="thr-alice", message="build a page"
    )
    dag_id, _ = coord.submit_dag(
        binding.scope(),
        request_id="team-request",
        session_id="session-team",
        nodes=[
            WorkNode(node_id="team.page", agent_id="coder", goal="Write the page"),
            WorkNode(
                node_id="team.verify",
                agent_id="reviewer",
                goal="Verify the page",
                depends_on=("team.page",),
            ),
        ],
    )
    claimed = q.claim_next(worker_id="coder-worker")
    assert claimed is not None
    assert coord.settle_node(claimed, status="failed", finding="Node.js is unavailable")

    result = bindings.get(binding.partition, "team-request")
    assert result is not None
    assert result.state == "blocked"
    assert result.answer == (
        "Team verification blocked at team.page (failed): Node.js is unavailable"
    )
    assert coord.dag_status(binding.partition, dag_id)["nodes"]["team.page"]["finding"] == (
        "Node.js is unavailable"
    )


def test_team_blocker_prefers_cause_over_alphabetically_first_node():
    nodes = {
        "team.page": {"state": "blocked", "finding": None},
        "team.research": {"state": "failed", "finding": "provider unavailable"},
    }
    assert team_blocker(nodes) == {"node_id": "team.research", **nodes["team.research"]}
