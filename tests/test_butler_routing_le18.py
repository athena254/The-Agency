"""LE-18: Butler routing classification for live-probe misroutes.

Live probes (Butler :8001 POST /v1/message) that misrouted before this fix:

* "Write a Python function that reverses a string, just the code." ->
  research-agent (must be coding)
* "Explain why the sky is blue in simple terms." -> coding-agent (LE-13c;
  must be general/research, NOT coding)
* "Draft a short polite email to my landlord ..." -> research via a weak
  name-score fallback (must be writing/general)
* Context follow-up "And which month is best there to avoid the crowds?"
  in a Kyoto (research) thread -> coding-agent + failed execution (must
  inherit the prior turn's domain)
* Greeting -> coding-agent via the zero-signal first-registered fallback

Root causes pinned by these tests: the coding keyword table had no
hit for python/function/code asks, there was no explanation/writing
intent at all, and a zero-score keyword result crowned ``agents[0]``
(the first seeded agent, coding) instead of the LE-10 general/research
fallback. The LLM router prompt was also history-blind: it classified
the bare message with no guidance and no prior-domain context.
"""

from __future__ import annotations

from typing import Any

import pytest
import pytest_asyncio

from agency.butler.config import ButlerConfig
from agency.butler.router import MessageRouter, is_followup_message
from agency.butler.service import ButlerService
from agency.butler.threads import ThreadStore
from agency.kernel.identity import Agent
from agency.llm.adapter import LLMAdapter
from agency.orchestrator import AgencyOrchestrator


def _agent(agent_id: str, name: str, domain: str) -> Agent:
    return Agent(id=agent_id, name=name, domain=domain)


def _router() -> MessageRouter:
    router = MessageRouter()
    router.register_agent(_agent("coding-agent", "Coding Agent", "coding"))
    router.register_agent(_agent("research-agent", "Research Agent", "research"))
    return router


def _bare_service() -> ButlerService:
    """Unstarted service over a hand-built coding+research roster."""
    return ButlerService(
        config=ButlerConfig(llm_provider="none", persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:"),
        router=_router(),
    )


@pytest_asyncio.fixture
async def started_service():
    service = _bare_service()
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


# ---------------------------------------------------------------------- #
# Keyword router: one classification per live probe
# ---------------------------------------------------------------------- #


def test_lookup_probe_detects_research() -> None:
    assert _router().detect_domain("Look up the current population of Japan") == "research"


def test_python_function_probe_detects_coding() -> None:
    router = _router()
    assert (
        router.detect_domain("Write a Python function that reverses a string, just the code.")
        == "coding"
    )


def test_explain_probe_is_general_not_coding() -> None:
    router = _router()
    domain = router.detect_domain("Explain why the sky is blue in simple terms.")
    assert domain in ("general", "research")
    assert domain != "coding"


def test_email_draft_probe_is_general_writing() -> None:
    # No writing domain exists in the approved roster taxonomy
    # (coding/personal/work/business/research); writing maps to general,
    # which pick_domain_agent resolves to the seeded research-agent.
    router = _router()
    domain = router.detect_domain("Draft a short polite email to my landlord about a dripping tap")
    assert domain == "general"


def test_word_arithmetic_probe_stays_research() -> None:
    # Word-form arithmetic is outside the deterministic-arithmetic grammar
    # and "what is" has always detected research; that mapping is kept.
    assert _router().detect_domain("What is 28473 multiplied by 91?") == "research"


@pytest.mark.asyncio
async def test_router_routes_each_probe_to_expected_agent() -> None:
    router = _router()
    assert (
        await router.route("Look up the current population of Japan", {})
    ).id == "research-agent"
    assert (
        await router.route("Write a Python function that reverses a string, just the code.", {})
    ).id == "coding-agent"
    explain = await router.route("Explain why the sky is blue in simple terms.", {})
    assert explain.domain != "coding"
    assert explain.id == "research-agent"
    email = await router.route("Draft a short polite email to my landlord about a dripping tap", {})
    assert email.id == "research-agent"
    assert email.domain != "coding"


@pytest.mark.asyncio
async def test_greeting_routes_to_general_not_first_registered_coding() -> None:
    agent = await _router().route("Hello!", {})
    assert agent.domain != "coding"
    assert agent.id == "research-agent"


@pytest.mark.asyncio
async def test_zero_signal_routes_to_general_not_registration_order() -> None:
    # LE-10 principle extended to the zero-score path: registration order
    # (coding first) must not crown a specialist for a signal-free ask.
    router = MessageRouter()
    router.register_agent(_agent("research-agent", "Research Agent", "research"))
    router.register_agent(_agent("coding-agent", "Coding Agent", "coding"))
    agent = await router.route("xyzzy qwerty plugh", {})
    assert agent.id == "research-agent"


# ---------------------------------------------------------------------- #
# Follow-up inheritance (keyword router)
# ---------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("And which month is best there to avoid the crowds?", id="and-there"),
        pytest.param("What about the crowds there?", id="what-about"),
        pytest.param("How does that work?", id="that"),
        pytest.param("And then?", id="and-then"),
    ],
)
def test_followup_shape_detection(message: str) -> None:
    assert is_followup_message(message)


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("Look up the current population of Japan", id="fresh-lookup"),
        pytest.param("Write a Python function that reverses a string", id="fresh-code"),
        pytest.param("Scan for vulnerabilities and exploits", id="fresh-security"),
    ],
)
def test_non_followup_shape_detection(message: str) -> None:
    assert not is_followup_message(message)


