"""B-3: Butler chat -> Forge draft -> explicit confirm -> exactly one job.

Router intents are deterministic: a build/create request naming a product
(tool/app/...) is a forge draft, plain debug stays coding, and ship/deploy/
release is a decision-required release intent (never a draft, never executed).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
import pytest_asyncio

from agency.butler.config import ButlerConfig
from agency.butler.router import MessageRouter
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.forge.orchestration import JobState
from agency.gateway.bridge import ButlerGateway, ForgeDraft
from agency.gateway.contract import EventKind, GatewayStore
from agency.orchestrator import AgencyOrchestrator
from agency.prototype.forge_api import ForgeGateway

# ------------------------------------------------------------------ #
# Router intents
# ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    "message",
    [
        "build me a weather tool",
        "build a weather tool",
        "create a dashboard app",
        "make me a reporting tool",
        "build me a weather tool that fixes bug reports",
    ],
)
def test_build_request_with_product_noun_is_forge_draft(message: str) -> None:
    assert MessageRouter().detect_domain(message) == "forge-draft"


@pytest.mark.parametrize(
    "message",
    [
        "fix the bug in checkout",
        "coding task: fix bug",
        "write code to implement the refactor",
        "implement a feature",
    ],
)
def test_plain_coding_debug_stays_coding(message: str) -> None:
    assert MessageRouter().detect_domain(message) == "coding"


@pytest.mark.parametrize(
    "message",
    [
        "ship my app",
        "deploy my app",
        "release the app",
        "ship it",
    ],
)
def test_ship_deploy_release_is_release_intent_not_draft(message: str) -> None:
    assert MessageRouter().detect_domain(message) == "forge-release"


def test_release_intent_takes_precedence_over_draft() -> None:
    # Ambiguous build+ship: fail safe to decision-required, draft nothing.
    assert MessageRouter().detect_domain("build a weather tool and ship my app") == "forge-release"


def test_build_without_product_noun_is_not_a_forge_draft() -> None:
    assert MessageRouter().detect_domain("build a feature") != "forge-draft"


def test_existing_domains_unchanged() -> None:
    router = MessageRouter()
    assert router.detect_domain("scan for vulnerabilities and exploits") == "security"
    assert router.detect_domain("please remember what we discussed") == "memory"
    assert router.detect_domain("xyzzy qwerty") is None


# ------------------------------------------------------------------ #
# Service turns (unwired Butler fails closed: nothing executed)
# ------------------------------------------------------------------ #


@pytest_asyncio.fixture
async def service() -> AsyncGenerator[ButlerService]:
    svc = ButlerService(
        config=ButlerConfig(), orchestrator=AgencyOrchestrator(memory_db_path=":memory:")
    )
    await svc.start()
    try:
        yield svc
    finally:
        await svc.stop()


@pytest.mark.asyncio
async def test_release_turn_is_decision_required_and_executes_nothing(
    service: ButlerService,
) -> None:
    before = await service.orchestrator.list_tasks()
    turn = await service.handle_message_turn("ship my app", "tester", {})
    assert "decision required" in turn.text.lower()
    assert "nothing" in turn.text.lower()
    assert turn.task_id is None
    assert turn.forge_draft is None
    after = await service.orchestrator.list_tasks()
    assert len(after) == len(before)


@pytest.mark.asyncio
async def test_coding_debug_turn_still_executes(service: ButlerService) -> None:
    before = await service.orchestrator.list_tasks()
    turn = await service.handle_message_turn("fix the bug in checkout", "tester", {})
    assert turn.text
    assert turn.forge_draft is None
    after = await service.orchestrator.list_tasks()
    assert len(after) == len(before) + 1


@pytest.mark.asyncio
async def test_draft_intent_without_forge_gateway_submits_nothing(
    service: ButlerService,
) -> None:
    before = await service.orchestrator.list_tasks()
    turn = await service.handle_message_turn("build me a weather tool", "tester", {})
    assert "not submitted" in turn.text.lower()
    assert turn.task_id is None
    assert turn.forge_draft is None
    after = await service.orchestrator.list_tasks()
    assert len(after) == len(before)


# ------------------------------------------------------------------ #
# Wired journey: gateway admit -> Butler draft turn -> confirm(s)
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_chat_draft_then_confirm_queues_exactly_one_forge_job(
    tmp_path: Path,
) -> None:
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    repo = tmp_path / "repo"
    repo.mkdir()
    forge = ForgeGateway(tmp_path / "forge.db", repo)
    svc = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads,
    )
    gateway = ButlerGateway(store, svc, threads)
    svc.attach_forge_gateway(gateway, forge)
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Weather tool")
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    try:
        receipt = await gateway.admit_turn(
            binding=binding,
            message="build me a weather tool",
            request_id="req-weather",
            fingerprint="fp-1",
            thread_id=thread.id,
            destination_id="local-owner",
            conversation_id="local-owner",
        )
        # Structured draft summary, explicit confirm semantics, no job yet.
        assert "Product: weather tool" in receipt.reply_text
        assert "User goal:" in receipt.reply_text
        assert "Assumptions:" in receipt.reply_text
        assert "Acceptance criteria:" in receipt.reply_text
        assert "Unresolved decision:" in receipt.reply_text
        assert "Confirm to submit" in receipt.reply_text
        assert receipt.task_id is None
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
        events = store.events_since("req-weather")
        decision = next(e for e in events if e.kind is EventKind.DECISION_NEEDED)
        assert decision.published is False
        assert not any(e.text.startswith("Forge job queued:") for e in events)

        # Separate explicit confirm action queues exactly one job.
        result = svc.confirm_forge_draft(binding, "req-weather")
        assert result["replayed"] is False
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
        job_id = jobs[0][0].job_id

        # Double-confirm (bounced connection replay) still queues one job.
        replay = svc.confirm_forge_draft(binding, "req-weather")
        assert replay["replayed"] is True
        assert replay["job"]["job_id"] == job_id
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
        assert forge._ops.get(job_id).job_id == job_id
        # B-3 payload scope: a product draft is code work. On this base a
        # code job with no contract blocks at dispatch awaiting one (it must
        # never run as a docs job).
        queued = forge._ops.get(job_id)
        assert queued.scope == "code"
        blocked = forge._ops.dispatch_next()
        assert blocked is not None
        assert blocked.state is JobState.BLOCKED
        assert "contract" in (blocked.failure_detail or "").lower()
        assert forge._ops.get(job_id).state is JobState.BLOCKED
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


# ------------------------------------------------------------------ #
# Payload scope derivation (build/product -> code, other -> docs)
# ------------------------------------------------------------------ #


def _draft(product: str, goal: str) -> ForgeDraft:
    return ForgeDraft(
        request_id="req-scope",
        product=product,
        user_goal=goal,
        assumptions=("a",),
        acceptance=("b",),
        decision="d",
    )


@pytest.mark.parametrize(
    "product,goal",
    [
        ("weather tool", "build me a weather tool"),
        ("dashboard app", "create a dashboard app"),
        ("reporting tool", "make me a reporting tool"),
        ("cli", "build a cli"),
        ("website project", "build a website project"),
    ],
)
def test_product_draft_payload_scope_is_code(product: str, goal: str) -> None:
    assert _draft(product, goal).payload()["scope"] == "code"


@pytest.mark.parametrize(
    "product,goal",
    [
        ("documentation update", "update the docs"),
        ("release notes", "write the release notes"),
    ],
)
def test_non_product_draft_payload_scope_is_docs(product: str, goal: str) -> None:
    assert _draft(product, goal).payload()["scope"] == "docs"


# ------------------------------------------------------------------ #
# Wired helpers for owner-check / error / binding tests
# ------------------------------------------------------------------ #


async def _wired(tmp_path: Path):  # type: ignore[no-untyped-def]
    threads = ThreadStore(str(tmp_path / "threads.db"))
    store = GatewayStore(str(tmp_path / "gateway.db"))
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    forge = ForgeGateway(tmp_path / "forge.db", repo)
    svc = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads,
    )
    gateway = ButlerGateway(store, svc, threads)
    svc.attach_forge_gateway(gateway, forge)
    workspace = threads.create_workspace("owner-1", "Personal")
    thread = threads.create_thread("owner-1", workspace.id, "Weather tool")
    gateway.configure_local_owner("owner-1", thread.id, "local-owner")
    binding = gateway.resolve("local", "owner-1", "local")
    return svc, gateway, store, forge, threads, binding


def _admit_record(store: GatewayStore, request_id: str) -> None:
    store.admit_request(
        request_id=request_id,
        fingerprint=f"fp-{request_id}",
        owner_id="owner-1",
        platform="local",
        sender_id="owner-1",
        conversation_id="local-owner",
        thread_id="thread-1",
        destination_id="local-owner",
    )


@pytest.mark.asyncio
async def test_draft_turn_from_non_owner_fails_closed_without_ledger_append(
    tmp_path: Path,
) -> None:
    svc, _gateway, store, forge, threads, _binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-owner")
        before = store.events_since("req-owner")
        turn = await svc.handle_message_turn(
            "build me a weather tool", "owner-2", {"request_id": "req-owner"}
        )
        assert turn.forge_draft is None
        assert "not created" in turn.text.lower()
        assert "not submitted" in turn.text.lower()
        # No DECISION_NEEDED (or any event) was appended for the stranger.
        assert store.events_since("req-owner") == before
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_draft_failure_is_fail_closed_reply_not_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, gateway, store, forge, threads, _binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-boom")

        def _boom(*_args: object) -> ForgeDraft:
            raise RuntimeError("secret draft failure text")

        monkeypatch.setattr(gateway, "draft_forge_work", _boom)
        before = store.events_since("req-boom")
        turn = await svc.handle_message_turn(
            "build me a weather tool", "owner-1", {"request_id": "req-boom"}
        )
        assert turn.forge_draft is None
        assert turn.status == "failed"
        assert "Forge draft not created (not submitted)" in turn.text
        assert "secret" not in turn.text.lower()
        assert store.events_since("req-boom") == before
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_confirm_submits_draft_bound_to_its_decision_sequence(tmp_path: Path) -> None:
    svc, gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-bind")
        first = await svc.handle_message_turn(
            "build me a weather tool", "owner-1", {"request_id": "req-bind"}
        )
        assert first.forge_draft is not None
        second = await svc.handle_message_turn(
            "build a reporting tool", "owner-1", {"request_id": "req-bind"}
        )
        assert second.forge_draft is not None
        decisions = [
            e for e in store.events_since("req-bind") if e.kind is EventKind.DECISION_NEEDED
        ]
        assert len(decisions) == 2
        first_seq, second_seq = decisions[0].sequence, decisions[1].sequence

        # A different owner's confirm cannot spend this owner's draft.
        store.bind_account("owner-2", "local", "owner-2", "local")
        stranger = gateway.resolve("local", "owner-2", "local")
        with pytest.raises(ValueError, match="unknown forge draft"):
            svc.confirm_forge_draft(stranger, "req-bind")
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []

        result = svc.confirm_forge_draft(binding, "req-bind")
        assert result["replayed"] is False
        # The approved sequence is the one tied to the submitted (latest)
        # draft snapshot, not merely the first decision event.
        after = {
            e.sequence: e.published
            for e in store.events_since("req-bind")
            if e.kind is EventKind.DECISION_NEEDED
        }
        assert after[second_seq] is True
        assert after[first_seq] is False
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
        assert "reporting tool" in jobs[0][0].title.lower()
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


# ------------------------------------------------------------------ #
# Production composition: prototype create_app wires the forge gateway
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_production_create_app_wires_forge_gateway_end_to_end(
    tmp_path: Path,
) -> None:
    from agency.prototype.app import create_app

    threads = ThreadStore(str(tmp_path / "threads.db"))
    repo = tmp_path / "repo"
    repo.mkdir()
    svc = ButlerService(
        config=ButlerConfig(),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        thread_store=threads,
    )
    app = create_app(svc, forge_db=tmp_path / "forge.db", forge_repo=repo)
    gateway = app.state.butler_gateway
    forge = app.state.forge_gateway
    try:
        assert gateway is not None
        assert isinstance(forge, ForgeGateway)
        assert svc._forge_gateway is gateway
        assert svc._forge_job_gateway is forge
        workspace = threads.create_workspace("owner-1", "Personal")
        thread = threads.create_thread("owner-1", workspace.id, "Weather tool")
        gateway.configure_local_owner("owner-1", thread.id, "local-owner")
        binding = gateway.resolve("local", "owner-1", "local")
        receipt = await gateway.admit_turn(
            binding=binding,
            message="build me a weather tool",
            request_id="req-comp",
            fingerprint="fp-comp-1",
            thread_id=thread.id,
            destination_id="local-owner",
            conversation_id="local-owner",
        )
        # Wired in production composition: a draft is created, not the
        # unwired fail-closed reply.
        assert "Forge draft created (not submitted)" in receipt.reply_text
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []

        result = svc.confirm_forge_draft(binding, "req-comp")
        assert result["replayed"] is False
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
        job_id = jobs[0][0].job_id

        replay = svc.confirm_forge_draft(binding, "req-comp")
        assert replay["replayed"] is True
        assert replay["job"]["job_id"] == job_id
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
    finally:
        await svc.stop()
        if isinstance(forge, ForgeGateway):
            forge.close()
        app.state.butler_gateway_store.close()
        threads.close()
