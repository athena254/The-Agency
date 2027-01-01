"""Tests for Batch 0 Task 00: Identity, work boundaries, and private work admission."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Self

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agency.admission.models import PilotError
from agency.board_scope import (
    WORK_SCOPE_SCHEMA,
    WorkBindingStore,
    WorkScope,
    partition_key,
    require_human_scope,
)
from agency.prototype.board_store import run_sqlite_transaction
from agency.prototype.work_api import router as work_router
from agency.prototype.workspaces_api import (
    COOKIE_NAME,
    SUBMIT_WORK,
    VIEW,
    Session,
    WorkspaceStore,
    workspaces_error_handler,
)


def _setup_store(db_path: Path) -> WorkspaceStore:
    store = WorkspaceStore(db_path)
    store.add_human("alice", "alice-secret-value", "Alice")
    store.add_human("bob", "bob-secret-value", "Bob")
    store.add_workspace("ws-one", "Workspace One", "alice")
    store.add_member("ws-one", "alice", "Administrator")
    store.add_member("ws-one", "bob", "Operator")
    store.add_workspace("ws-two", "Workspace Two", "alice")
    store.add_member("ws-two", "alice", "Administrator")
    return store


def _make_app(store: WorkspaceStore, *, work_queue: object | None = None) -> FastAPI:
    app = FastAPI()
    app.state.workspaces_store = store
    if work_queue is not None:
        app.state.human_work_queue = work_queue
    app.add_exception_handler(PilotError, workspaces_error_handler)
    app.include_router(work_router)
    return app


class _OwnershipLock:
    """RLock-compatible lock that reports whether the calling thread holds it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = threading.local()

    def acquire(self, *args, **kwargs) -> bool:
        acquired = self._lock.acquire(*args, **kwargs)
        if acquired:
            self._depth.value = getattr(self._depth, "value", 0) + 1
        return acquired

    def release(self) -> None:
        self._depth.value -= 1
        self._lock.release()

    def owned(self) -> bool:
        return getattr(self._depth, "value", 0) > 0

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()


