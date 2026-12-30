"""Private conversation stays in the verified gateway and survives replay."""

import pytest

from tests.test_butler_gateway_http import _post
from tests.test_butler_gateway_http import enabled_board as enabled_board_fixture
from tests.test_butler_gateway_http import wired_env as wired_env_fixture

enabled_board = enabled_board_fixture
wired_env = wired_env_fixture


@pytest.mark.usefixtures("enabled_board")
def test_offline_private_intake(monkeypatch, request):
    import httpx

    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "local")
    monkeypatch.setenv("BUTLER_INTAKE_EXAMPLES", '{"progress":["where are we at"]}')
    client, app, service, _ = request.getfixturevalue("wired_env")

    calls = []

    async def forbidden(*args, **kwargs):
        calls.append(True)
        raise httpx.ConnectError("Offline test")

    monkeypatch.setattr(httpx.AsyncClient, "post", forbidden)
    for i, (message, expected) in enumerate(
        (
            ("Hello", "Hello"),
            ("Any updates?", "No tracked work"),
            ("Don't research anything", "keep this"),
            ("Why do you always send me to the research agent?", "specialist"),
            ("Hey Butler, where are we at?", "No tracked work"),
            ("Could you look into solar energy but don't delegate", "keep this"),
            ("Research solar power, but keep this between us", "keep this"),
            ("A little later perhaps", "Should we"),
            ("Much obliged", "welcome"),
        )
    ):
        result = _post(client, message, f"offline-{i}").json()
        assert result["agent_id"] is result["task_id"] is None
        assert expected in result["response"]
    db = app.state.butler_gateway_store.connection
    assert db.execute("SELECT count(*) FROM work_bindings").fetchone()[0] == 0
    assert not calls
    client.portal.call(service.orchestrator.start_dispatcher)
    for i, message in enumerate(
        (
            "Research solar energy",
            "Look into solar energy",
            "Hello, research solar energy",
        )
    ):
        ref = f"assign-{i}"
        result = _post(client, message, ref).json()
        assert result["agent_id"] and result["task_id"]
        assert _post(client, message, ref).json()["task_id"] == result["task_id"]
    assert db.execute("SELECT count(*) FROM work_bindings").fetchone()[0] == 3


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
            ("Hi Butler, what's 12 + 3 please?", "15"),
            ("What is 7 / 0?", "undefined"),
            ("I'm doing well, thanks!", "Glad"),
            ("Can we chat?", "on your mind"),
            ("Why am I always talking to the research agent?", "specialist"),
            ("Who handled that?", "No tracked work"),
            ("Hey Butler, please don't delegate this, research solar", "can't answer"),
            ("Please don't forward this to research", "can't answer"),
            ("What’s the Workboard?", "tracks assignments"),
            ("What’s the Lattice?", "no vote"),
            ("Tell me more", "Which part"),
            ("Wait", "unchanged"),
        )
    ):
        key = f"conversation-{index}"
        reply = _post(client, message, key).json()
        assert reply["state"] == "completed"
        assert reply["agent_id"] is reply["task_id"] is None
        assert reply["response"].startswith("Butler · No new assignment\n\n")
        assert expected in reply["response"]
        assert reply["response"] == _post(client, message, key).json()["response"]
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
    again = _post(client, "Thanks Butler, research solar power", "mixed").json()
    assert again["task_id"] == reply["task_id"]
    assert again["agent_id"] == reply["agent_id"]


@pytest.mark.usefixtures("enabled_board")
def test_completed_handoff_retains_worker_in_original_thread(wired_env):
    import time

    client, app, service, _ = wired_env
    client.portal.call(service.orchestrator.start_dispatcher)
    job = _post(client, "Reply with exactly: ready", "report-task").json()
    store = app.state.butler_gateway_store
    deadline = time.monotonic() + 12
    while store.get_request("report-task").state == "queued" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert store.get_request("report-task").state == "completed"
    progress = _post(client, "Who handled that?", "report-check").json()
    assert progress["task_id"] is None
    assert job["agent_id"] in progress["response"] and "report-task" in progress["response"]
    again = _post(client, "Reply with exactly: ready", "report-task").json()
    assert again["agent_id"] == job["agent_id"]
    assert _post(client, "/new Elsewhere", "new-thread").status_code == 200
    assert "No tracked work" in _post(client, "Who handled that?", "check-other").json()["response"]


def test_direct_request_never_falls_through_without_private_bridge(wired_env):
    client, _, service, _ = wired_env
    reply = client.portal.call(
        service.handle_message_turn, "Butler only: research solar", "danny", {}
    )
    assert reply.agent is reply.task_id is None
    assert "No task submitted" in reply.text


@pytest.mark.usefixtures("enabled_board")
def test_dynamic_intake_after_admission_only(monkeypatch, request):
    import httpx

    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "systemone")
    monkeypatch.setenv("BUTLER_INTAKE_ENDPOINT", "https://api.hal-x.ai/v1/systemone")
    monkeypatch.setenv("BUTLER_INTAKE_MODEL", "thx-01")
    monkeypatch.setenv("BUTLER_INTAKE_KEY_ENV", "HALX_API_KEY")
    monkeypatch.setenv("HALX_API_KEY", "test-only")
    client, app, service, _ = request.getfixturevalue("wired_env")
    calls = []

    async def mock_post(self, url, *, headers, json):
        assert url == "https://api.hal-x.ai/v1/systemone"
        assert headers == {"Authorization": "Bearer test-only"}
        assert json["model"] == "thx-01"
        calls.append(json["state"])
        choice = {
            "Much obliged mate": "thanks",
            "How are my errands coming along": "progress",
            "Could you organize the invoices": "work",
        }.get(json["state"], "chat")
        criteria = json["questions"]["intent"]["criteria"]
        scores = dict.fromkeys(criteria, 0.0)
        scores[choice] = 1.0
        if json["state"] == "It depends":
            scores.update(chat=0.55, work=0.45)
        if json["state"] == "Anyone home now":
            raise httpx.ReadTimeout("timeout")
        if json["state"] == "Something else":
            scores["chat"] = True
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "answers": {"intent": {"type": "choice", "choice": choice, "probabilities": scores}}
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)
    for i, (msg, expected) in enumerate(
        (
            ("Much obliged mate", "welcome"),
            ("How are my errands coming along", "No tracked work"),
            ("It depends", "Should we"),
            ("Anyone home now", "Should we"),
            ("Something else", "Should we"),
            ("Hello", "Hello"),
            ("Butler only: private note", "can't answer"),
        )
    ):
        for _ in range(2):
            reply = _post(client, msg, f"dynamic-{i}").json()
            assert expected in reply["response"]
            assert reply["task_id"] is None
    assert len(calls) == 5
    assert (
        app.state.butler_gateway_store.connection.execute(
            "SELECT count(*) FROM work_bindings"
        ).fetchone()[0]
        == 0
    )
    client.portal.call(service.orchestrator.start_dispatcher)
    assert _post(client, "Could you organize the invoices", "dynamic-work").json()["task_id"]
    assert len(calls) == 6
    assert _post(client, "Research solar energy", "explicit-work").json()["task_id"]
    assert len(calls) == 6
