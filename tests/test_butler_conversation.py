"""Private conversation stays in the verified gateway and survives replay."""

import pytest

from tests.test_butler_gateway_http import _post
from tests.test_butler_gateway_http import enabled_board as enabled_board_fixture
from tests.test_butler_gateway_http import wired_env as wired_env_fixture

enabled_board = enabled_board_fixture
wired_env = wired_env_fixture


@pytest.mark.usefixtures("enabled_board")
def test_conversation_never_routes(wired_env, monkeypatch):
    client, app, service, threads = wired_env

    async def unexpected(*args, **kwargs):
        pytest.fail("Conversation reached the agent path")

    monkeypatch.setattr(service, "handle_message_turn", unexpected)
    for index, (message, expected) in enumerate(
        (
            ("Good afternoon, Butler!", "Hello"),
            ("Hey Remex, how are you today?", "ready to help"),
            ("Thank you so much, Butler.", "welcome"),
            ("Who am I talking to?", "I'm Butler"),
            ("How do you delegate tasks?", "specialist"),
            ("Can you help me?", "on your mind"),
            ("Go ahead", "Which task"),
            ("Hello Butler, what is Forge?", "Blacksmith"),
            ("Hey, any updates please?", "No tracked work"),
            ("What is 12 + 3?", "15"),
            ("Butler only: what is Forge?", "Blacksmith"),
            ("Butler only, research solar power", "can't answer"),
        )
    ):
        key = f"conversation-{index}"
        reply = _post(client, message, key).json()
        assert reply["state"] == "completed"
        assert reply["agent_id"] is reply["task_id"] is None
        assert reply["response"].startswith("Butler · No new assignment\n\n")
        assert expected in reply["response"]
        assert reply["response"] in _post(client, message, key).json()["response"]
        assert len(threads.list_messages("danny", reply["thread_id"])) == (index + 1) * 2
    db = app.state.butler_gateway_store.connection
    assert db.execute("SELECT count(*) FROM work_bindings").fetchone()[0] == 0


@pytest.mark.usefixtures("enabled_board")
def test_mixed_greeting_still_routes(wired_env):
    client, _, service, _ = wired_env
    client.portal.call(service.orchestrator.start_dispatcher)
    reply = _post(client, "Thanks Butler, research solar power", "mixed").json()
    assert reply["agent_id"] and reply["task_id"]
    assert "No new assignment" not in reply["response"]


def test_direct_request_never_falls_through_without_private_bridge(wired_env):
    client, _, service, _ = wired_env
    reply = client.portal.call(
        service.handle_message_turn, "Butler only: research solar", "danny", {}
    )
    assert reply.agent is reply.task_id is None
    assert "No task submitted" in reply.text
