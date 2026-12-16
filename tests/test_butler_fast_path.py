"""BUG-5 (LT-15/16): Butler fast path for trivial direct-answer prompts.

The fast path must skip planner decomposition and LLM routing for eligible
simple prompts. A reply whose literal the requester pinned ("Reply with
exactly: X") takes zero model calls — the pinned literal is the answer and
the requester-oracle verification compares against it. Other eligible
prompts take exactly one executor model call on the bare user text (no
tool-driver loop, no roster grounding prompt), while ambiguous or
multi-step prompts fall through to the full route -> plan -> execute
pipeline.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from agency.butler.config import ButlerConfig
from agency.butler.decision import FakeJevClient, JevDecisionModel
from agency.butler.router import MessageRouter, pick_domain_agent
from agency.butler.service import ButlerService
from agency.kernel.identity import Agent
from agency.llm.adapter import LLMAdapter
from agency.orchestrator import AgencyOrchestrator


class _NoLatticeLease:
    lattice = None

    async def release(self) -> None:
        pass


async def _no_lattice() -> _NoLatticeLease:
    return _NoLatticeLease()


class _Counters:
    def __init__(self, orchestrator: AgencyOrchestrator) -> None:
        self.planner_calls = 0
        self.executor_calls = 0
        self.executor_prompts: list[Any] = []
        self.tool_driver_calls = 0
        plan = orchestrator._planner.plan

        def counting_plan(*args: Any, **kwargs: Any) -> Any:
            self.planner_calls += 1
            return plan(*args, **kwargs)

        orchestrator._planner.plan = counting_plan  # type: ignore[method-assign]
        execute = orchestrator._executor.execute

        async def counting_execute(*args: Any, **kwargs: Any) -> Any:
            self.executor_calls += 1
            self.executor_prompts.append(args[0] if args else kwargs.get("task"))
            return await execute(*args, **kwargs)

        orchestrator._executor.execute = counting_execute  # type: ignore[method-assign]
        driver = getattr(orchestrator, "_tool_driver", None)
        if driver is not None:
            run = driver.run

            async def counting_run(*args: Any, **kwargs: Any) -> Any:
                self.tool_driver_calls += 1
                return await run(*args, **kwargs)

            driver.run = counting_run


@pytest_asyncio.fixture
async def fast_service(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[ButlerService, _Counters]]:
    monkeypatch.setattr("agency.orchestrator.acquire_lattice", _no_lattice)
    orchestrator = AgencyOrchestrator(
        memory_db_path=":memory:",
        llm=LLMAdapter(provider="echo", model="echo"),
    )
    agent = await orchestrator.register_agent("evidence-agent", "evidence", ["respond"])
    router = MessageRouter()
    router.register_agent(agent)
    service = ButlerService(
        config=ButlerConfig(llm_provider="none", persona_enabled=False),
        orchestrator=orchestrator,
        router=router,
    )
    counters = _Counters(orchestrator)
    await service.start()
    # Butler no longer executes inline: the worker owns execution (§1B row 2).
    await orchestrator.start_dispatcher()
    try:
        yield service, counters
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_fast_path_exact_reply_skips_planner_and_llm_routing(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    service, counters = fast_service
    routed_llm_calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        routed_llm_calls.append(prompt)
        return "evidence"

    service._llm = fake_llm
    turn = await service.handle_message_turn("Reply with exactly: pong", "tester", {})

    assert turn.text.strip()
    assert turn.status == "completed"
    # The requester pinned the literal, so no model call is needed at all:
    # planner, LLM router, tool driver and executor all stay at zero.
    assert turn.text.startswith("pong")
    assert counters.planner_calls == 0
    assert counters.executor_calls == 0
    assert counters.tool_driver_calls == 0
    assert routed_llm_calls == []
    # Task recording semantics preserved: a completed durable task exists and
    # carries the server-stamped fast-direct marker.
    tasks = await service.orchestrator.list_tasks()
    assert tasks[-1].task_id == turn.task_id
    assert tasks[-1].status.value == "completed"
    assert tasks[-1].input["context"].get("_fast_direct") is True


@pytest.mark.asyncio
async def test_fast_path_keyword_confident_short_ask(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    service, counters = fast_service
    turn = await service.handle_message_turn("Summarize the evidence count?", "tester", {})
    assert turn.status == "completed"
    assert counters.planner_calls == 0
    assert counters.executor_calls == 1


@pytest.mark.asyncio
async def test_complex_multi_step_prompt_falls_through_to_planner(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    service, counters = fast_service
    turn = await service.handle_message_turn(
        "Assess the evidence pipeline in detail and then verify each stage systematically",
        "tester",
        {},
    )
    assert turn.status == "completed"
    assert counters.planner_calls >= 1
    tasks = await service.orchestrator.list_tasks()
    assert tasks[-1].input["context"].get("_fast_direct") is not True


@pytest.mark.asyncio
async def test_keyword_miss_still_routes_via_llm_router(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    service, counters = fast_service
    routed: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        routed.append(prompt)
        return "evidence"

    service._llm = fake_llm
    turn = await service.handle_message_turn(
        "Describe in detail the historical dissemination of maritime trade "
        "networks across disparate coastal regions over several centuries",
        "tester",
        {},
    )
    assert turn.status == "completed"
    assert len(routed) == 1
    assert counters.planner_calls >= 1


@pytest_asyncio.fixture
async def fast_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AgencyOrchestrator, _Counters]]:
    """Orchestrator alone (no Butler routing) for fast-direct execution tests."""
    monkeypatch.setattr("agency.orchestrator.acquire_lattice", _no_lattice)
    orchestrator = AgencyOrchestrator(
        memory_db_path=":memory:",
        llm=LLMAdapter(provider="echo", model="echo"),
    )
    counters = _Counters(orchestrator)
    await orchestrator.start()
    try:
        yield orchestrator, counters
    finally:
        await orchestrator.stop()


async def _submit_fast(orchestrator: AgencyOrchestrator, agent_id: str, description: str) -> Any:
    task = await orchestrator.submit_task(
        title="direct",
        description=description,
        agent_id=agent_id,
        context={"_fast_direct": True},
    )
    return await orchestrator.execute_task(task.task_id)


@pytest.mark.asyncio
async def test_fast_direct_pinned_reply_on_tool_capable_agent_skips_all_models(
    fast_orchestrator: tuple[AgencyOrchestrator, _Counters],
) -> None:
    """LT-15 shape: coding is tool-capable, yet a pinned reply skips the tool
    driver, planner and executor; the verify/risk/audit/memory tail runs."""
    orchestrator, counters = fast_orchestrator
    agent = await orchestrator.register_agent("coding-agent", "coding", ["respond"])
    result = await _submit_fast(orchestrator, agent.id, "Reply with exactly: pong")
    assert result.status.value == "completed"
    assert result.output == "pong"
    assert counters.planner_calls == 0
    assert counters.executor_calls == 0
    assert counters.tool_driver_calls == 0
    # Pinned literals keep the requester-oracle accuracy label.
    assert result.assessment is not None
    accuracy = result.assessment.subtasks[0].checks[1]
    assert accuracy.method == "requester_exact_match/v1"


@pytest.mark.asyncio
async def test_fast_direct_arithmetic_bare_prompt_zero_model_calls(
    fast_orchestrator: tuple[AgencyOrchestrator, _Counters],
) -> None:
    """LT-16 shape: research is tool-capable, yet a fast arithmetic ask is
    answered deterministically with zero model calls — no tool loop, no
    planner, no executor (the single executor call alone took 24-34s live
    due to provider queueing)."""
    orchestrator, counters = fast_orchestrator
    agent = await orchestrator.register_agent("research-agent", "research", ["respond"])
    result = await _submit_fast(orchestrator, agent.id, "What is 2+2? Reply with just the number.")
    assert result.status.value == "completed"
    assert result.output == "4"
    assert counters.planner_calls == 0
    assert counters.tool_driver_calls == 0
    assert counters.executor_calls == 0
    assert counters.executor_prompts == []
    # Honest labeling: computed-deterministic, distinct from requester-pinned.
    assert result.assessment is not None
    accuracy = result.assessment.subtasks[0].checks[1]
    assert accuracy.method == "deterministic_arithmetic/v1"
    assert accuracy.reason == "deterministic_arithmetic_passed"
    assert accuracy.status.value == "passed"


@pytest.mark.asyncio
async def test_butler_arithmetic_prompt_skips_planner_executor_and_llm_router(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    """LT-16 live shape through the gateway: zero planner, zero executor and
    zero LLM-router calls; the answer line is the computed literal."""
    service, counters = fast_service
    routed_llm_calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        routed_llm_calls.append(prompt)
        return "evidence"

    service._llm = fake_llm
    turn = await service.handle_message_turn(
        "What is 2+2? Reply with just the number.", "tester", {}
    )
    assert turn.status == "completed"
    assert turn.text.splitlines()[0] == "4"
    assert counters.planner_calls == 0
    assert counters.executor_calls == 0
    assert counters.tool_driver_calls == 0
    assert routed_llm_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt, expected",
    [
        pytest.param("What is 17 + 25?", "42", id="add"),
        pytest.param("Calculate 7 * 6.", "42", id="multiply-star"),
        pytest.param("What is 7 x 6?", "42", id="multiply-x"),
        pytest.param("What is 9 / 3?", "3", id="divide-integral"),
        pytest.param("What is 10 / 4?", "2.5", id="divide-decimal"),
        pytest.param("What is 1.5 + 2.25?", "3.75", id="decimal-add"),
        pytest.param("Compute -5 + 3", "-2", id="leading-minus"),
        pytest.param("2+2", "4", id="bare"),
    ],
)
async def test_fast_direct_arithmetic_table_zero_model_calls(
    fast_orchestrator: tuple[AgencyOrchestrator, _Counters],
    prompt: str,
    expected: str,
) -> None:
    orchestrator, counters = fast_orchestrator
    agent = await orchestrator.register_agent("research-agent", "research", ["respond"])
    result = await _submit_fast(orchestrator, agent.id, prompt)
    assert result.status.value == "completed"
    assert result.output == expected
    assert counters.planner_calls == 0
    assert counters.executor_calls == 0
    assert counters.tool_driver_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param("What is 2+2 and then multiply by 3, step by step", id="multi-step"),
        pytest.param(
            "If a train travels at 60 miles per hour for 2 hours, how far does it travel?",
            id="word-problem",
        ),
        pytest.param("2+2+2", id="chained-operators"),
        pytest.param("What is 1/0?", id="division-by-zero"),
        pytest.param(
            "What is 2+2? Please answer briefly and nothing else at all, "
            "just be concise, thanks a lot for your help with this tiny sum today please.",
            id="over-long",
        ),
        pytest.param("What is 2+2?\nReply with just the number.", id="multi-line"),
    ],
)
async def test_arithmetic_fallthrough_uses_full_path(
    fast_service: tuple[ButlerService, _Counters],
    prompt: str,
) -> None:
    """Anything outside the single-binary-expression grammar falls through
    to the full model path (mocked echo, no network): planner, executor or
    the tool-driver loop must run — never the zero-call deterministic path.
    These prompts detect the research domain, whose seeded agent is
    tool-capable, so several take the tool loop instead of the planner;
    division by zero is fast-path eligible but the detector rejects it, so
    it takes the single classic executor call."""
    service, _counters = fast_service
    # Re-wrap post-start: orchestrator.start() replaces the tool driver the
    # fixture counters wrapped, so a fresh counter set sees every stage.
    counters = _Counters(service.orchestrator)
    turn = await service.handle_message_turn(prompt, "tester", {})
    assert turn.status == "completed"
    assert counters.planner_calls + counters.executor_calls + counters.tool_driver_calls >= 1


@pytest.mark.parametrize(
    "text, expected",
    [
        pytest.param("What is 2+2? Reply with just the number.", "4", id="lt16"),
        pytest.param("17+25", "42", id="bare-add"),
        pytest.param("calculate 1.5 + 2.25.", "3.75", id="calculate-decimal"),
        pytest.param("What is -5 + 3?", "-2", id="leading-minus"),
        pytest.param("What is 9/0?", None, id="division-by-zero"),
        pytest.param("What is (2+2)?", None, id="parentheses"),
        pytest.param("2+2+2", None, id="chained"),
        pytest.param("2 + 2 meters", None, id="units"),
        pytest.param("10 % 3", None, id="unsupported-operator"),
        pytest.param("2^3", None, id="power-operator"),
        pytest.param("What is 2+2 and then multiply by 3, step by step", None, id="multi-step"),
        pytest.param("What is 2+2?\nReply with just the number.", None, id="multi-line"),
        pytest.param("", None, id="empty"),
        pytest.param("Summarize the evidence count?", None, id="not-arithmetic"),
    ],
)
def test_deterministic_arithmetic_detector_grammar(text: str, expected: str | None) -> None:
    from agency.orchestrator import _deterministic_arithmetic_output

    assert _deterministic_arithmetic_output(text) == expected


@pytest.mark.asyncio
async def test_fast_direct_pinned_reply_never_waits_on_hanging_executor(
    fast_orchestrator: tuple[AgencyOrchestrator, _Counters],
) -> None:
    """A hanging executor cannot stall a pinned reply: it is never called."""
    orchestrator, counters = fast_orchestrator
    agent = await orchestrator.register_agent("coding-agent", "coding", ["respond"])

    async def hanging_execute(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(60)
        raise AssertionError("unreachable")  # pragma: no cover

    orchestrator._executor.execute = hanging_execute  # type: ignore[method-assign]
    result = await asyncio.wait_for(
        _submit_fast(orchestrator, agent.id, "Reply with exactly: pong"), timeout=5
    )
    assert result.status.value == "completed"
    assert result.output == "pong"
    assert counters.tool_driver_calls == 0


# ---------------------------------------------------------------------- #
# LE-10 routing quality + LE-2 fast-path invariance/audit reason
# ---------------------------------------------------------------------- #


def _bare_service(specs: list[tuple[str, str, str]], **config_overrides: Any) -> ButlerService:
    """Unstarted ButlerService over a hand-built router (no seeding/sync)."""
    router = MessageRouter()
    for agent_id, name, domain in specs:
        router.register_agent(Agent(id=agent_id, name=name, domain=domain))
    return ButlerService(
        config=ButlerConfig(llm_provider="none", persona_enabled=False, **config_overrides),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        router=router,
    )


_CODING_RESEARCH = [
    ("coding-agent", "Coding Agent", "coding"),
    ("research-agent", "Research Agent", "research"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply, expected",
    [
        pytest.param("general", "research", id="general-maps-to-research"),
        pytest.param("not coding, research", "research", id="negated-coding"),
        pytest.param("not research, coding", "coding", id="negated-research"),
        pytest.param("coding", "coding", id="exact"),
        pytest.param("The answer is coding.", "coding", id="word-boundary"),
        pytest.param("research, then coding", "research", id="earliest-position"),
        pytest.param("researcher", None, id="substring-is-not-a-match"),
    ],
)
async def test_llm_route_parsing(reply: str, expected: str | None) -> None:
    """LE-10: exact match first, then earliest non-negated word-boundary."""
    service = _bare_service(_CODING_RESEARCH)
    prompts: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        prompts.append(prompt)
        return reply

    domain = await service._llm_route(fake_llm, "explain why the sky is blue", {"sender": "t"})
    assert domain == expected
    # "general" is an allowed answer even though no agent owns that domain.
    assert "general" in prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["general", "not coding, research"])
async def test_service_route_general_and_negated_replies_pick_research_agent(
    fast_service: tuple[ButlerService, _Counters], reply: str
) -> None:
    """LE-10 end-to-end: general/negated LLM replies land on research-agent,
    never on a forced specialist (coding-agent)."""
    service, _counters = fast_service

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        return reply

    service._llm = fake_llm
    agent = await service.route("explain why the sky is blue", {"sender": "t"})
    assert agent.id == "research-agent"


def test_pick_domain_agent_canonical_best_name_and_general() -> None:
    """LE-10 helper: canonical id wins; else best name score; general->research."""
    custom = Agent(
        id="custom-evidence-collector", name="Custom Evidence Collector", domain="evidence"
    )
    canonical = Agent(id="evidence-agent", name="Evidence Agent", domain="evidence")
    for roster in ([custom, canonical], [canonical, custom]):
        picked = pick_domain_agent(roster, "evidence", "verify the evidence")
        assert picked is not None and picked.id == "evidence-agent"

    beta = Agent(id="beta-helper", name="Beta Evidence Helper", domain="evidence")
    alpha = Agent(id="alpha-helper", name="Alpha Helper", domain="evidence")
    picked = pick_domain_agent([alpha, beta], "evidence", "evidence beta please")
    assert picked is not None and picked.id == "beta-helper"

    coding = Agent(id="coding-agent", name="Coding Agent", domain="coding")
    research = Agent(id="research-agent", name="Research Agent", domain="research")
    picked = pick_domain_agent([coding, research], "general", "anything")
    assert picked is not None and picked.id == "research-agent"
    assert pick_domain_agent([coding], "evidence", "verify the evidence") is None


@pytest.mark.asyncio
async def test_service_llm_loop_prefers_canonical_domain_agent(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    """LE-10: the LLM-route loop uses the same canonical preference."""
    service, _counters = fast_service
    service._router.register_agent(
        Agent(id="custom-evidence-collector", name="Custom Evidence Collector", domain="evidence")
    )
    service._router.register_agent(
        Agent(id="evidence-agent", name="Evidence Agent", domain="evidence")
    )

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        return "evidence"

    service._llm = fake_llm
    agent = await service.route("verify the evidence report", {"sender": "t"})
    assert agent.id == "evidence-agent"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prompt, expected_reason",
    [
        pytest.param("Summarize the evidence count?", "domain:evidence", id="domain"),
        pytest.param("Hello!", "greeting", id="greeting"),
        pytest.param("Reply with exactly: pong", "exact", id="exact"),
        pytest.param("What is 2+2? Reply with just the number.", "arithmetic", id="arithmetic"),
    ],
)
async def test_fast_direct_agent_reasons_per_branch(prompt: str, expected_reason: str) -> None:
    """LE-2: each fast branch reports its audit reason."""
    service = _bare_service(
        [
            ("coding-agent", "Coding Agent", "coding"),
            ("evidence-agent", "Evidence Agent", "evidence"),
        ]
    )
    agent, reason = await service._fast_direct_agent(prompt)
    assert agent is not None
    assert reason == expected_reason


@pytest.mark.asyncio
async def test_fast_direct_agent_disabled_under_jev_decision() -> None:
    """LE-2: decision_provider=jev disables the fast path entirely."""
    service = _bare_service(_CODING_RESEARCH, decision_provider="jev")
    agent, reason = await service._fast_direct_agent("What is 2+2? Reply with just the number.")
    assert agent is None
    assert reason is None


async def _started_custom_service(
    monkeypatch: pytest.MonkeyPatch, *, decision_provider: str = "none"
) -> tuple[ButlerService, _Counters]:
    monkeypatch.setattr("agency.orchestrator.acquire_lattice", _no_lattice)
    orchestrator = AgencyOrchestrator(
        memory_db_path=":memory:",
        llm=LLMAdapter(provider="echo", model="echo"),
    )
    router = MessageRouter()
    for agent_id, name, domain in _CODING_RESEARCH:
        agent = await orchestrator.register_agent(name, domain, ["respond"], agent_id=agent_id)
        router.register_agent(agent)
    service = ButlerService(
        config=ButlerConfig(
            llm_provider="none",
            persona_enabled=False,
            decision_provider=decision_provider,
        ),
        orchestrator=orchestrator,
        router=router,
    )
    if decision_provider == "jev":
        service._decision_model = JevDecisionModel(
            FakeJevClient({"routes_to_research": 0.9}), router
        )
    counters = _Counters(orchestrator)
    await service.start()
    # Butler no longer executes inline: the worker owns execution (§1B row 2).
    await orchestrator.start_dispatcher()
    return service, counters


@pytest.mark.asyncio
async def test_arithmetic_fast_before_and_after_priming_thread_history(
    fast_service: tuple[ButlerService, _Counters],
) -> None:
    """LE-2 invariance: history never changes fast-path eligibility.

    Eligibility is f(text, decision_enabled, roster) only, so the same
    arithmetic prompt stays fast (zero routing-LLM calls) after a priming
    turn has entered the thread history, and the audit evidence carries
    the fast reason both times.
    """
    service, counters = fast_service
    routed_llm_calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        routed_llm_calls.append(prompt)
        return "evidence"

    service._llm = fake_llm
    workspace = service.create_workspace("tester", "le2")
    thread = service.create_thread("tester", workspace.id, "le2")
    context = {"thread_id": thread.id}
    prompt = "What is 2+2? Reply with just the number."

    first = await service.handle_message_turn(prompt, "tester", dict(context))
    assert first.status == "completed"
    assert first.text.splitlines()[0] == "4"

    # Prime the thread with an unrelated completed turn.
    primed = await service.handle_message_turn(
        "Summarize the evidence count?", "tester", dict(context)
    )
    assert primed.status == "completed"
    planner_after_prime = counters.planner_calls

    second = await service.handle_message_turn(prompt, "tester", dict(context))
    assert second.status == "completed"
    assert second.text.splitlines()[0] == "4"
    assert routed_llm_calls == []
    assert counters.planner_calls == planner_after_prime

    entries = await service._audit.query()
    route_evidence = [e.evidence or {} for e in entries if e.action == "butler.route"]
    arithmetic_evidence = [ev for ev in route_evidence if ev.get("message_length") == len(prompt)]
    assert len(arithmetic_evidence) == 2
    for evidence in arithmetic_evidence:
        assert evidence.get("fast_direct") is True
        assert evidence.get("fast_reason") == "domain:research"


@pytest.mark.asyncio
async def test_unowned_domain_confident_ask_uses_route_without_fast_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LE-2: eligible text with no owning agent falls through to route().

    The routing LLM must be consulted and the ``butler.route`` audit
    evidence stays on the non-fast shape (no fast_direct/fast_reason).
    """
    service, _counters = await _started_custom_service(monkeypatch)
    try:
        routed_llm_calls: list[str] = []

        async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
            routed_llm_calls.append(prompt)
            return "research"

        service._llm = fake_llm
        prompt = "Summarize the evidence count?"
        turn = await service.handle_message_turn(prompt, "tester", {})
        assert turn.status == "completed"
        assert len(routed_llm_calls) >= 1

        entries = await service._audit.query()
        route_evidence = [e.evidence or {} for e in entries if e.action == "butler.route"]
        assert route_evidence[-1] == {"message_length": len(prompt)}
        tasks = await service.orchestrator.list_tasks()
        assert tasks[-1].input["context"].get("_fast_direct") is not True
    finally:
        await service.stop()


