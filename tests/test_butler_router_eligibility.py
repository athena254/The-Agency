"""Plan 1B row 1: eligibility-filtered, auditable Butler agent selection.

Agents are kernel ``Agent`` identities (the shape ``MessageRouter`` holds).
The availability signals those objects actually carry are ``revoked``
(``agency.kernel.identity.Agent.revoked``) and operator flags in the free-form
``metadata`` dict. There is no per-agent success/latency stats store consulted
by the router and no per-agent budget/load field on kernel ``Agent`` objects,
so ranking stays deterministic (canonical domain agent, then name/domain
score, then stable agent-id tie-break).
"""

from __future__ import annotations

from typing import Any

import pytest
import pytest_asyncio

from agency.butler.config import ButlerConfig
from agency.butler.router import ROUTING_REASON_CONTEXT_KEY, MessageRouter, NoEligibleAgentError
from agency.butler.service import ButlerService
from agency.kernel.identity import Agent
from agency.orchestrator import AgencyOrchestrator

CODING_PROBE = "Write a Python function that reverses a string, just the code."


def _agent(
    agent_id: str,
    domain: str,
    *,
    name: str | None = None,
    capabilities: list[str] | None = None,
    revoked: bool = False,
    metadata: dict[str, Any] | None = None,
) -> Agent:
    return Agent(
        id=agent_id,
        name=name or agent_id.replace("-", " ").title(),
        domain=domain,
        capabilities=capabilities or [],
        revoked=revoked,
        metadata=metadata or {},
    )


def _router(*agents: Agent) -> MessageRouter:
    router = MessageRouter()
    for agent in agents:
        router.register_agent(agent)
    return router


def test_agent_lookup_tracks_registration() -> None:
    agent = _agent("lookup", "coding")
    router = _router(agent)
    assert router.get_agent(agent.id) is agent
    router.unregister_agent(agent.id)
    assert router.get_agent(agent.id) is None


def _standard_router() -> MessageRouter:
    return _router(
        _agent("coding-agent", "coding"),
        _agent("research-agent", "research"),
    )


# ---------------------------------------------------------------------- #
# Eligibility before ranking
# ---------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_revoked_canonical_falls_to_next_eligible_coding_agent() -> None:
    router = _router(
        _agent("coding-agent", "coding", revoked=True),
        _agent("coding-next", "coding"),
        _agent("research-agent", "research"),
    )
    context: dict[str, Any] = {}
    agent, reason = await router.route_with_reason(CODING_PROBE, context)
    assert agent is not None and agent.id == "coding-next"
    assert reason.source == "deterministic"
    assert reason.domain == "coding"
    assert reason.chosen_agent_id == "coding-next"
    assert reason.eligible_count == 2
    assert ("coding-agent", "revoked") in reason.excluded
    assert context[ROUTING_REASON_CONTEXT_KEY]["chosen_agent_id"] == "coding-next"
    assert context[ROUTING_REASON_CONTEXT_KEY]["source"] == "deterministic"


@pytest.mark.asyncio
async def test_disabled_metadata_agent_is_excluded() -> None:
    router = _router(
        _agent("coding-agent", "coding", metadata={"disabled": True}),
        _agent("coding-next", "coding"),
        _agent("research-agent", "research"),
    )
    agent, reason = await router.route_with_reason(CODING_PROBE, {})
    assert agent is not None and agent.id == "coding-next"
    assert ("coding-agent", "disabled") in reason.excluded


@pytest.mark.asyncio
async def test_capability_authorized_agent_can_serve_domain() -> None:
    router = _router(
        _agent("coding-agent", "coding", revoked=True),
        _agent("polyglot", "research", capabilities=["coding", "respond"]),
        _agent("research-agent", "research"),
    )
    agent = await router.route(CODING_PROBE, {})
    assert agent.id == "polyglot"