@pytest.mark.asyncio
async def test_followup_inherits_prior_research_domain() -> None:
    agent = await _router().route(
        "And which month is best there to avoid the crowds?",
        {"_prior_domain": "research"},
    )
    assert agent.id == "research-agent"
    assert agent.domain != "coding"


@pytest.mark.asyncio
async def test_followup_inherits_prior_coding_domain() -> None:
    # Inheritance is symmetric, not hard-coded to research.
    agent = await _router().route("And how do I test it there?", {"prior_domain": "coding"})
    assert agent.id == "coding-agent"


@pytest.mark.asyncio
async def test_strong_own_domain_beats_prior_domain() -> None:
    # A fresh, self-contained ask in a coding thread still routes on its
    # own signal; inheritance only fills a signal-free follow-up.
    agent = await _router().route("Look up the latest news on Kyoto", {"_prior_domain": "coding"})
    assert agent.id == "research-agent"


@pytest.mark.asyncio
async def test_followup_without_prior_falls_back_to_general() -> None:
    agent = await _router().route("And which month is best there to avoid the crowds?", {})
    assert agent.domain != "coding"
    assert agent.id == "research-agent"


# ---------------------------------------------------------------------- #
# Service route: deterministic intents beat a misrouting LLM router
# (fake LLM mimics the live classifier choice for each probe)
# ---------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_service_route_coding_probe_beats_llm_research_answer(started_service) -> None:
    calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        calls.append(prompt)
        return "research"  # the live misroute

    started_service._llm = fake_llm
    agent = await started_service.route(
        "Write a Python function that reverses a string, just the code.", {"sender": "t"}
    )
    assert agent.id == "coding-agent"
    assert agent.domain == "coding"
    assert calls == []  # deterministic intent pre-empts the LLM router


@pytest.mark.asyncio
async def test_service_route_explain_probe_beats_llm_coding_answer(started_service) -> None:
    calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        calls.append(prompt)
        return "coding"  # the LE-13c live misroute

    started_service._llm = fake_llm
    agent = await started_service.route(
        "Explain why the sky is blue in simple terms.", {"sender": "t"}
    )
    assert agent.domain != "coding"
    assert agent.id == "research-agent"
    assert calls == []


@pytest.mark.asyncio
async def test_service_route_email_probe_is_general_writing(started_service) -> None:
    calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        calls.append(prompt)
        return "research"

    started_service._llm = fake_llm
    agent = await started_service.route(
        "Draft a short polite email to my landlord about a dripping tap", {"sender": "t"}
    )
    assert agent.id == "research-agent"
    assert calls == []