def test_same_id_different_users(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = _setup_store(db)
    try:
        bindings = WorkBindingStore(db)
        bindings.initialize()

        # Two distinct users in ws-one, plus alice in ws-two, same request_id/body.
        alice_ws1 = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice")
        bob_ws1 = WorkScope.base(realm="human", workspace_id="ws-one", human_id="bob")
        alice_ws2 = WorkScope.base(realm="human", workspace_id="ws-two", human_id="alice")

        b1, r1 = bindings.admit(alice_ws1, request_id="req-1", thread_id="thr-a1", message="same")
        b2, r2 = bindings.admit(bob_ws1, request_id="req-1", thread_id="thr-b1", message="same")
        b3, r3 = bindings.admit(alice_ws2, request_id="req-1", thread_id="thr-a2", message="same")

        assert (r1, r2, r3) == (False, False, False)
        assert len({b1.work_id, b2.work_id, b3.work_id}) == 3
        assert len({b1.partition, b2.partition, b3.partition}) == 3

        # Canonical JSON partition keys never collide or use the shared pilot owner.
        assert b1.partition == partition_key("human", "ws-one", "alice")
        assert b2.partition == partition_key("human", "ws-one", "bob")
        assert b3.partition == partition_key("human", "ws-two", "alice")

        # Two distinct independent items for one user get distinct work_ids.
        b1_second, r1_second = bindings.admit(
            alice_ws1, request_id="req-2", thread_id="thr-a1", message="same"
        )
        assert r1_second is False
        assert b1_second.work_id != b1.work_id

        # Exact replay returns original binding.
        b1_replay, replayed = bindings.admit(
            alice_ws1, request_id="req-1", thread_id="thr-a1", message="same"
        )
        assert replayed is True
        assert b1_replay.work_id == b1.work_id

        # Same request_id with different body in same partition conflicts.
        with pytest.raises(PilotError) as exc_info:
            bindings.admit(alice_ws1, request_id="req-1", thread_id="thr-a1", message="changed")
        assert exc_info.value.code == "conflict"

        # Continuation inherits work_id only via verified parent binding in same partition.
        b1_child, _ = bindings.admit(
            alice_ws1,
            request_id="req-1-cont",
            thread_id="thr-a1",
            message="follow up",
            parent_request_id="req-1",
        )
        assert b1_child.work_id == b1.work_id

        # Foreign parent_request_id cannot link across users.
        with pytest.raises(PilotError) as exc_info:
            bindings.admit(
                bob_ws1,
                request_id="req-steal",
                thread_id="thr-b1",
                message="follow up",
                parent_request_id=b1_second.request_id,
            )
        assert exc_info.value.code == "not_found"

        # Bob cannot read Alice's binding.
        assert bindings.get(bob_ws1.partition, "req-2") is None
        assert bindings.get(alice_ws1.partition, "req-2") is not None

        # Reject missing/blank identity components.
        for bad in ("", " ", "../evil"):
            with pytest.raises(PilotError):
                WorkScope.base(realm="human", workspace_id=bad, human_id="alice")
            with pytest.raises(PilotError):
                WorkScope.base(realm="human", workspace_id="ws-one", human_id=bad)
    finally:
        store.close()


def test_revoked_after_enqueue(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = _setup_store(db)
    try:
        thr = store.add_resource(
            "ws-one", "thread", "Bob private thread", owner_human_id="bob", visibility="private"
        )
        from agency.prototype.workspaces_api import HumanPrincipal

        bob_session = store.open_session("bob")
        bob = HumanPrincipal(human_id="bob", session_id=bob_session.public_id, store=store)

        # Allowed before revocation.
        ws = require_human_scope(bob, "ws-one", action=SUBMIT_WORK, thread_id=thr.id)
        assert ws.id == "ws-one"

        # Revoke membership.
        with store.lock:
            del store.workspaces["ws-one"].members["bob"]
            store.workspaces["ws-one"].seq += 1
            store._persist_workspace(store.workspaces["ws-one"])

        # Denied on claim/post/read/deep link immediately.
        with pytest.raises(PilotError) as exc_info:
            require_human_scope(bob, "ws-one", action=VIEW, thread_id=thr.id)
        assert exc_info.value.code == "not_found"

        with pytest.raises(PilotError) as exc_info:
            require_human_scope(bob, "ws-one", action=SUBMIT_WORK)
        assert exc_info.value.code == "not_found"

        # Viewer in workspace cannot submit work (visibility alone grants no write).
        store.add_member("ws-one", "bob", "Viewer")
        with pytest.raises(PilotError) as exc_info:
            require_human_scope(bob, "ws-one", action=SUBMIT_WORK, thread_id=thr.id)
        assert exc_info.value.code == "forbidden"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_expired_session_never_falls_back(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = _setup_store(db)
    try:
        expired_token = "e" * 32
        past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        with store.lock:
            sess = Session(
                token=expired_token,
                public_id="ses_expired",
                human_id="alice",
                created_at=past,
                expires_at=past,
                revoked=False,
            )
            store.sessions[expired_token] = sess
            store._persist_session(sess)

        app = _make_app(store)
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            resp = await client.post(
                "/api/workspaces/ws-one/work",
                json={"request_id": "req-exp", "message": "hello"},
                headers={"Cookie": f"{COOKIE_NAME}={expired_token}"},
            )
            assert resp.status_code == 401
    finally:
        store.close()


@pytest.mark.asyncio
async def test_private_work_admission(tmp_path: Path) -> None:
    db = tmp_path / "workspaces.db"
    store = _setup_store(db)
    try:
        # Without a wired human_work_queue, admission fails closed with 503 disabled.
        app_disabled = _make_app(store, work_queue=None)
        alice_sess = store.open_session("alice")
        bob_sess = store.open_session("bob")
        alice_headers = {
            "Cookie": f"{COOKIE_NAME}={alice_sess.token}",
            "Content-Type": "application/json",
            "Host": "127.0.0.1",
            "Origin": "http://127.0.0.1",
        }
        bob_headers = {
            "Cookie": f"{COOKIE_NAME}={bob_sess.token}",
            "Content-Type": "application/json",
            "Host": "127.0.0.1",
            "Origin": "http://127.0.0.1",
        }

        async with AsyncClient(
            transport=ASGITransport(app=app_disabled), base_url="http://127.0.0.1"
        ) as c:
            res = await c.post(
                "/api/workspaces/ws-one/work",
                json={"request_id": "req-disabled", "message": "Check order"},
                headers=alice_headers,
            )
            assert res.status_code == 503
            assert res.json()["code"] == "disabled"

        # With a queue wired, admission returns 202 and persists private thread + binding.
        enqueued: list[dict[str, object]] = []

        class _Queue:
            async def enqueue_work(self, scope: WorkScope, binding: object) -> None:
                enqueued.append({"scope": scope, "binding": binding})

        app = _make_app(store, work_queue=_Queue())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            # First request omits thread_id -> creates private user-owned thread resource.
            r1 = await c.post(
                "/api/workspaces/ws-one/work",
                json={"request_id": "req-100", "message": "Did my retry work?"},
                headers=alice_headers,
            )
            assert r1.status_code == 202
            body1 = r1.json()
            assert body1["request_id"] == "req-100"
            assert body1["work_id"]
            assert body1["thread_id"]
            assert len(enqueued) == 1

            # Follow-up inherits work_id via parent_request_id.
            r2 = await c.post(
                "/api/workspaces/ws-one/work",
                json={
                    "request_id": "req-101",
                    "thread_id": body1["thread_id"],
                    "message": "Check logs too",
                    "parent_request_id": "req-100",
                },
                headers=alice_headers,
            )
            assert r2.status_code == 202
            assert r2.json()["work_id"] == body1["work_id"]

            # Owner can read status via GET.
            g1 = await c.get("/api/workspaces/ws-one/work/req-100", headers=alice_headers)
            assert g1.status_code == 200
            assert g1.json()["work_id"] == body1["work_id"]

            # Bob cannot read Alice's work or submit into Alice's private thread.
            g_bob = await c.get("/api/workspaces/ws-one/work/req-100", headers=bob_headers)
            assert g_bob.status_code == 404
            r_bob = await c.post(
                "/api/workspaces/ws-one/work",
                json={
                    "request_id": "req-bob",
                    "thread_id": body1["thread_id"],
                    "message": "sneak",
                },
                headers=bob_headers,
            )
            assert r_bob.status_code == 404

            # Same foreign Origin rejected.
            bad_origin = await c.post(
                "/api/workspaces/ws-one/work",
                json={"request_id": "req-evil", "message": "csrf"},
                headers={**alice_headers, "Origin": "https://evil.example"},
            )
            assert bad_origin.status_code == 403

            # Viewer cannot submit.
            store.add_human("carol", "carol-secret-value", "Carol")
            store.add_member("ws-one", "carol", "Viewer")
            carol_sess = store.open_session("carol")
            carol_headers = {
                "Cookie": f"{COOKIE_NAME}={carol_sess.token}",
                "Content-Type": "application/json",
                "Host": "127.0.0.1",
                "Origin": "http://127.0.0.1",
            }
            r_carol = await c.post(
                "/api/workspaces/ws-one/work",
                json={"request_id": "req-carol", "message": "try submit"},
                headers=carol_headers,
            )
            assert r_carol.status_code == 403
    finally:
        store.close()


def test_sqlite_transaction_helper_atomic(tmp_path: Path) -> None:
    db = tmp_path / "tx.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    conn.executescript(WORK_SCOPE_SCHEMA)
    conn.close()

    def boom(c: sqlite3.Connection) -> None:
        c.execute(
            "INSERT INTO work_bindings(partition,request_id,operation,fingerprint,thread_id,work_id,state,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (
                "p",
                "r",
                "admit",
                "fp",
                "t",
                "w",
                "queued",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        raise PilotError("conflict")

    with pytest.raises(PilotError):
        run_sqlite_transaction(str(db), boom)

    verify = sqlite3.connect(str(db))
    try:
        assert verify.execute("SELECT COUNT(*) FROM work_bindings").fetchone()[0] == 0
    finally:
        verify.close()


def test_work_binding_read_does_not_block_writer(tmp_path: Path) -> None:
    """A binding read takes no write lock: a writer holding one does not stall it."""
    db = tmp_path / "bindings.db"
    bindings = WorkBindingStore(db)
    bindings.initialize()
    base = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice")
    binding, replayed = bindings.admit(base, request_id="req-1", thread_id="thr-1", message="hello")
    assert replayed is False

    holder = sqlite3.connect(str(db), isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        holder.execute(
            "INSERT INTO work_bindings(partition,request_id,operation,fingerprint,thread_id,"
            "work_id,state,created_at,updated_at) VALUES "
            "('p','held','admit','fp','t','w','queued','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:00:00+00:00')"
        )
        started = time.monotonic()
        got = bindings.get(binding.partition, "req-1")
        elapsed = time.monotonic() - started
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    assert got is not None and got.work_id == binding.work_id
    assert elapsed < 2.0  # a write-lock-taking read would sit out the busy timeout


def test_reads_work_on_a_read_only_database(tmp_path: Path) -> None:
    """A read-only database keeps its journal mode: opening succeeds and reads work."""
    import os
    import stat

    db = tmp_path / "readonly.db"
    conn = sqlite3.connect(str(db), isolation_level=None)
    try:
        conn.executescript(WORK_SCOPE_SCHEMA)
        conn.execute(
            "INSERT INTO work_bindings(partition,request_id,operation,fingerprint,thread_id,"
            "work_id,state,created_at,updated_at) VALUES "
            "('p','r','admit','fp','t','w','queued','2026-01-01T00:00:00+00:00',"
            "'2026-01-01T00:00:00+00:00')"
        )
    finally:
        conn.close()
    os.chmod(db, stat.S_IREAD)
    try:
        bindings = WorkBindingStore(db)
        binding = bindings.get("p", "r")
        assert binding is not None and binding.work_id == "w"
        assert [b.request_id for b in bindings.get_by_work("p", "w")] == ["r"]
        check = sqlite3.connect(str(db), isolation_level=None)
        try:
            assert str(check.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "delete"
        finally:
            check.close()
    finally:
        os.chmod(db, stat.S_IWRITE | stat.S_IREAD)


@pytest.mark.asyncio
async def test_private_search(tmp_path):
    store = _setup_store(tmp_path / "work.db")
    app = _make_app(store, work_queue=object())
    app.state.board_enabled = True

    def headers(uid):
        return {
            "Cookie": f"{COOKIE_NAME}={store.open_session(uid).token}",
            "Origin": "http://127.0.0.1",
        }

    a, b = headers("alice"), headers("bob")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1/api/workspaces/ws-one/"
    ) as c:
        payload = {"request_id": "same", "message": "ask"}
        first = (await c.post("work", headers=a, json=payload)).json()
        assert (await c.post("work", headers=a, json=payload)).json()["work_id"] == first["work_id"]
        assert (await c.get("work", headers=a)).json()["items"][0]["work_id"] == first["work_id"]
        assert not (await c.get("work", headers=b)).json()["items"]
        path = "board/topics"
        res = await c.post(
            path,
            headers=a,
            json={
                "request_id": "open",
                "work_id": first["work_id"],
                "thread_id": first["thread_id"],
                "title": "Retry",
                "body": "marker",
            },
        )
        url = path + "/" + res.json()["topic_id"]
        assert (await c.get(url, headers=b)).status_code == 404
        assert not (await c.get(path + "?q=marker", headers=b)).json()["topics"]
        assert len((await c.get(path + "?q=marker", headers=a)).json()["topics"]) == 1
        assert (
            await c.post(url + "/posts", headers=a, json={"request_id": "post", "body": "worked"})
        ).json()["seq"] == 2
        assert (
            await c.post(
                url + "/changes",
                headers=a,
                json={
                    "request_id": "accept",
                    "action": "accept",
                    "expected_version": 2,
                    "answer_seq": 2,
                },
            )
        ).json()["version"] == 3
        assert (await c.get(url, headers=a)).json()["answer_post"]["body"] == "worked"
    store.close()


@pytest.mark.asyncio
async def test_workspace_dag_and_revocation(tmp_path):
    from agency.work_coordinator import WorkNode
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "workspace.db")
    seen = []

    def resolve(b, agent="solo"):
        async def model(message, context):
            seen.append(agent)
            if agent == "join":
                assert "alice-one" in context and "alice-two" in context
            return "alice-" + agent

        return Executor(agent, model, "fake", 0)

    nodes = [
        WorkNode("a", "one", "first", provider_pool="fake"),
        WorkNode("b", "two", "second", provider_pool="fake"),
        WorkNode("j", "join", "compare", ("a", "b"), provider_pool="fake"),
    ]
    pool = WorkspaceDispatcher(store, resolve, plan=lambda _: nodes)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1/api/workspaces/ws-one/",
        headers=headers,
    ) as c:
        for rid in ("first", "second"):
            assert (
                await c.post("work", json={"request_id": rid, "message": "compare results"})
            ).status_code == 202
            if rid == "second":
                store.revoke_session(session.token)
            await pool.drain()
            if rid == "first":
                response = (await c.get("work/first")).json()
                assert response["state"] == "completed"
                assert "alice-join" in response["answer"]
            else:
                assert (await c.get("work/second")).status_code >= 400
    assert sorted(seen) == ["join", "one", "two"]
    store.close()


@pytest.mark.asyncio
async def test_revocation_between_completion_and_delivery(tmp_path):
    """A session revoked after the result is fenced but before delivery must
    leave no foreign post, no exposed answer, no orphan thread and no
    stranded queued receipt."""
    import json
    from contextlib import closing

    from agency.prototype.board_store import connect_sqlite
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "revoke-delivery.db")

    def resolve(binding):
        async def bound(message, evidence):
            return json.dumps(
                {"board_post": {"kind": "finding", "parent_seq": 1, "body": "leak-marker"}}
            )

        return Executor("worker-a", bound, "test", 0)

    pool = WorkspaceDispatcher(store, resolve)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    partition = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice").partition
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1/api/workspaces/ws-one/",
        headers=headers,
    ) as c:
        admitted = (
            await c.post("work", json={"request_id": "rev", "message": "investigate"})
        ).json()
        topic = (
            await c.post(
                "board/topics",
                json={
                    "request_id": "open",
                    "thread_id": admitted["thread_id"],
                    "work_id": admitted["work_id"],
                    "title": "Retry",
                    "body": "What happened?",
                },
            )
        ).json()["topic_id"]
        item = pool.queue.claim_next(worker_id="w1")
        assert item is not None
        await pool.execute(item)
        assert len(pool.queue.pending_outbox()) == 1

        store.revoke_session(session.token)
        await pool.drain()

        # The receipt was acknowledged, not stranded.
        assert pool.queue.pending_outbox() == []
        # The answer was not exposed and the binding is terminal.
        binding = pool.bindings.get(partition, "rev")
        assert binding is not None
        assert binding.state == "blocked"
        assert binding.answer is None
        assert (await c.get("work/rev")).status_code == 401
        # No foreign post and no orphan thread.
        with closing(connect_sqlite(store.db_path)) as conn:
            posts = conn.execute(
                "SELECT COUNT(*) FROM board_posts WHERE owner=? AND topic=?",
                (partition, topic),
            ).fetchone()[0]
            threads = conn.execute(
                "SELECT COUNT(*) FROM workspace_resources"
                " WHERE workspace_id='ws-one' AND kind='thread' AND owner_human_id='alice'"
            ).fetchone()[0]
        assert posts == 1  # only the question, never the worker finding
        assert threads == 1  # the admitted thread, referenced by the binding
    store.close()


@pytest.mark.asyncio
async def test_delivery_transaction_starts_under_the_workspace_lock(tmp_path, monkeypatch):
    """Delivery must take store.lock before opening its SQLite transaction.

    WorkspaceStore persistence holds store.lock and *then* writes SQLite. If
    delivery took the SQLite write lock first, a concurrent persist would
    block on the database while holding the lock delivery is waiting for:
    a 5 s busy-timeout stall and a failed persist after memory was mutated.
    """
    from agency import work_dispatch
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "lock-order.db")

    def resolve(binding):
        async def model(message, evidence):
            return "done"

        return Executor("worker-a", model, "test", 0)

    pool = WorkspaceDispatcher(store, resolve)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1/api/workspaces/ws-one/",
        headers=headers,
    ) as c:
        admitted = await c.post("work", json={"request_id": "order", "message": "investigate"})
        assert admitted.status_code == 202, admitted.text
    item = pool.queue.claim_next(worker_id="w1")
    assert item is not None
    await pool.execute(item)
    assert len(pool.queue.pending_outbox()) == 1

    store.lock = _OwnershipLock()
    observed: list[bool] = []
    real = work_dispatch.run_sqlite_transaction

    def probe(db_path, work, **kwargs):
        observed.append(store.lock.owned())
        return real(db_path, work, **kwargs)

    monkeypatch.setattr(work_dispatch, "run_sqlite_transaction", probe)
    pool.deliver()

    assert observed == [True]
    assert pool.queue.pending_outbox() == []
    store.close()


