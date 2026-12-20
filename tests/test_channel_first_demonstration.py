"""First demonstration: one verified channel turn, end to end and offline.

The §09 demonstration narrowed to its first turn: a Telegram update is
verified by the poller handler, admitted through the real private channel
ingress over the real Butler HTTP app and SQLite ledger, executed exactly once
by a deterministic worker stand-in, and its result is delivered back to the
channel and acknowledged against a matching receipt. Only network boundaries
are faked (the Bot API send and the ASGI transport); no live provider is
contacted.

Live qualification remains owner-only and is NOT run here: a real Telegram
bot (getMe, polling, sendMessage), a real model-backed specialist, and the
production deployment's credentials and hosts.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agency.butler.config import ButlerConfig
from agency.butler.server import create_app
from agency.butler.service import ButlerService, ButlerTurn
from agency.butler.threads import ThreadStore
from agency.gateway.bridge import ButlerGateway
from agency.gateway.channel_ingress import InstallationCredential, InstallationRegistry
from agency.gateway.channel_jobs import ChannelJobConsumer
from agency.gateway.contract import EventKind, GatewayStore
from agency.gateway.profiles import (
    ChannelConfigSpec,
    account_key,
    apply_channel_config,
    approve_account,
    register_workspace_thread,
)
from agency.kernel.identity import Agent
from agency.kernel.tasks import TaskManager, TaskStatus
from agency.orchestrator import AgencyOrchestrator
from agency.telegram.config import TelegramConfig
from agency.telegram.gateway_client import ChannelGatewayClient
from agency.telegram.handler import TelegramHandler

SECRET = b"fixture-secret"
TOKEN_A = "installation-token-bot-a-0000000001"
OWNER = "o1.p1"
ACCOUNT = 42
ANSWER = "The findings are in section 3."
AGENT = Agent(id="worker-1", name="worker", domain="research")


class _FakeWorker:
    """Deterministic specialist stand-in: one real task, one answer, no model.

    It writes the task into the real Butler task ledger so the consumer's own
    attribution check (assigned agent and request id) is what accepts the
    result - the fake never decides that itself.
    """

    def __init__(self, task_manager: TaskManager) -> None:
        self.orchestrator = SimpleNamespace(_task_manager=task_manager)
        self.turns: list[dict[str, Any]] = []

    async def handle_message_turn(
        self, message: str, sender: str, context: dict[str, Any], **kwargs: Any
    ) -> ButlerTurn:
        self.turns.append(
            {"message": message, "sender": sender, "context": dict(context), **kwargs}
        )
        manager: TaskManager = self.orchestrator._task_manager
        task = await manager.create_task(
            title="channel job",
            created_by=AGENT.id,
            input={"context": dict(context)},
        )
        await manager.update_status(task.task_id, TaskStatus.COMPLETED, output={"summary": ANSWER})
        scope = kwargs.get("channel_scope")
        if scope is not None and scope.on_submitted is not None:
            scope.on_submitted(task.task_id)
        return ButlerTurn(
            text=ANSWER,
            status="completed",
            agent=AGENT,
            task_id=task.task_id,
            thread_id=context.get("thread_id"),
        )


def _update(update_id: int = 10, text: str = "summarize the findings") -> dict[str, Any]:
    """One provider-verified private text update (the poller's input)."""
    return {
        "update_id": update_id,
        "message": {
            "from": {"id": ACCOUNT},
            "chat": {"id": ACCOUNT, "type": "private"},
            "text": text,
        },
    }


@pytest.mark.asyncio
async def test_one_verified_turn_runs_once_and_delivers_a_matching_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = GatewayStore(str(tmp_path / "gateway.db"))
    threads = ThreadStore(str(tmp_path / "threads.db"))
    service = ButlerService(
        config=ButlerConfig(timeout=30.0, persona_enabled=False, llm_provider="none"),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
        thread_store=threads,
        llm=None,
    )
    app = create_app()
    app.state.butler = service
    app.state.butler_gateway_store = store
    app.state.channel_secret = SECRET
    app.state.channel_installation_registry = InstallationRegistry(
        [(TOKEN_A, InstallationCredential(org="o1", provider="telegram", installation="botA"))]
    )
    workspace = threads.create_workspace(OWNER, "Private")
    thread = threads.create_thread(OWNER, workspace.id, "Home")
    register_workspace_thread(
        store, org="o1", workspace="private", owner_id=OWNER, thread_id=thread.id
    )
    store.bind_account(
        OWNER, "telegram", account_key(SECRET, "o1", "telegram", "botA", str(ACCOUNT)), "botA"
    )
    approve_account(
        store,
        SECRET,
        org="o1",
        provider="telegram",
        installation="botA",
        account=str(ACCOUNT),
        owner_id=OWNER,
        approved_by="operator",
    )
    apply_channel_config(
        store,
        ChannelConfigSpec.model_validate(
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
                        "account": str(ACCOUNT),
                        "chat": str(ACCOUNT),
                        "topic": "root",
                        "profile": "home",
                        "owner": OWNER,
                        "thread": thread.id,
                    },
                ),
            }
        ),
        secret=SECRET,
        apply=True,
    )

    # The connector is the real Telegram channel client; the provider event is
    # the fixture update. Only the Bot API send is recorded instead of sent.
    connector = ChannelGatewayClient(
        base_url="http://butler", token=TOKEN_A, transport=httpx.ASGITransport(app=app)
    )
    handler = TelegramHandler(
        TelegramConfig(bot_token="test", beta_mode=False, allowed_user_ids=[ACCOUNT]),
        channel=connector,
    )
    sent: list[tuple[Any, str]] = []

    async def record_send(chat_id: Any, text: str, **_kwargs: Any) -> dict[str, Any]:
        sent.append((chat_id, text))
        return {}

    monkeypatch.setattr(handler._adapter, "send_message", record_send)
    worker = _FakeWorker(service.orchestrator._task_manager)
    try:
        # 1. One verified inbound turn is admitted through the ingress.
        update = _update()
        first = await handler.handle_update(update)
        assert first["status"] == "ok", first
        request_id = first["request_id"]
        # The poller's receipt is a short reference, never the worker answer.
        assert sent == [(ACCOUNT, f"Accepted. Ref: {request_id}")]
        record = store.get_request(request_id)
        assert record is not None
        # Identity came from the installation credential and the route, not
        # from anything in the update payload.
        assert (record.installation_id, record.thread_id, record.owner_id) == (
            "botA",
            thread.id,
            OWNER,
        )

        # A crash-replayed update returns the same receipt and one job only.
        replay = await handler.handle_update(update)
        assert replay["request_id"] == request_id
        inbox = store.connection.execute("SELECT * FROM channel_inbox").fetchall()
        assert len(inbox) == 1

        # 2. The admitted job is executed exactly once by the fake worker.
        consumer = ChannelJobConsumer(store, worker)
        assert await consumer.run_once() is True
        assert await consumer.run_once() is False
        assert len(worker.turns) == 1
        tasks = await worker.orchestrator._task_manager.list_tasks()
        assert len(tasks) == 1
        task = tasks[0]
        assert task.status is TaskStatus.COMPLETED
        # The route profile - not the message - decided the worker's bounds.
        scope = worker.turns[0]["channel_scope"]
        assert (scope.allowed_domains, scope.tone) == (frozenset({"research"}), "warm")

        # 3. The result is delivered back to the channel and acknowledged.
        bridge = ButlerGateway(store, worker, threads)
        binding = bridge.resolve(
            "telegram",
            account_key(SECRET, "o1", "telegram", "botA", str(ACCOUNT)),
            "botA",
        )
        pending = bridge.pending_events(binding, request_id, record.destination)
        assert [event.kind for event in pending] == [EventKind.ACKNOWLEDGED, EventKind.RESULT]
        result = pending[-1]
        assert (result.text, result.task_id) == (ANSWER, task.task_id)
        for event in pending:
            await handler._adapter.send_message(ACCOUNT, event.text)
            bridge.acknowledge_delivery(binding, request_id, record.destination, event.sequence)
        # Delivered once: nothing is pending for a second send.
        assert bridge.pending_events(binding, request_id, record.destination) == []
        assert store.last_acknowledged(request_id, record.destination) == result.sequence
        assert sent[-1] == (ACCOUNT, ANSWER)

        # 4. The installation-scoped receipt matches what was delivered.
        receipt = await connector.read_request(request_id)
        assert receipt["request_id"] == request_id
        assert receipt["thread_id"] == thread.id
        assert receipt["state"] == "completed"
        assert receipt["task_id"] == task.task_id
        assert receipt["last_verified_step"] == result.text
        assert receipt["last_sequence"] == result.sequence

        # Nothing remains to execute or deliver.
        assert await consumer.run_once() is False
        assert len(await worker.orchestrator._task_manager.list_tasks()) == 1
    finally:
        await connector.close()
        await handler.close()
        threads.close()
        store.close()
