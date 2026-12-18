"""Butler gateway boundary contract (plan §1A, A.1-A.5).

Pins the HTTP/gateway surface to the production-readiness contract:

* identity: the authenticated principal binding wins over any
  caller-supplied sender/callback override (body, headers, context);
* dedup: a request ID is scoped to the verified principal + channel +
  thread — same key + same content replays the stored receipt with
  exactly one execution, same key + changed content is a conflict with
  no second execution, and another principal/thread can neither replay
  nor squat on the key;
* receipts: the persisted record carries task_id, assigned agent and
  truthful state (including deadline/uncertain), and a retry returns
  the existing receipt;
* isolation: cross-thread/cross-principal access is denied without
  content leak, and retrieval rechecks authorization;
* honest unavailability: a worker that cannot run yields an explicit
  failed/unavailable status, never fabricated answer text;
* delivery is separate from execution: delivery retry/resumption never
  re-executes.

Baseline note (recorded pre-fix): the cross-principal forged-replay,
cross-thread scoped-key and status-revocation cases are expected to
FAIL against the pre-fix code; every other case pins existing behavior.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
from agency.kernel.identity import Agent
from agency.orchestrator import AgencyOrchestrator

OWNER_TOKEN = "sk-owner-token-with-at-least-24-chars"
EVE_TOKEN = "sk-eve-token-with-at-least-24-chars"
AGENT_TOKEN = "sk-agent-token-with-at-least-24-char"

# --------------------------------------------------------------------------- #
# Gateway-level fixture (counting fake butler, two principals)
# --------------------------------------------------------------------------- #


@dataclass
class _FakeTurn:
    text: str
    status: str
    agent: Agent
    task_id: str | None
    thread_id: str


class EchoButler:
    """Records every real execution; returns a deterministic echo turn."""

    def __init__(self, status: str = "completed", text: str | None = None) -> None:
        self.status = status
        self.text = text
        self.calls: list[dict[str, Any]] = []
        self.agent = Agent(id="worker-1", name="worker", domain="work")

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _FakeTurn:
        self.calls.append({"message": message, "sender": sender, "context": context, **kwargs})
        text = self.text if self.text is not None else f"echo:{message}"
        return _FakeTurn(text, self.status, self.agent, "task-1", context["thread_id"])


@pytest.fixture
def boundary_env(tmp_path: Path):  # type: ignore[no-untyped-def]
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)  # type: ignore[arg-type]
    workspace1 = threads.create_workspace("owner-1", "Personal")
    thread1 = threads.create_thread("owner-1", workspace1.id, "Owner one thread")
    gateway.configure_local_owner("owner-1", thread1.id, "local-owner")
    workspace2 = threads.create_workspace("owner-2", "Personal")
    thread2 = threads.create_thread("owner-2", workspace2.id, "Owner two thread")
    gateway.configure_local_owner("owner-2", thread2.id, "local-owner-2")
    try:
        yield gateway, store, threads, thread1, thread2, butler
    finally:
        store.close()
        threads.close()


def _admit(
    thread_id: str, destination: str, request_id: str = "req-1", **overrides: Any
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "request_id": request_id,
        "fingerprint": "fp-content-1",
        "message": "scan the firewall",
        "thread_id": thread_id,
        "destination_id": destination,
        "conversation_id": destination,
    }
    kwargs.update(overrides)
    return kwargs


# --------------------------------------------------------------------------- #
# Dedup scoping (A.2)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_same_request_same_content_replays_exactly_once(boundary_env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, thread1, _t2, butler = boundary_env
    binding = gateway.resolve("local", "owner-1", "local")
    first = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    replay = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert replay.replayed is True
    assert replay.request_id == first.request_id == "req-1"
    assert replay.task_id == first.task_id == "task-1"
    assert replay.state == first.state == "completed"
    assert "echo:scan the firewall" in replay.reply_text
    assert len(butler.calls) == 1  # exactly one execution


@pytest.mark.asyncio
async def test_gateway_same_request_changed_content_conflicts_without_second_execution(
    boundary_env,
) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, thread1, _t2, butler = boundary_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    with pytest.raises(AuthorizationError) as conflict:
        await gateway.admit_turn(
            binding=binding,
            **_admit(
                thread1.id, "local-owner", fingerprint="fp-changed-content", message="other work"
            ),
        )
    assert conflict.value.code == "conflict"
    assert len(butler.calls) == 1  # no second execution


@pytest.mark.asyncio
async def test_gateway_cross_principal_forged_replay_cannot_leak_or_execute(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """Another principal presenting owner-1's request_id + fingerprint
    (forged replay) must not receive owner-1's receipt or events."""
    gateway, _store, _threads, thread1, thread2, butler = boundary_env
    binding1 = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding1, **_admit(thread1.id, "local-owner"))
    binding2 = gateway.resolve("local", "owner-2", "local")
    with pytest.raises(AuthorizationError):
        await gateway.admit_turn(binding=binding2, **_admit(thread2.id, "local-owner-2"))
    assert len(butler.calls) == 1  # only owner-1's execution ever ran


