"""Wire-contract and bounded-run tests for phase 3 and phase 4 server work."""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from agency.admission.auth import OwnerAuthenticator
from agency.admission.models import OwnerPrincipal, PilotError
from agency.prototype import collaboration as collaboration_module
from agency.prototype.app import create_app
from agency.prototype.collaboration import (
    AgentEligibility,
    CollaborationEngine,
    ConversationStore,
    RunLimits,
    summary_of,
)
from tests.test_owner_service import concrete as concrete_fixture
from tests.test_owner_service import make_service

concrete = concrete_fixture

_TERMINAL = {"completed", "failed", "blocked", "cancelled", "uncertain"}


class Directory:
    def __init__(self) -> None:
        self._agents = {
            name: AgentEligibility(True)
            for name in ("research", "coding", "third", "fourth", "fifth")
        }

    def describe(self, agent_id: str) -> AgentEligibility:
        return self._agents.get(agent_id, AgentEligibility(False, "agent_not_registered"))

    def revoke(self, agent_id: str) -> None:
        self._agents[agent_id] = AgentEligibility(False, "agent_revoked")

    def restrict_tools(self, agent_id: str, tools: frozenset[str]) -> None:
        self._agents[agent_id] = AgentEligibility(True, allowed_tools=tools)


@dataclass
class Harness:
    client: AsyncClient
    app: Any
    concrete: dict[str, Any]
    state: dict[str, Any] = field(default_factory=dict)
    directory: Directory = field(default_factory=Directory)


