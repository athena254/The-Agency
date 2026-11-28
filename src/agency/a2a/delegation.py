"""A2A-carried delegation over the existing local task lifecycle.

The A2A envelope is transport-only: it carries a canonical, tamper-evident
delegation request, but it is not a grant, ballot or execution authority.
Remote recipients fail closed until real authenticated peer transport and the
owner's peer-authority decisions exist (see docs/ADR-001-peer-authority-defaults.md).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import uuid4

from agency.a2a.envelope import decode, encode, make_message


class DelegationStatus(str, Enum):
    DELEGATED = "DELEGATED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class DelegationOutcome:
    status: DelegationStatus
    message_id: str
    reason: str = ""
    child_task_id: str = ""


async def delegate_over_a2a(
    orchestrator: Any,
    parent_task_id: str,
    target_agent_id: str,
    title: str,
    input_payload: Mapping[str, Any],
    *,
    sender: str,
    local_agent_ids: Collection[str],
) -> DelegationOutcome:
    """Carry one delegation through the A2A wire, then use the local lifecycle."""
    for field, value in (
        ("parent_task_id", parent_task_id),
        ("target_agent_id", target_agent_id),
        ("sender", sender),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a nonblank string")

    message = make_message(
        id=str(uuid4()),
        kind="task-request",
        sender=sender,
        recipient=target_agent_id,
        payload={
            "task_id": parent_task_id,
            "title": title,
            "input": dict(input_payload),
        },
    )
    checked = decode(encode(message))

    if target_agent_id not in local_agent_ids:
        return DelegationOutcome(
            DelegationStatus.REJECTED,
            checked.id,
            reason="remote_transport_not_wired",
        )

    child = await orchestrator.delegate_task(
        parent_task_id,
        target_agent_id,
        title=checked.payload["title"],
        description=str(dict(checked.payload["input"])),
    )
    return DelegationOutcome(
        DelegationStatus.DELEGATED,
        checked.id,
        child_task_id=str(getattr(child, "task_id", "")),
    )


__all__ = ["DelegationOutcome", "DelegationStatus", "delegate_over_a2a"]
