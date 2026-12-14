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
from agency.gateway.bridge import ButlerGateway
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
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()