@pytest.fixture
async def harness(concrete, monkeypatch):
    c = concrete
    service = make_service(c)
    auth = OwnerAuthenticator(
        owner_id="owner",
        subject_id="subject",
        bearer_secret=SecretStr("SYNTHETIC_OWNER_TOKEN_32_CHARACTERS"),
    )
    app = create_app(c["butler"], pilot=service, authenticator=auth)
    client_type = c["client"]
    state: dict[str, Any] = {"script": [], "prompts": [], "gate": None, "hooks": []}

    async def handle(request):
        payload = json.loads(request.content)
        index = len(state["prompts"])
        state["prompts"].append(payload["messages"][0]["content"])
        for hook in state["hooks"]:
            if callable(hook):
                hook(index, state)
        if state["gate"] is not None:
            await state["gate"].wait()
        content = state["script"].pop(0) if state["script"] else final("done")
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw),
    )
    directory = Directory()
    app.state.collaboration_directory = directory
    async with (
        app.router.lifespan_context(app),
        client_type(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client,
    ):
        client.headers.update(
            {
                "Authorization": "Bearer SYNTHETIC_OWNER_TOKEN_32_CHARACTERS",
                "X-Prototype-CSRF": app.state.csrf_token,
                "Origin": "http://127.0.0.1",
            }
        )
        yield Harness(client, app, c, state, directory)


def final(text: str) -> str:
    return json.dumps({"final": text}, ensure_ascii=False)


def handoff(target: str, summary: str = "notes") -> str:
    return final(
        json.dumps(
            {"propose_handoff": {"target_agent_id": target, "summary": summary}},
            ensure_ascii=False,
        )
    )


async def new_thread(
    client: AsyncClient,
    request_id: str,
    title: str,
    *,
    kind: str | None = None,
    participants: list[str] | None = None,
) -> str:
    body: dict[str, Any] = {"request_id": request_id, "title": title}
    if kind is not None:
        body["kind"] = kind
    if participants is not None:
        body["participant_agent_ids"] = participants
    response = await client.post("/api/pilot/threads", json=body)
    assert response.status_code in (200, 201), response.text
    return response.json()["thread"]["id"]


async def terminal_run(
    client: AsyncClient, thread_id: str, run_id: str, *, timeout: float = 30.0
) -> dict[str, Any]:
    last_body: dict[str, Any] | None = None
    try:
        async with asyncio.timeout(timeout):
            while True:
                response = await client.get(f"/api/pilot/threads/{thread_id}/runs/{run_id}")
                assert response.status_code == 200, response.text
                last_body = response.json()
                if last_body["run"]["state"] in _TERMINAL:
                    return last_body
                await asyncio.sleep(0.005)
    except TimeoutError:
        raise AssertionError(
            f"run {run_id} did not settle within {timeout}s; last body: {last_body}"
        ) from None


async def wait_task(client: AsyncClient, task_id: str, *, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while True:
            response = await client.get(f"/api/pilot/tasks/{task_id}")
            assert response.status_code == 200, response.text
            if response.json()["state"] not in {"ADMITTED", "RUNNING"}:
                return
            await asyncio.sleep(0.005)


async def read_messages(client: AsyncClient, thread_id: str) -> list[dict[str, Any]]:
    response = await client.get(f"/api/pilot/threads/{thread_id}/messages")
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def ticket(scope: str, owner: str, thread: str, anchor: str) -> str:
    raw = json.dumps(
        {"v": 1, "scope": scope, "owner": owner, "thread": thread, "anchor": anchor},
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def seed_messages(db_path: str, thread_id: str, count: int) -> list[str]:
    """Write canonical thread rows in order; rowid order is the server order."""
    ids = [f"{thread_id[:8]}-m{index:03d}" for index in range(count)]
    conn = sqlite3.connect(db_path)
    try:
        conn.executemany(
            "INSERT INTO thread_messages(id,thread_id,role,content,created_at) VALUES (?,?,?,?,?)",
            [
                (mid, thread_id, "user", f"message {mid}", "2026-01-01T00:00:00+00:00")
                for mid in ids
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return ids


async def test_tail_window_starts_at_newest_and_pages_backward(harness: Harness) -> None:
    client = harness.client
    thread_id = await new_thread(client, "tail", "Tail")
    empty = await client.get(f"/api/pilot/threads/{thread_id}/messages", params={"tail": "1"})
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"messages": [], "older_cursor": None}
    ids = seed_messages(harness.concrete["store"]._db_path, thread_id, 120)

    response = await client.get(f"/api/pilot/threads/{thread_id}/messages", params={"tail": "1"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["id"] for row in body["messages"]] == ids[70:120]
    assert body["older_cursor"] == ticket("messages", "owner", thread_id, ids[70])
    assert "next_cursor" not in body

    windows = [[row["id"] for row in body["messages"]]]
    cursor = body["older_cursor"]
    while cursor is not None:
        page = await client.get(
            f"/api/pilot/threads/{thread_id}/messages",
            params={"tail": "1", "older_cursor": cursor},
        )
        assert page.status_code == 200, page.text
        page_body = page.json()
        windows.append([row["id"] for row in page_body["messages"]])
        cursor = page_body["older_cursor"]
    windows.reverse()
    assert windows == [ids[0:20], ids[20:70], ids[70:120]]
    assert [mid for window in windows for mid in window] == ids


async def test_legacy_message_pages_are_unchanged(harness: Harness) -> None:
    client = harness.client
    thread_id = await new_thread(client, "legacy-paging", "Legacy")
    empty = await client.get(f"/api/pilot/threads/{thread_id}/messages")
    assert empty.json() == {"messages": []}
    ids = seed_messages(harness.concrete["store"]._db_path, thread_id, 120)

    first = await client.get(f"/api/pilot/threads/{thread_id}/messages")
    assert first.status_code == 200, first.text
    body = first.json()
    assert list(body) == ["messages", "next_cursor"]
    assert [row["id"] for row in body["messages"]] == ids[0:50]
    assert body["next_cursor"] == ticket("messages", "owner", thread_id, ids[49])

    second = await client.get(
        f"/api/pilot/threads/{thread_id}/messages", params={"cursor": body["next_cursor"]}
    )
    assert second.status_code == 200, second.text
    assert [row["id"] for row in second.json()["messages"]] == ids[50:100]

    # tail=0 is still the legacy contract, byte for byte.
    zero = await client.get(f"/api/pilot/threads/{thread_id}/messages", params={"tail": "0"})
    assert zero.json() == body


async def test_tail_cursor_is_scoped_and_parameters_are_strict(harness: Harness) -> None:
    client = harness.client
    thread_id = await new_thread(client, "scope-a", "A")
    other_id = await new_thread(client, "scope-b", "B")
    ids = seed_messages(harness.concrete["store"]._db_path, thread_id, 60)
    other_ids = seed_messages(harness.concrete["store"]._db_path, other_id, 5)
    page = await client.get(f"/api/pilot/threads/{thread_id}/messages", params={"tail": "1"})
    cursor = page.json()["older_cursor"]
    assert cursor is not None

    for params in (
        {"tail": "1", "older_cursor": ticket("messages", "owner", other_id, other_ids[0])},
        {"tail": "1", "older_cursor": ticket("messages", "other", thread_id, ids[10])},
        {"tail": "1", "older_cursor": ticket("messages", "owner", thread_id, "missing")},
        {"tail": "1", "older_cursor": "garbage"},
        {"older_cursor": cursor},
        {"tail": "2"},
        {"tail": "1", "cursor": ticket("messages", "owner", thread_id, ids[0])},
    ):
        response = await client.get(f"/api/pilot/threads/{thread_id}/messages", params=params)
        assert response.status_code == 422, (params, response.text)

    duplicated = await client.get(
        f"/api/pilot/threads/{thread_id}/messages",
        params=[("tail", "1"), ("tail", "1")],
    )
    assert duplicated.status_code == 422, duplicated.text


async def test_blocked_pilot_does_not_advertise_task_submission(
    harness: Harness, monkeypatch
) -> None:
    monkeypatch.setattr(harness.app.state.pilot, "_blocked", True)
    body = (await harness.client.get("/api/pilot/capabilities")).json()
    assert body["uncertainty_blocked"]
    for name in ("butler", "tasks"):
        entry = body["subsystems"][name]
        assert entry["available"] is False
        assert entry["reason"] == "uncertainty_blocked"
        assert "recovery" in entry["fix"]
    assert body["subsystems"]["audit"]["available"]


async def test_capabilities_additive_and_subsystem_map(harness: Harness) -> None:
    response = await harness.client.get("/api/pilot/capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["enabled"] is True and body["mode"] == "single_owner_pilot"
    assert body["direct_chat"] is True
    assert body["group_chat"] is True
    assert body["collaboration_runs"] is True
    subsystems = body["subsystems"]
    assert "collaboration" in subsystems and "approvals" in subsystems
    # Convention: every entry carries message + fix; fix is None exactly when
    # the subsystem is available, and plain-English text otherwise.
    for value in subsystems.values():
        assert set(value) == {"available", "reason", "message", "fix"}
        assert isinstance(value["available"], bool)
        assert isinstance(value["reason"], str)
        assert isinstance(value["message"], str) and value["message"]
        assert "_" not in value["message"] and value["reason"] not in value["message"]
        if value["fix"] is not None:
            assert isinstance(value["fix"], str) and value["fix"]
            assert "_" not in value["fix"] and value["reason"] not in value["fix"]
        assert (value["fix"] is None) is value["available"]
    assert subsystems["approvals"]["available"] is False
    assert "approval" in subsystems["approvals"]["message"].lower()
    assert subsystems["approvals"]["fix"]
    assert "channel" in subsystems["channels"]["message"].lower()
    assert subsystems["channels"]["available"] is False
    assert subsystems["channels"]["fix"]
    assert "approvals_v2" not in subsystems


async def test_thread_kind_validation_and_backward_compatibility(harness: Harness) -> None:
    client = harness.client
    legacy = await new_thread(client, "legacy", "Legacy")
    legacy_view = (await client.get("/api/pilot/threads")).json()["threads"][0]
    assert legacy == legacy_view["id"]
    assert legacy_view["kind"] == "butler"
    assert legacy_view["participant_agent_ids"] == []
    assert legacy_view["latest_activity_at"] == legacy_view["updated_at"]
    direct = await new_thread(client, "direct", "Direct", kind="direct", participants=["research"])
    group = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    kinds = {
        row["id"]: row["kind"] for row in (await client.get("/api/pilot/threads")).json()["threads"]
    }
    assert kinds == {legacy: "butler", direct: "direct", group: "group"}
    for body in (
        {
            "request_id": "bad1",
            "title": "x",
            "kind": "group",
            "participant_agent_ids": ["research"],
        },
        {
            "request_id": "bad2",
            "title": "x",
            "kind": "group",
            "participant_agent_ids": ["research"] * 2,
        },
        {
            "request_id": "bad3",
            "title": "x",
            "kind": "group",
            "participant_agent_ids": ["a", "b", "c", "d", "e"],
        },
        {"request_id": "bad4", "title": "x", "participant_agent_ids": ["research"]},
    ):
        response = await client.post("/api/pilot/threads", json=body)
        assert response.status_code == 422, (body, response.text)


async def test_task_targets_reply_and_message_metadata(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [final("first"), final("second"), final("third")]
    direct = await new_thread(client, "direct", "Direct", kind="direct", participants=["research"])
    group = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    first = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "t1", "thread_id": direct, "message": "hello"},
    )
    assert first.status_code == 202, first.text
    await wait_task(client, first.json()["task_id"])
    group_targeted = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "t2",
            "thread_id": group,
            "message": "hello",
            "target_agent_id": "coding",
            "reply_to_message_id": None,
        },
    )
    assert group_targeted.status_code == 202, group_targeted.text
    await wait_task(client, group_targeted.json()["task_id"])
    group_butler = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "t3", "thread_id": group, "message": "hello"},
    )
    assert group_butler.status_code == 202, group_butler.text
    await wait_task(client, group_butler.json()["task_id"])
    direct_messages = await read_messages(client, direct)
    group_messages = await read_messages(client, group)
    assert direct_messages[0]["target_agent_ids"] == ["research"]
    assert direct_messages[1]["author_kind"] == "agent"
    assert direct_messages[1]["author_id"] == "research"
    assert group_messages[0]["target_agent_ids"] == ["coding"]
    assert group_messages[3]["author_kind"] == "butler"
    assert "target_agent_ids" not in group_messages[3]
    reply = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "t4",
            "thread_id": group,
            "message": "reply",
            "reply_to_message_id": group_messages[0]["id"],
        },
    )
    assert reply.status_code in (202, 429), reply.text
    invalid = [
        (
            {"request_id": "i1", "thread_id": group, "message": "x", "target_agent_id": "outsider"},
            404,
        ),
        (
            {"request_id": "i2", "thread_id": direct, "message": "x", "target_agent_id": "coding"},
            404,
        ),
        (
            {
                "request_id": "i3",
                "thread_id": direct,
                "message": "x",
                "reply_to_message_id": "other",
            },
            404,
        ),
        (
            {
                "request_id": "i4",
                "thread_id": group,
                "message": "x",
                "reply_to_message_id": direct_messages[0]["id"],
            },
            404,
        ),
    ]
    for payload, expected in invalid:
        response = await client.post("/api/pilot/tasks", json=payload)
        assert response.status_code == expected, (payload, response.text)