@pytest.mark.asyncio
async def test_no_eligible_agent_is_explicit_never_first_registered() -> None:
    router = _router(
        _agent("coding-agent", "coding", revoked=True),
        _agent("research-agent", "research", metadata={"disabled": True}),
    )
    with pytest.raises(NoEligibleAgentError) as excinfo:
        await router.route(CODING_PROBE, {})
    # Compatibility: the historical empty-roster error was ValueError.
    assert isinstance(excinfo.value, ValueError)
    assert excinfo.value.reason.source == "none"
    assert excinfo.value.reason.chosen_agent_id is None
    assert excinfo.value.reason.eligible_count == 0
    assert {agent_id for agent_id, _ in excinfo.value.reason.excluded} == {
        "coding-agent",
        "research-agent",
    }

    picked, reason = await router.route_with_reason(CODING_PROBE, {})
    assert picked is None
    assert reason.source == "none"


@pytest.mark.asyncio
async def test_empty_roster_raises_value_error_subclass() -> None:
    with pytest.raises(ValueError, match="No agents registered"):
        await MessageRouter().route("hello", {})


@pytest.mark.asyncio
async def test_zero_signal_general_fallback_uses_next_eligible_research() -> None:
    # LE-18 general fallback, restricted to eligible agents: the canonical
    # research-agent is revoked, so the next eligible research agent serves
    # a signal-free ask instead of the first-registered coding specialist.
    router = _router(
        _agent("coding-agent", "coding"),
        _agent("research-agent", "research", revoked=True),
        _agent("research-next", "research"),
    )
    agent, reason = await router.route_with_reason("xyzzy qwerty plugh", {})
    assert agent is not None and agent.id == "research-next"
    assert reason.source == "general-fallback"


# ---------------------------------------------------------------------- #
# Stable deterministic tie-breaks
# ---------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_domain_tie_break_is_stable_and_order_independent() -> None:
    def build(reverse: bool) -> MessageRouter:
        pair = [
            _agent("zeta-helper", "evidence"),
            _agent("alpha-helper", "evidence"),
            _agent("research-agent", "research"),
        ]
        return _router(*(reversed(pair) if reverse else pair))

    first = await build(False).route("verify the evidence report", {})
    second = await build(True).route("verify the evidence report", {})
    again = await build(False).route("verify the evidence report", {})
    assert first.id == second.id == again.id == "alpha-helper"


# ---------------------------------------------------------------------- #
# Selection reason labels (LE-18 behaviours preserved)
# ---------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "context", "expected_agent", "expected_source", "expected_domain"),
    [
        pytest.param(
            CODING_PROBE, {}, "coding-agent", "deterministic", "coding", id="coding-probe"
        ),
        pytest.param(
            "Explain why the sky is blue in simple terms.",
            {},
            "research-agent",
            "deterministic",
            "general",
            id="explain-general",
        ),
        pytest.param(
            "Look up the current population of Japan",
            {},
            "research-agent",
            "keyword",
            "research",
            id="keyword-research",
        ),
        pytest.param(
            "And which month is best there to avoid the crowds?",
            {"_prior_domain": "research"},
            "research-agent",
            "follow-up-inherit",
            "research",
            id="followup-inherit",
        ),
        pytest.param(
            "xyzzy qwerty plugh",
            {},
            "research-agent",
            "general-fallback",
            "general",
            id="zero-signal",
        ),
    ],
)
async def test_selection_reason_sources(
    message: str,
    context: dict[str, Any],
    expected_agent: str,
    expected_source: str,
    expected_domain: str,
) -> None:
    agent, reason = await _standard_router().route_with_reason(message, dict(context))
    assert agent is not None and agent.id == expected_agent
    assert reason.source == expected_source
    assert reason.domain == expected_domain
    assert reason.chosen_agent_id == expected_agent
    assert reason.eligible_count == 2
    assert reason.excluded == ()


@pytest.mark.asyncio
async def test_route_stamps_reason_into_context_dict() -> None:
    context: dict[str, Any] = {}
    agent = await _standard_router().route(CODING_PROBE, context)
    assert agent.id == "coding-agent"
    stamped = context[ROUTING_REASON_CONTEXT_KEY]
    assert stamped["source"] == "deterministic"
    assert stamped["domain"] == "coding"
    assert stamped["chosen_agent_id"] == "coding-agent"
    assert stamped["eligible_count"] == 2
    assert stamped["excluded"] == []