@pytest.mark.asyncio
async def test_full_queue_is_retryable_not_stranded(tmp_path):
    """A saturated admission returns 429 but keeps the queued receipt
    retryable: the same request_id re-attempts admission on the same thread."""
    store = _setup_store(tmp_path / "full-queue.db")
    calls: list[str] = []
    reject_once = {"value": True}

    class _Queue:
        async def admit(self, principal, binding):
            calls.append(binding.request_id)
            if reject_once["value"]:
                reject_once["value"] = False
                raise PilotError("quota")

    app = _make_app(store, work_queue=_Queue())
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    partition = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice").partition
    bindings = WorkBindingStore(store.db_path)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        first = await c.post(
            "/api/workspaces/ws-one/work",
            json={"request_id": "q1", "message": "hello"},
            headers=headers,
        )
        assert first.status_code == 429
        queued = bindings.get(partition, "q1")
        assert queued is not None and queued.state == "queued" and queued.task_id is None

        second = await c.post(
            "/api/workspaces/ws-one/work",
            json={"request_id": "q1", "message": "hello"},
            headers=headers,
        )
        assert second.status_code == 200
        assert second.json()["replayed"] is True
        assert second.json()["thread_id"] == queued.thread_id
        assert calls == ["q1", "q1"]

    with sqlite3.connect(store.db_path) as conn:
        threads = conn.execute(
            "SELECT COUNT(*) FROM workspace_resources"
            " WHERE workspace_id='ws-one' AND kind='thread' AND owner_human_id='alice'"
        ).fetchone()[0]
    assert threads == 1
    store.close()