async def test_owner_isolation_and_cursor_validation(harness: Harness) -> None:
    client = harness.client
    thread_id = await new_thread(client, "owner-thread", "Private")
    run_thread = await new_thread(
        client,
        "group-thread",
        "Group",
        kind="group",
        participants=["research", "coding"],
    )
    other = OwnerPrincipal("other", "local", "subject")
    c = harness.concrete
    store = ConversationStore(c["store"]._db_path)
    await store.initialize()
    with pytest.raises(PilotError) as denied:
        await store.thread_ext(other, thread_id)
    assert denied.value.code == "not_found"
    assert await store.decorate_messages(other, []) == []
    assert await store.list_runs(other, run_thread) == []
    with pytest.raises(PilotError) as denied:
        await store.get_run(other, run_thread, "any-run")
    assert denied.value.code == "not_found"
    for path in (
        f"/api/pilot/threads/{thread_id}/messages",
        f"/api/pilot/threads/{run_thread}/runs",
    ):
        response = await client.get(path, headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401, response.text
    foreign_send = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "foreign", "thread_id": thread_id, "message": "hi"},
        headers={"Authorization": "Bearer wrong"},
    )
    assert foreign_send.status_code == 401, foreign_send.text
    bad_cursors = [
        "garbage",
        ticket("messages", "owner", thread_id, "missing"),
        ticket("messages", "other", thread_id, "missing"),
        ticket("messages", "owner", run_thread, "missing"),
    ]
    for cursor in bad_cursors:
        response = await client.get(
            f"/api/pilot/threads/{thread_id}/messages", params={"cursor": cursor}
        )
        assert response.status_code == 422, (cursor, response.text)
    response = await client.post(
        f"/api/pilot/threads/{run_thread}/runs",
        json={
            "request_id": "join",
            "goal": "join attempt",
            "initial_agent_ids": ["outsider"],
        },
    )
    assert response.status_code == 422, response.text


