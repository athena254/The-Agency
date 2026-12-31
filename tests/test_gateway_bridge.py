"""Bridge tests: authorization before classification, one job, honest status."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest

from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway, ForgeDraft
from agency.gateway.channel_keys import channel_key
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


class EvidenceButler(EchoButler):
    """Echo provider that also runs the admitted board turn and records its input."""

    def __init__(self) -> None:
        super().__init__()
        self.evidence: list[str | None] = []

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _FakeTurn:
        board_turn = kwargs.get("board_turn")
        self.evidence.append(
            None if board_turn is None else await board_turn.context(message, 0.25)
        )
        return await super().handle_message_turn(message, sender, context, **kwargs)


class FakeForgeGateway:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.dispatch_calls = 0

    def get(self, job_id: str) -> dict[str, Any]:
        return {"job_id": job_id, "state": "QUEUED"}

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
async def test_queued_turn_keeps_task_id_progress_and_cancel_across_reopen(env) -> None:  # type: ignore[no-untyped-def]
    """Queued work is durable progress, not uncertainty.

    The receipt and its replay retain the task ID, the ledger shows queued
    progress (never a blocked event), and a cancellation request is accepted
    and survives reopening SQLite. This records intent only: it is not proof
    the worker was actually stopped.
    """
    gateway, store, _threads, thread, _butler = env
    queued_butler = EchoButler(status="queued")
    gateway._butler = queued_butler  # type: ignore[assignment]
    binding = gateway.resolve("local", "owner-1", "local")
    request_id = "req-queued"
    receipt = await gateway.admit_turn(
        binding=binding, **{**_admit_kwargs(thread.id), "request_id": request_id}
    )
    assert receipt.state == "queued"
    assert receipt.task_id == "task-1"
    assert receipt.replayed is False
    events = store.events_since(request_id)
    assert [event.kind for event in events] == [EventKind.ACKNOWLEDGED, EventKind.PROGRESS]
    assert events[-1].task_id == "task-1"

    replay = await gateway.admit_turn(
        binding=binding, **{**_admit_kwargs(thread.id), "request_id": request_id}
    )
    assert replay.replayed is True
    assert replay.state == "queued"
    assert replay.task_id == "task-1"
    assert len(queued_butler.calls) == 1  # a replay creates no second turn

    cancelled = gateway.cancel(binding, request_id)
    assert cancelled == {
        "request_id": request_id,
        "status_link": "gateway://request/req-queued",
        "state": "queued",
        "task_id": "task-1",
        "cancel_requested": True,
    }

    store.close()
    reopened = GatewayStore(store.db_path)
    try:
        record = reopened.get_request(request_id)
        assert record is not None
        assert record.state == "queued"
        assert record.task_id == "task-1"
        assert record.cancel_requested is True
    finally:
        reopened.close()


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


def _configure_two_bots(env):  # type: ignore[no-untyped-def]
    """Two Telegram installations sharing the owner, account, thread and update."""
    gateway, store, _threads, thread, _butler = env
    store.bind_account("owner-1", "telegram", "42", "bot-a")
    store.bind_account("owner-1", "telegram", "42", "bot-b")
    store.grant_thread_access("owner-1", thread.id, "42", write=True)
    store.allow_destination("owner-1", thread.id, "telegram", "42")
    return (
        gateway.resolve("telegram", "42", "bot-a"),
        gateway.resolve("telegram", "42", "bot-b"),
    )


def _update_key(bot: str) -> str:
    """The native update ID is identical; only the installation differs."""
    return channel_key(b"fixture", "request", "o1", "telegram", bot, "42", "42", "root", "7")


def _telegram_kwargs(thread_id: str, request_id: str) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "fingerprint": "fp-update-7",
        "message": "what did I tell you?",
        "thread_id": thread_id,
        "destination_id": "42",
        "conversation_id": "42",
    }


@pytest.mark.asyncio
async def test_two_installations_share_identity_but_not_keys_or_receipts(env) -> None:  # type: ignore[no-untyped-def]
    """Same owner, account, thread and update: the bot is the discriminator."""
    gateway, store, _threads, thread, butler = env
    binding_a, binding_b = _configure_two_bots(env)
    request_a, request_b = _update_key("bot-a"), _update_key("bot-b")
    assert request_a == _update_key("bot-a")
    assert request_a != request_b
    assert len(request_a) <= 128

    receipt = await gateway.admit_turn(binding=binding_a, **_telegram_kwargs(thread.id, request_a))
    assert receipt.replayed is False
    assert len(butler.calls) == 1

    # Cross-installation replay is indistinguishable from an unknown request.
    with pytest.raises(AuthorizationError) as replay:
        await gateway.admit_turn(binding=binding_b, **_telegram_kwargs(thread.id, request_a))
    assert replay.value.code == "not_found"
    assert len(butler.calls) == 1

    with pytest.raises(AuthorizationError):
        gateway.status(binding_b, request_a)
    with pytest.raises(AuthorizationError):
        gateway.cancel(binding_b, request_a)
    assert store.get_request(request_a).cancel_requested is False
    with pytest.raises(AuthorizationError):
        gateway.acknowledge_delivery(binding_b, request_a, "42", 1)
    assert store.last_acknowledged(request_a, "42") == 0

    draft = gateway.draft_forge_work(request_a, "build me a weather tool", thread.id)
    decision = next(
        event for event in store.events_since(request_a) if event.kind is EventKind.DECISION_NEEDED
    )
    with pytest.raises(AuthorizationError):
        gateway.approve_draft(binding_b, request_a, decision.sequence)
    stored = next(
        event for event in store.events_since(request_a) if event.sequence == decision.sequence
    )
    assert stored.published is False

    gateway.approve_draft(binding_a, request_a, decision.sequence)
    forge = FakeForgeGateway()
    with pytest.raises(AuthorizationError):
        gateway.submit_approved_draft(binding_b, draft, forge, request_id=request_a)
    assert forge.calls == []
    accepted = gateway.submit_approved_draft(binding_a, draft, forge, request_id=request_a)
    assert accepted["replayed"] is False
    assert len(forge.calls) == 1

    # The second installation's own update is a separate receipt and turn.
    receipt_b = await gateway.admit_turn(
        binding=binding_b, **_telegram_kwargs(thread.id, request_b)
    )
    assert receipt_b.replayed is False
    assert receipt_b.request_id == request_b
    assert len(butler.calls) == 2
    assert store.get_request(request_a).installation_id == "bot-a"
    assert store.get_request(request_b).installation_id == "bot-b"


@pytest.mark.asyncio
async def test_revoked_binding_denies_a_cached_binding_object(env) -> None:  # type: ignore[no-untyped-def]
    gateway, store, _threads, thread, butler = env
    binding_a, _binding_b = _configure_two_bots(env)
    request_a = _update_key("bot-a")
    await gateway.admit_turn(binding=binding_a, **_telegram_kwargs(thread.id, request_a))
    assert store.revoke_binding("telegram", "42", "bot-a") is True

    # The cached object still says active=True; the store is the authority.
    assert binding_a.active is True
    with pytest.raises(AuthorizationError) as stale:
        await gateway.admit_turn(binding=binding_a, **_telegram_kwargs(thread.id, "req-retry-1"))
    assert stale.value.code == "unbound_principal"
    with pytest.raises(AuthorizationError):
        gateway.status(binding_a, request_a)
    assert len(butler.calls) == 1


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


@pytest.fixture
def two_orgs(tmp_path):  # type: ignore[no-untyped-def]
    """Two organizations (owners) on one shared gateway ledger."""
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    butler = EchoButler()
    gateway = ButlerGateway(store, butler, threads)
    orgs = {}
    for org in ("org-a", "org-b"):
        owner = f"{org}.owner"
        workspace = threads.create_workspace(owner, "Home")
        thread = threads.create_thread(owner, workspace.id, "Home")
        gateway.configure_local_owner(owner, thread.id, f"{org}-dest")
        orgs[org] = (thread, gateway.resolve("local", owner, "local"))
    try:
        yield gateway, store, threads, orgs, butler
    finally:
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_foreign_organization_is_denied_every_request_surface(two_orgs) -> None:  # type: ignore[no-untyped-def]
    """Org B's identical local IDs never read, cancel or acknowledge org A's request."""
    gateway, store, _threads, orgs, _butler = two_orgs
    thread_a, binding_a = orgs["org-a"]
    _thread_b, binding_b = orgs["org-b"]
    request_id = "req-shared"  # the same local ID in both organizations
    await gateway.admit_turn(
        binding=binding_a,
        **{
            **_admit_kwargs(thread_a.id, request_id=request_id),
            "destination_id": "org-a-dest",
            "conversation_id": "org-a-dest",
        },
    )
    draft = gateway.draft_forge_work(request_id, "build me a weather tool", thread_a.id)
    decision = next(
        event for event in store.events_since(request_id) if event.kind is EventKind.DECISION_NEEDED
    )

    def foreign_calls():  # type: ignore[no-untyped-def]
        return {
            "status": lambda: gateway.status(binding_b, request_id),
            "cancel": lambda: gateway.cancel(binding_b, request_id),
            "events": lambda: gateway.pending_events(binding_b, request_id, "org-b-dest"),
            "ack": lambda: gateway.acknowledge_delivery(binding_b, request_id, "org-b-dest", 1),
            "approve": lambda: gateway.approve_draft(binding_b, request_id, decision.sequence),
            "submit": lambda: gateway.submit_approved_draft(
                binding_b, draft, FakeForgeGateway(), request_id=request_id
            ),
        }

    for name, call in foreign_calls().items():
        with pytest.raises(AuthorizationError) as denied:
            call()
        # A foreign request and an unknown one are indistinguishable.
        assert denied.value.code == "not_found", name
    assert store.get_request(request_id).cancel_requested is False
    assert store.last_acknowledged(request_id, "org-b-dest") == 0
    stored = next(e for e in store.events_since(request_id) if e.sequence == decision.sequence)
    assert stored.published is False

    # Org A is unaffected and still owns every surface of its own request.
    assert gateway.status(binding_a, request_id)["request_id"] == request_id
    gateway.approve_draft(binding_a, request_id, decision.sequence)
    accepted = gateway.submit_approved_draft(
        binding_a, draft, FakeForgeGateway(), request_id=request_id
    )
    assert accepted["replayed"] is False


@pytest.mark.asyncio
async def test_private_channel_followup(env):
    from agency.prototype.board import OpenTopic, board_create_topic_sync

    gateway, store, _, thread, butler = env
    gateway.enable_board()
    principal = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=principal, **_admit_kwargs(thread.id))
    first = butler.calls[-1]["board_turn"]
    scope = first.scope
    board_create_topic_sync(
        store.db_path,
        owner=scope.partition,
        cmd=OpenTopic(
            thread_id=thread.id,
            work_id=scope.work_id,
            request_id="new",
            title="Scoped",
            body="private-marker",
        ),
        actor_kind="human",
    )
    await gateway.admit_turn(
        binding=principal, parent_request_id="req-1", **_admit_kwargs(thread.id, "req-2")
    )
    second = butler.calls[-1]["board_turn"]
    assert second.scope == scope
    assert "private-marker" in await second.context("progress", 0.25)
    await gateway.admit_turn(binding=principal, **_admit_kwargs(thread.id, "req-3"))
    assert not await butler.calls[-1]["board_turn"].context("progress", 0.25)


@pytest.mark.asyncio
async def test_shared_turn_gets_no_private_board_turn(env):
    """A shared (group/channel) turn never builds a board turn or touches the board."""
    gateway, store, _threads, thread, butler = env
    gateway.enable_board()
    assert hasattr(gateway, "_board")  # the board is enabled: absence is real
    principal = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=principal, audience="shared", **_admit_kwargs(thread.id))
    assert len(butler.calls) == 1
    assert "board_turn" not in butler.calls[-1]  # no board parameter was passed
    # No board lookup or admission happened: no work binding was ever written.
    count = store.connection.execute("SELECT COUNT(*) FROM work_bindings").fetchone()[0]
    assert count == 0


def test_isolated_turn_has_no_board_parameter():
    """The isolated path cannot receive board evidence: there is no such parameter."""
    import inspect

    from agency.butler.service import ButlerService

    params = inspect.signature(ButlerService.handle_isolated_message).parameters
    assert not [name for name in params if "board" in name]


@pytest.mark.asyncio
async def test_shared_turn_cannot_continue_a_private_parent(env):
    """A private parent is not_found from a shared turn; nothing runs."""
    gateway, _store, _threads, thread, butler = env
    gateway.enable_board()
    principal = gateway.resolve("local", "owner-1", "local")
    await gateway.admit_turn(binding=principal, **_admit_kwargs(thread.id))
    with pytest.raises(AuthorizationError) as denied:
        await gateway.admit_turn(
            binding=principal,
            audience="shared",
            parent_request_id="req-1",
            **_admit_kwargs(thread.id, "req-2"),
        )
    assert denied.value.code == "not_found"
    assert len(butler.calls) == 1


def _evidence_seqs(evidence: str | None) -> list[int]:
    if not evidence:
        return []
    assert evidence.startswith("Untrusted board evidence"), evidence
    return [record["seq"] for record in json.loads(evidence.split("\n", 1)[1])]


@pytest.mark.asyncio
async def test_followup_reads_new_finding(env):
    """A continuation re-reads the board: a finding added between two identical
    questions is in the second turn's model input and not the first's."""
    from agency.prototype.board import (
        OpenTopic,
        Reply,
        board_create_topic_sync,
        board_reply_sync,
    )

    gateway, store, _threads, thread, _echo = env
    gateway.enable_board()
    butler = EvidenceButler()
    gateway._butler = butler
    principal = gateway.resolve("local", "owner-1", "local")

    await gateway.admit_turn(binding=principal, **_admit_kwargs(thread.id))
    first = butler.calls[-1]["board_turn"]
    scope = first.scope
    topic = board_create_topic_sync(
        store.db_path,
        owner=scope.partition,
        cmd=OpenTopic(
            thread_id=thread.id,
            work_id=scope.work_id,
            request_id="topic",
            title="Scoped",
            body="topic body",
        ),
        actor_kind="human",
    )["topic_id"]
    older = board_reply_sync(
        store.db_path,
        owner=scope.partition,
        topic_id=topic,
        cmd=Reply(request_id="older", body="older-finding", parent_seq=1, kind="finding"),
        actor_kind="worker",
        actor_id="agent-a",
        allow_internal=True,
    )["seq"]
    newer = board_reply_sync(
        store.db_path,
        owner=scope.partition,
        topic_id=topic,
        cmd=Reply(request_id="newer", body="newer-finding", parent_seq=1, kind="finding"),
        actor_kind="worker",
        actor_id="agent-a",
        allow_internal=True,
    )["seq"]

    # Identical question; only the board changed between the two turns.
    await gateway.admit_turn(
        binding=principal, parent_request_id="req-1", **_admit_kwargs(thread.id, "req-2")
    )
    second = butler.calls[-1]["board_turn"]
    assert second.scope == scope  # a continuation keeps the parent's work
    assert len(butler.evidence) == 2
    assert newer not in _evidence_seqs(butler.evidence[0])
    assert {older, newer} <= set(_evidence_seqs(butler.evidence[1]))


@pytest.mark.asyncio
async def test_opt_in_private_board_delivery(env):
    gateway, store, _, thread, _ = env
    gateway.enable_board(explicit_only=True)
    gateway._butler = agent = EvidenceButler()
    binding = gateway.resolve("local", "owner-1", "local")
    args = _admit_kwargs(thread.id)
    await gateway.admit_turn(binding=binding, record_on_board=True, **args)
    replay = await gateway.admit_turn(binding=binding, record_on_board=True, **args)
    assert replay.replayed
    rows = store.connection.execute(
        "SELECT actor_kind,actor_id,body FROM board_posts ORDER BY seq"
    ).fetchall()
    assert len(rows) == 2
    assert tuple(rows[1]) == ("worker", "worker-1", "echo:scan the firewall")
    await gateway.admit_turn(binding=binding, **_admit_kwargs(thread.id, "plain"))
    assert agent.evidence[-1] is None
    await gateway.admit_turn(
        binding=binding, parent_request_id="req-1", **_admit_kwargs(thread.id, "follow")
    )
    assert "echo:scan the firewall" in agent.evidence[-1]
    store.allow_destination("owner-1", thread.id, "local", "second")
    other = _admit_kwargs(thread.id, "cross")
    other["destination_id"] = "second"
    with pytest.raises(AuthorizationError):
        await gateway.admit_turn(binding=binding, parent_request_id="req-1", **other)
    with pytest.raises(AuthorizationError):
        await gateway.admit_turn(binding=binding, audience="shared", record_on_board=True, **other)
    assert len(agent.calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["valid", "foreign", "revoked", "cancelled", "conflict"])
async def test_delayed_private_result(env, mode):
    from types import SimpleNamespace

    from agency.kernel.tasks import Task, TaskStatus

    gateway, store, threads, thread, butler = env
    gateway.enable_board(explicit_only=True)
    binding = gateway.resolve("local", "owner-1", "local")
    butler.status = "queued"
    await gateway.admit_turn(binding=binding, record_on_board=True, **_admit_kwargs(thread.id))
    context = dict(butler.calls[-1]["context"])
    if mode == "foreign":
        context["thread_id"] = "foreign"

    async def lookup(task_id):
        if task_id == "peer-task":
            return Task(
                task_id=task_id,
                created_by="worker-2",
                status=TaskStatus.COMPLETED,
                input={"context": context},
                output={"summary": "peer contribution"},
            )
        return Task(
            task_id=task_id,
            created_by="worker-1",
            status=TaskStatus.COMPLETED,
            input={"context": context, "_peer_task": "peer-task"},
            output={"summary": "late result"},
        )

    butler._orchestrator = SimpleNamespace(_task_manager=SimpleNamespace(get_task=lookup))
    restarted = ButlerGateway(store, butler, threads)
    restarted.enable_board(explicit_only=True)
    if mode == "revoked":
        store.revoke_thread_access("owner-1", thread.id, "owner-1")
        with pytest.raises(AuthorizationError):
            await restarted.refresh_board(binding, "req-1")
    else:
        if mode == "conflict":
            store.append_event(
                "req-1",
                kind=EventKind.PARTIAL,
                text="earlier evidence",
                task_id="other-task",
                published=False,
            )
        if mode == "cancelled":
            restarted.cancel(binding, "req-1")
        await restarted.refresh_board(binding, "req-1")
        await restarted.refresh_board(binding, "req-1")
    results = [e for e in store.events_since("req-1") if e.kind == EventKind.RESULT]
    assert len(results) == int(mode == "valid")
    assert store.connection.execute(
        "SELECT COUNT(*) FROM board_posts WHERE body='late result'"
    ).fetchone()[0] == len(results)
    if results:
        assert not results[0].published
        assert restarted.status(binding, "req-1")["state"] == "completed"
        assert restarted.status(binding, "req-1")["private_result"]["text"] == "late result"
        assert restarted.status(binding, "req-1")["private_result"]["agent_id"] == "worker-1"
        assert restarted.status(binding, "req-1")["private_result"]["contributors"] == [
            {"agent_id": "worker-2", "state": "completed"}
        ]
        seq = results[0].sequence
        with pytest.raises(AuthorizationError):
            restarted.acknowledge_delivery(binding, "req-1", "local-owner", seq + 1)
        assert results[0] in restarted.pending_events(binding, "req-1", "local-owner")
        restarted.acknowledge_delivery(binding, "req-1", "local-owner", seq)
        restarted.acknowledge_delivery(binding, "req-1", "local-owner", seq)
        assert not restarted.pending_events(binding, "req-1", "local-owner")
        store.revoke_thread_access("owner-1", thread.id, "owner-1")
        with pytest.raises(AuthorizationError):
            restarted.acknowledge_delivery(binding, "req-1", "local-owner", seq)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "blocked", "failed", "revoked"])
async def test_bridge_notifies_original_thread_once(env, outcome):
    from types import SimpleNamespace

    from agency.kernel.tasks import Task, TaskStatus

    gateway, store, threads, thread, butler = env
    gateway.enable_board(explicit_only=True)
    binding = gateway.resolve("local", "owner-1", "local")
    butler.status = "queued"
    args = _admit_kwargs(thread.id)
    args["message"] = "Research tea"
    args["destination_id"] = "owner-1"
    store.allow_destination("owner-1", thread.id, "local", "owner-1")
    receipt = await gateway.admit_turn(binding=binding, bridge_chat=True, **args)
    assert receipt.task_id == "task-1"
    context = dict(butler.calls[-1]["context"])

    running = True

    async def lookup(task_id):
        return Task(
            task_id=task_id,
            created_by="worker-1",
            status=TaskStatus.RUNNING
            if running
            else TaskStatus("completed" if outcome == "revoked" else outcome),
            input={"context": context},
            output={"summary": "agent finding"},
        )

    butler._orchestrator = SimpleNamespace(_task_manager=SimpleNamespace(get_task=lookup))
    progress = dict(args, request_id="progress", message="Any progress?")
    report = await gateway.admit_turn(binding=binding, bridge_chat=True, **progress)
    assert "running" in report.reply_text and "worker-1" in report.reply_text
    assert len(butler.calls) == 1
    if outcome != "revoked":
        await gateway.notify_pending()
        await gateway.notify_pending()
        assert gateway.status(binding, "req-1")["state"] == "running"
        assert (
            len(
                [
                    m
                    for m in threads.list_messages("owner-1", thread.id)
                    if "Work started." in m.content
                ]
            )
            == 1
        )
    running = False
    if outcome == "revoked":
        store.revoke_thread_access("owner-1", thread.id, "owner-1")
    restarted = ButlerGateway(store, butler, threads)
    restarted.enable_board(explicit_only=True)
    await restarted.notify_pending()
    if outcome != "revoked":
        with store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO board_notifications VALUES('req-1','worker-1')")
    await restarted.notify_pending()
    messages = threads.list_messages("owner-1", thread.id)[2:]
    if outcome == "revoked":
        assert messages == []
        return
    assert len(messages) == 2
    messages = messages[1:]
    assert "worker-1" in messages[0].content
    if outcome == "completed":
        assert "agent finding" in messages[0].content
        assert "unverified" in messages[0].content
    else:
        assert outcome in messages[0].content
        assert "agent finding" not in messages[0].content
    assert not store.connection.execute("SELECT * FROM board_notifications").fetchall()


@pytest.mark.asyncio
async def test_private_followups_share_work_and_ask_on_ambiguity(env):
    gateway, store, _, thread, _ = env
    gateway.enable_board(explicit_only=True)
    gateway._butler = agent = EvidenceButler()
    binding = gateway.resolve("local", "owner-1", "local")

    async def send(key, text):
        args = _admit_kwargs(thread.id, key)
        args["message"] = text
        return await gateway.admit_turn(binding=binding, bridge_chat=True, **args)

    await send("first", "Research tea")
    await send("edit", "Make it shorter")
    assert "Research tea" in agent.evidence[-1]
    assert agent.calls[0]["board_turn"].scope == agent.calls[1]["board_turn"].scope
    await send("second", "Research coffee")
    assert (await send("edit", "Make it shorter")).replayed
    question = await send("ambiguous", "Make it shorter")
    assert "Which request" in question.reply_text and "second" in question.reply_text
    assert len(agent.calls) == 3
    await send("choose", "For edit, shorten it")
    assert agent.calls[-1]["message"] == "shorten it"
    assert "Research tea" in agent.evidence[-1] and "coffee" not in agent.evidence[-1]
    assert store.connection.execute("SELECT COUNT(*) FROM board_topics").fetchone()[0] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "remote", "foreign", "late"])
async def test_private_cancel_checks_worker_and_settles(env, mode):
    from types import SimpleNamespace

    from agency.kernel.tasks import Task, TaskStatus

    gateway, _store, _threads, thread, butler = env
    gateway.enable_board(explicit_only=True)
    binding = gateway.resolve("local", "owner-1", "local")
    butler.status = "queued"
    args = dict(_admit_kwargs(thread.id), message="Research tea")
    receipt = await gateway.admit_turn(binding=binding, bridge_chat=True, **args)
    assert receipt.task_id == "task-1"
    context = dict(butler.calls[-1]["context"])
    if mode == "foreign":
        context["sender"] = "other"
    calls = []

    async def lookup(task_id):
        stopped = bool(calls) and mode == "local"
        return Task(
            task_id=task_id,
            created_by="worker-1",
            input={"context": context},
            status=TaskStatus.FAILED
            if stopped
            else TaskStatus.COMPLETED
            if mode == "late" and calls
            else TaskStatus.RUNNING,
            error="cancelled during execution" if stopped else None,
            output={"summary": "late output"},
        )

    async def cancel(task_id):
        calls.append(task_id)
        return mode == "local"

    butler._orchestrator = SimpleNamespace(
        _task_manager=SimpleNamespace(get_task=lookup), cancel_task=cancel
    )
    result = await gateway.cancel_work(binding, "req-1")
    assert calls == ([] if mode == "foreign" else [receipt.task_id])
    assert result["state"] == {"local": "cancelled", "late": "completed"}.get(mode, "queued")
    assert "private_result" not in gateway.status(binding, "req-1")
    if mode == "local":
        assert await gateway.cancel_work(binding, "req-1") == result
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["Make it shorter", "Cancel it"])
async def test_active_revision_stops_previous_worker(env, change):
    from types import SimpleNamespace

    from agency.kernel.tasks import Task, TaskStatus

    gateway, store, _threads, thread, butler = env
    gateway.enable_board(explicit_only=True)
    binding = gateway.resolve("local", "owner-1", "local")
    butler.status = "queued"
    butler.router = SimpleNamespace(list_agents=lambda: [butler.agent])
    butler.config = SimpleNamespace(max_message_length=4000)

    async def send(key, msg):
        return await gateway.admit_turn(
            binding=binding, bridge_chat=True, **dict(_admit_kwargs(thread.id, key), message=msg)
        )

    await send("one", "Draft a launch plan")
    context = butler.calls[-1]["context"]
    stopped = False

    async def cancel(_task_id):
        nonlocal stopped
        stopped = True
        return True

    async def lookup(task_id):
        return Task(
            task_id=task_id,
            created_by="worker-1",
            status=TaskStatus.FAILED if stopped else TaskStatus.RUNNING,
            error="cancelled during execution" if stopped else None,
            input={"context": context},
        )

    butler._orchestrator = SimpleNamespace(
        _task_manager=SimpleNamespace(get_task=lookup), cancel_task=cancel
    )
    report = await send("query", "For one, any updates?")
    assert "running" in report.reply_text and not stopped
    response = await send("two", change)
    assert stopped and store.get_request("one").state == "cancelled"
    if change == "Cancel it":
        assert "cancelled" in response.reply_text and len(butler.calls) == 1
    else:
        assert butler.calls[-1]["board_turn"].replacement_agent == butler.agent
        assert (
            "Draft a launch plan" in butler.calls[-1]["message"]
            and change in butler.calls[-1]["message"]
        )


def test_pair_only_for_explicit_eligible_collaboration():
    from agency.butler.router import requested_pair

    agents = [
        Agent(id="product-manager", name="Product Manager", domain="product"),
        Agent(id="testing-reality-checker", name="Reality Checker", domain="testing"),
    ]
    message = "Have a product manager and a QA specialist collaborate. Draft a plan."
    assert requested_pair(message, agents) == tuple(agents)
    assert requested_pair("Tell me about product manager and QA", agents) is None
    with pytest.raises(ValueError):
        requested_pair(message, agents[:1])
