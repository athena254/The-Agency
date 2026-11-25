"""A2A envelope codec tests: typed messages, canonical bytes, strict validation.

Hermetic: no socket, no token, no execution. A passing decode means only that the
bytes are canonical and internally consistent, never that a task was authorized.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from agency.a2a import (
    KINDS,
    PROTO,
    A2AError,
    A2AMessage,
    canonical_json,
    decode,
    digest_of,
    encode,
    make_message,
)
from agency.kernel.tasks import TaskStatus


def request_message(**overrides: object) -> A2AMessage:
    fields: dict[str, object] = {
        "id": "msg-0001",
        "kind": "task-request",
        "sender": "agent-planner",
        "recipient": "agent-coder",
        "payload": {
            "task_id": "task-0001",
            "title": "review the diff",
            "input": {"prompt": "hello", "n": 1},
        },
    }
    fields.update(overrides)
    return make_message(**fields)  # type: ignore[arg-type]


def wire_object(wire: bytes) -> dict[str, object]:
    return json.loads(wire.decode("utf-8"))


def test_make_message_roundtrip_and_exact_digest_bytes() -> None:
    message = request_message()
    assert message.proto == PROTO
    assert (message.id, message.kind, message.sender, message.recipient) == (
        "msg-0001",
        "task-request",
        "agent-planner",
        "agent-coder",
    )
    body = message.body()
    assert digest_of(body) == hashlib.sha256(canonical_json(body)).hexdigest()
    assert message.digest == digest_of(body)
    wire = encode(message)
    assert wire.startswith(b"{") and wire.endswith(b"}")
    assert b", " not in wire and b": " not in wire
    assert decode(wire) == message
    assert encode(decode(wire)) == wire


def test_canonical_encoding_is_byte_stable_across_mapping_order() -> None:
    first = make_message(
        id="msg-1",
        kind="task-request",
        sender="a",
        recipient="b",
        payload={"task_id": "t", "title": "x", "input": {"a": 1, "b": 2}},
    )
    second = make_message(
        id="msg-1",
        kind="task-request",
        sender="a",
        recipient="b",
        payload={"input": {"b": 2, "a": 1}, "title": "x", "task_id": "t"},
    )
    assert first == second
    wire = encode(first)
    assert canonical_json(wire_object(wire)) == wire


@pytest.mark.parametrize("kind", ["bogus", "TASK-REQUEST", "", "proposal"])
def test_unknown_kind_rejected_at_construction(kind: str) -> None:
    with pytest.raises(A2AError):
        request_message(kind=kind)


def test_unknown_kind_rejected_on_decode() -> None:
    original = wire_object(encode(request_message()))
    changed = {**original, "kind": "not-an-a2a-kind"}
    with pytest.raises(A2AError):
        decode(canonical_json(changed))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "msg-9999"),
        ("kind", "error"),
        ("sender", "agent-attacker"),
        ("recipient", "agent-attacker"),
        (
            "payload",
            {
                "task_id": "task-0001",
                "title": "review the diff",
                "input": {"prompt": "tampered", "n": 1},
            },
        ),
        ("digest", "0" * 64),
    ],
)
def test_tampered_field_rejected(field: str, value: object) -> None:
    original = wire_object(encode(request_message()))
    changed = {**original, field: value}
    with pytest.raises(A2AError):
        decode(canonical_json(changed))


def test_extra_envelope_field_rejected() -> None:
    original = wire_object(encode(request_message()))
    changed = {**original, "authority": "granted"}
    with pytest.raises(A2AError):
        decode(canonical_json(changed))


def test_extra_payload_field_rejected_at_construction_and_decode() -> None:
    with pytest.raises(A2AError):
        request_message(payload={"task_id": "t", "title": "x", "input": {}, "grant": "full"})
    original = wire_object(encode(request_message()))
    changed = dict(original)
    changed["payload"] = {**dict(original["payload"]), "grant": "full"}  # type: ignore[arg-type]
    with pytest.raises(A2AError):
        decode(canonical_json(changed))


@pytest.mark.parametrize(
    "wire",
    [
        b'{"digest":"' + b"0" * 64 + b'", "id":"x"}',
        b'{"b":1,"a":2}',
        b'{"a":1,"a":1}',
        b'{"a":1.0}',
        b'{"a":"e\xcc\x81"}',
    ],
)
def test_noncanonical_wire_rejected(wire: bytes) -> None:
    with pytest.raises(A2AError):
        decode(wire)


def test_trailing_whitespace_rejected() -> None:
    with pytest.raises(A2AError):
        decode(encode(request_message()) + b" ")


def test_payload_schema_is_enforced() -> None:
    with pytest.raises(A2AError):
        request_message(kind="task-request", payload={"task_id": "t", "title": "x", "input": []})
    with pytest.raises(A2AError):
        request_message(kind="task-request", payload={"task_id": "", "title": "x", "input": {}})
    with pytest.raises(A2AError):
        request_message(kind="task-status", payload={"task_id": "t", "status": "almost-done"})


@pytest.mark.parametrize("status", [member.value for member in TaskStatus])
def test_task_status_payload_uses_kernel_lifecycle_values(status: str) -> None:
    message = make_message(
        id="msg-status",
        kind="task-status",
        sender="agent-coder",
        recipient="agent-planner",
        payload={"task_id": "task-0001", "status": status},
    )
    assert decode(encode(message)).payload["status"] == status


def test_all_declared_kinds_have_a_closed_payload_schema() -> None:
    payloads = {
        "task-request": {"task_id": "t", "title": "x", "input": {}},
        "task-status": {"task_id": "t", "status": TaskStatus.RUNNING.value},
        "task-result": {"task_id": "t", "output": {"ok": True}},
        "task-cancel": {"task_id": "t", "reason": "superseded"},
        "error": {"task_id": "t", "code": "E1", "message": "refused"},
    }
    assert set(payloads) == set(KINDS)
    for kind, payload in payloads.items():
        message = make_message(
            id=f"msg-{kind}",
            kind=kind,
            sender="a",
            recipient="b",
            payload=payload,
        )
        assert decode(encode(message)) == message


def test_oversized_and_non_bytes_wire_rejected() -> None:
    with pytest.raises(A2AError):
        decode("not bytes")  # type: ignore[arg-type]
    with pytest.raises(A2AError):
        decode(b"x" * 70000)