async def test_idempotent_run_and_monotonic_events(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [final("ok"), final("ok")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    body = {
        "request_id": "run-once",
        "goal": "compare options",
        "initial_agent_ids": ["research", "coding"],
    }
    first = await client.post(f"/api/pilot/threads/{thread_id}/runs", json=body)
    assert first.status_code == 202, first.text
    run_id = first.json()["id"]
    replay = await client.post(f"/api/pilot/threads/{thread_id}/runs", json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == run_id
    conflict = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={**body, "goal": "different"},
    )
    assert conflict.status_code == 409, conflict.text
    settled = await terminal_run(client, thread_id, run_id)
    assert settled["run"]["state"] == "completed"
    assert settled["run"]["completed_turns"] == 2
    runs = (await client.get(f"/api/pilot/threads/{thread_id}/runs")).json()
    assert [row["id"] for row in runs["runs"]] == [run_id]
    assert runs["next_cursor"] is None
    sequences = [event["sequence"] for event in settled["events"]]
    assert sequences == list(range(1, len(sequences) + 1)) and sequences
    tail = await client.get(f"/api/pilot/threads/{thread_id}/runs/{run_id}", params={"after": 1})
    assert tail.status_code == 200, tail.text
    assert [event["sequence"] for event in tail.json()["events"]] == sequences[1:]
    assert "next_after" in tail.json()


async def test_research_to_coding_handoff_executes_real_hops(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [
        handoff("coding", "use a bounded cache"),
        final("implementation outline"),
    ]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "collab",
            "goal": "compare two local caching options",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    settled = await terminal_run(client, thread_id, run_id)
    kinds = [event["kind"] for event in settled["events"]]
    assert "handoff_accepted" in kinds
    completed = [event for event in settled["events"] if event["kind"] == "turn_completed"]
    assert [event["agent_id"] for event in completed] == ["research", "coding"]
    assert all(event["task_id"] and event["message_id"] for event in completed)
    messages = await read_messages(client, thread_id)
    agents = [
        row["author_id"]
        for row in messages
        if row.get("author_kind") == "agent" and row.get("role") == "assistant"
    ]
    assert agents == ["research", "coding"]
    assert any("Acting agent: research" in prompt for prompt in harness.state["prompts"])
    assert any(
        "Handoff payload: use a bounded cache" in prompt for prompt in harness.state["prompts"]
    )


async def test_self_handoff_refused_and_default_successor(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [handoff("research", "self"), final("done")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "self-handoff",
            "goal": "self handoff",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    settled = await terminal_run(client, thread_id, run_id)
    assert settled["run"]["state"] == "completed"
    refused = [event for event in settled["events"] if event["kind"] == "handoff_refused"]
    assert refused and refused[0]["safe_summary"] == "self_handoff"
    completed = [event for event in settled["events"] if event["kind"] == "turn_completed"]
    assert [event["agent_id"] for event in completed] == ["research", "coding"]


async def test_repeated_directed_pair_refused(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [
        handoff("coding", "first"),
        handoff("research", "back"),
        handoff("coding", "again"),
    ]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "repeat",
            "goal": "repeat pair",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    settled = await terminal_run(client, thread_id, run_id)
    refused = [event for event in settled["events"] if event["kind"] == "handoff_refused"]
    assert any(event["safe_summary"] == "repeated_pair" for event in refused)
    accepted = [event for event in settled["events"] if event["kind"] == "handoff_accepted"]
    assert len(accepted) == 2


async def test_revocation_mid_run_blocks_with_preserved_result(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [handoff("coding", "before revocation")]
    harness.state["hooks"] = [lambda index, state: harness.directory.revoke("coding")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "revoked",
            "goal": "revoke before handoff",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    settled = await terminal_run(client, thread_id, run_id)
    assert settled["run"]["state"] == "blocked"
    assert settled["run"]["stop_reason"] == "agent_revoked"
    assert settled["run"]["completed_turns"] == 1
    assert any(
        event["kind"] == "handoff_refused" and event["safe_summary"] == "agent_revoked"
        for event in settled["events"]
    )
    messages = await read_messages(client, thread_id)
    assert any(row.get("author_id") == "research" for row in messages)


async def test_agent_permissions_are_intersected_with_run_scope(harness: Harness) -> None:
    client = harness.client
    harness.directory.restrict_tools("coding", frozenset({"shell"}))
    harness.state["script"] = [handoff("coding", "out of scope")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "scoped-permissions",
            "goal": "respect scope",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    settled = await terminal_run(client, thread_id, created.json()["id"])
    assert settled["run"]["state"] == "blocked"
    assert settled["run"]["stop_reason"] == "no_tools_in_scope"
    assert any(
        event["kind"] == "handoff_refused" and event["safe_summary"] == "no_tools_in_scope"
        for event in settled["events"]
    )


async def test_limits_clamp_and_caps(harness: Harness) -> None:
    client = harness.client
    harness.app.state.collaboration_limits = RunLimits(
        max_agents=2, max_turns=1, max_handoffs=0, deadline_seconds=300
    )
    harness.state["script"] = [final("one turn")]
    thread_id = await new_thread(
        client,
        "group",
        "Group",
        kind="group",
        participants=["research", "coding", "third"],
    )
    rejected = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "too-many",
            "goal": "three agents",
            "initial_agent_ids": ["research", "coding", "third"],
        },
    )
    assert rejected.status_code == 422, rejected.text
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "capped",
            "goal": "one turn",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    assert created.json()["limits"] == {
        "max_agents": 2,
        "max_turns": 1,
        "max_handoffs": 0,
        "deadline_seconds": 300,
    }
    settled = await terminal_run(client, thread_id, created.json()["id"])
    assert settled["run"]["state"] == "blocked"
    assert settled["run"]["stop_reason"] == "turn_limit"
    assert settled["run"]["completed_turns"] == 1


async def test_duplicate_task_admission_publishes_once(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [final("once")]
    thread_id = await new_thread(client, "legacy", "Legacy")
    body = {"request_id": "turn", "thread_id": thread_id, "message": "same"}
    first = await client.post("/api/pilot/tasks", json=body)
    assert first.status_code == 202, first.text
    replay = await client.post("/api/pilot/tasks", json=body)
    assert replay.status_code == 200 and replay.json()["task_id"] == first.json()["task_id"]
    await wait_task(client, first.json()["task_id"])
    messages = await read_messages(client, thread_id)
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", "same"),
        ("assistant", "once"),
    ]
    assert len(harness.state["prompts"]) == 1


async def test_restart_reconciliation_and_stale_attempt_fencing(harness: Harness) -> None:
    client = harness.client
    gate = asyncio.Event()
    harness.state["gate"] = gate
    harness.state["script"] = [final("late")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "restart",
            "goal": "restart",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    async with asyncio.timeout(5):
        while not harness.state["prompts"]:
            await asyncio.sleep(0.005)
    c = harness.concrete
    other_store = ConversationStore(c["store"]._db_path)
    await other_store.initialize()
    other_engine = CollaborationEngine(harness.app.state.pilot, other_store, harness.directory)
    await other_engine.reconcile()
    settled = await terminal_run(client, thread_id, run_id)
    assert settled["run"]["state"] == "uncertain"
    assert settled["run"]["stop_reason"] == "restart_unsettled"
    engine: CollaborationEngine = harness.app.state.collaboration_engine
    principal = OwnerPrincipal("owner", "local", "subject")
    with pytest.raises(PilotError) as stale:
        await engine._fenced_save(
            principal, run_id, "stale-attempt", lambda data: {**data, "state": "completed"}
        )
    assert stale.value.code == "conflict"
    assert (await terminal_run(client, thread_id, run_id))["run"]["state"] == "uncertain"
    gate.set()


async def test_cancel_during_turn_stops_further_dispatch(harness: Harness) -> None:
    client = harness.client
    gate = asyncio.Event()
    harness.state["gate"] = gate
    harness.state["script"] = [final("held"), final("never")]
    thread_id = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    created = await client.post(
        f"/api/pilot/threads/{thread_id}/runs",
        json={
            "request_id": "cancel-turn",
            "goal": "cancel",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    async with asyncio.timeout(5):
        while not harness.state["prompts"]:
            await asyncio.sleep(0.005)
    cancelled = await client.post(
        f"/api/pilot/threads/{thread_id}/runs/{run_id}/cancel",
        json={"request_id": "cancel-request"},
    )
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["stop_requested"] is True
    gate.set()
    settled = await terminal_run(client, thread_id, run_id)
    assert settled["run"]["state"] == "cancelled"
    assert settled["run"]["stop_reason"] == "owner_cancel"
    assert any(event["kind"] == "stop_requested" for event in settled["events"])
    await asyncio.sleep(0.05)
    assert len(harness.state["prompts"]) == 1
    replay = await client.post(
        f"/api/pilot/threads/{thread_id}/runs/{run_id}/cancel",
        json={"request_id": "cancel-request"},
    )
    assert replay.status_code == 200, replay.text


async def test_no_unrelated_transcript_or_memory_reaches_worker(harness: Harness) -> None:
    client = harness.client
    harness.state["script"] = [final("private answer"), final("public answer"), final("run answer")]
    private = await new_thread(client, "private", "Private")
    private_task = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "private-turn",
            "thread_id": private,
            "message": "PRIVATE_MARKER_42",
        },
    )
    assert private_task.status_code == 202, private_task.text
    await wait_task(client, private_task.json()["task_id"])
    group = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    public_task = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "public-turn", "thread_id": group, "message": "public topic"},
    )
    assert public_task.status_code == 202, public_task.text
    await wait_task(client, public_task.json()["task_id"])
    created = await client.post(
        f"/api/pilot/threads/{group}/runs",
        json={
            "request_id": "scoped",
            "goal": "only shared context",
            "initial_agent_ids": ["research", "coding"],
        },
    )
    assert created.status_code == 202, created.text
    await terminal_run(client, group, created.json()["id"])
    assert any("Acting agent: research" in prompt for prompt in harness.state["prompts"])
    for prompt in harness.state["prompts"]:
        if "Bounded group collaboration turn." in prompt:
            assert "PRIVATE_MARKER_42" not in prompt
            assert private not in prompt
            assert "public topic" in prompt


async def test_targeted_group_turn_reports_actual_executor(harness: Harness) -> None:
    """A targeted turn must ship the real executor beside the requested target.

    The requested ``author_id`` / ``target_agent_ids`` stay untouched; the new
    executor fields report the shared owner provider that actually ran the turn.
    Older messages (without the new fields) must keep loading intact.
    """
    client = harness.client
    harness.state["script"] = [final("legacy answer"), final("targeted answer")]

    legacy = await new_thread(client, "executor-legacy", "Legacy")
    legacy_task = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "exec-legacy", "thread_id": legacy, "message": "hello"},
    )
    assert legacy_task.status_code == 202, legacy_task.text
    await wait_task(client, legacy_task.json()["task_id"])
    historical = await read_messages(client, legacy)
    assert [row["content"] for row in historical] == ["hello", "legacy answer"]

    group = await new_thread(
        client, "executor-group", "Group", kind="group", participants=["research", "coding"]
    )
    targeted = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "exec-target",
            "thread_id": group,
            "message": "ship it",
            "target_agent_id": "coding",
        },
    )
    assert targeted.status_code == 202, targeted.text
    await wait_task(client, targeted.json()["task_id"])

    messages = await read_messages(client, group)
    shipped = messages[-1]
    assert shipped["author_kind"] == "agent"
    assert shipped["author_id"] == "coding"  # requested target preserved
    assert shipped["executor_kind"] == "butler"
    assert shipped["executor_agent_id"] is None
    assert shipped["executor_agent_id"] != shipped["author_id"]

    # Historical messages from before the new fields still load unchanged.
    assert [row["content"] for row in await read_messages(client, legacy)] == [
        "hello",
        "legacy answer",
    ]


async def test_direct_turn_with_unbound_target_rejected(harness: Harness) -> None:
    """MC-P0: a direct turn naming an agent with no server-side binding must
    fail closed before execution; nothing runs or is recorded under its name.
    """
    client = harness.client
    harness.state["script"] = [final("must not run")]
    direct = await new_thread(
        client, "mc-bound-direct", "Direct", kind="direct", participants=["ghost"]
    )
    for payload in (
        {
            "request_id": "mc-ghost-explicit",
            "thread_id": direct,
            "message": "hello",
            "target_agent_id": "ghost",
        },
        {
            "request_id": "mc-ghost-implicit",
            "thread_id": direct,
            "message": "hello",
        },
    ):
        response = await client.post("/api/pilot/tasks", json=payload)
        assert response.status_code == 403, (payload, response.text)
        assert response.json()["code"] == "forbidden"
    assert harness.state["prompts"] == []
    assert await read_messages(client, direct) == []


async def test_group_turn_with_unbound_target_rejected(harness: Harness) -> None:
    """MC-P0 group equivalent: an explicit member target that is not bound
    server-side is rejected before the shared provider executes for it.
    """
    client = harness.client
    harness.state["script"] = [final("must not run")]
    group = await new_thread(
        client,
        "mc-bound-group",
        "Group",
        kind="group",
        participants=["research", "ghost"],
    )
    response = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "mc-group-ghost",
            "thread_id": group,
            "message": "hello",
            "target_agent_id": "ghost",
        },
    )
    assert response.status_code == 403, response.text
    assert response.json()["code"] == "forbidden"
    assert harness.state["prompts"] == []
    assert await read_messages(client, group) == []

    # A client-supplied executor id is never trusted (strict request schema).
    forged = await client.post(
        "/api/pilot/tasks",
        json={
            "request_id": "mc-forged-executor",
            "thread_id": group,
            "message": "hello",
            "target_agent_id": "research",
            "executor_agent_id": "research",
        },
    )
    assert forged.status_code == 422, forged.text
    assert harness.state["prompts"] == []


