"""Telegram reports only the handoff evidence returned by Butler."""

import httpx
import pytest

from agency.telegram.gateway_client import ButlerGatewayClient


async def _reply(**fields):
    def respond(request):
        assert request.url.path == "/v1/message"
        return httpx.Response(200, json={"request_id": "r1", **fields})

    client = ButlerGatewayClient(token="test", transport=httpx.MockTransport(respond))
    try:
        return await client.submit_message("hello", "telegram:101", {})
    finally:
        await client.close()


@pytest.mark.parametrize("state", ["failed", "blocked", "uncertain", "queued"])
async def test_selected_agent_without_task_is_not_a_handoff(state):
    text, pending = await _reply(
        response="Try /status r1", state=state, task_id=" ", agent_name="Research"
    )
    assert "No confirmed handoff" in text and "Research" not in text
    assert state in text and text.endswith("Ref: r1")
    assert pending is None


@pytest.mark.parametrize("state", ["completed", "running", "cancelled"])
async def test_replay_retains_task_state_without_guessing_the_worker(state):
    text, pending = await _reply(response="original", state=state, task_id="t1")
    assert text.startswith("original")
    assert f"Task {state} · Agent unknown" in text
    assert pending == ("r1" if state == "running" else None)


async def test_local_command_and_chat_are_identified_once():
    for body in ("Thread opened", "Butler · No new assignment\n\nHello"):
        text, pending = await _reply(response=body, state="completed")
        assert text.startswith("Butler · ") and text.count("Butler · ") == 1
        assert body in text
        assert pending is None
