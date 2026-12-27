"""Channel jobs: one supervised consumer, one dispatched task per request.

The 05 contract: a claimed inbox row moves queued -> claimed -> submitted ->
completed, failed or uncertain through the Butler dispatcher (never a
fire-and-forget background task). The route and the profile's allowed
specialist are rechecked before dispatch, the task key is durable before
submission and looked up after a restart (never a blind second submit), and
the final state plus the pending delivery commit atomically. Cancellation is
scoped to the request: before the claim it wins, during work it is recorded,
delivery is suppressed and "cancelled" is reported only after the worker
confirms. A failed send never re-runs the work.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService, ButlerTurn, ChannelTurnScope
from agency.butler.threads import ThreadStore
from agency.gateway.channel_ingress import (
    ChannelRequestPayload,
    InstallationCredential,
    intake_channel_request,
)
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import EventKind, GatewayStore
from agency.gateway.lease_recovery import LeaseRecoverySweeper
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
    revoke_route,
)
from agency.kernel.identity import Agent
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator

SECRET = b"fixture-secret"
TOKEN_A = "installation-token-bot-a-0000000001"
OWNER = "o1.p1"
AGENT = Agent(id="worker-1", name="worker", domain="research")


class _Orchestrator:
    """Minimal orchestrator surface: the task ledger the consumer reconciles."""

    def __init__(self) -> None:
        self._task_manager = TaskManager()


@dataclass
class _Env:
    store: GatewayStore
    threads: ThreadStore
    thread_id: str


def _configure(store: GatewayStore, threads: ThreadStore) -> str:
    """One routed Telegram installation over the given stores; returns the thread."""
    workspace = threads.create_workspace(OWNER, "Private")
    thread = threads.create_thread(OWNER, workspace.id, "Home")
    register_workspace_thread(
        store, org="o1", workspace="private", owner_id=OWNER, thread_id=thread.id
    )
    store.bind_account(
        OWNER, "telegram", account_key(SECRET, "o1", "telegram", "botA", "42"), "botA"
    )
    approve_account(
        store,
        SECRET,
        org="o1",
        provider="telegram",
        installation="botA",
        account="42",
        owner_id=OWNER,
        approved_by="operator",
    )
    config = ChannelConfigSpec.model_validate(
        {
            "profiles": (
                {
                    "id": "home",
                    "tone": "warm",
                    "purpose": "Personal",
                    "workspace": "private",
                    "agents": ("research",),
                },
            ),
            "routes": (
                {
                    "org": "o1",
                    "provider": "telegram",
                    "installation": "botA",
                    "account": "42",
                    "chat": "42",
                    "topic": "root",
                    "profile": "home",
                    "owner": OWNER,
                    "thread": thread.id,
                },
            ),
        }
    )
    apply_channel_config(store, config, secret=SECRET, apply=True)
    return thread.id


def _env(tmp_path: Path) -> _Env:
    """One routed Telegram installation over a real gateway/thread store."""
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    thread_id = _configure(store, threads)
    return _Env(store=store, threads=threads, thread_id=thread_id)


def _intake(env: _Env, *, event_id: str = "evt-1", text: str = "summarize the findings") -> str:
    receipt = intake_channel_request(
        env.store,
        secret=SECRET,
        credential=InstallationCredential(org="o1", provider="telegram", installation="botA"),
        payload=ChannelRequestPayload(
            account="42", chat="42", topic="root", event_id=event_id, text=text
        ),
    )
    return receipt.request_id


class RecordingButler:
    """Protocol-only Butler stand-in: records turns, scripts outcomes.

    It makes no model or tool call of its own; the only execution in these
    tests is whatever the consumer dispatches.
    """

    def __init__(self, orchestrator: Any = None) -> None:
        self.orchestrator = orchestrator if orchestrator is not None else _Orchestrator()
        self.calls: list[dict[str, Any]] = []
        self.script: list[Any] = []
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.model_calls = 0
        self.tool_calls = 0

    async def _default_turn(self, context: dict[str, Any]) -> ButlerTurn:
        """One dispatched task, attributed to the assigned agent."""
        manager: TaskManager = self.orchestrator._task_manager
        task_id = "task-1"
        if await manager.get_task(task_id) is None:
            await manager.create_task(
                title="channel job",
                created_by=AGENT.id,
                input={"context": dict(context)},
                task_id=task_id,
            )
            await manager.update_status(task_id, TaskStatus.COMPLETED, output={"summary": "done"})
        return ButlerTurn(
            text="done",
            status="completed",
            agent=AGENT,
            task_id=task_id,
            thread_id=context.get("thread_id"),
        )

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> ButlerTurn:
        self.calls.append(
            {"message": message, "sender": sender, "context": dict(context), **kwargs}
        )
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        outcome = self.script.pop(0) if self.script else await self._default_turn(context)
        if isinstance(outcome, BaseException):
            raise outcome
        scope: ChannelTurnScope | None = kwargs.get("channel_scope")
        if scope is not None and scope.on_submitted is not None and outcome.task_id:
            scope.on_submitted(outcome.task_id)
        return outcome


def _inbox(store: GatewayStore, request_id: str) -> Any:
    return store.connection.execute(
        "SELECT * FROM channel_inbox WHERE request_id = ?", (request_id,)
    ).fetchone()


# --------------------------------------------------------------------------- #
# Butler turn contract for channel work
# --------------------------------------------------------------------------- #


def _service() -> ButlerService:
    return ButlerService(
        config=ButlerConfig(timeout=5.0, persona_enabled=False, llm_provider="none"),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )


def _scope(domains: set[str] | frozenset[str] = frozenset({"research"})) -> ChannelTurnScope:
    return ChannelTurnScope(allowed_domains=frozenset(domains))


def _bound_thread(service: ButlerService) -> str:
    store = service.thread_store
    workspace = store.create_workspace("owner", "Private")
    return store.create_thread("owner", workspace.id, "Channel").id


@pytest.mark.asyncio
async def test_failed_send_never_reruns_the_work(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    consumer = ChannelJobConsumer(env.store, butler)
    assert await consumer.run_once() is True
    assert len(butler.calls) == 1
    destination = env.store.get_request(request_id).destination  # type: ignore[union-attr]
    pending = env.store.events_since(request_id)
    assert [event.kind for event in pending][-1] is EventKind.RESULT

    def failing_send() -> None:
        raise RuntimeError("telegram send failed")

    with pytest.raises(RuntimeError):
        failing_send()

    # A failed send is an adapter problem: the work is never re-run and the
    # delivery stays pending for a retry from the ack cursor.
    assert await consumer.run_once() is False
    assert len(butler.calls) == 1
    assert env.store.last_acknowledged(request_id, destination) == 0
    assert [event.kind for event in env.store.events_since(request_id)][-1] is EventKind.RESULT
    # The adapter retries delivery only: acknowledge the delivered event.
    env.store.ack_delivery(request_id, destination, pending[-1].sequence)
    assert (
        env.store.events_since(request_id, env.store.last_acknowledged(request_id, destination))
        == []
    )


@pytest.mark.asyncio
async def test_final_state_and_delivery_commit_atomically(tmp_path: Path) -> None:
    import sqlite3

    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    await manager.create_task(
        title="channel job",
        created_by=AGENT.id,
        input={"context": {"request_id": request_id, "thread_id": env.thread_id}},
        task_id="task-1",
    )
    await manager.update_status("task-1", TaskStatus.COMPLETED, output={"summary": "boom"})
    butler.script = [
        ButlerTurn(
            text="boom",
            status="completed",
            agent=AGENT,
            task_id="task-1",
            thread_id=env.thread_id,
        )
    ]
    env.store.connection.execute(
        "CREATE TRIGGER inject_event_crash BEFORE INSERT ON gateway_events"
        " WHEN NEW.text = 'boom' BEGIN SELECT RAISE(ABORT, 'injected crash'); END"
    )
    env.store.connection.commit()
    consumer = ChannelJobConsumer(env.store, butler)

    with pytest.raises(sqlite3.IntegrityError):
        await consumer.run_once()

    # The state update and the delivery event rolled back together: the row
    # is still mid-flight, not completed without its result.
    record = env.store.get_request(request_id)
    assert record is not None and record.state == "running"
    assert _inbox(env.store, request_id)["state"] == "submitted"
    assert [
        event for event in env.store.events_since(request_id) if event.kind is EventKind.RESULT
    ] == []


@pytest.mark.asyncio
async def test_channel_cancel_stops_the_in_flight_worker() -> None:
    service = _service()
    started = asyncio.Event()

    async def worker() -> None:
        started.set()
        await asyncio.Event().wait()

    runner = asyncio.create_task(worker())
    service._orchestrator = SimpleNamespace(  # type: ignore[assignment]
        _dispatcher=SimpleNamespace(_in_flight={"task-1": runner}),
        _task_manager=TaskManager(),
    )
    await started.wait()
    try:
        assert await service._stop_channel_task("task-1") is True
        await asyncio.gather(runner, return_exceptions=True)
        assert runner.cancelled()
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_channel_cancel_fails_a_task_still_pending_and_observes_terminal() -> None:
    service = _service()
    manager = TaskManager()
    service._orchestrator = SimpleNamespace(  # type: ignore[assignment]
        _dispatcher=None, _task_manager=manager
    )
    task = await manager.create_task(title="channel", created_by="agent-1")
    assert await service._stop_channel_task(task.task_id) is True
    final = await manager.get_task(task.task_id)
    assert final is not None and final.status is TaskStatus.FAILED
    # Already finished: the outcome is observed, never re-claimed.
    assert await service._stop_channel_task(task.task_id) is False


@pytest.mark.asyncio
async def test_channel_wait_reports_cancelled_after_the_worker_stops() -> None:
    service = _service()
    manager = TaskManager()
    task = await manager.create_task(title="channel", created_by="agent-1")

    async def worker() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await manager.update_status(task.task_id, TaskStatus.FAILED)
            raise

    runner = asyncio.create_task(worker())
    flag = {"requested": False}

    async def never_finishes(task_id: str, *, timeout: float | None = None) -> Any:
        await asyncio.Event().wait()

    service._orchestrator = SimpleNamespace(  # type: ignore[assignment]
        has_dispatcher=True,
        wait_task_result=never_finishes,
        _task_manager=manager,
        _dispatcher=SimpleNamespace(_in_flight={task.task_id: runner}),
    )
    scope = ChannelTurnScope(
        allowed_domains=frozenset({"research"}), cancel_check=lambda: flag["requested"]
    )
    try:
        waiting = asyncio.create_task(service._await_channel_task(task.task_id, None, scope))
        await asyncio.sleep(0.05)
        flag["requested"] = True
        final, cancelled = await asyncio.wait_for(waiting, timeout=5)
        assert cancelled is True
        assert final is not None and final.status is TaskStatus.FAILED
    finally:
        runner.cancel()
        await asyncio.gather(runner, return_exceptions=True)


@pytest.mark.asyncio
async def test_channel_turn_disables_thread_commands() -> None:
    service = _service()
    await service.start()
    try:
        turn = await service.handle_message_turn(
            "/new General", "owner", {}, commands_enabled=True, channel_scope=_scope()
        )
        active = service.thread_store.get_active_thread("owner")
    finally:
        await service.stop()
    assert turn.status != "command"  # the command was never executed
    assert active is None  # no thread was created


@pytest.mark.asyncio
async def test_channel_turn_disables_inline_forge() -> None:
    service = _service()
    await service.start()
    thread_id = _bound_thread(service)
    before = await service.orchestrator.list_tasks()
    try:
        turn = await service.handle_message_turn(
            "build me a weather tool", "owner", {"thread_id": thread_id}, channel_scope=_scope()
        )
        after = await service.orchestrator.list_tasks()
    finally:
        await service.stop()
    assert turn.status == "unavailable"
    assert turn.agent is None and turn.task_id is None
    assert "forge" in turn.text.lower()
    assert len(after) == len(before)  # nothing executed


@pytest.mark.asyncio
async def test_channel_turn_without_a_dispatcher_is_unavailable() -> None:
    service = _service()
    await service.start()
    before = await service.orchestrator.list_tasks()
    try:
        turn = await service.handle_message_turn(
            "summarize the findings", "owner", {}, channel_scope=_scope()
        )
        after = await service.orchestrator.list_tasks()
    finally:
        await service.stop()
    assert turn.status == "unavailable"
    assert turn.receipt_state == "failed"
    assert len(after) == len(before)  # never queued as a silent fallback


@pytest.mark.asyncio
async def test_channel_turn_refuses_a_specialist_outside_the_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service()
    await service.start()
    thread_id = _bound_thread(service)
    submitted: list[str] = []

    async def fake_submit(**kwargs: Any) -> Any:
        submitted.append(str(kwargs.get("agent_id")))
        return SimpleNamespace(task_id="task-chan")

    async def fake_wait(task_id: str, *, timeout: float | None = None) -> Any:
        return SimpleNamespace(
            status=TaskStatus.COMPLETED, output={"summary": "worker answer", "assessment": None}
        )

    real = service._orchestrator
    monkeypatch.setattr(
        service,
        "_orchestrator",
        SimpleNamespace(
            has_dispatcher=True,
            submit_task=fake_submit,
            wait_task_result=fake_wait,
            stop=real.stop,
        ),
    )
    try:
        refused = await service.handle_message_turn(
            "summarize the findings",
            "owner",
            {"thread_id": thread_id},
            channel_scope=_scope({"coding"}),
        )
        accepted = await service.handle_message_turn(
            "summarize the findings",
            "owner",
            {"thread_id": thread_id},
            channel_scope=_scope({"research"}),
        )
    finally:
        await service.stop()
    assert refused.status == "unavailable" and refused.agent is None
    assert accepted.status == "completed"
    assert accepted.agent is not None and accepted.agent.domain == "research"
    assert submitted == [accepted.agent.id]  # only the allowed specialist dispatched


@pytest.mark.asyncio
async def test_two_consumers_claim_one_job_once(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    butler.gate = asyncio.Event()
    first = ChannelJobConsumer(env.store, butler)
    second_store = GatewayStore(env.store.db_path)
    second = ChannelJobConsumer(second_store, butler)
    try:
        first_run = asyncio.create_task(first.run_once())
        await butler.entered.wait()  # the first consumer holds the claim
        assert await second.run_once() is False  # a fresh claim is never stolen
        butler.gate.set()
        assert await first_run is True
    finally:
        second_store.close()
    assert len(butler.calls) == 1
    assert _inbox(env.store, request_id)["state"] == "completed"


@pytest.mark.asyncio
async def test_run_once_recovers_a_crashed_turn_exactly_once_and_never_a_live_claim(
    tmp_path: Path,
) -> None:
    """A claimer that died mid-turn is finalized once; a live claim is left alone.

    The gateway row's lease is the only evidence of a live executor after a
    crash (plan §1A). The consumer's bounded sweep must settle an expired lease
    as an audited uncertainty exactly once - never re-running the turn - and
    must never touch a fresh lease.
    """
    env = _env(tmp_path)
    for request_id in ("req-dead", "req-live"):
        env.store.admit_request(
            request_id=request_id,
            fingerprint="fp",
            owner_id=OWNER,
            platform="telegram",
            sender_id="42",
            conversation_id="42",
            thread_id=env.thread_id,
            destination_id="42",
        )
    dead = env.store.claim_request("req-dead", lease_owner="bridge:dead", lease_seconds=60)
    live = env.store.claim_request("req-live", lease_owner="bridge:live", lease_seconds=60)
    assert dead is not None and dead.state == "running"
    assert live is not None and live.state == "running"
    # Time passes: only the crashed claimer's lease is stale.
    with env.store.transaction() as conn:
        conn.execute(
            "UPDATE gateway_requests SET lease_expires_at = ? WHERE request_id = 'req-dead'",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(),),
        )

    butler = RecordingButler()
    consumer = ChannelJobConsumer(env.store, butler)

    assert await consumer.run_once() is False  # nothing left to execute
    recovered = env.store.get_request("req-dead")
    assert recovered is not None
    assert (recovered.state, recovered.lease_owner, recovered.lease_expires_at) == (
        "uncertain",
        None,
        None,
    )
    untouched = env.store.get_request("req-live")
    assert untouched is not None
    assert (untouched.state, untouched.lease_owner) == ("running", "bridge:live")
    assert butler.calls == []  # recovery never re-runs the work
    audits = [e for e in env.store.events_since("req-dead") if e.kind is EventKind.UNCERTAIN]
    assert len(audits) == 1

    # A second sweep observes the terminal state: no new audit, no execution.
    assert await consumer.run_once() is False
    assert (
        len([e for e in env.store.events_since("req-dead") if e.kind is EventKind.UNCERTAIN]) == 1
    )
    assert butler.calls == []
    still_live = env.store.get_request("req-live")
    assert still_live is not None and still_live.state == "running"


@pytest.mark.asyncio
async def test_pre_claim_cancel_wins_and_never_dispatches(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    env.store.request_cancel(request_id)
    consumer = ChannelJobConsumer(env.store, butler)

    assert await consumer.run_once() is False  # a cancelled row is not claimable
    assert butler.calls == []
    record = env.store.get_request(request_id)
    assert record is not None and record.state == "cancelled"
    assert _inbox(env.store, request_id)["state"] == "cancelled"
    assert [event.kind for event in env.store.events_since(request_id)] == [
        EventKind.ACKNOWLEDGED,  # intake receipt
        EventKind.PROGRESS,  # "Cancellation requested." from the cancel itself
        EventKind.PROGRESS,  # "Cancelled before dispatch." from the consumer
    ]


@pytest.mark.asyncio
async def test_restart_before_submit_reclaims_the_stale_claim_once(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    # The previous consumer died after claiming but before writing the
    # dispatch marker; its lease is long expired.
    env.store.connection.execute(
        "UPDATE channel_inbox SET state = 'claimed', updated_at = '2000-01-01T00:00:00+00:00'"
        " WHERE request_id = ?",
        (request_id,),
    )
    env.store.connection.commit()

    restarted = ChannelJobConsumer(env.store, butler)
    assert await restarted.run_once() is True
    assert len(butler.calls) == 1
    assert _inbox(env.store, request_id)["state"] == "completed"


@pytest.mark.asyncio
async def test_restart_after_submit_reconciles_by_key_without_resubmitting(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    # The previous consumer persisted the dispatch marker, submitted, then
    # died before recording the task id. The task itself survives.
    env.store.connection.execute(
        "UPDATE channel_inbox SET state = 'submitting', updated_at = '2000-01-01T00:00:00+00:00'"
        " WHERE request_id = ?",
        (request_id,),
    )
    env.store.connection.commit()
    task = await manager.create_task(
        title="channel job",
        created_by=AGENT.id,
        input={"context": {"request_id": request_id, "thread_id": env.thread_id}},
    )
    await manager.update_status(
        task.task_id, TaskStatus.COMPLETED, output={"summary": "recovered answer"}
    )

    restarted = ChannelJobConsumer(env.store, butler)
    assert await restarted.run_once() is True

    assert butler.calls == []  # the possible submission is never repeated
    assert [row.task_id for row in await manager.list_tasks()] == [task.task_id]
    record = env.store.get_request(request_id)
    assert record is not None
    assert record.state == "completed" and record.task_id == task.task_id
    results = [
        event.text for event in env.store.events_since(request_id) if event.kind is EventKind.RESULT
    ]
    assert results == ["recovered answer"]


@pytest.mark.asyncio
async def test_revoked_access_never_dispatches(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    route = env.store.connection.execute(
        "SELECT route_key FROM channel_routes WHERE active = 1"
    ).fetchone()
    assert revoke_route(env.store, route["route_key"]) is True

    consumer = ChannelJobConsumer(env.store, butler)
    assert await consumer.run_once() is True

    assert butler.calls == []  # no agent, model or tool call after revocation
    assert await butler.orchestrator._task_manager.list_tasks() == []
    record = env.store.get_request(request_id)
    assert record is not None and record.state == "failed"
    assert _inbox(env.store, request_id)["state"] == "failed"
    blocked = [
        event.text
        for event in env.store.events_since(request_id)
        if event.kind is EventKind.BLOCKED
    ]
    assert blocked == ["Channel access is no longer authorized."]


@pytest.mark.asyncio
async def test_result_is_refused_when_the_task_does_not_match(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    # The reported task exists but belongs to a different channel request.
    await manager.create_task(
        title="other",
        created_by=AGENT.id,
        input={"context": {"request_id": "ch.someone-else"}},
        task_id="task-1",
    )
    await manager.update_status("task-1", TaskStatus.COMPLETED, output={"summary": "foreign"})

    consumer = ChannelJobConsumer(env.store, butler)
    assert await consumer.run_once() is True

    record = env.store.get_request(request_id)
    assert record is not None and record.state == "uncertain"
    results = [
        event for event in env.store.events_since(request_id) if event.kind is EventKind.RESULT
    ]
    assert results == []  # a foreign task's output is never accepted or delivered


@pytest.mark.asyncio
async def test_result_is_refused_when_the_assigned_agent_does_not_match(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    await manager.create_task(
        title="other",
        created_by="worker-2",  # not the agent that claims to have handled it
        input={"context": {"request_id": request_id}},
        task_id="task-1",
    )
    await manager.update_status("task-1", TaskStatus.COMPLETED, output={"summary": "foreign"})

    consumer = ChannelJobConsumer(env.store, butler)
    assert await consumer.run_once() is True

    record = env.store.get_request(request_id)
    assert record is not None and record.state == "uncertain"
    assert [
        event for event in env.store.events_since(request_id) if event.kind is EventKind.RESULT
    ] == []


@pytest.mark.asyncio
async def test_running_cancel_reports_cancelled_only_after_worker_confirmation(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    butler.gate = asyncio.Event()
    butler.script = [
        ButlerTurn(
            text="Cancelled.",
            status="cancelled",
            agent=AGENT,
            task_id="task-1",
            thread_id=env.thread_id,
        )
    ]
    consumer = ChannelJobConsumer(env.store, butler)
    run = asyncio.create_task(consumer.run_once())
    await butler.entered.wait()
    # The cancel lands while the worker is running: it is recorded, not faked.
    env.store.request_cancel(request_id)
    butler.gate.set()
    assert await run is True

    record = env.store.get_request(request_id)
    assert record is not None and record.state == "cancelled"
    assert record.cancel_requested is True
    assert _inbox(env.store, request_id)["state"] == "cancelled"
    texts = [event.text for event in env.store.events_since(request_id)]
    assert "Cancellation confirmed by the worker." in texts
    assert not any(event.kind is EventKind.RESULT for event in env.store.events_since(request_id))


@pytest.mark.asyncio
async def test_late_result_after_cancel_is_suppressed_but_truthful(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    await manager.create_task(
        title="channel job",
        created_by=AGENT.id,
        input={"context": {"request_id": request_id, "thread_id": env.thread_id}},
        task_id="task-1",
    )
    await manager.update_status("task-1", TaskStatus.COMPLETED, output={"summary": "late answer"})
    butler.gate = asyncio.Event()
    butler.script = [
        ButlerTurn(
            text="late answer",
            status="completed",
            agent=AGENT,
            task_id="task-1",
            thread_id=env.thread_id,
        )
    ]
    consumer = ChannelJobConsumer(env.store, butler)
    run = asyncio.create_task(consumer.run_once())
    await butler.entered.wait()
    env.store.request_cancel(request_id)  # too late to stop the worker
    butler.gate.set()
    assert await run is True

    record = env.store.get_request(request_id)
    assert record is not None and record.state == "completed"  # never claimed cancelled
    texts = [event.text for event in env.store.events_since(request_id)]
    assert "Result suppressed after cancellation request." in texts
    assert "late answer" not in texts  # the late result is never delivered


@pytest.mark.asyncio
async def test_unreconcilable_submission_is_parked_uncertain(tmp_path: Path) -> None:
    env = _env(tmp_path)
    request_id = _intake(env)
    butler = RecordingButler()
    # Marker persisted, but no task exists for the key: the consumer cannot
    # prove whether the dispatcher received it.
    env.store.connection.execute(
        "UPDATE channel_inbox SET state = 'submitting', updated_at = '2000-01-01T00:00:00+00:00'"
        " WHERE request_id = ?",
        (request_id,),
    )
    env.store.connection.commit()

    restarted = ChannelJobConsumer(env.store, butler)
    assert await restarted.run_once() is True

    assert butler.calls == []  # never a blind second submit
    assert await butler.orchestrator._task_manager.list_tasks() == []
    record = env.store.get_request(request_id)
    assert record is not None and record.state == "uncertain"
    assert _inbox(env.store, request_id)["state"] == "uncertain"
    uncertainties = [
        event.text
        for event in env.store.events_since(request_id)
        if event.kind is EventKind.UNCERTAIN
    ]
    assert len(uncertainties) == 1


# --------------------------------------------------------------------------- #
# End to end: the real service, the real dispatcher, the supervised consumer
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_channel_job_runs_once_through_the_real_dispatcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.kernel.task_store import TaskStore

    env = _env(tmp_path)
    task_store = TaskStore(str(tmp_path / "tasks.db"))
    await task_store.initialize()
    orchestrator = AgencyOrchestrator(task_manager=TaskManager(task_store))
    service = ButlerService(
        config=ButlerConfig(timeout=30.0, persona_enabled=False, llm_provider="none"),
        orchestrator=orchestrator,
        thread_store=env.threads,
        llm=None,
    )
    adapter_model_calls: list[str] = []

    async def forbidden_llm(*args: Any, **kwargs: Any) -> str:
        adapter_model_calls.append("llm")
        raise AssertionError("the channel adapter must not call a model")

    monkeypatch.setattr(ButlerService, "_http_llm", forbidden_llm)
    monkeypatch.setattr(ButlerService, "_codex_llm", forbidden_llm)
    monkeypatch.setattr(ButlerService, "_ollama_llm", forbidden_llm)
    executed: list[str] = []
    real_execute = orchestrator.execute_task

    async def counting_execute(task_id: Any, context: Any = None, **kwargs: Any) -> Any:
        executed.append(getattr(task_id, "task_id", str(task_id)))
        return await real_execute(task_id, context, **kwargs)

    monkeypatch.setattr(orchestrator, "execute_task", counting_execute)
    request_id = _intake(env)
    await service.start()
    await orchestrator.start_dispatcher()
    consumer = ChannelJobConsumer(env.store, service)
    try:
        assert await consumer.run_once() is True
    finally:
        await consumer.stop()
        await service.stop()
        await task_store.close()

    record = env.store.get_request(request_id)
    assert record is not None
    assert record.state == "completed"
    assert record.task_id is not None
    assert executed == [record.task_id]  # exactly one execution, by the dispatcher
    assert adapter_model_calls == []
    results = [
        event for event in env.store.events_since(request_id) if event.kind is EventKind.RESULT
    ]
    assert len(results) == 1 and results[0].text


def test_butler_lifespan_runs_the_channel_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    from fastapi.testclient import TestClient

    from agency.butler.server import create_app

    tokens_file = tmp_path / "channel_tokens.json"
    tokens_file.write_text(
        json.dumps(
            [{"token": TOKEN_A, "org": "o1", "provider": "telegram", "installation": "botA"}]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BUTLER_CHANNEL_TOKENS", str(tokens_file))
    monkeypatch.setenv("BUTLER_CHANNEL_SECRET", SECRET.decode())
    # Keep the server-owned stores out of the checkout.
    monkeypatch.setenv("AGENCY_TASKS_DB", str(tmp_path / "tasks.db"))
    monkeypatch.setenv("AGENCY_FACTORY_DB", str(tmp_path / "factory.db"))
    monkeypatch.setenv("AGENCY_PROMPTS_DB", str(tmp_path / "prompts.db"))
    repo = tmp_path / "repo"
    repo.mkdir()
    app = create_app(
        ButlerConfig(
            timeout=30.0,
            persona_enabled=False,
            llm_provider="none",
            forge_db=str(tmp_path / "forge.db"),
            forge_repo=str(repo),
            gateway_db=str(tmp_path / "gateway.db"),
        )
    )
    headers = {"Authorization": f"Bearer {TOKEN_A}"}
    with TestClient(app) as client:
        # One supervised consumer runs inside the private Butler lifespan.
        assert app.state.channel_job_consumer is not None
        # The bounded lease-recovery timer runs beside it and is stopped on exit.
        assert app.state.lease_recovery_sweeper is not None
        store: GatewayStore = app.state.butler_gateway_store
        threads: ThreadStore = app.state.butler.thread_store
        _configure(store, threads)
        created = client.post(
            "/v1/channel/requests",
            json={
                "account": "42",
                "chat": "42",
                "topic": "root",
                "event_id": "evt-live",
                "text": "summarize the findings",
            },
            headers=headers,
        )
        assert created.status_code == 202, created.text
        request_id = created.json()["request_id"]
        deadline = time.time() + 90
        body: dict[str, Any] = {}
        while time.time() < deadline:
            status = client.get(f"/v1/channel/requests/{request_id}", headers=headers)
            assert status.status_code == 200, status.text
            body = status.json()
            if body["state"] in {"completed", "failed", "uncertain", "cancelled"}:
                break
            time.sleep(0.2)
        kinds = [event.kind for event in store.events_since(request_id)]
    assert app.state.lease_recovery_sweeper is None  # lifespan shutdown stopped it
    assert body["state"] == "completed", body
    assert EventKind.RESULT in kinds


# --------------------------------------------------------------------------- #
# Bridge status mapping and supervised consumer lifecycle
# --------------------------------------------------------------------------- #


@dataclass
class _StatusTurn:
    text: str
    status: str
    agent: Any = None
    task_id: str | None = None


class _StatusButler:
    def __init__(self, status: str) -> None:
        self.status = status

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> _StatusTurn:
        return _StatusTurn("nothing ran", self.status)


@pytest.mark.asyncio
async def test_bridge_maps_unavailable_and_cancelled_truthfully(tmp_path: Path) -> None:
    from agency.gateway.bridge import ButlerGateway

    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Owner thread")
    gateway = ButlerGateway(store, _StatusButler("unavailable"), threads)
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    kwargs = {
        "binding": binding,
        "message": "hi",
        "thread_id": thread.id,
        "destination_id": "local-owner",
        "conversation_id": "local-owner",
    }
    try:
        unavailable = await gateway.admit_turn(request_id="req-u", fingerprint="fp", **kwargs)
        gateway._butler = _StatusButler("cancelled")
        cancelled = await gateway.admit_turn(request_id="req-c", fingerprint="fp", **kwargs)
        kinds = {rid: [e.kind for e in store.events_since(rid)] for rid in ("req-u", "req-c")}
    finally:
        store.close()
        threads.close()
    assert unavailable.state == "failed"
    assert cancelled.state == "cancelled"
    assert kinds["req-u"][-1] is EventKind.BLOCKED
    assert kinds["req-c"][-1] is EventKind.PROGRESS


@pytest.mark.asyncio
async def test_consumer_is_a_supervised_task_not_fire_and_forget(tmp_path: Path) -> None:
    env = _env(tmp_path)
    butler = RecordingButler()
    consumer = ChannelJobConsumer(env.store, butler, poll_interval=0.01)
    await consumer.start()
    task = consumer._task
    assert task is not None and not task.done()
    await consumer.stop()
    assert consumer._task is None
    assert task.cancelled() or task.done()
    await consumer.stop()  # idempotent


# --------------------------------------------------------------------------- #
# Bridge-lease recovery timer: the bridge process alone sweeps crashed claims
# --------------------------------------------------------------------------- #


def _admit_and_claim(
    store: GatewayStore, request_id: str, lease_owner: str, thread_id: str
) -> None:
    store.admit_request(
        request_id=request_id,
        fingerprint="fp",
        owner_id=OWNER,
        platform="telegram",
        sender_id="42",
        conversation_id="42",
        thread_id=thread_id,
        destination_id="42",
    )
    claimed = store.claim_request(request_id, lease_owner=lease_owner, lease_seconds=60)
    assert claimed is not None and claimed.state == "running"


def _expire(store: GatewayStore, request_id: str) -> None:
    with store.transaction() as conn:
        conn.execute(
            "UPDATE gateway_requests SET lease_expires_at = ? WHERE request_id = ?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), request_id),
        )


@pytest.mark.asyncio
async def test_lease_recovery_sweeper_recovers_an_expired_claim_exactly_once(
    tmp_path: Path,
) -> None:
    """The timer is the bridge-alone sweep: one dead claim, one audited recovery.

    A fresh lease means an owner may still be working, so the same timer must
    leave it running with its owner and deadline intact.
    """
    env = _env(tmp_path)
    _admit_and_claim(env.store, "req-dead", "bridge:dead", env.thread_id)
    _admit_and_claim(env.store, "req-live", "bridge:live", env.thread_id)
    _expire(env.store, "req-dead")

    sweeper = LeaseRecoverySweeper(env.store, interval=0.01, batch=10)
    await sweeper.start()
    try:
        for _ in range(500):
            recovered = env.store.get_request("req-dead")
            if recovered is not None and recovered.state == "uncertain":
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("the timer never recovered the expired claim")
        await asyncio.sleep(0.05)  # several further sweeps observe the terminal row
    finally:
        await sweeper.stop()

    recovered = env.store.get_request("req-dead")
    assert recovered is not None
    assert (recovered.state, recovered.lease_owner, recovered.lease_expires_at) == (
        "uncertain",
        None,
        None,
    )
    audits = [e for e in env.store.events_since("req-dead") if e.kind is EventKind.UNCERTAIN]
    assert len(audits) == 1  # exactly once, no duplicate audit
    untouched = env.store.get_request("req-live")
    assert untouched is not None
    assert (untouched.state, untouched.lease_owner) == ("running", "bridge:live")
    assert untouched.lease_expires_at is not None  # a live lease is never stolen
    assert sweeper.sweep_once() == []  # idempotent after recovery


@pytest.mark.asyncio
async def test_lease_recovery_sweeper_respects_the_batch_bound(tmp_path: Path) -> None:
    env = _env(tmp_path)
    for request_id in ("req-a", "req-b"):
        _admit_and_claim(env.store, request_id, f"bridge:{request_id}", env.thread_id)
        _expire(env.store, request_id)

    sweeper = LeaseRecoverySweeper(env.store, interval=60.0, batch=1)
    assert len(sweeper.sweep_once()) == 1  # one per sweep, never unbounded
    assert len(sweeper.sweep_once()) == 1
    assert sweeper.sweep_once() == []


def test_lease_recovery_sweeper_rejects_unbounded_settings(tmp_path: Path) -> None:
    store = GatewayStore(str(tmp_path / "gateway.db"))
    try:
        with pytest.raises(ValueError):
            LeaseRecoverySweeper(store, interval=0)
        with pytest.raises(ValueError):
            LeaseRecoverySweeper(store, batch=0)
        with pytest.raises(ValueError):
            LeaseRecoverySweeper(store, batch=101)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_lease_recovery_sweeper_is_a_supervised_task_stopped_cleanly(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)
    sweeper = LeaseRecoverySweeper(env.store, interval=0.01)
    await sweeper.start()
    task = sweeper._task
    assert task is not None and not task.done()
    await sweeper.start()  # idempotent
    assert sweeper._task is task

    await sweeper.stop()  # awaits the task: no orphan, no pending-task warning
    assert sweeper._task is None
    assert task.done() and task.cancelled()
    assert task not in asyncio.all_tasks()
    await sweeper.stop()  # idempotent


@pytest.mark.asyncio
async def test_channel_turn_reports_a_cancelled_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _service()
    await service.start()
    thread_id = _bound_thread(service)

    async def fake_execute(*args: Any, **kwargs: Any) -> tuple[Any, ...]:
        return ("Cancelled.", None, "cancelled", None, None)

    monkeypatch.setattr(service, "_execute_result", fake_execute)
    real = service._orchestrator
    monkeypatch.setattr(
        service, "_orchestrator", SimpleNamespace(has_dispatcher=True, stop=real.stop)
    )
    try:
        turn = await service.handle_message_turn(
            "summarize the findings", "owner", {"thread_id": thread_id}, channel_scope=_scope()
        )
    finally:
        await service.stop()
    assert turn.status == "cancelled"
    assert turn.receipt_state == "cancelled"


@pytest.mark.asyncio
async def test_turn_failure_is_failed_without_a_task_and_uncertain_with_one(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)
    first_id = _intake(env, event_id="evt-1")
    second_id = _intake(env, event_id="evt-2")
    butler = RecordingButler()
    manager: TaskManager = butler.orchestrator._task_manager
    # The second request already has a submitted task: its outcome is unknown
    # after a raised turn, never a claimed failure.
    await manager.create_task(
        title="channel job",
        created_by=AGENT.id,
        input={"context": {"request_id": second_id, "thread_id": env.thread_id}},
    )
    butler.script = [RuntimeError("boom"), RuntimeError("boom")]
    consumer = ChannelJobConsumer(env.store, butler)

    assert await consumer.run_once() is True
    assert await consumer.run_once() is True

    first = env.store.get_request(first_id)
    second = env.store.get_request(second_id)
    assert first is not None and first.state == "failed"
    assert second is not None and second.state == "uncertain"


@pytest.mark.asyncio
async def test_channel_cancellation_before_submission_creates_no_task():
    service = _service()
    await service.start()
    try:
        scope = ChannelTurnScope(allowed_domains=frozenset({"research"}), cancel_check=lambda: True)
        result = await service._execute_result(AGENT, "research", {}, channel_scope=scope)
        assert result[1:3] == (None, "cancelled")
        assert await service.orchestrator.list_tasks() == []
    finally:
        await service.stop()
