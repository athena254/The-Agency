"""ACP is bound to the existing Agency agent runtime, not a parallel one.

These tests are the acceptance path for the ACP runtime binding: a session
resolves to a registered agent, prompts are admitted through that runtime's
``TaskManager``, every emitted ``session/update`` frame is wire-valid, and the
``agency acp`` console entry point is wired into the real Typer app.
"""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import pytest
from typer.testing import CliRunner

import agency.acp.cli as acp_cli
from agency.acp import AcpError, AcpRuntime, AcpServer, SessionUpdateNotification, process_stream
from agency.cli.main import app
from agency.kernel.registry import AgentRegistry
from agency.kernel.tasks import TaskManager, TaskStatus


def request(method: str, params: dict[str, Any] | None = None, rpc_id: Any = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": rpc_id}
    if params is not None:
        message["params"] = params
    return message


def prompt_params(session_id: str, text: str = "hello") -> dict[str, Any]:
    return {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]}


def bound() -> tuple[AcpServer, AgentRegistry, TaskManager, str]:
    agents = AgentRegistry()
    agent = agents.register(name="acp-agent", domain="general", capabilities=["inspect"])
    tasks = TaskManager()
    runtime = AcpRuntime(tasks=tasks, agents=agents, default_agent_id=agent.id)
    return AcpServer(runtime=runtime), agents, tasks, agent.id


async def test_session_new_binds_to_registered_agent() -> None:
    server, _agents, _tasks, agent_id = bound()
    response = await server.handle(request("session/new", {"cwd": "."}))
    assert response is not None
    assert response["result"]["agentId"] == agent_id


async def test_prompt_admits_task_into_the_bound_runtime() -> None:
    server, _agents, tasks, agent_id = bound()
    created = await server.handle(request("session/new", {"cwd": "."}))
    assert created is not None
    session_id = created["result"]["sessionId"]

    emitted: list[dict[str, Any]] = []
    response = await server.handle(
        request("session/prompt", prompt_params(session_id, "do work")), notify=emitted.append
    )
    assert response is not None
    meta = response["result"]["meta"]
    assert "queued_not_executed" in meta["caveats"]

    queued = await tasks.get_task(meta["taskId"])
    assert queued is not None
    assert queued.created_by == agent_id
    assert queued.input["agentId"] == agent_id
    assert queued.input["sessionId"] == session_id
    assert queued.input["prompt"] == "do work"
    assert queued.status is TaskStatus.PENDING


async def test_server_uses_the_injected_runtime_not_a_parallel_queue() -> None:
    server, _agents, tasks, _agent_id = bound()
    assert server.tasks is tasks


async def test_session_new_refuses_unknown_agent() -> None:
    server, _agents, _tasks, _agent_id = bound()
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/new", {"agentId": "does-not-exist"}))
    assert caught.value.code == -32602


async def test_session_new_refuses_revoked_agent() -> None:
    server, agents, _tasks, agent_id = bound()
    agents.revoke(agent_id)
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/new", {"agentId": agent_id}))
    assert caught.value.code == -32602


async def test_session_new_fails_closed_when_no_agent_is_bound() -> None:
    agents = AgentRegistry()
    runtime = AcpRuntime(tasks=TaskManager(), agents=agents)
    server = AcpServer(runtime=runtime)
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/new", {"cwd": "."}))
    assert caught.value.code == -32602


async def test_emitted_session_update_is_wire_well_formed() -> None:
    server, _agents, _tasks, _agent_id = bound()
    created = await server.handle(request("session/new", {"cwd": "."}))
    assert created is not None
    session_id = created["result"]["sessionId"]

    emitted: list[dict[str, Any]] = []
    await server.handle(request("session/prompt", prompt_params(session_id)), notify=emitted.append)
    assert len(emitted) == 1

    frame = SessionUpdateNotification.model_validate(emitted[0])
    assert frame.jsonrpc == "2.0"
    assert frame.method == "session/update"
    assert frame.params.sessionId == session_id
    assert frame.params.update.sessionUpdate == "agent_message_chunk"
    assert frame.params.update.content.type == "text"
    assert frame.params.update.content.text
    assert frame.model_dump() == emitted[0]


def test_process_stream_emits_update_before_the_prompt_result() -> None:
    server = AcpServer()
    created = asyncio.run(server.handle(request("session/new", {"cwd": "."})))
    assert created is not None
    session_id = created["result"]["sessionId"]

    init = request("initialize", {"protocolVersion": 1}, rpc_id=1)
    prompt = request("session/prompt", prompt_params(session_id, "x"), rpc_id=2)
    stdin = io.StringIO("".join(json.dumps(frame) + "\n" for frame in (init, prompt)))
    stdout = io.StringIO()
    assert process_stream(stdin, stdout, server=server) == 0
    frames = [json.loads(line) for line in stdout.getvalue().splitlines()]

    update_index = next(i for i, f in enumerate(frames) if f.get("method") == "session/update")
    result_index = next(i for i, f in enumerate(frames) if f.get("id") == 2 and "result" in f)
    assert update_index < result_index
    SessionUpdateNotification.model_validate(frames[update_index])


def test_acp_cli_command_is_registered() -> None:
    result = CliRunner().invoke(app, ["acp", "--help"])
    assert result.exit_code == 0
    assert "ACP" in result.output


def test_acp_cli_command_delegates_to_serve_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(acp_cli, "serve_stdio", lambda: calls.append(1) or 0)
    result = CliRunner().invoke(app, ["acp"])
    assert result.exit_code == 0
    assert calls == [1]