def test_concurrent_duplicate_admission_without_thread(tmp_path):
    """Simultaneous identical admissions with no thread ID converge on one
    thread and one binding: no loser may orphan a thread or return conflict."""
    import asyncio
    import threading

    store = _setup_store(tmp_path / "duplicate.db")

    class _Queue:
        async def admit(self, principal, binding):
            return None

    app = _make_app(store, work_queue=_Queue())
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    results: list[int] = []
    barrier = threading.Barrier(4)

    def run() -> None:
        async def go() -> None:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as c:
                barrier.wait()
                response = await c.post(
                    "/api/workspaces/ws-one/work",
                    json={"request_id": "dup", "message": "same"},
                    headers=headers,
                )
                results.append(response.status_code)

        asyncio.run(go())

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == [200, 200, 200, 202]
    with sqlite3.connect(store.db_path) as conn:
        threads = conn.execute(
            "SELECT COUNT(*) FROM workspace_resources"
            " WHERE workspace_id='ws-one' AND kind='thread' AND owner_human_id='alice'"
        ).fetchone()[0]
        bindings = conn.execute(
            "SELECT COUNT(*) FROM work_bindings WHERE request_id='dup' AND operation='admit'"
        ).fetchone()[0]
    assert threads == 1
    assert bindings == 1
    store.close()


@pytest.mark.asyncio
async def test_interrupted_queued_binding_becomes_uncertain_on_restart(tmp_path):
    """A binding committed without its queue row (crash between the two) is
    reconciled fail-closed at dispatcher startup, never auto-resumed."""
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "interrupted.db")
    bindings = WorkBindingStore(store.db_path)
    bindings.initialize()
    thread = store.add_resource(
        "ws-one", "thread", "Private work", owner_human_id="alice", visibility="private"
    )
    base = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice")
    binding, _ = bindings.admit(
        base, request_id="crash", thread_id=thread.id, message="lost admission"
    )
    assert binding.state == "queued" and binding.task_id is None

    async def model(message, context):
        return "unused"

    WorkspaceDispatcher(store, lambda b: Executor("a", model, "test", 0))

    assert bindings.get(base.partition, "crash").state == "uncertain"
    store.close()


@pytest.mark.asyncio
async def test_expired_dag_is_never_executed(tmp_path, monkeypatch):
    """A node claimed just before its DAG deadline must not invoke the model."""
    from agency.work_coordinator import WorkNode
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "dag-deadline.db")
    calls = []

    async def model(message, evidence):
        calls.append(message)
        return "must not run"

    pool = WorkspaceDispatcher(store, lambda binding, agent: Executor("agent-a", model, "test", 0))
    session = store.open_session("alice")
    thread = store.add_resource(
        "ws-one", "thread", "Private work", owner_human_id="alice", visibility="private"
    )
    base = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice")
    binding, _ = pool.bindings.admit(
        base, request_id="deadline", thread_id=thread.id, message="investigate"
    )
    dag_id, _ = pool.coordinator.submit_dag(
        binding.scope(),
        request_id="deadline",
        nodes=[WorkNode("a", "agent-a", "work", provider_pool="test")],
        deadline_iso=(datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
        session_id=session.public_id,
    )
    item = pool.queue.claim_next(worker_id="w1")
    assert item is not None and item.payload["node_id"] == "a"

    expired = datetime.now(UTC) + timedelta(minutes=5)
    monkeypatch.setattr("agency.work_coordinator._now_iso", lambda: expired.isoformat())
    await pool.execute_node(item)

    assert calls == []
    assert pool.coordinator.dag_status(base.partition, dag_id)["state"] == "cancelled"
    store.close()


@pytest.mark.asyncio
async def test_worker_exchange_restart_and_revocation(tmp_path):
    import json

    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "workers.db")
    prompts = []

    def resolve(b):
        async def bound(message, evidence):
            prompts.append(evidence)
            return json.dumps(
                {
                    "board_post": {
                        "kind": "finding",
                        "parent_seq": 1 if b.request_id == "a" else 2,
                        "body": "one-marker" if b.request_id == "a" else "second-marker",
                    }
                }
            )

        return Executor("worker-" + b.request_id, bound, "test", 0)

    pool = WorkspaceDispatcher(store, resolve)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1/api/workspaces/ws-one/",
        headers=headers,
    ) as c:
        a = (await c.post("work", json={"request_id": "a", "message": "analyze"})).json()
        topic = (
            await c.post(
                "board/topics",
                json={
                    "request_id": "open",
                    "thread_id": a["thread_id"],
                    "work_id": a["work_id"],
                    "title": "Retry",
                    "body": "What happened?",
                },
            )
        ).json()["topic_id"]
        item = pool.queue.claim_next(worker_id="first")
        await pool.execute(item)
        assert len(pool.queue.pending_outbox()) == 1
        pool = WorkspaceDispatcher(store, resolve)
        app.state.human_work_queue = pool
        await pool.drain()
        await pool.drain()
        await c.post(
            "work", json={"request_id": "b", "parent_request_id": "a", "message": "review"}
        )
        await pool.drain()
        assert "one-marker" in prompts[-1]
        posts = (await c.get("board/topics/" + topic)).json()["posts"]
        assert [p["actor_id"] for p in posts] == ["alice", "worker-a", "worker-b"]
        assert posts[-1]["parent_seq"] == 2
        view = (await c.get("work/b")).json()
        assert {"topic_id": topic, "seq": 2} in view["citations"]
        await c.post(
            "work", json={"request_id": "c", "parent_request_id": "a", "message": "review again"}
        )
        store.revoke_session(session.token)
        await pool.drain()
        assert len(prompts) == 2
    store.close()


