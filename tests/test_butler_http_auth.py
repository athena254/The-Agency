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
    "kind",
    ["brief", "page", "multipage", "single", "stats", "revise", "repeat", "paid", "revise_page"],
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
    pages = {
        "index.html": html.replace("</body>", '<a href="about.html">About</a></body>'),
        "about.html": html.replace("Bakery", "About"),
    }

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
                if kind == "multipage":
                    assert "JSON object" in message
                    return json.dumps(pages)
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
        "multipage": "Build a 2-page website with operations and marketing for 40 buns.",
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
            elif kind in ("page", "revise_page", "multipage"):
                if kind == "multipage":
                    assert status["artifacts"] == ["about.html", "index.html"]
                    assert (await c.get(status["preview_url"])).text == pages["index.html"]
                    about_url = status["preview_url"].replace("index.html", "about.html")
                    assert (await c.get(about_url)).text == pages["about.html"]
                else:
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


@pytest.mark.parametrize("failure", [429, 504])
async def test_configured_workspace_rotation(tmp_path, monkeypatch, failure):
    import sqlite3

    import httpx

    from tests.test_board_scope import _setup_store

    db = tmp_path / "workers.db"
    _setup_store(db).close()
    config = tmp_path / "workers.json"
    models = ["first", "second", "third"]
    config.write_text(json.dumps({"database": str(db), "workspace": "ws-one", "models": models}))
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps([{"token": OWNER_TOKEN, "caller_id": "alice", "role": "human"}]))
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens))
    monkeypatch.setenv("AGENCY_BUTLER_WORKERS", str(config))
    app = create_app()
    pool = app.state.human_work_queue
    app.state.butler = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        llm=None,
    )
    calls = []
    real_send = AsyncClient.send

    async def send(self, request, **kwargs):
        if request.url.host == "test":
            return await real_send(self, request, **kwargs)
        assert request.url.host == "127.0.0.1"
        payload = json.loads(request.content)
        calls.append(payload["model"])
        prompt = payload["messages"][0]["content"]
        answer = "Ready."
        if "Recall previous reply" in prompt:
            assert (
                "Are you ready?" in prompt and "Ready." in prompt and "Reviewed memo." not in prompt
            )
            answer = "History found."
        elif "ADMIT or DENY" in prompt:
            answer = "ADMIT"
        elif "APPROVE if ready" in prompt:
            answer = "APPROVE"
        elif "Deliver the requested document" in prompt:
            answer = "Reviewed memo."
        return httpx.Response(
            failure if len(calls) < 3 else 200,
            request=request,
            json={"choices": [{"message": {"content": answer}}]},
        )

    monkeypatch.setattr(AsyncClient, "send", send)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        ) as client:
            login = "/v1/requests/workspaces/session"
            body = {"human_id": "bob", "secret": "bob-secret-value"}
            assert (await client.post(login, json=body)).status_code == 403
            body = {"human_id": "alice", "secret": "alice-secret-value"}
            response = await client.post(login, json=body)
            assert response.status_code == 200, response.text
            data = {
                "message": "Are you ready?",
                "context": {"workspace_id": "ws-one", "request_id": "req1"},
            }
            result = await client.post("/v1/message", json=data)
            assert result.status_code == 200, result.text
            link = result.json()["status_link"]
            for _ in models:
                with sqlite3.connect(db) as conn:
                    conn.execute(
                        "UPDATE wq_assignments SET backoff_until=NULL WHERE status='pending'"
                    )
                await pool.drain()
            assert calls == models
            assert (await client.get(link)).json()["answer"] == "Ready."
            data["message"] = "Draft a memo with operations and marketing."
            data["context"]["request_id"] = "req2"
            queued = await client.post("/v1/message", json=data)
            await pool.drain()
            memo = await client.get(queued.json()["status_link"])
            assert memo.json()["answer"] == "Reviewed memo.", memo.text
            assert calls == models + ["first"] * 6
            data["message"] = "Recall previous reply"
            data["context"].update(request_id="req3", parent_request_id="req1")
            child = await client.post("/v1/message", json=data)
            await pool.drain()
            status = await client.get(child.json()["status_link"])
            assert status.json()["answer"] == "History found."
            assert (await client.delete(login)).status_code == 200
            assert (await client.get(link)).status_code == 401
    finally:
        pool.store.close()
        await app.state.butler.stop()


def test_compact_team_keeps_explicit_roles():
    from agency.work_dispatch import DomainTeam

    team = DomainTeam(
        {
            "design": ("d", ("artist", "type")),
            "engineering": ("e", ("dev",)),
            "testing": ("t", ("qa",)),
        },
        "writer",
        "reviewer",
        compact=True,
    )
    assert not team.stages("Draft a memo", infer_page=True)
    assert len(team.stages("Build a website", infer_page=True)) == 6
    assert len(team.stages("Build a website with design engineering testing", infer_page=True)) == 9


def test_free_worker_credentials_and_limits(tmp_path, monkeypatch):
    from agency.butler.workers import WorkerConfig, _transport_config

    env_file = tmp_path / ".env"
    env_file.write_text("AGENCY_LLM_API_KEY=fixture-key\n")
    monkeypatch.setenv("AGENCY_ENV_FILE", str(env_file))
    monkeypatch.delenv("AGENCY_LLM_API_KEY", raising=False)
    monkeypatch.setenv("BUTLER_LLM_PROVIDER", "openai")
    monkeypatch.setenv("BUTLER_API_KEY_ENV_VAR", "AGENCY_LLM_API_KEY")
    monkeypatch.setenv("BUTLER_LLM_BASE_URL", "https://api.tokenrouter.com/v1")
    config = WorkerConfig(
        database=env_file, workspace="test", models=["deepseek/deepseek-v4.1-flash-1214-free"]
    )
    assert _transport_config(config)[1] == {}
    config.provider = "tokenrouter-free"
    assert _transport_config(config) == (
        "https://api.tokenrouter.com/v1/chat/completions",
        {"Authorization": "Bearer fixture-key"},
    )
    with pytest.raises(ValueError):
        _transport_config(config.model_copy(update={"models": ["paid"]}))
    monkeypatch.setenv("BUTLER_LLM_BASE_URL", "https://other.example/v1")
    with pytest.raises(ValueError):
        _transport_config(config)