@pytest.mark.asyncio
async def test_gateway_same_principal_other_thread_request_id_is_scoped(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """The dedup key is scoped to principal+thread: reusing the ID on a
    different authorized thread must not replay the first thread's receipt."""
    gateway, store, threads, thread1, _t2, butler = boundary_env
    other = threads.create_thread("owner-1", thread1.workspace_id, "Second thread")
    store.grant_thread_access("owner-1", other.id, "owner-1", write=True)
    store.allow_destination("owner-1", other.id, "local", "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    with pytest.raises(AuthorizationError):
        await gateway.admit_turn(binding=binding, **_admit(other.id, "local-owner"))
    assert len(butler.calls) == 1


# --------------------------------------------------------------------------- #
# Receipt persistence + deadline state (A.3)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_receipt_persisted_fields_and_retry_returns_existing(boundary_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread1, _t2, butler = boundary_env
    binding = gateway.resolve("local", "owner-1", "local")
    receipt = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert receipt.agent_id == "worker-1"
    assert receipt.task_id == "task-1"
    assert receipt.status_link == "gateway://request/req-1"

    record = store.get_request("req-1")
    assert record is not None
    assert (record.owner_id, record.sender_id, record.platform) == ("owner-1", "owner-1", "local")
    assert record.thread_id == thread1.id
    assert record.destination == "local-owner"
    assert record.state == "completed"
    assert record.task_id == "task-1"

    status = gateway.status(binding, "req-1")
    assert status["state"] == "completed"
    assert status["task_id"] == "task-1"
    assert status["thread_id"] == thread1.id

    replay = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert replay.replayed is True
    assert replay.task_id == "task-1"
    assert replay.state == "completed"
    assert len(butler.calls) == 1


@pytest.mark.asyncio
async def test_gateway_timeout_receipt_is_uncertain_with_task_id(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """Deadline expiry is an honest uncertain state bound to the task,
    never a fabricated completion."""
    gateway, store, _threads, thread1, _t2, _butler = boundary_env
    gateway._butler = EchoButler(status="timeout")  # type: ignore[assignment]
    binding = gateway.resolve("local", "owner-1", "local")
    receipt = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert receipt.state == "uncertain"
    assert receipt.task_id == "task-1"
    record = store.get_request("req-1")
    assert record is not None and record.state == "uncertain" and record.task_id == "task-1"
    assert store.events_since("req-1")[-1].kind is EventKind.UNCERTAIN


# --------------------------------------------------------------------------- #
# Isolation + retrieval recheck (A.4)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_cross_thread_admission_denied_before_execution(boundary_env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, thread1, _t2, butler = boundary_env
    binding2 = gateway.resolve("local", "owner-2", "local")
    with pytest.raises((AuthorizationError, KeyError)):
        await gateway.admit_turn(
            binding=binding2,
            **_admit(thread1.id, "local-owner-2", request_id="req-foreign-thread"),
        )
    assert butler.calls == []


@pytest.mark.asyncio
async def test_gateway_retrieval_rechecks_authorization(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """Another principal cannot fetch/redirect another's receipt or
    result events; unknown and foreign IDs are indistinguishable."""
    gateway, _store, _threads, thread1, _t2, _butler = boundary_env
    binding1 = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding1, **_admit(thread1.id, "local-owner"))
    binding2 = gateway.resolve("local", "owner-2", "local")

    with pytest.raises(AuthorizationError) as foreign:
        gateway.status(binding2, "req-1")
    with pytest.raises(AuthorizationError) as unknown:
        gateway.status(binding2, "req-does-not-exist")
    assert foreign.value.code == unknown.value.code == "not_found"

    with pytest.raises(AuthorizationError):
        gateway.pending_events(binding2, "req-1", "local-owner-2")
    with pytest.raises(AuthorizationError):
        gateway.acknowledge_delivery(binding2, "req-1", "local-owner-2", 1)


@pytest.mark.asyncio
async def test_gateway_status_rechecks_thread_access_after_revocation(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """Retrieval rechecks authorization at read time: once thread access
    is revoked, status/result retrieval is denied even for the owner
    account that originally admitted the request."""
    gateway, store, _threads, thread1, _t2, _butler = boundary_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert gateway.status(binding, "req-1")["state"] == "completed"

    store.revoke_thread_access("owner-1", thread1.id, "owner-1")
    with pytest.raises(AuthorizationError):
        gateway.status(binding, "req-1")
    with pytest.raises(AuthorizationError):
        gateway.pending_events(binding, "req-1", "local-owner")


# --------------------------------------------------------------------------- #
# Honest unavailability (A.1 worker side)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_worker_unavailable_is_explicit_failure_never_fabricated(
    boundary_env,
) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread1, _t2, _butler = boundary_env
    gateway._butler = EchoButler(  # type: ignore[assignment]
        status="failed", text="no eligible worker available for this request"
    )
    binding = gateway.resolve("local", "owner-1", "local")
    receipt = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert receipt.state == "failed"
    assert receipt.reply_text == "no eligible worker available for this request"
    assert "echo:" not in receipt.reply_text  # nothing fabricated in its place
    record = store.get_request("req-1")
    assert record is not None and record.state == "failed"
    assert store.events_since("req-1")[-1].kind is EventKind.BLOCKED


# --------------------------------------------------------------------------- #
# Delivery separated from execution (A.5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_gateway_delivery_retry_does_not_reexecute(boundary_env) -> None:  # type: ignore[no-untyped-def]
    gateway, _store, _threads, thread1, _t2, butler = boundary_env
    binding = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert len(butler.calls) == 1

    # Simulated delivery failure: events fetched but never acknowledged,
    # fetched again — same sequences, still one execution.
    first_fetch = gateway.pending_events(binding, "req-1", "local-owner")
    second_fetch = gateway.pending_events(binding, "req-1", "local-owner")
    assert [e.sequence for e in first_fetch] == [e.sequence for e in second_fetch]
    assert first_fetch

    gateway.acknowledge_delivery(binding, "req-1", "local-owner", first_fetch[-1].sequence)
    assert gateway.pending_events(binding, "req-1", "local-owner") == []

    # A duplicate (replayed) update after delivery also never re-executes.
    replay = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert replay.replayed is True
    assert len(butler.calls) == 1


# --------------------------------------------------------------------------- #
# HTTP surface: spoofing, callback field (A.1), wired cross-principal (A.2/A.4)
# --------------------------------------------------------------------------- #


def _http_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tokens: list[dict[str, str]]) -> Any:
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(json.dumps(tokens), encoding="utf-8")
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    app = create_app()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    app.state.orchestrator = orchestrator
    app.state.butler = ButlerService(config=ButlerConfig(), orchestrator=orchestrator, llm=None)
    return app


@pytest.mark.asyncio
async def test_http_sender_spoof_and_callback_override_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _http_app(
        tmp_path,
        monkeypatch,
        [
            {"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"},
            {"token": AGENT_TOKEN, "caller_id": "external-agent-1", "role": "agent"},
        ],
    )
    orchestrator = app.state.orchestrator
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Forged sender in body + context + headers: the authenticated
            # principal (external-agent-1) must win everywhere.
            response = await client.post(
                "/v1/message",
                json={
                    "message": "status please",
                    "sender": "danny",
                    "context": {"sender": "danny"},
                },
                headers={
                    "Authorization": f"Bearer {AGENT_TOKEN}",
                    "X-Sender-Id": "danny",
                    "X-Forwarded-User": "danny",
                },
            )
            assert response.status_code == 200, response.text
            tasks = await orchestrator._task_manager.list_tasks()
            assert tasks
            assert tasks[-1].input.get("context", {}).get("sender") == "external-agent-1"

            # There is no caller-supplied callback surface: an extra
            # callback field is rejected outright, never honored.
            callback = await client.post(
                "/v1/message",
                json={
                    "message": "status please",
                    "callback_url": "https://evil.example/hook",
                },
                headers={"Authorization": f"Bearer {AGENT_TOKEN}"},
            )
            assert callback.status_code == 422
    finally:
        await app.state.butler.stop()


@pytest.fixture
def wired_http_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    tokens_file = tmp_path / "tokens.json"
    tokens_file.write_text(
        json.dumps(
            [
                {"token": OWNER_TOKEN, "caller_id": "danny", "role": "owner"},
                {"token": EVE_TOKEN, "caller_id": "eve", "role": "owner"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENCY_API_TOKENS", str(tokens_file))
    repo = tmp_path / "repo"
    repo.mkdir()
    orchestrator = AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:")
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(), orchestrator=orchestrator, thread_store=threads, llm=None
    )
    config = ButlerConfig(
        forge_db=str(tmp_path / "forge.db"),
        forge_repo=str(repo),
        gateway_db=str(tmp_path / "gateway.db"),
    )
    app = create_app(config)
    app.state.butler = service
    app.state.orchestrator = orchestrator
    try:
        with TestClient(app) as client:
            yield client, app
    finally:
        threads.close()


def _wired_post(client: TestClient, token: str, message: str, request_id: str) -> Any:
    return client.post(
        "/v1/message",
        json={
            "message": message,
            "sender": "spoofed-sender",
            "context": {"request_id": request_id},
        },
        headers={"Authorization": f"Bearer {token}"},
    )


def test_http_wired_cross_principal_same_request_id_denied_without_leak(wired_http_env) -> None:  # type: ignore[no-untyped-def]
    client, app = wired_http_env
    first = _wired_post(client, OWNER_TOKEN, "build me a weather tool", "req-boundary-1")
    assert first.status_code == 200, first.text
    assert "gateway" in first.json()["response"].lower()

    # Eve reusing Danny's request_id — same content, then changed content —
    # is denied (403: foreign scope, indistinguishable from unknown) with
    # no leak of Danny's receipt text and no execution. Pre-fix this surfaced
    # as a 409 conflict (global fingerprint check); scoping the dedup key
    # to the verified principal makes cross_scope reuse simply not hers.
    for message in ("build me a weather tool", "build me something else entirely"):
        attempt = _wired_post(client, EVE_TOKEN, message, "req-boundary-1")
        assert attempt.status_code == 403, attempt.text
        assert "Forge drafting is handled by the gateway" not in attempt.text

    store: GatewayStore = app.state.butler_gateway_store
    assert len(store.list_owner_requests("danny")) == 1
    assert store.list_owner_requests("eve") == []
    results = [e for e in store.events_since("req-boundary-1") if e.kind is EventKind.RESULT]
    assert len(results) == 1  # exactly one turn receipt

    # Danny's own retry replays the existing receipt without a second turn.
    replay = _wired_post(client, OWNER_TOKEN, "build me a weather tool", "req-boundary-1")
    assert replay.status_code == 200, replay.text
    assert "gateway" in replay.json()["response"].lower()
    results = [e for e in store.events_since("req-boundary-1") if e.kind is EventKind.RESULT]
    assert len(results) == 1


# --------------------------------------------------------------------------- #
# Worker crash: the claim lease is the only evidence of a live owner (A.5)
# --------------------------------------------------------------------------- #


def _admit_without_running(gateway: ButlerGateway, thread_id: str, request_id: str = "req-1"):  # type: ignore[no-untyped-def]
    """The admission half of a turn, with no execution yet."""
    binding = gateway.resolve("local", "owner-1", "local")
    return gateway._authorize_and_admit(
        binding,
        request_id=request_id,
        thread_id=thread_id,
        destination_id="local-owner",
        conversation_id="local-owner",
        fingerprint="fp-content-1",
    )


def _claim_then_die(
    store: GatewayStore, request_id: str = "req-1", *, lease_seconds: float = 60.0
) -> None:
    """The claim half of a turn: the process dies before settling the row."""
    claimed = store.claim_request(request_id, lease_owner="worker-1", lease_seconds=lease_seconds)
    assert claimed is not None and claimed.state == "running"


def _expire_lease(store: GatewayStore, request_id: str = "req-1") -> None:
    """Time passes: the crashed claimer's lease is now stale."""
    with store.transaction() as conn:
        conn.execute(
            "UPDATE gateway_requests SET lease_expires_at = ? WHERE request_id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), request_id),
        )


@pytest.mark.asyncio
async def test_gateway_crashed_turn_recovers_to_audited_uncertain_without_execution(
    boundary_env,
) -> None:  # type: ignore[no-untyped-def]
    """A row left ``running`` by a dead worker is finalized honestly on retry.

    The gateway cannot prove whether the worker submitted anything before it
    died, so recovery is a terminal, audited uncertainty - never a second
    execution and never a rewrite of the recorded task evidence.
    """
    gateway, store, _threads, thread1, _t2, butler = boundary_env
    _admit_without_running(gateway, thread1.id)
    _claim_then_die(store)
    _expire_lease(store)
    binding = gateway.resolve("local", "owner-1", "local")

    receipt = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert receipt.replayed is True
    assert receipt.state == "uncertain"
    assert butler.calls == []  # recovery never re-runs the work

    record = store.get_request("req-1")
    assert record is not None
    assert record.state == "uncertain"
    assert record.lease_owner is None and record.lease_expires_at is None
    audits = [event for event in store.events_since("req-1") if event.kind is EventKind.UNCERTAIN]
    assert len(audits) == 1

    # A second retry observes the terminal state: no new audit, no execution.
    again = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert again.state == "uncertain"
    assert len([e for e in store.events_since("req-1") if e.kind is EventKind.UNCERTAIN]) == 1
    assert butler.calls == []


@pytest.mark.asyncio
async def test_gateway_replay_never_recovers_a_live_claim(boundary_env) -> None:  # type: ignore[no-untyped-def]
    """A fresh lease means an owner may still be working: leave it alone."""
    gateway, store, _threads, thread1, _t2, butler = boundary_env
    _admit_without_running(gateway, thread1.id)
    _claim_then_die(store)  # fresh lease
    binding = gateway.resolve("local", "owner-1", "local")

    receipt = await gateway.admit_turn(binding=binding, **_admit(thread1.id, "local-owner"))
    assert receipt.replayed is True
    assert receipt.state == "running"
    record = store.get_request("req-1")
    assert record is not None and record.state == "running"
    assert record.lease_owner == "worker-1"
    assert butler.calls == []  # a live claim is never executed twice


@pytest.mark.asyncio
async def test_gateway_foreign_replay_cannot_recover_another_owners_turn(
    boundary_env,
) -> None:  # type: ignore[no-untyped-def]
    """Recovery runs only inside the verified scope: a foreign retry is
    indistinguishable from an unknown request and changes nothing."""
    gateway, store, _threads, thread1, thread2, _butler = boundary_env
    _admit_without_running(gateway, thread1.id)
    _claim_then_die(store)
    _expire_lease(store)
    binding2 = gateway.resolve("local", "owner-2", "local")

    with pytest.raises(AuthorizationError) as denied:
        await gateway.admit_turn(binding=binding2, **_admit(thread2.id, "local-owner-2"))
    assert denied.value.code == "not_found"
    record = store.get_request("req-1")
    assert record is not None and record.state == "running"


def test_gateway_expired_lease_sweep_is_bounded_idempotent_and_preserves_evidence(
    boundary_env,
) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread1, _t2, _butler = boundary_env
    for request_id in ("req-expired", "req-fresh", "req-done"):
        _admit_without_running(gateway, thread1.id, request_id)
    _claim_then_die(store, "req-expired")
    store.update_request("req-expired", state="running", task_id="task-7")
    _expire_lease(store, "req-expired")
    _claim_then_die(store, "req-fresh")
    store.update_request("req-done", state="completed", task_id="task-9")

    assert store.recover_expired_requests(limit=1) == ["req-expired"]  # bounded
    recovered = store.get_request("req-expired")
    assert recovered is not None
    assert (recovered.state, recovered.task_id) == ("uncertain", "task-7")
    assert store.get_request("req-fresh").state == "running"  # never stolen
    assert store.get_request("req-done").state == "completed"  # never rewritten
    assert store.recover_expired_requests() == []  # idempotent
    audits = [e for e in store.events_since("req-expired") if e.kind is EventKind.UNCERTAIN]
    assert len(audits) == 1


def test_gateway_claim_requires_a_bounded_lease(boundary_env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread1, _t2, _butler = boundary_env
    _admit_without_running(gateway, thread1.id)
    with pytest.raises(ValueError):
        store.claim_request("req-1", lease_owner="worker-1", lease_seconds=0)
    with pytest.raises(ValueError):
        store.claim_request("req-1", lease_owner="", lease_seconds=60.0)
    assert store.get_request("req-1").state == "admitted"