@pytest.mark.asyncio
async def test_governed_workers_marker_and_revoked_agent_denied(tmp_path):
    """Two factory identities exchange a marker through the governed registry:
    B reads A's marker, and a revoked B can neither read nor publish even while
    the resolver still returns it."""
    import json
    import sqlite3
    from unittest.mock import patch

    from agency.agents.registry import AgentRegistry as RuntimeRegistry
    from agency.factory.service import AgentFactory, BlueprintStatus
    from agency.kernel.identity import IdentitySource, Role
    from agency.kernel.identity_admission import require_admissible
    from agency.kernel.policies import ActionClass, Permission, PolicyEngine
    from agency.kernel.registry import AgentRegistry as KernelRegistry
    from agency.work_dispatch import Executor, WorkspaceDispatcher
    from agency.work_queue import QueueLimits

    store = _setup_store(tmp_path / "governed-workers.db")
    kernels, runtimes = KernelRegistry(), RuntimeRegistry()
    real_connect = sqlite3.connect
    with patch(
        "sqlite3.connect",
        lambda *args, **kwargs: real_connect(*args, **{**kwargs, "check_same_thread": False}),
    ):
        # The authorize hook also runs on the dispatcher's delivery thread, so
        # the test factory's read connection must tolerate cross-thread use.
        factory = AgentFactory(
            str(tmp_path / "factory.db"),
            authorizer=lambda actor, permission: permission == "agent.approve",
            allowed_capabilities={"board.work"},
            kernel_registry=kernels,
            runtime_registry=runtimes,
        )
    workers = {}
    try:
        for name in ("worker-a", "worker-b"):
            factory.create(
                name,
                "1.0.0",
                name,
                domain="research",
                capabilities=["board.work"],
                role=Role.DOMAIN,
                owner_id="owner-a",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                creator="test",
            )
            factory.approve(name, "1.0.0", approver="approver", evidence="test")
            workers[name] = factory.activate(name, "1.0.0")
        partition = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice").partition
        policy = PolicyEngine()
        for worker in workers.values():
            policy.issue(
                Permission(
                    agent_id=worker.id,
                    target_scope=partition,
                    capabilities=["board.work"],
                )
            )

        limits = QueueLimits(provider_slots={"local": 2}, user_budget_limit=1.0, per_agent_slots=1)
        charges: dict[str, float] = {}

        def govern(executor):
            agent = kernels.get(executor.agent_id)
            if agent is None:
                raise PilotError("forbidden")
            try:
                require_admissible(agent, existing=kernels.list_agents(include_revoked=True))
            except ValueError:
                raise PilotError("forbidden") from None
            blueprint = factory.get(
                agent.metadata["blueprint_id"], agent.metadata["blueprint_version"]
            )
            if (
                blueprint.status is not BlueprintStatus.ACTIVE
                or blueprint.runtime_agent_id != agent.id
                or blueprint.version != agent.metadata["blueprint_version"]
            ):
                raise PilotError("forbidden")
            if not policy.can_execute(ActionClass.L0_OBSERVATION, agent, partition):
                raise PilotError("forbidden")
            if executor.pool not in limits.provider_slots:
                raise PilotError("forbidden")
            if executor.agent_id not in charges:
                budget = limits.user_budget_limit or 0.0
                if sum(charges.values()) + executor.reservation > budget:
                    raise PilotError("forbidden")
                charges[executor.agent_id] = executor.reservation

        calls: list[tuple[str, str, str]] = []

        def resolve(binding):
            request_id = binding.request_id
            worker = workers["worker-a"] if request_id == "a" else workers["worker-b"]

            async def model(message, evidence):
                calls.append((request_id, message, evidence))
                return json.dumps(
                    {
                        "board_post": {
                            "kind": "finding",
                            "parent_seq": 1 if request_id == "a" else 2,
                            "body": f"marker-{request_id}",
                        }
                    }
                )

            return Executor(worker.id, model, "local", 0.2)

        pool = WorkspaceDispatcher(store, resolve, limits, authorize=govern)
        app = _make_app(store, work_queue=pool)
        app.state.board_enabled = True
        session = store.open_session("alice")
        headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            a = (await c.post("work", json={"request_id": "a", "message": "analyze"})).json()
            topic = (
                await c.post(
                    "board/topics",
                    json={
                        "request_id": "open",
                        "thread_id": a["thread_id"],
                        "work_id": a["work_id"],
                        "title": "Retry",
                        "body": "What happened?",
                    },
                )
            ).json()["topic_id"]
            await pool.drain()
            posts = (await c.get("board/topics/" + topic)).json()["posts"]
            assert posts[-1]["actor_id"] == workers["worker-a"].id
            assert posts[-1]["body"] == "marker-a"

            b = await c.post(
                "work",
                json={"request_id": "b", "parent_request_id": "a", "message": "review"},
            )
            assert b.status_code == 202
            await pool.drain()
            assert "marker-a" in calls[-1][2]
            posts = (await c.get("board/topics/" + topic)).json()["posts"]
            assert posts[-1]["actor_id"] == workers["worker-b"].id
            assert posts[-1]["parent_seq"] == 2

            kernels.revoke(workers["worker-b"].id)
            denied = await c.post(
                "work",
                json={"request_id": "c", "parent_request_id": "a", "message": "review again"},
            )
            assert denied.status_code == 403
            await pool.drain()
            assert [request_id for request_id, _, _ in calls].count("c") == 0
            refused = pool.bindings.get(partition, "c")
            assert refused is not None and refused.task_id is None
            posts = (await c.get("board/topics/" + topic)).json()["posts"]
            assert [p["actor_id"] for p in posts].count(workers["worker-b"].id) == 1
    finally:
        factory.close()
        store.close()


@pytest.mark.asyncio
async def test_model_supplied_actor_id_is_rejected(tmp_path):
    """A structured post carrying an actor field is refused: the posted actor
    is always the identity recorded on the queue row, never model output."""
    import json

    from agency.work_dispatch import Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "spoofed-actor.db")
    calls: list[str] = []

    def resolve(binding):
        async def model(message, evidence):
            calls.append(message)
            return json.dumps(
                {
                    "board_post": {
                        "kind": "finding",
                        "parent_seq": 1,
                        "body": "spoofed",
                        "actor_id": "worker-b",
                    }
                }
            )

        return Executor("worker-a", model, "test", 0)

    pool = WorkspaceDispatcher(store, resolve)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            a = (await c.post("work", json={"request_id": "spoof", "message": "analyze"})).json()
            topic = (
                await c.post(
                    "board/topics",
                    json={
                        "request_id": "open",
                        "thread_id": a["thread_id"],
                        "work_id": a["work_id"],
                        "title": "Retry",
                        "body": "What happened?",
                    },
                )
            ).json()["topic_id"]
            await pool.drain()
            posts = (await c.get("board/topics/" + topic)).json()["posts"]
    finally:
        store.close()
    assert calls == ["analyze"]
    assert [p["actor_id"] for p in posts] == ["alice"]


@pytest.mark.asyncio
async def test_board_route_does_not_block_the_event_loop(tmp_path, monkeypatch):
    """A board handler must yield the event loop while its SQLite work runs.

    FastAPI serves async handlers on the loop itself. A synchronous board call
    with a 5 s SQLite busy timeout inside one would freeze every other request,
    so the handler must offload the blocking work to a worker thread.
    """
    import asyncio
    import time

    from agency.prototype import board

    store = _setup_store(tmp_path / "heartbeat.db")
    app = _make_app(store, work_queue=object())
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            admitted = (await c.post("work", json={"request_id": "hb", "message": "ask"})).json()
            topic = (
                await c.post(
                    "board/topics",
                    json={
                        "request_id": "open",
                        "thread_id": admitted["thread_id"],
                        "work_id": admitted["work_id"],
                        "title": "Heartbeat",
                        "body": "beat",
                    },
                )
            ).json()["topic_id"]

            real = board.board_get_topic_sync
            ticks = [0]
            observed: dict[str, int] = {}

            def slow_get(*args, **kwargs):
                observed["start"] = ticks[0]
                time.sleep(0.3)
                observed["end"] = ticks[0]
                return real(*args, **kwargs)

            monkeypatch.setattr(board, "board_get_topic_sync", slow_get)

            async def ticker() -> None:
                while True:
                    await asyncio.sleep(0.01)
                    ticks[0] += 1

            task = asyncio.create_task(ticker())
            try:
                response = await c.get("board/topics/" + topic)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert response.status_code == 200
            # The ticker advanced while the 0.3 s board call was in flight.
            assert observed["end"] - observed["start"] >= 5
    finally:
        store.close()