# ---------------------------------------------------------------------- #
# Service plumbing (minimal route()-call-site changes)
# ---------------------------------------------------------------------- #


@pytest_asyncio.fixture
async def eligibility_service():
    router = _router(
        _agent("coding-agent", "coding", revoked=True),
        _agent("coding-next", "coding"),
        _agent("research-agent", "research"),
    )
    service = ButlerService(
        config=ButlerConfig(llm_provider="none", persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        router=router,
    )
    await service.start()
    # Startup manifest sync may replace the coding-agent object; re-apply
    # the revocation to whatever object the router now holds for that id.
    for agent in router.list_agents():
        if agent.id == "coding-agent":
            agent.revoked = True
    try:
        yield service
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_service_deterministic_route_skips_revoked_and_stamps_reason(
    eligibility_service,
) -> None:
    context: dict[str, Any] = {"sender": "t"}
    agent = await eligibility_service.route(CODING_PROBE, context)
    assert agent.domain == "coding"
    assert agent.revoked is False
    reason = context[ROUTING_REASON_CONTEXT_KEY]
    assert reason["source"] == "deterministic"
    assert reason["domain"] == "coding"
    assert reason["chosen_agent_id"] == agent.id
    assert {"agent_id": "coding-agent", "reason": "revoked"} in reason["excluded"]


@pytest.mark.asyncio
async def test_service_llm_route_reason_and_eligible_domains_in_prompt(eligibility_service) -> None:
    prompts: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        prompts.append(prompt)
        return "research"

    eligibility_service._llm = fake_llm
    context: dict[str, Any] = {"sender": "t"}
    agent = await eligibility_service.route("Tell me something interesting about otters", context)
    assert agent.id == "research-agent"
    assert len(prompts) == 1
    eligible_segment = prompts[0].split("Eligible domains", 1)[-1]
    assert "research" in eligible_segment
    assert context[ROUTING_REASON_CONTEXT_KEY]["source"] == "llm"
    assert context[ROUTING_REASON_CONTEXT_KEY]["domain"] == "research"


@pytest.mark.parametrize(
    ("message", "domain"),
    [
        ("Run the testing tax reconciliation", "testing"),
        ("Write an engineering Python function", "engineering"),
        ("Explain the academic evidence in simple terms", "academic"),
        ("Draft a sales email for the new product", "sales"),
    ],
)
async def test_explicit_domain_outranks_generic_intent(message: str, domain: str) -> None:
    router = _router(
        _agent(f"{domain}-agent", domain),
        _agent("coding-agent", "coding"),
        _agent("research-agent", "research"),
    )
    agent = await router.route(message, {})
    assert agent.id == f"{domain}-agent"


@pytest.mark.asyncio
async def test_service_no_eligible_turn_is_explicit_failed_turn(eligibility_service) -> None:
    for agent in eligibility_service.router.list_agents():
        agent.revoked = True

    async def fail_execute(*args: Any, **kwargs: Any) -> Any:  # pragma: no cover - must not run
        raise AssertionError("execution must not run without an eligible agent")

    eligibility_service._execute_result = fail_execute
    turn = await eligibility_service.handle_message_turn(CODING_PROBE, "alice", {})
    assert turn.status == "failed"
    assert turn.agent is None
    assert turn.receipt_state == "failed"
    assert turn.routing_reason is not None
    assert turn.routing_reason["source"] == "none"
    assert turn.routing_reason["chosen_agent_id"] is None
    assert turn.routing_reason["eligible_count"] == 0
    assert turn.routing_reason["excluded_count"] > 0


@pytest.mark.asyncio
async def test_butler_is_never_a_worker():
    router = _router(_agent("butler", "coding"), _agent("butler-agent", "research"))
    with pytest.raises(NoEligibleAgentError):
        await router.route(CODING_PROBE, {})