@pytest.mark.asyncio
async def test_service_route_followup_inherits_prior_over_llm_coding(started_service) -> None:
    calls: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        calls.append(prompt)
        return "coding"  # the live follow-up misroute

    started_service._llm = fake_llm
    agent = await started_service.route(
        "And which month is best there to avoid the crowds?",
        {"sender": "t", "_prior_domain": "research"},
    )
    assert agent.id == "research-agent"
    assert calls == []


@pytest.mark.asyncio
async def test_llm_route_prompt_carries_guidance_and_prior_domain(started_service) -> None:
    prompts: list[str] = []

    async def fake_llm(prompt: str, context: dict[str, Any]) -> str:
        prompts.append(prompt)
        return "general"

    started_service._llm = fake_llm
    agent = await started_service.route(
        "Tell me something interesting about otters", {"sender": "t", "_prior_domain": "research"}
    )
    assert agent.id == "research-agent"
    assert len(prompts) == 1
    # Guidance for the live misclassifications + prior-domain context.
    assert "coding" in prompts[0]
    assert "general" in prompts[0]
    assert "research" in prompts[0]


@pytest.mark.asyncio
async def test_fast_direct_word_arithmetic_stays_research_domain() -> None:
    service = _bare_service()
    agent, reason = await service._fast_direct_agent("What is 28473 multiplied by 91?")
    assert agent is not None and agent.id == "research-agent"
    assert reason == "domain:research"


@pytest.mark.asyncio
async def test_fast_direct_greeting_lands_on_general_agent() -> None:
    service = _bare_service()
    agent, reason = await service._fast_direct_agent("Hello!")
    assert agent is not None
    assert agent.id == "research-agent"
    assert reason == "domain:general"


# ---------------------------------------------------------------------- #
# handle_message_turn: prior domain stamped server-side from thread history
# ---------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_thread_followup_inherits_prior_turn_domain(tmp_path) -> None:
    store = ThreadStore(str(tmp_path / "threads.db"))
    orchestrator = AgencyOrchestrator(
        memory_db_path=str(tmp_path / "memory.db"),
        llm=LLMAdapter(provider="echo", model="echo"),
    )
    service = ButlerService(
        config=ButlerConfig(
            llm_provider="none", decision_provider="none", persona_enabled=False, timeout=10.0
        ),
        orchestrator=orchestrator,
        thread_store=store,
    )
    captured: dict[str, Any] = {}

    async def echo_result(agent, text, merged, task_holder=None):
        captured.update(merged)
        if task_holder is not None:
            task_holder["task_id"] = "test-task"
        return f"echo: {text}", "test-task"

    service._execute_result = echo_result
    await service.start()
    try:
        workspace = service.create_workspace("alice", "WS")
        thread = service.create_thread("alice", workspace.id, "Kyoto")
        store.append_message("alice", thread.id, "user", "Look up the current best month for Kyoto")
        store.append_message("alice", thread.id, "assistant", "April and November are popular.")
        # Caller-supplied prior domains are stripped; the server stamps its own.
        turn = await service.handle_message_turn(
            "And which month is best there to avoid the crowds?",
            "alice",
            {"thread_id": thread.id, "_prior_domain": "coding", "prior_domain": "coding"},
        )
        assert turn.agent is not None
        assert turn.agent.domain != "coding"
        assert turn.agent.id == "research-agent"
        assert captured.get("_prior_domain") == "research"
    finally:
        await service.stop()
        store.close()


@pytest.mark.parametrize(
    ("message", "domain"),
    [
        ("Summarize this personal shopping list in one line: apples and bread.", "personal"),
        ("Summarize this work handoff: Sam drafts the agenda, Jo takes notes.", "work"),
        ("Summarise my business update: sold 18 cups.", "business"),
        ("Summarize this work Python function: def f(): pass", "coding"),
        ("Summarize this personalisation report", None),
    ],
)
def test_summary_domain_precedes_prior_turn(message, domain):
    assert _router().deterministic_domain(message) == domain