async def test_direct_default_turn_records_actual_executor_after_reload(
    harness: Harness,
) -> None:
    """MC-P0: a bound direct turn still executes via the shared owner pilot.
    The requested target stays recorded as requested, while the executor
    fields name the server-resolved actual executor, including after reload.
    """
    client = harness.client
    harness.state["script"] = [final("direct answer")]
    direct = await new_thread(
        client, "mc-exec-direct", "Direct", kind="direct", participants=["research"]
    )
    sent = await client.post(
        "/api/pilot/tasks",
        json={"request_id": "mc-exec-direct-1", "thread_id": direct, "message": "hello"},
    )
    assert sent.status_code == 202, sent.text
    await wait_task(client, sent.json()["task_id"])

    messages = await read_messages(client, direct)
    assert messages[0]["target_agent_ids"] == ["research"]  # requested, on user row
    assistant = messages[1]
    assert assistant["author_id"] == "research"
    assert assistant["requested_target_agent_id"] == "research"
    assert assistant["executor_kind"] == "butler"  # actual, server-resolved
    assert assistant["executor_agent_id"] is None
    assert assistant["executor_agent_id"] != assistant["requested_target_agent_id"]

    # Reload through a fresh store over the same DB: persisted fields survive.
    c = harness.concrete
    fresh = ConversationStore(c["store"]._db_path)
    await fresh.initialize()
    principal = OwnerPrincipal("owner", "local", "subject")
    reloaded = await fresh.decorate_messages(
        principal, await harness.app.state.pilot.list_messages(principal, direct)
    )
    assert reloaded[1]["requested_target_agent_id"] == "research"
    assert reloaded[1]["executor_kind"] == "butler"
    assert reloaded[1]["executor_agent_id"] is None