@pytest.mark.asyncio
async def test_jev_arithmetic_turn_is_not_fast_and_audit_shape_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LE-2: under decision_provider=jev an arithmetic ask takes route()."""
    service, _counters = await _started_custom_service(monkeypatch, decision_provider="jev")
    try:
        # start() replaced the tool driver the helper wrapped; re-wrap so a
        # fresh counter set sees every stage (mirrors the fallthrough test).
        counters = _Counters(service.orchestrator)
        prompt = "What is 2+2? Reply with just the number."
        turn = await service.handle_message_turn(prompt, "tester", {})
        assert turn.status == "completed"
        assert turn.text.splitlines()[0] != "4"
        assert counters.planner_calls + counters.executor_calls + counters.tool_driver_calls >= 1

        entries = await service._audit.query()
        route_evidence = [e.evidence or {} for e in entries if e.action == "butler.route"]
        assert route_evidence[-1] == {"message_length": len(prompt)}
        tasks = await service.orchestrator.list_tasks()
        assert tasks[-1].input["context"].get("_fast_direct") is not True
    finally:
        await service.stop()


def test_fast_path_patterns_are_bounded() -> None:
    from agency.butler.service import _fast_direct_eligible

    assert _fast_direct_eligible("Hello!")
    assert _fast_direct_eligible("Reply with exactly: pong")
    assert _fast_direct_eligible("What is 2+2?")
    assert not _fast_direct_eligible("Hello! " * 40)
    assert not _fast_direct_eligible(
        "Plan a multi-step rollout: first implement X, then verify Y, then deploy Z"
    )
    assert not _fast_direct_eligible("Write code to implement a parser and fix the bug")
    assert not _fast_direct_eligible("x" * 201)
