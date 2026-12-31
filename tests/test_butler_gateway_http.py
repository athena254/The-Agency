"""Butler HTTP gateway admission (Wave 4.5): wired forge drafts, unwired parity.

When ``ButlerConfig`` names a Forge DB, the server lifespan composes the
gateway exactly like the prototype and ``POST /v1/message`` admits turns
through it (bearer-verified self-binding on platform ``local``). Without
that configuration the historical unwired behavior is unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import EventKind, GatewayStore
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.forge_api import ForgeGateway

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"


def _tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))


def _service(tmp_path: Path) -> tuple[ButlerService, AgencyOrchestrator, ThreadStore]:
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(), orchestrator=orchestrator, thread_store=threads, llm=None
    )
    return service, orchestrator, threads


@pytest.fixture
def wired_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:
    _tokens(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    service, orchestrator, threads = _service(tmp_path)
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    app.state.orchestrator = orchestrator
    try:
        with TestClient(app) as client:
            yield client, app, service, threads
    finally:
        threads.close()


def _post(client: TestClient, message: str, request_id: str) -> Any:
    return client.post(
        "/v1/message",
        json={"message": message, "context": {"request_id": request_id}},
        headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
    )


def test_butler_config_forge_settings_default_unset_and_env_driven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ButlerConfig().forge_db is None
    assert ButlerConfig().forge_repo is None
    assert ButlerConfig().gateway_db is None
    monkeypatch.setenv("BUTLER_FORGE_DB", str(tmp_path / "forge.db"))
    monkeypatch.setenv("BUTLER_FORGE_REPO", str(tmp_path))
    monkeypatch.setenv("BUTLER_GATEWAY_DB", str(tmp_path / "gateway.db"))
    config = ButlerConfig()
    assert str(config.forge_db) == str(tmp_path / "forge.db")
    assert str(config.forge_repo) == str(tmp_path)
    assert str(config.gateway_db) == str(tmp_path / "gateway.db")


def test_build_request_directs_to_gateway_not_400(wired_env: tuple) -> None:
    client, app, _service_obj, threads = wired_env
    response = _post(client, "build me a weather tool", "req-http-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "gateway" in body["response"].lower()
    assert "no draft was created" in body["response"].lower()
    assert body["agent_id"] is None
    assert body["request_id"] == "req-http-1"
    assert body["status_link"] == "gateway://request/req-http-1"
    assert body["thread_id"]
    assert body["project_id"]

    store: GatewayStore = app.state.butler_gateway_store
    record = store.get_request("req-http-1")
    assert record is not None and record.owner_id == "danny"
    # The turn performs no Forge work: no draft decision was appended.
    decisions = [e for e in store.events_since("req-http-1") if e.kind is EventKind.DECISION_NEEDED]
    assert decisions == []

    forge: ForgeGateway = app.state.forge_gateway
    jobs, _ = forge.list_jobs(None, 10)
    assert jobs == []

    # Bearer-verified self-binding: platform local, installation/account = caller.
    binding = store.resolve_principal("local", "danny", "danny")
    assert binding is not None and binding.owner_id == "danny"

    # Auto-provisioned active thread for the principal.
    active = threads.get_active_thread("danny")
    assert active is not None and active.id == body["thread_id"]


def test_first_turn_autoprovisions_binding_and_thread(wired_env: tuple) -> None:
    client, app, _service_obj, threads = wired_env
    response = _post(client, "hello there, status please", "req-first-1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["thread_id"]
    store: GatewayStore = app.state.butler_gateway_store
    assert store.resolve_principal("local", "danny", "danny") is not None
    active = threads.get_active_thread("danny")
    assert active is not None and active.id == body["thread_id"]
    contents = [m.content for m in threads.list_messages("danny", body["thread_id"])]
    assert "hello there, status please" in contents


def test_profile_requires_bound_bearer(wired_env: tuple) -> None:
    client, _, _, _ = wired_env
    headers = {"Authorization": f"Bearer {OWNER_TOKEN}"}
    assert client.get("/v1/profile").status_code == 503
    assert client.get("/v1/profile", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get("/v1/profile", headers=headers).status_code == 403
    turn = _post(client, "/current", "profile-turn").json()
    profile = client.get("/v1/profile", headers=headers)
    assert profile.status_code == 200, profile.text
    assert profile.json()["principal"] == "danny"
    assert profile.json()["workspace"] == turn["project_id"]


@pytest.mark.parametrize("command", ["/current", "/threads"])
def test_command_replay_preserves_reply(wired_env: tuple, command: str) -> None:
    client, app, _, _ = wired_env
    first = _post(client, command, "command-replay")
    retry = _post(client, command, "command-replay")
    assert first.status_code == retry.status_code == 200
    assert first.json()["state"] == "completed"
    for key in ("response", "request_id", "thread_id"):
        assert retry.json()[key] == first.json()[key]
    events = app.state.butler_gateway_store.events_since("command-replay")
    assert sum(e.kind is EventKind.RESULT for e in events) == 1


def test_replay_same_request_id_returns_one_receipt(wired_env: tuple) -> None:
    client, app, _service_obj, _threads = wired_env
    first = _post(client, "build me a weather tool", "req-replay-1")
    second = _post(client, "build me a weather tool", "req-replay-1")
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert "gateway" in second.json()["response"].lower()

    store: GatewayStore = app.state.butler_gateway_store
    assert len(store.list_owner_requests("danny")) == 1
    events = store.events_since("req-replay-1")
    assert len([e for e in events if e.kind is EventKind.RESULT]) == 1
    assert [e for e in events if e.kind is EventKind.DECISION_NEEDED] == []
    # No inline draft was created by either turn.
    assert store.load_forge_draft("req-replay-1", "danny") is None


def test_gateway_store_closes_on_shutdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _tokens(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    service, _orchestrator, threads = _service(tmp_path)
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    try:
        with TestClient(app):
            store = app.state.butler_gateway_store
            assert store is not None
            assert app.state.forge_gateway is not None
        assert app.state.butler_gateway_store is None
        assert app.state.butler_gateway is None
        assert app.state.forge_gateway is None
        assert store._conn is None
    finally:
        threads.close()


def test_unconfigured_build_request_returns_usable_directive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tokens(tmp_path, monkeypatch)
    service, _orchestrator, threads = _service(tmp_path)

    async def run() -> object:
        app = create_app()
        app.state.butler = service
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/v1/message",
                json={
                    "message": "build me a weather tool",
                    "context": {"request_id": "req-unwired-1"},
                },
                headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
            )
        await service.stop()
        return response

    import asyncio

    try:
        response = asyncio.run(run())
        # B02: an agent-less Forge directive is a usable turn, not the generic 400.
        assert response.status_code == 200, response.text  # type: ignore[attr-defined]
        body = response.json()  # type: ignore[attr-defined]
        assert "gateway" in body["response"].lower()
        assert "next action" in body["response"].lower()
        assert body["agent_id"] is None
    finally:
        threads.close()


def test_configured_but_missing_repo_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tokens(tmp_path, monkeypatch)
    service, _orchestrator, threads = _service(tmp_path)
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(tmp_path / "no-such-repo"),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    try:
        with pytest.raises(RuntimeError, match="forge_repo"), TestClient(app):
            pass
    finally:
        threads.close()


def test_configured_but_missing_forge_parent_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tokens(tmp_path, monkeypatch)
    service, _orchestrator, threads = _service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    config = ButlerConfig(
        forge_db=str(tmp_path / "missing-dir" / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    try:
        with pytest.raises(RuntimeError, match="forge_db"), TestClient(app):
            pass
    finally:
        threads.close()


@pytest.mark.asyncio
async def test_draft_persistence_restart_decision_replays(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    forge = ForgeGateway(tmp_path / "forge.db", repo)
    threads_db = str(tmp_path / "threads.db")
    gateway_db = str(tmp_path / "gateway.db")

    threads = ThreadStore(threads_db)
    store = GatewayStore(gateway_db)
    svc = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads,
    )
    gateway = ButlerGateway(store, svc, threads)
    svc.attach_forge_gateway(gateway, forge)
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Weather")
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    try:
        receipt = await gateway.admit_turn(
            binding=binding,
            message="build me a weather tool",
            request_id="req-restart",
            fingerprint="fp-restart",
            thread_id=thread.id,
            destination_id="local-owner",
            conversation_id="local-owner",
        )
        # The turn performs no Forge work; the gateway surface drafts and the
        # durable mirror is what a restarted decision loads.
        assert "gateway" in receipt.reply_text.lower()
        draft = gateway.draft_forge_work("req-restart", "build me a weather tool", thread.id)
        decision = next(
            e for e in store.events_since("req-restart") if e.kind is EventKind.DECISION_NEEDED
        )
        store.save_forge_draft(
            "req-restart",
            "owner-1",
            json.dumps(
                {
                    "request_id": draft.request_id,
                    "product": draft.product,
                    "user_goal": draft.user_goal,
                    "assumptions": list(draft.assumptions),
                    "acceptance": list(draft.acceptance),
                    "decision": draft.decision,
                }
            ),
            decision.sequence,
        )
        revision, digest = decision.sequence, draft.fingerprint()
    finally:
        await svc.stop()
        store.close()
        threads.close()

    # Fresh service + fresh store instances over the same files: the
    # in-memory draft dict is empty, the durable draft row must carry it, and
    # the replacement decision path (not a direct confirm) must replay.
    threads2 = ThreadStore(threads_db)
    store2 = GatewayStore(gateway_db)
    svc2 = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads2,
    )
    gateway2 = ButlerGateway(store2, svc2, threads2)
    svc2.attach_forge_gateway(gateway2, forge)
    binding2 = gateway2.resolve("local", "owner-1", "local")
    try:
        assert svc2._forge_drafts == {}
        result = svc2.decide_forge_draft(
            binding2,
            "req-restart",
            decision="approve",
            revision=revision,
            expected_digest=digest,
        )
        assert result["replayed"] is False
        jobs, _ = forge.list_jobs(None, 10)
        assert len(jobs) == 1
        replay = svc2.decide_forge_draft(
            binding2,
            "req-restart",
            decision="approve",
            revision=revision,
            expected_digest=digest,
        )
        assert replay["replayed"] is True
        assert replay["job"]["job_id"] == result["job"]["job_id"]
        jobs, _ = forge.list_jobs(None, 10)
        assert len(jobs) == 1
    finally:
        await svc2.stop()
        forge.close()
        store2.close()
        threads2.close()


def test_gateway_store_draft_roundtrip_owner_scoped(tmp_path: Path) -> None:
    store = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        store.save_forge_draft(
            "req-1",
            "owner-1",
            '{"request_id":"req-1","product":"weather tool"}',
            3,
        )
        loaded = store.load_forge_draft("req-1", "owner-1")
        assert loaded is not None
        assert loaded[0].startswith('{"request_id"')
        assert loaded[1] == 3
        assert store.load_forge_draft("req-1", "owner-2") is None
    finally:
        store.close()


def test_http_draft_decision_reject_fresh_revision_approve_twice(wired_env: tuple) -> None:
    """Only HTTP requests: inspect, reject, fresh revision, approve twice."""
    client, app, _service_obj, _threads = wired_env
    headers = {"Authorization": f"Bearer {OWNER_TOKEN}"}

    # One admitted request, then the draft turn for it.
    admitted = _post(client, "build me a weather tool", "req-draft-1")
    assert admitted.status_code == 200, admitted.text
    first = client.post(
        "/v1/forge/drafts",
        json={"request_id": "req-draft-1", "message": "build me a weather tool"},
        headers=headers,
    )
    assert first.status_code == 202, first.text
    state = client.get("/v1/forge/drafts/req-draft-1", headers=headers)
    assert state.status_code == 200, state.text
    body = state.json()
    assert body["revision"] >= 1 and len(body["digest"]) == 64

    reject = client.post(
        "/v1/forge/drafts/req-draft-1/decision",
        json={
            "decision": "reject",
            "revision": body["revision"],
            "expected_digest": body["digest"],
        },
        headers=headers,
    )
    assert reject.status_code == 200, reject.text
    assert reject.json()["state"] == "rejected"
    assert reject.json()["job_id"] is None

    admitted2 = _post(client, "build me a weather tool", "req-draft-2")
    assert admitted2.status_code == 200, admitted2.text
    second = client.post(
        "/v1/forge/drafts",
        json={"request_id": "req-draft-2", "message": "build me a weather tool"},
        headers=headers,
    )
    assert second.status_code == 202, second.text
    state2 = client.get("/v1/forge/drafts/req-draft-2", headers=headers).json()
    decision = {
        "decision": "approve",
        "revision": state2["revision"],
        "expected_digest": state2["digest"],
    }
    approve = client.post("/v1/forge/drafts/req-draft-2/decision", json=decision, headers=headers)
    assert approve.status_code == 200, approve.text
    job_id = approve.json()["job_id"]
    assert job_id
    replay = client.post("/v1/forge/drafts/req-draft-2/decision", json=decision, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["job_id"] == job_id

    # A wrong revision or digest is refused before anything is recorded.
    conflict = client.post(
        "/v1/forge/drafts/req-draft-2/decision",
        json={**decision, "revision": decision["revision"] + 1},
        headers=headers,
    )
    assert conflict.status_code == 409, conflict.text

    # Restart/reopen the durable Forge ledger: zero jobs for the rejection,
    # exactly one for the approval.
    config = app.state.butler_config
    reopened = ForgeGateway(Path(str(config.forge_db)), Path(str(config.forge_repo)))
    try:
        jobs, _has_more = reopened.list_jobs(None, 10)
        assert [job[0].job_id for job in jobs] == [job_id]
    finally:
        reopened.close()

    unauthorized = client.get(
        "/v1/forge/drafts/req-draft-1", headers={"Authorization": "Bearer wrong"}
    )
    assert unauthorized.status_code in (401, 403)


SECOND_OWNER_TOKEN = "sk-second-owner-token-with-24-chars"


@pytest.fixture
def two_owner_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:
    """Two organizations (owners) authenticated against one gateway ledger."""
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"},
                {"token": SECOND_OWNER_TOKEN, "caller_id": "robin", "role": "owner"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    repo = tmp_path / "repo"
    repo.mkdir()
    service, orchestrator, threads = _service(tmp_path)
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    app.state.orchestrator = orchestrator
    try:
        with TestClient(app) as client:
            yield client, app
    finally:
        threads.close()


def test_draft_creation_is_scoped_to_the_requests_organization(two_owner_env: tuple) -> None:
    """Another organization's request ID is not_found, never a second revision."""
    client, app = two_owner_env
    headers_a = {"Authorization": f"Bearer {OWNER_TOKEN}"}
    headers_b = {"Authorization": f"Bearer {SECOND_OWNER_TOKEN}"}
    shared_id = "req-org-shared"
    assert _post(client, "build me a weather tool", shared_id).status_code == 200
    # Org B authenticates once so it has its own binding before the attempt.
    other = client.post(
        "/v1/message",
        json={"message": "hello", "context": {"request_id": "req-org-b-own"}},
        headers=headers_b,
    )
    assert other.status_code == 200, other.text

    mine = client.post(
        "/v1/forge/drafts",
        json={"request_id": shared_id, "message": "build me a weather tool"},
        headers=headers_a,
    )
    assert mine.status_code == 202, mine.text
    state = client.get(f"/v1/forge/drafts/{shared_id}", headers=headers_a).json()
    store: GatewayStore = app.state.butler_gateway_store
    before = store.events_since(shared_id)

    foreign = client.post(
        "/v1/forge/drafts",
        json={"request_id": shared_id, "message": "build me a weather tool"},
        headers=headers_b,
    )
    assert foreign.status_code == 404, foreign.text
    # Org A's ledger and durable draft mirror are exactly as they were.
    assert store.events_since(shared_id) == before
    assert client.get(f"/v1/forge/drafts/{shared_id}", headers=headers_a).json() == state
    assert store.load_forge_draft(shared_id, "robin") is None