async def test_collaboration_run_records_actual_executor_and_rejects_unbound(
    harness: Harness,
) -> None:
    """MC-P0 collaboration path: bound agents run through the shared pilot
    with the actual executor recorded beside the requested acting agent;
    an unbound initial agent is refused at run start.
    """
    client = harness.client
    unbound_group = await new_thread(
        client,
        "mc-run-unbound",
        "Group",
        kind="group",
        participants=["research", "ghost"],
    )
    refused = await client.post(
        f"/api/pilot/threads/{unbound_group}/runs",
        json={
            "request_id": "mc-run-ghost",
            "goal": "ghost turn",
            "initial_agent_ids": ["ghost"],
        },
    )
    assert refused.status_code == 403, refused.text
    assert harness.state["prompts"] == []

    harness.state["script"] = [final("run answer")]
    group = await new_thread(
        client,
        "mc-run-bound",
        "Group",
        kind="group",
        participants=["research", "coding"],
    )
    created = await client.post(
        f"/api/pilot/threads/{group}/runs",
        json={
            "request_id": "mc-run-research",
            "goal": "one research turn",
            "initial_agent_ids": ["research"],
        },
    )
    assert created.status_code == 202, created.text
    settled = await terminal_run(client, group, created.json()["id"])
    assert settled["run"]["state"] == "completed"

    messages = await read_messages(client, group)
    assistant = [row for row in messages if row["role"] == "assistant"][-1]
    assert assistant["author_id"] == "research"
    assert assistant["requested_target_agent_id"] == "research"
    assert assistant["executor_kind"] == "butler"
    assert assistant["executor_agent_id"] is None
    assert assistant["executor_agent_id"] != assistant["requested_target_agent_id"]

    c = harness.concrete
    fresh = ConversationStore(c["store"]._db_path)
    await fresh.initialize()
    principal = OwnerPrincipal("owner", "local", "subject")
    run = await fresh.get_run(principal, group, created.json()["id"])
    assert run["executor_kind"] == "butler"
    assert run["executor_agent_id"] is None


