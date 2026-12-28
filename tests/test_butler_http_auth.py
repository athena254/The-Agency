"""Butler HTTP /v1/message: authenticated senders, bound identity, scoped threads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.orchestrator import AgencyOrchestrator

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
AGENT_TOKEN = "sk-agent-token-with-at-least-24-char"


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"},
                {"token": AGENT_TOKEN, "caller_id": "external-agent-1", "role": "agent"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_app()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    app.state.orchestrator = orchestrator
    app.state.butler = ButlerService(config=ButlerConfig(), orchestrator=orchestrator, llm=None)
    return app, orchestrator


@pytest.fixture
async def butler_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """App + orchestrator with guaranteed teardown (no lifespan runs here)."""
    app, orchestrator = _make_app(tmp_path, monkeypatch)
    try:
        yield app, orchestrator
    finally:
        service = app.state.butler
        if service is not None:
            try:
                await service.stop()
            except Exception:  # noqa: S110, BLE001 — teardown best effort
                pass


@pytest.mark.asyncio
async def test_unauthenticated_message_is_401_when_tokens_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = _make_app(tmp_path, monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/message", json={"message": "hello"})
    assert response.status_code == 401
    service = app.state.butler
    if service is not None:
        try:
            await service.stop()
        except Exception:  # noqa: S110, BLE001 — teardown best effort
            pass


@pytest.mark.asyncio
async def test_unconfigured_tokens_keep_message_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENCY_API_TOKENS", raising=False)
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/message", json={"message": "hello"})
    assert response.status_code == 503
    assert response.json() == {"detail": "Peer authorization is unavailable."}


@pytest.mark.asyncio
async def test_authenticated_external_agent_gets_a_reply(butler_env) -> None:
    app, _ = butler_env
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/message",
            json={"message": "status please"},
            headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["response"]
    assert body["agent_id"]
    assert body["domain"]


@pytest.mark.asyncio
async def test_sender_is_bound_not_spoofed(butler_env) -> None:
    """The caller-supplied 'sender' can never become the thread owner."""
    app, orchestrator = butler_env
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/v1/message",
            json={"message": "hello", "context": {"sender": "danny"}},
            headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
        )
    assert response.status_code == 200
    # The task's audit-relevant identity is the butler-routed agent, and the
    # butler stored the authenticated principal as the turn sender.
    tasks = await orchestrator._task_manager.list_tasks()
    assert tasks, "expected the message to become a task"
    # The turn context carries the bound sender, not the spoofed one.
    context = tasks[-1].input.get("context", {})
    assert context.get("sender") == "external-agent-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind", ["brief", "page", "single", "stats", "revise", "repeat", "paid", "revise_page"]
)
async def test_workspace_chat(tmp_path, monkeypatch, kind):
    from agency.work_dispatch import DomainTeam, Executor, Throttled, WorkspaceDispatcher
    from tests.test_board_scope import COOKIE_NAME, _setup_store

    store = _setup_store(tmp_path / "workspace.db")
    team = DomainTeam(
        {"operations": ("ops", ("stock",)), "marketing": ("cm", ("copy",))},
        "writer",
        "reviewer",
        specialties={"stock": "inventory counts", "copy": "customer notices"},
    )
    calls = []
    html = (
        "<!doctype html><html><head><title>Bakery</title></head><body><h1>Bakery</h1></body></html>"
    )

    def resolve(binding, agent="solo"):
        async def run(message, evidence):
            calls.append(agent)
            if agent == "solo":
                raise Throttled
            if agent in ("ops", "cm"):
                assert ("inventory counts" if agent == "ops" else "customer notices") in message
                return "ADMIT"
            if agent == "writer":
                assert "40 buns" in evidence
                if kind in ("revise", "repeat", "paid", "revise_page"):
                    draft = (
                        html.replace("Bakery", "Old") if kind == "revise_page" else "Original draft"
                    )
                    if calls.count(agent) == 1:
                        return draft
                    assert draft in evidence and "Use the approved count" in evidence
                return html if kind in ("page", "revise_page") else "Prepare 40 buns."
            if agent == "reviewer":
                if kind in ("revise", "repeat", "paid", "revise_page"):
                    assert "REVISE:" in message
                    if calls.count(agent) == 1 or kind == "repeat":
                        return "REVISE: Use the approved count of 40."
                    assert (html if kind == "revise_page" else "Prepare 40 buns.") in evidence
                if kind == "brief":
                    assert "Recheck numbers" in message and "Prepare 40 buns." in evidence
                return "APPROVE"
            if kind == "brief":
                assert "ADMIT" not in evidence
                assert "Separate supplied facts" in message
            return "40 buns"

        async def backup(message, evidence):
            calls.append("backup")
            return "Forty buns."

        if kind == "paid" and agent == "writer":
            return Executor(agent, run, "paid", 1)
        return Executor(agent, run, "free", 0, fallback=Executor(agent, backup, "free", 0))

    pool = WorkspaceDispatcher(store, resolve, team=team, authorize=lambda ex: None)
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps([{"token": OWNER_TOKEN, "caller_id": "alice", "role": "human"}]))
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens))
    app = create_app(workspace_dispatcher=pool)
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    app.state.butler = ButlerService(config=ButlerConfig(), orchestrator=orchestrator, llm=None)
    session = store.open_session("alice")
    headers = {"Authorization": f"Bearer {OWNER_TOKEN}", "Cookie": f"{COOKIE_NAME}={session.token}"}
    message = {
        "revise": "Draft a launch memo with operations and marketing for 40 buns.",
        "repeat": "Draft a launch memo with operations and marketing for 40 buns.",
        "paid": "Draft a launch memo with operations and marketing for 40 buns.",
        "revise_page": "Build a website with operations and marketing for 40 buns.",
        "brief": "Draft a launch memo with operations and marketing for 40 buns.",
        "page": "Build a website with operations and marketing for 40 buns.",
        "single": "How many buns in four tens?",
        "stats": "Median of [1, 3, 8]",
    }[kind]
    data = {
        "message": message,
        "sender": "bob",
        "context": {"workspace_work": True, "workspace_id": "ws-one", "request_id": "req1"},
    }
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers=headers
        ) as c:
            bob = {"Cookie": f"{COOKIE_NAME}={store.open_session('bob').token}"}
            assert (await c.post("/v1/message", json=data, headers=bob)).status_code == 403
            first = await c.post("/v1/message", json=data)
            assert first.status_code == 200, first.text
            link = first.json()["status_link"]
            if kind in ("revise", "revise_page"):
                # Stop immediately after revision admission and reopen the durable queue.
                for _ in range(6):
                    item = pool.coordinator.claim_next(worker_id=pool.worker)
                    assert item is not None
                    await pool.execute(item)
                assert calls[-1] == "reviewer"
                assert (await c.get(link)).json()["state"] != "completed"
                assert (await c.get(link + "/index.html")).status_code == 404
                pool = WorkspaceDispatcher(store, resolve, team=team, authorize=lambda ex: None)
                app.state.human_work_queue = pool
            await pool.drain()
            if kind == "single":
                import sqlite3

                with sqlite3.connect(store.db_path) as db:
                    db.execute(
                        "UPDATE wq_assignments SET backoff_until=NULL WHERE status='pending'"
                    )
                await pool.drain()
                assert calls == ["solo", "backup"]
            status = (await c.get(link)).json()
            if kind in ("revise", "repeat", "paid", "revise_page"):
                assert (
                    calls.count("writer") == calls.count("reviewer") == (1 if kind == "paid" else 2)
                )
                assert calls.count("stock") == calls.count("copy") == 1
                if kind in ("repeat", "paid"):
                    assert status["state"] == "blocked"
                    assert "Use the approved count" in status["review_feedback"]
                    assert "Original draft" not in str(status)
                    return
            assert status["state"] == "completed", status
            if kind == "stats":
                assert not calls and status["answer"] == "3"
            elif kind in ("page", "revise_page"):
                assert (await c.get(status["preview_url"])).text == html
                assert (await c.get(status["preview_url"], headers=bob)).status_code == 403
            else:
                assert status["answer"] == (
                    "Prepare 40 buns." if kind in ("brief", "revise") else "Forty buns."
                )
            before = list(calls)
            assert (await c.post("/v1/message", json=data)).json()["state"] == "completed"
            await pool.drain()
            assert calls == before
            store.revoke_session(session.token)
            assert (await c.get(link)).status_code in (401, 403)
    finally:
        store.close()
        await app.state.butler.stop()