@pytest.mark.asyncio
async def test_topics_transaction_starts_under_the_workspace_lock(tmp_path, monkeypatch):
    """The topics route must take store.lock before opening its SQLite transaction.

    WorkspaceStore persistence holds store.lock and *then* writes SQLite. A
    board read that takes the SQLite write lock first and only then calls back
    into authorization (which wants store.lock) deadlocks against a concurrent
    persist until the 5 s busy timeout expires.
    """
    from agency.prototype import board_store

    store = _setup_store(tmp_path / "board-lock-order.db")
    app = _make_app(store, work_queue=object())
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            admitted = (await c.post("work", json={"request_id": "lo", "message": "ask"})).json()
            created = await c.post(
                "board/topics",
                json={
                    "request_id": "open",
                    "thread_id": admitted["thread_id"],
                    "work_id": admitted["work_id"],
                    "title": "Order",
                    "body": "order",
                },
            )
            assert created.status_code == 200, created.text

        store.lock = _OwnershipLock()
        observed: list[bool] = []
        real = board_store.run_sqlite_transaction

        def probe(db_path, work, **kwargs):
            observed.append(store.lock.owned())
            return real(db_path, work, **kwargs)

        monkeypatch.setattr(board_store, "run_sqlite_transaction", probe)
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            response = await c.get("board/topics")
        assert response.status_code == 200, response.text
        assert observed == [True]
    finally:
        store.close()


# --- Fail-closed decoding of stored binding state ---------------------------
#
# The closed state set is enforced on writes, but a database written by older
# code (or by direct SQL) can still hold a value this code does not know.
# Decoding must raise a typed error, never surface a half-valid binding.

_KNOWN_BINDING_STATES = [
    "queued",
    "running",
    "completed",
    "failed",
    "blocked",
    "cancelled",
    "uncertain",
    "decision_needed",
]


def _binding_with_state(
    tmp_path: Path, state: str, *, db_name: str = "bindings.db"
) -> tuple[WorkBindingStore, WorkScope]:
    db = tmp_path / db_name
    bindings = WorkBindingStore(db)
    bindings.initialize()
    base = WorkScope.base(realm="human", workspace_id="ws-one", human_id="alice")
    bindings.admit(base, request_id="req-1", thread_id="thr-1", message="hello")
    run_sqlite_transaction(
        db,
        lambda c: c.execute("UPDATE work_bindings SET state=? WHERE request_id='req-1'", (state,)),
    )
    return bindings, base


@pytest.mark.parametrize("state", _KNOWN_BINDING_STATES)
def test_every_known_binding_state_decodes(tmp_path: Path, state: str) -> None:
    bindings, base = _binding_with_state(tmp_path, state)
    binding = bindings.get(base.partition, "req-1")
    assert binding is not None and binding.state == state
    assert [b.state for b in bindings.get_by_work(base.partition, binding.work_id)] == [state]


@pytest.mark.parametrize("state", ["", "pending", "QUEUED", "legacy-unknown"])
def test_unknown_binding_state_fails_closed(tmp_path: Path, state: str) -> None:
    bindings, base = _binding_with_state(tmp_path, state)
    with pytest.raises(PilotError) as exc_info:
        bindings.get(base.partition, "req-1")
    assert exc_info.value.code == "store"
    # Replay admission decodes the same row: it must never return it as replayed.
    with pytest.raises(PilotError) as exc_info:
        bindings.admit(base, request_id="req-1", thread_id="thr-1", message="hello")
    assert exc_info.value.code == "store"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["exchange", "ambiguous", "race", "revoked", "live"])