async def test_run_summary_projection_surfaces_actual_executor(
    harness: Harness,
) -> None:
    """MC-P0 projection: run detail/list (``summary_of`` via ``_run_body``)
    must surface the actual executor, not strip it, and the executor must
    differ from the requested target (``research``) that actually ran.
    ``executor_agent_id`` is None, so ``exclude_none`` omits it on the wire.
    """
    client = harness.client
    harness.state["script"] = [final("run answer")]
    group = await new_thread(
        client,
        "mc-run-projection",
        "Group",
        kind="group",
        participants=["research", "coding"],
    )
    created = await client.post(
        f"/api/pilot/threads/{group}/runs",
        json={
            "request_id": "mc-run-projection-1",
            "goal": "one research turn",
            "initial_agent_ids": ["research"],
        },
    )
    assert created.status_code == 202, created.text
    settled = await terminal_run(client, group, created.json()["id"])
    assert settled["run"]["state"] == "completed"

    messages = await read_messages(client, group)
    assistant = [row for row in messages if row["role"] == "assistant"][-1]
    assert assistant["requested_target_agent_id"] == "research"

    run = settled["run"]
    assert run["executor_kind"] == "butler"
    assert run.get("executor_agent_id") is None
    assert run.get("executor_agent_id") != assistant["requested_target_agent_id"]

    listed = await client.get(f"/api/pilot/threads/{group}/runs")
    assert listed.status_code == 200, listed.text
    listed_run = next(row for row in listed.json()["runs"] if row["id"] == created.json()["id"])
    assert listed_run["executor_kind"] == "butler"
    assert listed_run.get("executor_agent_id") is None
    assert listed_run.get("executor_agent_id") != assistant["requested_target_agent_id"]


