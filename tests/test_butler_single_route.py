"""Regression: one routing decision per HTTP turn, reported agent == executor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.orchestrator import AgencyOrchestrator

_TOKEN = "sk-single-route-test-token-0123456789abcdef"
_CALLS: list[str] = []


async def _alternating_route(self: ButlerService, message: str, context: dict) -> object:  # type: ignore[no-untyped-def]
    """A nondeterministic classifier: call #1 and #2 disagree on purpose."""
    from agency.kernel.identity import Agent

    _CALLS.append(message)
    agents = self._router.list_agents()
    chosen = agents[0] if len(_CALLS) == 1 else agents[-1]
    # The second choice must differ, or the test could not detect a second call.
    if len(agents) > 1 and chosen.id == agents[0].id and len(_CALLS) > 1:
        chosen = agents[-1]
    return Agent(
        id=chosen.id,
        name=chosen.name,
        domain=chosen.domain,
        trust_level=chosen.trust_level,
        capabilities=list(chosen.capabilities),
    )


@pytest.mark.asyncio
async def test_http_message_routes_once_and_reports_the_executed_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps([{"token": _TOKEN, "caller_id": "owner", "role": "owner"}]),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    _CALLS.clear()
    monkeypatch.setattr(ButlerService, "route", _alternating_route)

    app = create_app()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    await orchestrator.start()
    # Butler submits only; the worker executes (§1B row 2).
    await orchestrator.start_dispatcher()
    app.state.orchestrator = orchestrator
    service = ButlerService(config=ButlerConfig(), orchestrator=orchestrator, llm=None)
    app.state.butler = service
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/v1/message",
                json={"message": "scan the firewall for vulnerabilities"},
                headers={"Authorization": f"Bearer {_TOKEN}"},
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(_CALLS) == 1, f"route called {len(_CALLS)} times"
        expected = service._router.list_agents()[0]
        assert body["agent_id"] == expected.id
        assert body["agent_name"] == expected.name
        assert body["domain"] == expected.domain
        # Structured receipt fields survive the HTTP adapter unchanged.
        assert body["state"] == "completed"
        assert body["receipt_state"] == "completed"
        assert body["task_id"] is not None
        assert body["thread_id"] is None
        assert body["request_id"] is None  # no gateway admission on this route
        tasks = await orchestrator.list_tasks()
        assert tasks and getattr(tasks[-1], "created_by", None) == expected.id
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_string_api_still_returns_a_plain_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing adapters that consume handle_message text keep working."""
    service = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )
    await service.start()
    # Butler submits only; the worker executes (§1B row 2).
    await service.orchestrator.start_dispatcher()
    try:
        reply = await service.handle_message("hello there", "owner", {})
        assert isinstance(reply, str) and reply
        turn = await service.handle_message_turn("hello there", "owner", {})
        assert isinstance(turn.text, str)
        assert turn.status in {"completed", "failed", "timeout"}
        assert turn.agent is not None
    finally:
        await service.stop()