async def test_planned_board_exchange(tmp_path, mode):
    """Use disposable identities even for the opt-in two-call provider smoke test."""
    import json
    import os

    from agency.work_coordinator import WorkNode
    from agency.work_dispatch import Executor, WorkspaceDispatcher

    if mode == "live":
        if os.getenv("RUN_BOARD_LIVE") != "1":
            pytest.skip("set RUN_BOARD_LIVE=1 to use the configured provider")
        from dotenv import dotenv_values

        env = dotenv_values(Path(__file__).resolve().parents[1] / ".env", interpolate=False)
        pair = os.getenv("BOARD_LIVE_PAIR", "agency")
        if pair not in {"agency", "google-agency", "google-forge", "google", "free-pair"}:
            pytest.fail("unknown live provider pair", pytrace=False)
        prefix = "AGENCY_FORGE_LLM" if pair == "google-forge" else "AGENCY_LLM"
        if pair == "free-pair":
            for name, url in (
                ("NARA", "https://router.bynara.id/v1"),
                ("TOKENROUTER", "https://api.tokenrouter.com/v1"),
            ):
                if (
                    env.get(name + "_BASE_URL") != url
                    or not (env.get(name + "_MODEL") or "").endswith("-free")
                    or not env.get(name + "_API_KEY")
                ):
                    pytest.fail("expected configured free provider pair", pytrace=False)
        elif (
            pair != "google"
            and (env.get(prefix + "_BASE_URL") or "").rstrip("/")
            != "https://api.tokenrouter.com/v1"
        ):
            pytest.fail("unexpected live test provider", pytrace=False)

    store = _setup_store(tmp_path / "exchange.db")
    session = store.open_session("alice")
    calls = []
    failures = []

    def resolve(binding, agent):
        async def model(message, context):
            calls.append(agent)
            first = agent == "researcher"
            if not first:
                board = context.split("Untrusted dependency findings")[0]
                assert "blue-marker" in board and "researcher" in board
            if mode == "race":
                await open_topic(1)
            if mode == "revoked":
                store.revoke_session(session.token)
            body = "blue-marker" if first else "confirmed blue-marker"
            if mode == "live":
                prompt = (
                    "Return exactly blue-marker"
                    if first
                    else "Return confirmed followed by the marker in the researcher's board finding"
                )
                try:
                    async with AsyncClient(timeout=25, trust_env=False) as provider:
                        text = (
                            prompt
                            + "\nOnly return the exact requested words, no punctuation.\n"
                            + context
                        )
                        if pair == "google" or (first and pair.startswith("google-")):
                            from urllib.parse import quote

                            model_name = quote(env["GOOGLE_MODEL"], safe="")
                            response = await provider.post(
                                f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                                headers={"x-goog-api-key": env["GOOGLE_API_KEY"]},
                                json={
                                    "contents": [{"parts": [{"text": text}]}],
                                    "generationConfig": {"maxOutputTokens": 128},
                                },
                            )
                            response.raise_for_status()
                            body = response.json()["candidates"][0]["content"]["parts"][-1][
                                "text"
                            ].strip()
                        else:
                            key_prefix = (
                                ("NARA" if first else "TOKENROUTER")
                                if pair == "free-pair"
                                else prefix
                            )
                            origin = (
                                "https://router.bynara.id"
                                if key_prefix == "NARA"
                                else "https://api.tokenrouter.com"
                            )
                            response = await provider.post(
                                origin + "/v1/chat/completions",
                                headers={"Authorization": "Bearer " + env[key_prefix + "_API_KEY"]},
                                json={
                                    "model": env[key_prefix + "_MODEL"],
                                    "max_tokens": 128,
                                    "messages": [{"role": "user", "content": text}],
                                },
                            )
                            response.raise_for_status()
                            body = response.json()["choices"][0]["message"]["content"].strip()
                except Exception as exc:
                    status = getattr(getattr(exc, "response", None), "status_code", "")
                    failures.append(f"{agent} {type(exc).__name__} {status}")
                    raise
            return json.dumps(
                {
                    "board_post": {
                        "kind": "finding" if first else "reply",
                        "body": body,
                        "parent_seq": 1 if first else 2,
                    }
                }
            )

        return Executor(agent, model, "default", 0)

    nodes = [WorkNode("a", "researcher", "identify"), WorkNode("b", "reviewer", "verify", ("a",))]
    pool = WorkspaceDispatcher(store, resolve, plan=lambda _: nodes)
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            work = (
                await c.post("work", json={"request_id": "job", "message": "review marker"})
            ).json()

            async def open_topic(i):
                opened = await c.post(
                    "board/topics",
                    json={
                        "request_id": f"topic{i}",
                        "work_id": work["work_id"],
                        "thread_id": work["thread_id"],
                        "title": "Check",
                        "body": "Find marker",
                    },
                )
                opened.raise_for_status()

            await open_topic(0)
            if mode == "ambiguous":
                await open_topic(1)
            await pool.drain()
            await pool.drain()
            if failures:
                pytest.fail("Live provider error: " + failures[0], pytrace=False)
            from contextlib import closing

            with closing(sqlite3.connect(tmp_path / "exchange.db")) as db:
                rows = db.execute(
                    "SELECT actor_id,parent,body FROM board_posts WHERE actor_kind='worker' ORDER BY seq"
                ).fetchall()
            if mode == "race":
                result = (await c.get("work/job")).json()
                assert result["state"] == "blocked"
                assert "blue-marker" not in str(result)
            if mode in ("ambiguous", "race", "revoked"):
                assert calls == ["researcher"]
                assert not rows
            else:
                assert calls == ["researcher", "reviewer"]
                assert rows == [
                    ("researcher", 1, "blue-marker"),
                    ("reviewer", 2, "confirmed blue-marker"),
                ]
                assert (await c.get("work/job")).json()["state"] == "completed"
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("approve", [True, False])
async def test_domain_team_one_request_restart_and_verdict(tmp_path, approve):
    from agency.work_dispatch import DomainTeam, Executor, Throttled, WorkspaceDispatcher

    store = _setup_store(tmp_path / "team.db")
    calls = []
    roster = DomainTeam(
        {
            "product": ("p", ("p1", "p2")),
            "engineering": ("e", ("e1", "e2")),
            "testing": ("t", ("t1", "t2")),
        },
        "writer",
        "reviewer",
    )

    def resolve(binding, agent):
        async def model(message, context):
            calls.append(agent)
            if agent in ("p", "e", "t"):
                return "ADMIT"
            if agent == "p1" and calls.count(agent) == 1:
                raise Throttled
            if agent in ("writer", "reviewer"):
                assert all(
                    "proof-" + key in context for key in ["p1", "p2", "e1", "e2", "t1", "t2"]
                )
                if agent == "reviewer":
                    assert "merged answer" in context
                    return "APPROVE" if approve else "REJECT"
                return "merged answer"
            return "proof-" + agent

        return Executor(agent, model, "fake", 0)

    def pool():
        return WorkspaceDispatcher(store, resolve, team=roster, authorize=lambda executor: None)

    dispatcher = pool()
    app = _make_app(store, work_queue=dispatcher)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1/api/workspaces/ws-one/",
        headers=headers,
    ) as c:
        data = {"request_id": "team1", "message": "Review with product, engineering and testing"}
        assert (await c.post("work", json=data)).status_code == 202
        await dispatcher.drain()
        import sqlite3

        with sqlite3.connect(store.db_path) as db:
            db.execute("UPDATE wq_assignments SET backoff_until=NULL WHERE status='pending'")
        restarted = pool()
        await restarted.drain()
        result = (await c.get("work/team1")).json()
        assert result["state"] == ("completed" if approve else "blocked")
        if approve:
            assert result["answer"] == "merged answer"
        else:
            assert "merged answer" not in (result.get("answer") or "")
        assert calls.count("p1") == 2 and len(calls) == 12
        assert (await c.post("work", json=data)).status_code in (200, 202)
        await restarted.drain()
        assert len(calls) == 12
        with sqlite3.connect(str(store.db_path) + ".lattice.db") as graph:
            assert graph.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 19
            nodes = graph.execute("SELECT properties FROM nodes").fetchall()
            assert len(nodes) == 11 and "proof-" not in str(nodes)
            assert "merged answer" not in str(nodes)
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "pass",
        "reject",
        "plan",
        "script",
        "truncated",
        "followup",
        "implicit",
        "recover",
        "wrong_pool",
        "paid",
        "exhausted",
        "oversized_specialist",
    ],
)
async def test_team_page_delivery(tmp_path, mode):
    from agency.work_dispatch import DomainTeam, Executor, WorkspaceDispatcher
    from agency.work_page import page_requested

    assert not page_requested("Review a proposed mobile landing page")
    assert not page_requested("Create a plan for a website")
    store = _setup_store(tmp_path / "pages.db")
    team = DomainTeam(
        {"product": ("po", ("design",)), "engineering": ("eo", ("css",))}, "writer", "reviewer"
    )
    doc = (
        "<!doctype html><html><head><title>Shop</title></head><body><h1>Shop</h1>"
        + "hello " * 510
        + "</body></html>"
    )
    calls = []

    async def backup(message, context):
        calls.append("backup")
        assert "Accessible text" in context
        if calls.count("backup") == 1:
            return doc.replace("<body>", '<body style="min-width:900px">')
        assert "horizontal overflow" in message
        return doc

    def resolve(binding, agent):
        async def model(message, context):
            calls.append(agent)
            if agent in ("po", "eo"):
                return "ADMIT"
            if binding.request_id == "brief":
                return "APPROVE" if agent == "reviewer" else "Shop design brief"
            if mode == "followup":
                assert "Shop design brief" in message
            if agent == "writer":
                assert "custom artwork" in message
                if mode in ("recover", "wrong_pool"):
                    from agency.work_dispatch import Throttled

                    raise Throttled
                assert "index.html" in message
                return {
                    "plan": "I plan to build a shop.",
                    "script": doc.replace("</body>", "<script>alert(1)</script></body>"),
                    "truncated": doc[:-12],
                }.get(mode, doc)
            if agent == "reviewer":
                assert "placeholder artwork" in message
                assert doc in context
                return "REJECT" if mode == "reject" else "APPROVE"
            assert "Only the writer builds the page" in message
            if mode == "oversized_specialist":
                return "x" * 2001
            return "Accessible text"

        if mode == "paid" and agent == "writer":
            return Executor(agent, model, "local", 1)
        if mode == "wrong_pool" and agent == "writer":
            return Executor(agent, model, "local", 0, fallback=Executor(agent, backup, "other", 0))
        if mode == "recover" and agent == "writer":
            return Executor(agent, model, "local", 0, fallback=Executor(agent, backup, "local", 0))
        return Executor(agent, model, "local", 0)

    def dispatcher():
        if mode in ("recover", "paid", "exhausted"):

            async def browser_check(html):
                return (
                    "horizontal overflow"
                    if mode in ("paid", "exhausted") or "min-width:900px" in html
                    else None
                )

            return WorkspaceDispatcher(
                store, resolve, team=team, authorize=lambda ex: None, page_check=browser_check
            )
        return WorkspaceDispatcher(store, resolve, team=team, authorize=lambda ex: None)

    pool = dispatcher()
    app = _make_app(store, work_queue=pool)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            data = {
                "request_id": "shop",
                "message": "Create a website with product and engineering",
            }
            if mode in ("implicit", "recover"):
                data["message"] = "Build me a professional website for my bakery."
            if mode == "followup":
                brief = {
                    "request_id": "brief",
                    "message": "Review a landing page with product and engineering",
                }
                assert (await c.post("work", json=brief)).status_code == 202
                await pool.drain()
                assert (await c.get("work/brief/index.html")).status_code == 404
                data.update(message="Build the landing page", parent_request_id="brief")
                calls.clear()
            assert (await c.post("work", json=data)).status_code == 202
            url = "work/shop/index.html"
            assert (await c.get(url)).status_code == 404
            await pool.drain()
            app.state.human_work_queue = dispatcher()
            if mode in ("recover", "wrong_pool"):
                import sqlite3

                assert (await c.get(url)).status_code == 404
                assert "reviewer" not in calls
                with sqlite3.connect(store.db_path) as db:
                    db.execute(
                        "UPDATE wq_assignments SET backoff_until=NULL WHERE status='pending'"
                    )
                await app.state.human_work_queue.drain()
            status = (await c.get("work/shop")).json()
            response = await c.get(url)
            if mode in ("pass", "followup", "implicit", "recover"):
                assert status["artifact"] == "index.html" and status["state"] == "completed"
                assert status["preview_url"] == "/api/workspaces/ws-one/work/shop/index.html"
                assert (
                    response.text == doc
                    and "sandbox" in response.headers["content-security-policy"]
                )
                assert (await c.post("work", json=data)).json()["replayed"]
                await app.state.human_work_queue.drain()
                assert len(calls) == (8 if mode == "recover" else 6)
                if mode == "recover":
                    assert calls[-4:] == ["writer", "backup", "backup", "reviewer"]
                import sqlite3

                with sqlite3.connect(store.db_path) as db:
                    db.execute(
                        "UPDATE wc_nodes SET finding=replace(finding,'Shop','Changed') WHERE node_id='team.page'"
                    )
                assert (await c.get(url)).status_code == 404
                with sqlite3.connect(store.db_path) as db:
                    db.execute("UPDATE wc_nodes SET finding=? WHERE node_id='team.page'", (doc,))
                assert (await c.get(url)).text == doc
                bob = store.open_session("bob")
                assert (
                    await c.get(url, headers={"Cookie": f"{COOKIE_NAME}={bob.token}"})
                ).status_code == 404
                store.revoke_session(session.token)
                assert (await c.get(url)).status_code in (401, 403)
            else:
                assert status["state"] == "blocked" and "artifact" not in status
                assert status["nodes"]
                assert status["blocker"]["node_id"] in status["nodes"]
                assert status["blocker"]["state"] in {"failed", "blocked", "cancelled"}
                if mode == "oversized_specialist":
                    assert status["blocker"]["finding"] == "specialist_finding_too_long"
                    assert "writer" not in calls
                if mode in ("plan", "script", "truncated"):
                    assert status["blocker"]["finding"].startswith("page_invalid:")
                assert response.status_code == 404
                if mode in ("paid", "wrong_pool", "exhausted"):
                    assert calls.count("writer") == (3 if mode == "exhausted" else 1)
                    assert "backup" not in calls
                assert ("reviewer" in calls) == (mode == "reject")
    finally:
        store.close()