def test_run_summary_defaults_executor_fields_when_absent() -> None:
    """Persisted/constructed summaries without executor keys (pre-MC-P0 run
    state) project with safe defaults instead of raising.
    """
    summary = summary_of(
        {
            "id": "run1",
            "thread_id": "thread1",
            "request_id": "req1",
            "state": "queued",
            "participant_agent_ids": ["research"],
            "completed_turns": 0,
            "limits": {
                "max_agents": 4,
                "max_turns": 6,
                "max_handoffs": 2,
                "deadline_seconds": 300,
            },
            "stop_requested": False,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
    )
    assert summary.executor_kind is None
    assert summary.executor_agent_id is None


async def test_collaboration_turn_resolves_executor_before_submit(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MC-P0 ordering: executor resolution must precede ``pilot.submit`` in
    ``_run_turn`` — if resolution fails, no task may have been submitted.
    The first resolution (in ``_drive``, when dispatching the turn) succeeds;
    the second (in ``_run_turn``) raises. Pre-fix that second call happens
    after submit, so submit is invoked; post-fix it happens before.
    """
    calls: list[int] = []

    def flaky_resolve(pilot: Any) -> tuple[str, str | None]:
        calls.append(1)
        if len(calls) > 1:
            raise PilotError("disabled")
        return "butler", None

    monkeypatch.setattr(collaboration_module, "resolve_actual_executor", flaky_resolve)
    service = harness.app.state.pilot
    original_submit = service.submit
    submit_calls: list[Any] = []

    async def counting_submit(principal: Any, request: Any) -> Any:
        submit_calls.append(request)
        return await original_submit(principal, request)

    monkeypatch.setattr(service, "submit", counting_submit)
    client = harness.client
    harness.state["script"] = [final("must not run")]
    group = await new_thread(
        client,
        "mc-run-resolve-order",
        "Group",
        kind="group",
        participants=["research", "coding"],
    )
    created = await client.post(
        f"/api/pilot/threads/{group}/runs",
        json={
            "request_id": "mc-run-resolve-order-1",
            "goal": "one research turn",
            "initial_agent_ids": ["research"],
        },
    )
    assert created.status_code == 202, created.text
    settled = await terminal_run(client, group, created.json()["id"])
    assert settled["run"]["state"] in _TERMINAL
    assert len(calls) >= 2
    assert submit_calls == []
    assert harness.state["prompts"] == []


async def test_board_owner_routes(harness: Harness):
    client = harness.client
    harness.app.state.board_enabled = True
    t = await new_thread(
        client, "group", "Group", kind="group", participants=["research", "coding"]
    )
    path = "/api/pilot/board/topics"
    res = await client.post(
        path,
        json={
            "request_id": "open",
            "thread_id": t,
            "work_id": t,
            "title": "Retry",
            "body": "marker",
        },
    )
    assert res.status_code == 200, res.text
    topic = res.json()["topic_id"]
    harness.state["script"] = [
        final(json.dumps({"board_post": {"kind": "finding", "parent_seq": 1, "body": "checked"}}))
    ]
    res = await client.post(
        f"/api/pilot/threads/{t}/runs",
        json={
            "request_id": "run",
            "goal": "Review",
            "initial_agent_ids": ["research"],
            "topic_id": topic,
        },
    )
    assert res.status_code == 202, res.text
    await terminal_run(client, t, res.json()["id"])
    detail = (await client.get(path + "/" + topic)).json()
    assert len(detail["posts"]) == 2, detail
    assert detail["posts"][1]["actor_kind"] == "butler"
    assert detail["posts"][1]["requested_role"] == "research"
    assert (await client.get(path + "?q=checked")).json()["topics"][0]["id"] == topic
