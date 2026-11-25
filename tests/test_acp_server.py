"""Tests for the ACP server core: methods, framing, capabilities and bounds."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import pytest

from agency.acp import (
    PROTOCOL_VERSION,
    AcpConfig,
    AcpError,
    AcpServer,
    PromptOutcome,
    process_stream,
)
from agency.kernel.tasks import TaskManager, TaskStatus


def request(method: str, params: dict[str, Any] | None = None, rpc_id: Any = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": rpc_id}
    if params is not None:
        message["params"] = params
    return message


async def new_session(server: AcpServer) -> str:
    response = await server.handle(request("session/new", {"cwd": "."}))
    assert response is not None
    return str(response["result"]["sessionId"])


def prompt_params(session_id: str, text: str = "hello") -> dict[str, Any]:
    return {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]}


async def test_initialize_advertises_protocol_capabilities_and_server_info() -> None:
    response = await AcpServer().handle(request("initialize", {"protocolVersion": 1}))
    assert response is not None
    result = response["result"]
    assert response["jsonrpc"] == "2.0"
    assert response["id"] == 1
    assert result["protocolVersion"] == PROTOCOL_VERSION
    assert result["serverInfo"]["name"] == "agency"
    assert result["capabilities"]["session"] == {
        "new": True,
        "prompt": True,
        "cancel": True,
    }
    assert result["capabilities"]["prompt"]["text"] is True
    assert result["capabilities"]["updates"]["session/update"] is True


async def test_session_new_returns_distinct_session_ids() -> None:
    server = AcpServer()
    first = await new_session(server)
    second = await new_session(server)
    assert first != second
    assert len(first) > 0 and len(second) > 0


async def test_session_new_rejects_non_string_cwd() -> None:
    with pytest.raises(AcpError) as caught:
        await AcpServer().handle(request("session/new", {"cwd": 42}))
    assert caught.value.code == -32602


async def test_prompt_emits_update_before_result_and_passes_text_to_handler() -> None:
    seen: list[tuple[str, str]] = []

    async def handler(session_id: str, text: str, cancel: asyncio.Event) -> PromptOutcome:
        seen.append((session_id, text))
        return PromptOutcome(text="ack", caveats=["test"], meta={"tag": "x"})

    server = AcpServer(prompt_handler=handler)
    session_id = await new_session(server)
    emitted: list[dict[str, Any]] = []
    response = await server.handle(
        request("session/prompt", prompt_params(session_id, "do work")),
        notify=emitted.append,
    )
    assert response is not None
    assert seen == [(session_id, "do work")]
    assert len(emitted) == 1
    update = emitted[0]
    assert update["method"] == "session/update"
    assert update["params"]["sessionId"] == session_id
    assert update["params"]["update"]["content"]["text"] == "ack"
    assert response["result"]["stopReason"] == "end_turn"
    assert response["result"]["meta"] == {"caveats": ["test"], "tag": "x"}


async def test_default_handler_queues_kernel_task_without_executing_it() -> None:
    tasks = TaskManager()
    server = AcpServer(tasks=tasks)
    session_id = await new_session(server)
    response = await server.handle(request("session/prompt", prompt_params(session_id)))
    assert response is not None
    meta = response["result"]["meta"]
    assert "queued_not_executed" in meta["caveats"]
    assert "peer_execution_disabled" in meta["caveats"]
    queued = await tasks.get_task(meta["taskId"])
    assert queued is not None
    assert queued.created_by == "acp"
    assert queued.input["prompt"] == "hello"
    assert queued.input["sessionId"] == session_id
    assert queued.status is TaskStatus.PENDING


async def test_prompt_rejects_unknown_session() -> None:
    with pytest.raises(AcpError) as caught:
        await AcpServer().handle(request("session/prompt", prompt_params("missing")))
    assert caught.value.code == -32602


async def test_prompt_rejects_empty_prompt() -> None:
    server = AcpServer()
    session_id = await new_session(server)
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/prompt", {"sessionId": session_id, "prompt": []}))
    assert caught.value.code == -32602


async def test_prompt_respects_text_bound() -> None:
    server = AcpServer(AcpConfig(max_prompt_chars=4))
    session_id = await new_session(server)
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/prompt", prompt_params(session_id, "too long")))
    assert caught.value.code == -32602


async def test_session_limit_fails_closed() -> None:
    server = AcpServer(AcpConfig(max_sessions=1))
    await new_session(server)
    with pytest.raises(AcpError) as caught:
        await server.handle(request("session/new", {"cwd": "."}))
    assert caught.value.code == -32000


async def test_unknown_method_is_minus_32601() -> None:
    with pytest.raises(AcpError) as caught:
        await AcpServer().handle(request("session/does-not-exist"))
    assert caught.value.code == -32601
    assert "session/does-not-exist" in caught.value.message


@pytest.mark.parametrize(
    "payload",
    [
        "not an object",
        {"jsonrpc": "1.0", "method": "initialize", "id": 1},
        {"jsonrpc": "2.0", "id": 1},
    ],
)
async def test_invalid_request_is_minus_32600(payload: Any) -> None:
    with pytest.raises(AcpError) as caught:
        await AcpServer().handle(payload)
    assert caught.value.code == -32600


async def test_non_object_params_are_invalid_request() -> None:
    with pytest.raises(AcpError) as caught:
        await AcpServer().handle({"jsonrpc": "2.0", "method": "initialize", "params": [1]})
    assert caught.value.code == -32600


async def test_notification_has_no_response_but_applies_cancel() -> None:
    async def handler(session_id: str, text: str, cancel: asyncio.Event) -> PromptOutcome:
        return PromptOutcome(text="ran")

    server = AcpServer(prompt_handler=handler)
    session_id = await new_session(server)
    cancelled = await server.handle(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}}
    )
    assert cancelled is None
    response = await server.handle(request("session/prompt", prompt_params(session_id)))
    assert response is not None
    assert response["result"]["stopReason"] == "cancelled"


async def test_cancel_before_prompt_does_not_call_handler() -> None:
    async def forbidden(session_id: str, text: str, cancel: asyncio.Event) -> PromptOutcome:
        raise AssertionError("handler must not run after cancel")

    server = AcpServer(prompt_handler=forbidden)
    session_id = await new_session(server)
    await server.handle(request("session/cancel", {"sessionId": session_id}))
    emitted: list[dict[str, Any]] = []
    response = await server.handle(
        request("session/prompt", prompt_params(session_id)), notify=emitted.append
    )
    assert response is not None
    assert response["result"]["stopReason"] == "cancelled"
    assert emitted[0]["params"]["update"]["content"]["text"] == "[cancelled]"


async def test_cooperative_cancel_interrupts_running_prompt() -> None:
    started = asyncio.Event()
    observed: list[asyncio.Event] = []

    async def slow(session_id: str, text: str, cancel: asyncio.Event) -> PromptOutcome:
        observed.append(cancel)
        started.set()
        await cancel.wait()
        return PromptOutcome(caveats=["cancelled"])

    server = AcpServer(prompt_handler=slow)
    session_id = await new_session(server)
    pending = asyncio.create_task(
        server.handle(request("session/prompt", prompt_params(session_id)))
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    await server.handle(request("session/cancel", {"sessionId": session_id}))
    response = await asyncio.wait_for(pending, timeout=1)
    assert response is not None
    assert response["result"]["stopReason"] == "cancelled"
    assert observed[0].is_set()


def test_process_stream_frames_parse_error_unknown_method_and_result() -> None:
    lines = [
        "not-json\n",
        json.dumps(request("initialize")) + "\n",
        json.dumps(request("no/such/method", rpc_id=9)) + "\n",
    ]
    stdin = io.StringIO("".join(lines))
    stdout = io.StringIO()
    assert process_stream(stdin, stdout) == 0
    frames = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert frames[0]["error"]["code"] == -32700
    assert frames[1]["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert frames[2]["id"] == 9
    assert frames[2]["error"]["code"] == -32601