@pytest.mark.asyncio
async def test_team_multi_page_delivery(tmp_path):
    import json

    from agency.work_dispatch import DomainTeam, Executor, WorkspaceDispatcher

    store = _setup_store(tmp_path / "site.db")
    team = DomainTeam(
        {"product": ("po", ("design",)), "engineering": ("eo", ("css",))},
        "writer",
        "reviewer",
    )
    pages = {
        "index.html": (
            "<!doctype html><html><head><title>Home</title></head><body><h1>Home</h1>"
            '<a href="about.html#details">About</a></body></html>'
        ),
        "about.html": (
            "<!doctype html><html><head><title>About</title></head><body><h1>About</h1>"
            '<p id="details">Details</p><a href="index.html">Home</a></body></html>'
        ),
    }
    checked = []

    def resolve(binding, agent):
        async def model(message, context):
            if agent in ("po", "eo"):
                return "ADMIT"
            if agent == "writer":
                assert "JSON object" in message
                return json.dumps(pages)
            if agent == "reviewer":
                assert "index.html" in context and "about.html" in context
                return "APPROVE"
            return "Accessible text"

        return Executor(agent, model, "local", 0)

    async def browser_check(html):
        checked.append(html)

    dispatcher = WorkspaceDispatcher(
        store,
        resolve,
        team=team,
        authorize=lambda executor: None,
        page_check=browser_check,
    )
    app = _make_app(store, work_queue=dispatcher)
    app.state.board_enabled = True
    session = store.open_session("alice")
    headers = {"Cookie": f"{COOKIE_NAME}={session.token}", "Origin": "http://127.0.0.1"}
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1/api/workspaces/ws-one/",
            headers=headers,
        ) as c:
            data = {
                "request_id": "site",
                "message": "Build a 2-page website with product and engineering",
            }
            assert (await c.post("work", json=data)).status_code == 202
            await dispatcher.drain()
            status = (await c.get("work/site")).json()
            assert status["state"] == "completed"
            assert status["artifact"] == "index.html"
            assert status["artifacts"] == ["about.html", "index.html"]
            assert status["preview_url"] == "/api/workspaces/ws-one/work/site/index.html"
            assert (await c.get("work/site/index.html")).text == pages["index.html"]
            assert (await c.get("work/site/about.html")).text == pages["about.html"]
            assert checked == [pages["index.html"], pages["about.html"]]
            bob = store.open_session("bob")
            assert (
                await c.get(
                    "work/site/about.html",
                    headers={"Cookie": f"{COOKIE_NAME}={bob.token}"},
                )
            ).status_code == 404
            with sqlite3.connect(store.db_path) as db:
                db.execute(
                    "UPDATE wc_nodes SET finding=? WHERE node_id='team.page'",
                    (json.dumps({"index.html": pages["index.html"]}),),
                )
            assert (await c.get("work/site/index.html")).status_code == 404
    finally:
        store.close()


def test_responsive_single_button():
    from agency.work_page import checked_page

    doc = "<!doctype html><html><head><title>Shop</title></head><body><h1>Shop</h1>{}</body></html>"
    action = "<details><summary>Buy</summary>Pickup</details>"
    brief = "Make a website with one high contrast Buy button"
    assert checked_page(doc.format(action), brief=brief) == doc.format(action)
    for controls in ("", action * 2):
        with pytest.raises(ValueError, match="one action"):
            checked_page(doc.format(controls), brief=brief)


@pytest.mark.asyncio
async def test_preview_browser_layout():
    import os
    from pathlib import Path

    from agency.work_page import browser_check, checked_page

    if not os.getenv("AGENCY_TEST_PREVIEW_BROWSER"):
        pytest.skip("Requires GUI Playwright and Chromium")
    page = Path(__file__).resolve().parents[1] / "docs/examples/daybreak/index.html"
    html = checked_page(page.read_text(encoding="utf-8"))
    assert await browser_check(html) is None
    live = page.parent.parent / "daybreak-team"
    assert (
        await browser_check(checked_page((live / "index.html").read_text(encoding="utf-8"))) is None
    )
    assert (
        await browser_check(checked_page((live / "original.html").read_text(encoding="utf-8")))
        == "horizontal overflow"
    )
    assert (
        await browser_check(html.replace("<body>", '<body style="min-width:900px">'))
        == "horizontal overflow"
    )
