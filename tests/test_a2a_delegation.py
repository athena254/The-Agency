"""A2A-carried delegation: canonical wire, local dispatch, remote fail-closed."""

from __future__ import annotations

import asyncio

from agency.a2a.delegation import DelegationStatus, delegate_over_a2a
from agency.a2a.envelope import decode, encode


class _Orchestrator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def delegate_task(
        self,
        parent_task_id: str,
        target_agent_id: str,
        *,
        title: str,
        description: str,
        **_kw: object,
    ) -> object:
        self.calls.append((parent_task_id, target_agent_id))
        return object()


def test_a2a_delegation_to_local_agent() -> None:
    orch = _Orchestrator()
    result = asyncio.run(
        delegate_over_a2a(
            orch,  # type: ignore[arg-type]
            "parent",
            "agent-b",
            "Do work",
            {"task": "work"},
            sender="agent-a",
            local_agent_ids=frozenset({"agent-b"}),
        )
    )
    assert result.status is DelegationStatus.DELEGATED
    assert orch.calls == [("parent", "agent-b")]
    assert result.message_id


def test_a2a_delegation_to_remote_agent_fails_closed() -> None:
    orch = _Orchestrator()
    result = asyncio.run(
        delegate_over_a2a(
            orch,  # type: ignore[arg-type]
            "parent",
            "remote-agent",
            "Do work",
            {"task": "work"},
            sender="agent-a",
            local_agent_ids=frozenset(),
        )
    )
    assert result.status is DelegationStatus.REJECTED
    assert result.reason == "remote_transport_not_wired"
    assert orch.calls == []


def test_a2a_delegation_wire_round_trip_is_canonical() -> None:
    from agency.a2a.envelope import make_message

    message = make_message(
        id="m1",
        kind="task-request",
        sender="agent-a",
        recipient="agent-b",
        payload={"task_id": "t1", "title": "work", "input": {}},
    )
    assert decode(encode(message)) == message
