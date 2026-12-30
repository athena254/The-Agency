"""T04 Butler client integration: real handlers, fake worker, no model path.

The Butler FastAPI app is exercised in-process through httpx ASGITransport
with its real lifespan, real auth registry and real gateway. The worker is a
scripted fake LLM (provider ``echo``), so no model is called. The TUI client
must never route to the old Brain.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.orchestrator import AgencyOrchestrator
from agency.ui.butler_client import (
    ButlerClient,
    ButlerConflict,
    ButlerDenied,
    ButlerTimeout,
    ButlerUnavailable,
)

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"


def _tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "echo")


def _service(tmp_path: Path) -> tuple[ButlerService, ThreadStore]:
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(), orchestrator=orchestrator, thread_store=threads, llm=None
    )
    return service, threads


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: Any) -> Any:
    """Run ``body(app, client)`` inside the real lifespan; return its value."""
    _tokens(tmp_path, monkeypatch)
    service, threads = _service(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service

    async def run() -> Any:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                client = ButlerClient("http://test", token=OWNER_TOKEN, transport=transport)
                try:
                    return await body(app, client, http)
                finally:
                    await service.stop()

    try:
        return asyncio.run(run())
    finally:
        threads.close()


def _result_events(app: Any, request_id: str) -> int:
    from agency.gateway.contract import EventKind

    store = app.state.butler_gateway_store
    events = store.events_since(request_id)
    return len([e for e in events if e.kind is EventKind.RESULT])


@pytest.mark.parametrize("_iteration", [1])
def test_one_admitted_request_is_attributed_and_executed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _iteration: int
) -> None:
    async def body(app: Any, client: ButlerClient, _http: Any) -> dict[str, Any]:
        await app.state.butler._orchestrator.start_dispatcher()
        reply = await client.send(
            "Research the history of the abacus", request_id="req-tui-1", thread_id=None
        )
        assert reply.request_id == "req-tui-1"
        assert reply.agent_name, "the reply must name the agent that ran it"
        assert reply.text.strip()
        # A retry of the same request never executes twice.
        replay = await client.send("Research the history of the abacus", request_id="req-tui-1")
        assert replay.request_id == "req-tui-1"
        return {"executions": _result_events(app, "req-tui-1"), "reply": reply}

    outcome = _run(tmp_path, monkeypatch, body)
    assert outcome["executions"] == 1


def test_missing_auth_keeps_the_screen_signed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(_app: Any, _client: ButlerClient, http: Any) -> Any:
        anonymous = ButlerClient("http://test", token="", transport=http._transport)
        profile = await anonymous.resolve_profile()
        with pytest.raises(ButlerDenied):
            await anonymous.send("anything", request_id="req-anon-1")
        return profile

    assert _run(tmp_path, monkeypatch, body) is None


def test_forged_profile_never_becomes_a_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.gateway.contract import AuthorizationError

    async def body(app: Any, _client: ButlerClient, http: Any) -> None:
        resp = await http.post(
            "/v1/message",
            json={
                "message": "hello",
                "sender": "mallory",
                "context": {"request_id": "req-forged-1", "sender": "mallory"},
            },
            headers={"Authorization": f"Bearer {OWNER_TOKEN}"},
        )
        assert resp.status_code == 200, resp.text
        gateway = app.state.butler_gateway
        with pytest.raises(AuthorizationError):
            gateway.resolve("local", "mallory", "mallory")

    _run(tmp_path, monkeypatch, body)


def test_changed_body_replay_is_a_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(_app: Any, client: ButlerClient, _http: Any) -> str:
        await client.send("first body", request_id="req-replay-tui")
        try:
            await client.send("changed body", request_id="req-replay-tui")
        except ButlerConflict:
            return "conflict"
        return "replayed"

    assert _run(tmp_path, monkeypatch, body) == "conflict"


def test_unavailable_butler_is_signed_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(_app: Any, _client: ButlerClient, _http: Any) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client = ButlerClient(
            "http://test", token=OWNER_TOKEN, transport=httpx.MockTransport(refuse)
        )
        assert await client.resolve_profile() is None
        with pytest.raises(ButlerUnavailable):
            await client.send("hello", request_id="req-down-1")

    _run(tmp_path, monkeypatch, body)


def test_timeout_is_uncertain_and_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(_app: Any, _client: ButlerClient, _http: Any) -> None:
        calls: list[str] = []

        def slow(request: httpx.Request) -> httpx.Response:
            calls.append(str(request.url))
            raise httpx.ReadTimeout("slow", request=request)

        client = ButlerClient("http://test", token=OWNER_TOKEN, transport=httpx.MockTransport(slow))
        with pytest.raises(ButlerTimeout):
            await client.send("hello", request_id="req-slow-1")
        assert len(calls) == 1  # no blind retry

    _run(tmp_path, monkeypatch, body)


def test_zero_local_llm_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import agency.tui.brain as brain_mod

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the TUI must never call the local model")

    monkeypatch.setattr(brain_mod.Brain, "ask", boom)

    async def body(_app: Any, client: ButlerClient, _http: Any) -> None:
        await client.send("hello", request_id="req-nobrain-1")

    _run(tmp_path, monkeypatch, body)


def test_private_conversation_recall_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(app: Any, client: ButlerClient, _http: Any) -> None:
        await client.send("Hello Butler", request_id="greet")
        question = "What did I just ask you?"
        first = await client.send(question, request_id="recall")
        assert "Hello Butler" in first.text
        assert not first.agent_name and not first.task_id
        await client.send("/new Garden", request_id="garden")
        fresh = await client.send(question, request_id="fresh")
        assert "Hello Butler" not in fresh.text
        assert (await client.send(question, request_id="recall")).text == first.text
        for index, (message, expected) in enumerate(
            [
                ("How do I start a new conversation?", "/new"),
                ("How do I cancel one?", "/cancel"),
                ("Asante!", "Karibu"),
                ("What is 21 times 3?", "63"),
                ("What is 42 minus 8?", "34"),
                ("Goodnight", "Take care"),
            ]
        ):
            reply = await client.send(message, request_id=f"chat-{index}")
            assert expected in reply.text
            assert not reply.task_id

    _run(tmp_path, monkeypatch, body)