def test_unverified_callers_get_no_forge_draft_control(
    wired_env: tuple[TestClient, Any, ButlerService, ThreadStore],
) -> None:
    """The draft control needs a verified caller: no credential, no state change."""
    client, app, _service_obj, _threads = wired_env
    owner = {"Authorization": f"Bearer {OWNER_TOKEN}"}
    shared_id = "req-no-control"
    assert _post(client, "build me a weather tool", shared_id).status_code == 200
    created = client.post(
        "/v1/forge/drafts",
        json={"request_id": shared_id, "message": "build me a weather tool"},
        headers=owner,
    )
    assert created.status_code == 202, created.text
    state = client.get(f"/v1/forge/drafts/{shared_id}", headers=owner).json()
    store: GatewayStore = app.state.butler_gateway_store
    before = store.events_since(shared_id)
    decision = {
        "decision": "approve",
        "revision": state["revision"],
        "expected_digest": state["digest"],
    }
    unauthenticated = [
        ("post", "/v1/forge/drafts", {"request_id": shared_id, "message": "build me a tool"}),
        ("get", f"/v1/forge/drafts/{shared_id}", None),
        ("post", f"/v1/forge/drafts/{shared_id}/decision", decision),
    ]
    for method, path, body in unauthenticated:
        # No credential at all: never even reaches the draft surface.
        missing = getattr(client, method)(path, **({"json": body} if body is not None else {}))
        assert missing.status_code in (401, 403, 503), (method, path, missing.text)
        # A wrong bearer is not a verified caller either.
        forged = getattr(client, method)(
            path,
            headers={"Authorization": "Bearer wrong"},
            **({"json": body} if body is not None else {}),
        )
        assert forged.status_code in (401, 403), (method, path, forged.text)

    # Nothing was drafted, approved or submitted, and the owner's draft is
    # exactly as it was - still decidable by exact revision+digest.
    assert store.events_since(shared_id) == before
    assert client.get(f"/v1/forge/drafts/{shared_id}", headers=owner).json() == state
    rejected = client.post(
        f"/v1/forge/drafts/{shared_id}/decision",
        json={**decision, "decision": "reject"},
        headers=owner,
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["state"] == "rejected"
    assert rejected.json()["job_id"] is None


@pytest.fixture
def enabled_board(monkeypatch):
    monkeypatch.setenv("AGENCY_BOARD_ENABLED", "1")


@pytest.mark.usefixtures("enabled_board")
def test_private_board_http_context(wired_env: tuple) -> None:
    client, app, service, _threads = wired_env
    client.portal.call(service.orchestrator.start_dispatcher)

    def send(**context):
        return client.post(
            "/v1/message",
            json={"message": "What is 6 + 4?", "context": context},
            headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        )

    first = send(request_id="private-root", record_on_board=True)
    assert first.status_code == 200
    assert first.json()["state"] == "completed"
    tid = first.json()["thread_id"]
    db = app.state.butler_gateway_store.connection
    assert (
        db.execute("SELECT count(*) FROM board_posts WHERE actor_kind='worker'").fetchone()[0] == 1
    )
    assert send(parent_request_id="private-root").status_code == 200
    assert send(request_id="unlinked", thread_id=tid).status_code == 200
    assert (
        send(request_id="invalid", thread_id=tid, parent_request_id="unlinked").status_code == 403
    )
    result = send(
        request_id="linked", thread_id=tid, parent_request_id="private-root", record_on_board=True
    )
    assert result.status_code == 200
    assert db.execute("SELECT count(*) FROM board_topics").fetchone()[0] == 1
    assert (
        db.execute("SELECT count(*) FROM board_posts WHERE actor_kind='worker'").fetchone()[0] == 2
    )


def test_clean_response_and_notice_survive_replay(wired_env, monkeypatch):
    from agency.butler.service import ButlerTurn

    client, _, service, _ = wired_env
    body = '  {"price":42}  '
    notice = "Runtime assessment: unavailable. No independent verification or authorization."

    async def respond(*args, **kwargs):
        return ButlerTurn(
            text=body, status="completed", task_id="task-clean", assessment_notice=notice
        )

    monkeypatch.setattr(service, "handle_message_turn", respond)
    for _ in range(2):
        result = _post(client, "Return JSON", "req-clean").json()
        assert result["response"] == body
        assert result["assessment_notice"] == notice


@pytest.mark.usefixtures("enabled_board")
def test_bridge_chat_and_progress_do_not_dispatch(wired_env, monkeypatch):
    client, app, service, _threads = wired_env
    client.portal.call(service.orchestrator.start_dispatcher)

    async def unexpected_wait(*args, **kwargs):
        pytest.fail("Bridge must return after durable submission")

    monkeypatch.setattr(service.orchestrator, "wait_task_result", unexpected_wait)
    for i, message in enumerate(("Hi!", "What is The Agency?", "Any updates?")):
        reply = _post(client, message, f"chat-{i}").json()
        assert reply["task_id"] is None
        assert reply["agent_id"] is None
    assert "no tracked work" in reply["response"].lower()
    work = _post(client, "Hi, research renewable energy", "assigned").json()
    assert work["state"] == "queued"
    assert work["agent_id"] and work["task_id"]
    assert (
        _post(client, "Hi, research renewable energy", "assigned").json()["task_id"]
        == work["task_id"]
    )
    progress = _post(client, "How far are they?", "progress").json()
    assert progress["task_id"] is None
    assert "assigned" in progress["response"]
    db = app.state.butler_gateway_store.connection
    assert db.execute("SELECT count(*) FROM work_bindings").fetchone()[0] == 1
    assert _post(client, "/new Other", "switch").status_code == 200
    assert "no tracked work" in _post(client, "Any updates?", "other").json()["response"].lower()


@pytest.mark.usefixtures("enabled_board")
def test_bridge_real_dispatcher_reports_to_original_thread(wired_env):
    import time

    client, app, service, threads = wired_env
    client.portal.call(service.orchestrator.start_dispatcher)
    response = _post(client, "Reply with exactly: ready", "notice-test").json()
    assert response["state"] == "queued"
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        messages = threads.list_messages("danny", response["thread_id"])
        if len(messages) >= 3:
            break
        time.sleep(0.1)
    assert len(messages) == 3, app.state.butler_gateway_store.get_request("notice-test")
    assert "notice-test" in messages[-1].content
    assert response["agent_id"] in messages[-1].content


@pytest.mark.usefixtures("enabled_board")
def test_private_board_without_forge(tmp_path, monkeypatch):
    _tokens(tmp_path, monkeypatch)
    service, orchestrator, threads = _service(tmp_path)
    app = create_app(ButlerConfig())
    app.state.butler = service
    app.state.orchestrator = orchestrator
    try:
        with TestClient(app) as client:
            assert app.state.forge_gateway is None
            assert (
                "no tracked work"
                in _post(client, "Any updates?", "empty").json()["response"].lower()
            )
            work = _post(client, "Research green energy", "work").json()
            assert work["task_id"]
            assert "work" in _post(client, "Any updates?", "read").json()["response"]
            assert (tmp_path / "butler_gateway.db").exists()
    finally:
        threads.close()


@pytest.mark.parametrize(
    "message",
    [
        "Please create a new research specialist from the Agent Factory using profile copy-profile@1.2.3 to count characters",
        "Please create a new work specialist to give a two-step project plan for packing a desk. Keep it brief.",
        "Can you request a new coding agent to review this code?",
    ],
)
def test_owner_staffing_forwards_raw_message_once_on_replay(wired_env, monkeypatch, message):
    from types import SimpleNamespace

    from agency.kernel.tasks import TaskStatus

    client, _app, service, _threads = wired_env
    calls = []
    agent = service.router.list_agents()[0]

    async def submit(message, *, actor):
        calls.append((message, actor))
        return SimpleNamespace(
            task_id="child-job",
            created_by=agent.id,
            status=TaskStatus.COMPLETED,
            output={"summary": "Done"},
        )

    async def get_task(task_id):
        return SimpleNamespace(created_by=agent.id)

    monkeypatch.setattr(service.orchestrator, "submit_staffing_request", submit)
    monkeypatch.setattr(service.orchestrator, "get_task", get_task)
    for _ in range(2):
        response = _post(client, message, "specialist-approved").json()
        assert response["state"] == "completed"
        assert response["task_id"] == "child-job"
        assert response["agent_id"] == agent.id
    assert calls == [(message, "danny")]
