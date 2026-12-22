"""Tests for Batch 0 Task 00: Identity, work boundaries, and private work admission."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
