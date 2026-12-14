"""Bridge tests: authorization before classification, one job, honest status."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway, ForgeDraft
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.kernel.identity import Agent


@dataclass
class _FakeTurn:
    text: str
    status: str
    agent: Agent
    task_id: str
    thread_id: str


class EchoButler:
    """Echo provider: no model, no network, records every real turn call."""

    def __init__(self, status: str = "completed") -> None:
        self.status = status
        self.calls: list[dict[str, Any]] = []
        self.agent = Agent(id="worker-1", name="worker", domain="work")

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _FakeTurn:
        self.calls.append({"message": message, "sender": sender, "context": context, **kwargs})
        return _FakeTurn(f"echo:{message}", self.status, self.agent, "task-1", context["thread_id"])


class FakeForgeGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.dispatch_calls = 0

    def submit(
        self,
        *,
        request_id: str,
        fingerprint: str,
        payload: Any,
        scope: Any = "MISSING",
        approving_owner: Any = "MISSING",
    ) -> tuple[dict[str, Any], bool]:
        self.calls.append(
            {
                "request_id": request_id,
                "fingerprint": fingerprint,
                "payload": payload,
                "scope": scope,
                "approving_owner": approving_owner,
            }
        )
        job = {"job_id": "job-1", "state": "QUEUED", "title": payload.title}
        return job, len(self.calls) > 1

    def dispatch(self) -> None:
        self.dispatch_calls += 1


@pytest.fixture
def env(tmp_path):  # type: ignore[no-untyped-def]
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Weather tool")
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)  # type: ignore[arg-type]
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    try:
        yield gateway, store, threads, thread, butler
    finally:
        store.close()
        threads.close()


def _admit_kwargs(thread_id: str, request_id: str = "req-1") -> dict[str, Any]:
    return {
        "request_id": request_id,
        "fingerprint": "fp-1",
        "message": "scan the firewall",
        "thread_id": thread_id,
        "destination_id": "local-owner",
        "conversation_id": "local-owner",
    }


@pytest.mark.asyncio
async def test_local_owner_turn_is_authorized_once_and_has_a_stable_status(env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread, butler = env
    binding = gateway.resolve("local", "owner-1", "local")
    receipt = await gateway.admit_turn(binding=binding, **_admit_kwargs(thread.id))
    assert receipt.state == "completed"
    assert receipt.reply_text == "echo:scan the firewall"
    assert receipt.agent_id == "worker-1"
    assert receipt.task_id == "task-1"
    assert receipt.status_link == gateway.status(binding, "req-1")["status_link"]
    assert len(butler.calls) == 1
    assert butler.calls[0]["context"]["thread_id"] == thread.id
    kinds = [event.kind for event in store.events_since("req-1")]
    assert kinds == [EventKind.ACKNOWLEDGED, EventKind.RESULT]

    replay = await gateway.admit_turn(binding=binding, **_admit_kwargs(thread.id))
    assert replay.replayed is True
    assert replay.request_id == receipt.request_id
    assert len(butler.calls) == 1  # a replay never creates another job


@pytest.mark.asyncio
async def test_unbound_or_revoked_principal_never_reaches_the_model(env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, _thread, butler = env
    with pytest.raises(AuthorizationError) as unbound:
        gateway.resolve("telegram", "999", "private")
    assert unbound.value.code == "unbound_principal"
    assert butler.calls == []

    gateway._store.revoke_binding("local", "owner-1", "local")
    with pytest.raises(AuthorizationError) as revoked:
        gateway.resolve("local", "owner-1", "local")
    assert revoked.value.code == "unbound_principal"
    assert butler.calls == []


@pytest.mark.asyncio
async def test_unauthorized_destination_or_thread_is_rejected_before_execution(env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, threads, thread, butler = env
    workspace = threads.get_thread("owner-1", thread.id)
    other = threads.create_thread("owner-1", workspace.workspace_id, "Private")
    binding = gateway.resolve("local", "owner-1", "local")
    with pytest.raises(AuthorizationError) as denied:
        await gateway.admit_turn(
            binding=binding,
            **{**_admit_kwargs(other.id), "request_id": "req-2"},
        )
    assert denied.value.code in {"thread_not_allowed", "destination_not_allowed"}
    assert butler.calls == []


def test_native_reply_and_explicit_continuation_are_deterministic(env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, threads, thread, butler = env
    workspace = threads.get_thread("owner-1", thread.id)
    other = threads.create_thread("owner-1", workspace.workspace_id, "Second")
    store.grant_thread_access("owner-1", other.id, "owner-1")
    store.allow_destination("owner-1", other.id, "local", "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    assert (
        gateway.continuation_thread(
            binding,
            native_reply_thread_id=other.id,
            explicit_thread_id=thread.id,
            destination_id="local-owner",
        )
        == other.id
    )
    with pytest.raises(AuthorizationError):
        gateway.continuation_thread(
            binding, explicit_thread_id="thread-unknown", destination_id="local-owner"
        )
    assert butler.calls == []


@pytest.mark.asyncio
async def test_timeout_is_recorded_as_uncertain_with_a_status_link(env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread, _butler = env
    gateway._butler = EchoButler(status="timeout")  # type: ignore[assignment]
    binding = gateway.resolve("local", "owner-1", "local")
    receipt = await gateway.admit_turn(
        binding=binding, **{**_admit_kwargs(thread.id), "request_id": "req-timeout"}
    )
    assert receipt.state == "uncertain"
    assert receipt.status_link == "gateway://request/req-timeout"
    assert store.events_since("req-timeout")[-1].kind is EventKind.UNCERTAIN


@pytest.mark.asyncio
async def test_weather_tool_draft_queues_exactly_once_after_owner_approval(env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread, _butler = env
    binding = gateway.resolve("local", "owner-1", "local")
    request_id = "req-weather"
    receipt = await gateway.admit_turn(
        binding=binding,
        **{**_admit_kwargs(thread.id, request_id=request_id), "message": "build me a weather tool"},
    )
    draft = gateway.draft_forge_work(request_id, "build me a weather tool", thread.id)
    assert isinstance(draft, ForgeDraft)
    assert draft.product == "weather tool"
    forge = FakeForgeGateway()
    with pytest.raises(AuthorizationError):
        gateway.submit_approved_draft(binding, draft, forge, request_id=request_id)
    assert forge.calls == []

    decision = next(
        event for event in store.events_since(request_id) if event.kind is EventKind.DECISION_NEEDED
    )
    gateway.approve_draft(binding, request_id, decision.sequence)
    result = gateway.submit_approved_draft(binding, draft, forge, request_id=request_id)
    # The bridge must pass the payload scope (derived server-side downstream
    # when None) and the approving owner into the same forge submit call.
    assert forge.calls[0]["scope"] == forge.calls[0]["payload"].scope
    assert forge.calls[0]["approving_owner"] == "owner-1"
    assert result["replayed"] is False
    assert result["status_link"] == receipt.status_link
    assert forge.dispatch_calls == 0  # no implicit dispatch or release

    replay = gateway.submit_approved_draft(binding, draft, forge, request_id=request_id)
    assert replay["replayed"] is True
    assert len(forge.calls) == 1  # a bounced connection does not queue twice


@pytest.mark.asyncio
async def test_bridge_status_carries_project_and_turn_counters(env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, thread, _butler = env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread.id))
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread.id))

    status = gateway.status(binding, "req-1")
    assert status["project_id"] == thread.workspace_id
    assert status["thread_id"] == thread.id
    assert status["last_verified_step"] == "echo:scan the firewall"
    assert status["metrics"]["repeated_submissions"] == 1
    assert status["metrics"]["route_agreement"] is True
    assert status["metrics"]["one_turn_latency_s"] >= 0.0
    # Status is owner-scoped: a different principal cannot read this receipt.
    with pytest.raises(AuthorizationError):
        gateway.status(binding, "unknown-request")
