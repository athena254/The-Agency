"""Butler HTTP thread commands + thread receipts (LE-9/LE-7).

Mirrors the Telegram proofs in ``test_butler_thread_transport.py`` over
the authenticated HTTP route: deterministic ``/new``/``/current``/
``/threads``/``/switch`` with zero route/LLM calls, plain follow-ups
persisting into the active (or explicitly reattached) thread, and
foreign-thread access denied with 404 and no append.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.orchestrator import AgencyOrchestrator

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
AGENT_TOKEN = "sk-agent-token-with-at-least-24-char"


class _HttpEnv:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
        self.store = ThreadStore(str(tmp_path / "threads.db"))
        self.orchestrator = AgencyOrchestrator(
            memory_db_path=str(tmp_path / "memory.db"), skill_db_path=":memory:"
        )
        self.service = ButlerService(
            orchestrator=self.orchestrator, thread_store=self.store, llm=None
        )
        self.route_calls: list[str] = []
        orig_route = self.service.route

        async def spy_route(message: str, context: dict[str, Any]) -> Any:
            self.route_calls.append(message)
            return await orig_route(message, context)

        self.service.route = spy_route  # type: ignore[method-assign]
        self.app = create_app()
        self.app.state.butler = self.service

    async def post(
        self,
        message: str,
        *,
        token: str = OWNER_TOKEN,
        context: dict[str, Any] | None = None,
    ) -> Any:
        body: dict[str, Any] = {"message": message}
        if context is not None:
            body["context"] = context
        async with AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://test"
        ) as client:
            return await client.post(
                "/v1/message",
                json=body,
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )

    async def close(self) -> None:
        try:
            await self.service.stop()
        except Exception:  # noqa: S110, BLE001 — teardown best effort
            pass
        self.store.close()


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_HttpEnv]:
    http_env = _HttpEnv(tmp_path, monkeypatch)
    try:
        yield http_env
    finally:
        await http_env.close()


@pytest.mark.asyncio
async def test_http_new_creates_active_thread_with_receipt(env: _HttpEnv) -> None:
    response = await env.post("/new Alpha", context={"request_id": "req-new-1"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["thread_id"]
    assert body["agent_id"] is None
    assert body["agent_name"] is None
    assert body["domain"] is None
    assert body["state"] == "completed"
    assert body["request_id"] == "req-new-1"
    assert "Alpha" in body["response"]
    assert env.route_calls == []
    active = env.store.get_active_thread("danny")
    assert active is not None
    assert active.title == "Alpha"
    assert active.id == body["thread_id"]
    assert body["project_id"] == active.workspace_id


@pytest.mark.asyncio
async def test_http_current_returns_real_thread_zero_route_calls(env: _HttpEnv) -> None:
    created = await env.post("/new Alpha")
    assert created.status_code == 200, created.text
    thread_id = created.json()["thread_id"]
    env.route_calls.clear()

    response = await env.post("/current")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Alpha" in body["response"]
    assert body["thread_id"] == thread_id
    assert env.route_calls == []


@pytest.mark.asyncio
async def test_http_threads_and_switch_threading(env: _HttpEnv) -> None:
    alpha = (await env.post("/new Alpha")).json()
    beta = (await env.post("/new Beta")).json()
    env.route_calls.clear()

    listing_response = await env.post("/threads")
    assert listing_response.status_code == 200, listing_response.text
    listing = listing_response.json()
    assert "Alpha" in listing["response"]
    assert "Beta" in listing["response"]
    assert "*active*" in listing["response"]
    # cmd_threads receipt follows the active thread.
    assert listing["thread_id"] == beta["thread_id"]
    assert listing["agent_id"] is None
    assert env.route_calls == []

    switched_response = await env.post("/switch Alpha")
    assert switched_response.status_code == 200, switched_response.text
    switched = switched_response.json()
    assert "Alpha" in switched["response"]
    assert switched["thread_id"] == alpha["thread_id"]
    active = env.store.get_active_thread("danny")
    assert active is not None and active.id == alpha["thread_id"]
    assert env.route_calls == []

    current = (await env.post("/current")).json()
    assert current["thread_id"] == alpha["thread_id"]


@pytest.mark.asyncio
async def test_http_help_lists_commands_without_routing(env: _HttpEnv) -> None:
    response = await env.post("/help")
    assert response.status_code == 200
    text = response.json()["response"]
    assert "Unknown" not in text
    assert all(cmd in text for cmd in ("/current", "/threads", "/new", "/switch"))
    assert env.route_calls == []


@pytest.mark.asyncio
async def test_http_unknown_command_deterministic_zero_route_calls(env: _HttpEnv) -> None:
    response = await env.post("/bogus")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Unknown command '/bogus'" in body["response"]
    assert body["agent_id"] is None
    assert env.route_calls == []


@pytest.mark.asyncio
async def test_http_failed_command_stays_user_visible_reply(env: _HttpEnv) -> None:
    response = await env.post("/switch NoSuchThread")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "No thread titled 'NoSuchThread'" in body["response"]
    assert body["agent_id"] is None
    assert env.route_calls == []


@pytest.mark.asyncio
async def test_http_unauthenticated_command_denied_before_handler(env: _HttpEnv) -> None:
    response = await env.post("/new Alpha", token="")
    assert response.status_code == 401
    assert env.route_calls == []
    assert env.store.get_active_thread("danny") is None
    assert env.store.list_workspaces("danny") == []


@pytest.mark.asyncio
async def test_http_followup_persists_into_active_thread(env: _HttpEnv) -> None:
    created = await env.post("/new Alpha")
    thread_id = created.json()["thread_id"]

    response = await env.post("hello thread", context={"request_id": "req-plain-1"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["thread_id"] == thread_id
    assert body["request_id"] == "req-plain-1"
    assert body["project_id"]
    contents = [m.content for m in env.store.list_messages("danny", thread_id)]
    assert "hello thread" in contents


@pytest.mark.asyncio
async def test_http_explicit_thread_reattach(env: _HttpEnv) -> None:
    alpha = (await env.post("/new Alpha")).json()
    beta = (await env.post("/new Beta")).json()
    assert (await env.post("/switch Beta")).status_code == 200

    response = await env.post("back to alpha", context={"thread_id": alpha["thread_id"]})
    assert response.status_code == 200, response.text
    assert response.json()["thread_id"] == alpha["thread_id"]
    alpha_contents = [m.content for m in env.store.list_messages("danny", alpha["thread_id"])]
    beta_contents = [m.content for m in env.store.list_messages("danny", beta["thread_id"])]
    assert "back to alpha" in alpha_contents
    assert "back to alpha" not in beta_contents


@pytest.mark.asyncio
async def test_http_foreign_thread_id_is_404_and_no_append(env: _HttpEnv) -> None:
    created = await env.post("/new Alpha")
    thread_id = created.json()["thread_id"]
    before = [m.content for m in env.store.list_messages("danny", thread_id)]
    calls_before = list(env.route_calls)

    response = await env.post(
        "steal this thread",
        token=AGENT_TOKEN,
        context={"thread_id": thread_id},
    )
    assert response.status_code == 404, response.text
    assert env.route_calls == calls_before
    after = [m.content for m in env.store.list_messages("danny", thread_id)]
    assert after == before
