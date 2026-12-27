"""B-3: Butler chat -> Forge draft -> explicit confirm -> exactly one job.

Router intents are deterministic: a build/create request naming a product
(tool/app/...) is a forge draft, plain debug stays coding, and ship/deploy/
release is a decision-required release intent (never a draft, never executed).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from agency.butler.config import ButlerConfig
from agency.butler.router import FORGE_DRAFT_DOMAIN, FORGE_RELEASE_DOMAIN, MessageRouter
from agency.butler.service import ButlerService, ChannelTurnScope
from agency.butler.threads import ThreadStore
from agency.forge.orchestration import JobState
from agency.gateway.bridge import ButlerGateway, ForgeDraft
from agency.gateway.contract import AuthorizationError, EventKind, GatewayStore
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
# B01: reproduce the documented intake failure
# ------------------------------------------------------------------ #

_SHOPPING_LIST = "Create a small web app: a single-page shopping list with add and remove items."


@pytest.mark.parametrize(
    "message",
    [
        _SHOPPING_LIST,
        "CREATE A SMALL WEB APP - SHOPPING LIST (SINGLE PAGE)!",
        "Create a small web app: a single-page shopping list...",
    ],
)
def test_b01_shopping_list_wording_pins_the_intended_draft_domain(message: str) -> None:
    """Pins the INTENDED B-3 draft classification, not the downstream 400.

    The intake failure recorded in gaps.md (2026-12-21) happens after routing:
    ``_forge_gateway_directive`` returns a completed turn with ``agent=None``
    and ``server.py:991`` turns that into HTTP 400. Reclassifying this as
    coding would bypass the draft/approval boundary, so the fix belongs to the
    server/draft surface - this card pins the router's deliberate priority
    (release > draft > LE-18 intents > keyword scoring).
    """
    router = MessageRouter()
    assert router.detect_domain(message) == FORGE_DRAFT_DOMAIN
    assert router.deterministic_domain(message) == FORGE_DRAFT_DOMAIN


def test_b01_release_intent_still_wins_over_the_shopping_list_draft() -> None:
    assert MessageRouter().detect_domain("ship my shopping list app") == FORGE_RELEASE_DOMAIN


def test_b01_general_conversation_is_not_a_forge_intent() -> None:
    router = MessageRouter()
    for message in ("hello there, how are you?", "what's the weather like today?"):
        assert router.detect_domain(message) not in (FORGE_DRAFT_DOMAIN, FORGE_RELEASE_DOMAIN)
    assert router.detect_domain("hello there, how are you?") is None


def test_b01_proposal_only_request_grants_no_forge_authority() -> None:
    """Recorded branch: no explicit draft/spec shape is recognized today.

    ``Draft a proposal for ...`` matches neither the draft nor the release
    regex, so it can at most reach an ordinary agent turn - never the release
    path. Whether an explicit draft shape should map to ``forge-draft`` is the
    open design question in gaps.md; it is not asserted as desired here.
    """
    message = "Draft a proposal for a shopping-list web app."
    router = MessageRouter()
    assert router.detect_domain(message) != FORGE_RELEASE_DOMAIN
    assert router.deterministic_domain(message) is None


# ------------------------------------------------------------------ #
# Service turns (unwired Butler fails closed: nothing executed)
# ------------------------------------------------------------------ #


@pytest_asyncio.fixture
async def service() -> AsyncGenerator[ButlerService]:
    svc = ButlerService(
        config=ButlerConfig(), orchestrator=AgencyOrchestrator(memory_db_path=":memory:")
    )
    await svc.start()
    # Butler submits only; the worker executes (§1B row 2).
    await svc.orchestrator.start_dispatcher()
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
    assert "gateway" in turn.text.lower()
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
async def test_draft_intent_directs_to_gateway_and_submits_nothing(
    service: ButlerService,
) -> None:
    before = await service.orchestrator.list_tasks()
    turn = await service.handle_message_turn("build me a weather tool", "tester", {})
    assert "gateway" in turn.text.lower()
    assert "no draft was created" in turn.text.lower()
    assert "no job was submitted" in turn.text.lower()
    assert turn.task_id is None
    assert turn.forge_draft is None
    after = await service.orchestrator.list_tasks()
    assert len(after) == len(before)


@pytest.mark.asyncio
async def test_b01_shopping_list_turn_directs_to_gateway_and_executes_nothing(
    service: ButlerService,
) -> None:
    """Draft intent is not authority to execute: nothing is queued or run.

    The worker-call proof for an approved draft is
    ``test_gateway_draft_then_confirm_queues_exactly_one_forge_job`` (one job,
    replay-safe) plus ``tests/test_service_forge_dispatch.py`` (the dispatcher
    runs the worker); this test only covers the unapproved turn.
    """
    before = await service.orchestrator.list_tasks()
    turn = await service.handle_message_turn(_SHOPPING_LIST, "tester", {})
    assert "gateway" in turn.text.lower()
    assert turn.agent is None
    assert turn.task_id is None
    assert turn.forge_draft is None
    after = await service.orchestrator.list_tasks()
    assert len(after) == len(before)


# ------------------------------------------------------------------ #
# Wired journey: gateway draft surface -> explicit confirm
# ------------------------------------------------------------------ #


def _save_draft(
    store: GatewayStore, draft: ForgeDraft, sequence: int, *, owner: str = "owner-1"
) -> None:
    """Durable draft mirror the confirm action loads after a restart."""
    store.save_forge_draft(
        draft.request_id,
        owner,
        json.dumps(
            {
                "request_id": draft.request_id,
                "product": draft.product,
                "user_goal": draft.user_goal,
                "assumptions": list(draft.assumptions),
                "acceptance": list(draft.acceptance),
                "decision": draft.decision,
            }
        ),
        sequence,
    )


@pytest.mark.asyncio
async def test_gateway_draft_then_confirm_queues_exactly_one_forge_job(
    tmp_path: Path, striker_on_path: None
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
        # The Butler turn performs no Forge work: it directs to the gateway.
        assert "gateway" in receipt.reply_text.lower()
        assert "no draft was created" in receipt.reply_text.lower()
        assert receipt.task_id is None
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []

        # The gateway draft surface owns drafting; submission stays separate.
        draft = gateway.draft_forge_work("req-weather", "build me a weather tool", thread.id)
        events = store.events_since("req-weather")
        decision = next(e for e in events if e.kind is EventKind.DECISION_NEEDED)
        assert decision.published is False
        assert not any(e.text.startswith("Forge job queued:") for e in events)
        _save_draft(store, draft, decision.sequence)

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
        installation_id="local",
    )


@pytest.mark.asyncio
async def test_draft_turn_directs_to_gateway_without_ledger_append(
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
        assert "gateway" in turn.text.lower()
        # No DECISION_NEEDED (or any event) was appended by the turn.
        assert store.events_since("req-owner") == before
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_draft_turn_never_calls_a_failing_gateway_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, gateway, store, forge, threads, _binding = await _wired(tmp_path)
    calls: list[tuple[object, ...]] = []

    def _boom(*args: object) -> ForgeDraft:
        calls.append(args)
        raise RuntimeError("secret draft failure text")

    monkeypatch.setattr(gateway, "draft_forge_work", _boom)
    try:
        _admit_record(store, "req-boom")
        before = store.events_since("req-boom")
        turn = await svc.handle_message_turn(
            "build me a weather tool", "owner-1", {"request_id": "req-boom"}
        )
        assert calls == [], "the Butler turn attempted inline Forge drafting"
        assert turn.forge_draft is None
        assert "gateway" in turn.text.lower()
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
        first = gateway.draft_forge_work("req-bind", "build me a weather tool", "")
        second = gateway.draft_forge_work("req-bind", "build a reporting tool", "")
        decisions = [
            e for e in store.events_since("req-bind") if e.kind is EventKind.DECISION_NEEDED
        ]
        assert len(decisions) == 2
        first_seq, second_seq = decisions[0].sequence, decisions[1].sequence
        # The durable mirror carries the latest snapshot + its sequence.
        _save_draft(store, second, second_seq)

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
        assert first.request_id == second.request_id == "req-bind"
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
        # The wired production turn directs to the gateway; it drafts nothing.
        assert "gateway" in receipt.reply_text.lower()
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []

        # The gateway draft surface creates the draft (never a job), and the
        # durable mirror lets the explicit confirm submit it exactly once.
        store = app.state.butler_gateway_store
        assert store is not None
        draft = gateway.draft_forge_work("req-comp", "build me a weather tool", thread.id)
        decision = next(
            e for e in store.events_since("req-comp") if e.kind is EventKind.DECISION_NEEDED
        )
        _save_draft(store, draft, decision.sequence)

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


@pytest.mark.asyncio
async def test_rejected_draft_queues_nothing_and_requires_a_fresh_revision(
    tmp_path: Path, striker_on_path: None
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
        await gateway.admit_turn(
            binding=binding,
            message="build me a weather tool",
            request_id="req-weather",
            fingerprint="fp-1",
            thread_id=thread.id,
            destination_id="local-owner",
            conversation_id="local-owner",
        )
        draft = gateway.draft_forge_work("req-weather", "build me a weather tool", thread.id)
        decision = next(
            e for e in store.events_since("req-weather") if e.kind is EventKind.DECISION_NEEDED
        )
        _save_draft(store, draft, decision.sequence)

        rejected = svc.reject_forge_draft(binding, "req-weather", revision=decision.sequence)
        assert rejected == {
            "request_id": "req-weather",
            "rejected": True,
            "revision": decision.sequence,
        }
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
        with pytest.raises(ValueError, match="fresh revision"):
            svc.confirm_forge_draft(binding, "req-weather")

        # A fresh revision needs a new draft turn; the old one stays spent.
        fresh = gateway.draft_forge_work("req-weather", "build me a weather tool", thread.id)
        fresh_decision = [
            e for e in store.events_since("req-weather") if e.kind is EventKind.DECISION_NEEDED
        ][-1]
        assert fresh_decision.sequence > decision.sequence
        _save_draft(store, fresh, fresh_decision.sequence)
        with pytest.raises(ValueError, match="stale"):
            svc.confirm_forge_draft(binding, "req-weather")  # cached old revision is refused
        approved = svc.confirm_forge_draft(binding, "req-weather")
        assert approved["replayed"] is False
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_decide_draft_validates_revision_and_digest_then_queues_once(
    tmp_path: Path, striker_on_path: None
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
        await gateway.admit_turn(
            binding=binding,
            message="build me a weather tool",
            request_id="req-weather",
            fingerprint="fp-1",
            thread_id=thread.id,
            destination_id="local-owner",
            conversation_id="local-owner",
        )
        draft = gateway.draft_forge_work("req-weather", "build me a weather tool", thread.id)
        decision = next(
            e for e in store.events_since("req-weather") if e.kind is EventKind.DECISION_NEEDED
        )
        _save_draft(store, draft, decision.sequence)

        with pytest.raises(KeyError):
            svc.decide_forge_draft(
                binding, "req-unknown", decision="approve", revision=1, expected_digest="x" * 16
            )
        with pytest.raises(ValueError, match="current draft revision"):
            svc.decide_forge_draft(
                binding,
                "req-weather",
                decision="approve",
                revision=decision.sequence + 1,
                expected_digest=draft.fingerprint(),
            )
        with pytest.raises(ValueError, match="digest"):
            svc.decide_forge_draft(
                binding,
                "req-weather",
                decision="approve",
                revision=decision.sequence,
                expected_digest="0" * 64,
            )

        rejected = svc.decide_forge_draft(
            binding,
            "req-weather",
            decision="reject",
            revision=decision.sequence,
            expected_digest=draft.fingerprint(),
        )
        assert rejected["decision"] == "reject" and rejected["rejected"] is True
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []

        fresh = gateway.draft_forge_work("req-weather", "build me a weather tool", thread.id)
        fresh_decision = [
            e for e in store.events_since("req-weather") if e.kind is EventKind.DECISION_NEEDED
        ][-1]
        _save_draft(store, fresh, fresh_decision.sequence)
        approved = svc.decide_forge_draft(
            binding,
            "req-weather",
            decision="approve",
            revision=fresh_decision.sequence,
            expected_digest=fresh.fingerprint(),
        )
        assert approved["decision"] == "approve" and approved["replayed"] is False
        replay = svc.decide_forge_draft(
            binding,
            "req-weather",
            decision="approve",
            revision=fresh_decision.sequence,
            expected_digest=fresh.fingerprint(),
        )
        assert replay["replayed"] is True
        assert replay["job"]["job_id"] == approved["job"]["job_id"]
        jobs, _has_more = forge.list_jobs(None, 10)
        assert len(jobs) == 1
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_bare_yes_with_open_drafts_requests_clarification(
    tmp_path: Path, striker_on_path: None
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
        for rid in ("req-one", "req-two"):
            await gateway.admit_turn(
                binding=binding,
                message="build me a weather tool",
                request_id=rid,
                fingerprint=f"fp-{rid}",
                thread_id=thread.id,
                destination_id="local-owner",
                conversation_id="local-owner",
            )
            state = svc.begin_forge_draft(binding, rid, "build me a weather tool", thread.id)
            assert state["revision"] >= 1

        # Only a channel with a verified binding (channel_scope, built after
        # the route/principal/thread recheck) gets the conversational control.
        turn = await svc.handle_message_turn(
            "yes please",
            "owner-1",
            {"thread_id": thread.id},
            channel_scope=ChannelTurnScope(allowed_domains=frozenset({"research"})),
        )
        assert turn.status == "clarification"
        assert turn.receipt_state == "clarification"
        assert "req-one" in turn.text and "req-two" in turn.text
        assert turn.forge_draft is None and turn.task_id is None
        # Nothing was approved by the bare assent.
        for rid in ("req-one", "req-two"):
            events = store.events_since(rid)
            assert not any(e.kind is EventKind.DECISION_NEEDED and e.published for e in events)
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_bare_yes_without_a_verified_channel_gets_no_draft_control(
    tmp_path: Path,
) -> None:
    """No channel_scope means no verified binding: the chat control is retired.

    The bare assent must not be intercepted (no draft references disclosed),
    must not approve or submit anything, and must leave the draft decidable
    on the authenticated decision surface.
    """
    svc, _gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-open")
        state = svc.begin_forge_draft(binding, "req-open", "build me a weather tool", "")
        turn = await svc.handle_message_turn("yes please", "owner-1", {})
        assert turn.status != "clarification"
        assert "req-open" not in turn.text
        assert not any(
            e.kind is EventKind.DECISION_NEEDED and e.published
            for e in store.events_since("req-open")
        )
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
        # The draft is untouched and still decidable by exact revision+digest.
        assert svc.forge_draft_state(binding, "req-open") == {
            "request_id": "req-open",
            "revision": state["revision"],
            "digest": state["digest"],
            "product": state["product"],
            "decision": state["decision"],
            "user_goal": state.get("user_goal", ""),
            "assumptions": state.get("assumptions", ()),
            "acceptance": state.get("acceptance", ()),
        }
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


# ------------------------------------------------------------------ #
# Decision guards: expired, cross-thread, revoked, foreign owner
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_decide_refuses_an_expired_draft_before_recording(tmp_path: Path) -> None:
    svc, _gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-expiry")
        state = svc.begin_forge_draft(
            binding,
            "req-expiry",
            "build me a weather tool",
            "thread-1",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
        # The expiry is durable: an empty in-memory cache (a restart) still
        # refuses, so it can only come from the stored snapshot.
        svc._forge_drafts.clear()
        before = store.events_since("req-expiry")
        for decision in ("approve", "reject"):
            with pytest.raises(ValueError, match="expired"):
                svc.decide_forge_draft(
                    binding,
                    "req-expiry",
                    decision=decision,
                    revision=state["revision"],
                    expected_digest=state["digest"],
                )
        assert store.events_since("req-expiry") == before
        assert not any(e.kind is EventKind.DECISION_NEEDED and e.published for e in before)
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_decide_refuses_a_cross_thread_decision(tmp_path: Path) -> None:
    svc, _gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-thread")
        workspace = threads.create_workspace("owner-1", "Threads")
        origin = threads.create_thread("owner-1", workspace.id, "Origin")
        other = threads.create_thread("owner-1", workspace.id, "Other")
        state = svc.begin_forge_draft(binding, "req-thread", "build me a weather tool", origin.id)
        # The thread is durable too: a restart still refuses a foreign thread.
        svc._forge_drafts.clear()
        before = store.events_since("req-thread")
        with pytest.raises(ValueError, match="thread"):
            svc.decide_forge_draft(
                binding,
                "req-thread",
                decision="reject",
                revision=state["revision"],
                expected_digest=state["digest"],
                thread_id=other.id,
            )
        assert store.events_since("req-thread") == before
        # The thread the draft was created in is accepted.
        rejected = svc.decide_forge_draft(
            binding,
            "req-thread",
            decision="reject",
            revision=state["revision"],
            expected_digest=state["digest"],
            thread_id=origin.id,
        )
        assert rejected["rejected"] is True
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_decide_refuses_a_revoked_binding_before_recording(tmp_path: Path) -> None:
    svc, _gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-revoked")
        state = svc.begin_forge_draft(binding, "req-revoked", "build me a weather tool", "thread-1")
        assert store.revoke_binding("local", "owner-1", "local") is True
        before = store.events_since("req-revoked")
        for decision in ("reject", "approve"):
            with pytest.raises(AuthorizationError):
                svc.decide_forge_draft(
                    binding,
                    "req-revoked",
                    decision=decision,
                    revision=state["revision"],
                    expected_digest=state["digest"],
                )
        # Neither a rejection note nor an approval was recorded.
        assert store.events_since("req-revoked") == before
        jobs, _has_more = forge.list_jobs(None, 10)
        assert jobs == []
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()


@pytest.mark.asyncio
async def test_decide_refuses_a_different_owner_principal(tmp_path: Path) -> None:
    svc, gateway, store, forge, threads, binding = await _wired(tmp_path)
    try:
        _admit_record(store, "req-owner")
        state = svc.begin_forge_draft(binding, "req-owner", "build me a weather tool", "thread-1")
        store.bind_account("owner-2", "local", "owner-2", "local")
        stranger = gateway.resolve("local", "owner-2", "local")
        before = store.events_since("req-owner")
        with pytest.raises(KeyError):
            svc.decide_forge_draft(
                stranger,
                "req-owner",
                decision="reject",
                revision=state["revision"],
                expected_digest=state["digest"],
            )
        assert store.events_since("req-owner") == before
        # The stranger's attempt left the owner's draft intact and decidable.
        rejected = svc.decide_forge_draft(
            binding,
            "req-owner",
            decision="reject",
            revision=state["revision"],
            expected_digest=state["digest"],
        )
        assert rejected["rejected"] is True
    finally:
        await svc.stop()
        forge.close()
        store.close()
        threads.close()
