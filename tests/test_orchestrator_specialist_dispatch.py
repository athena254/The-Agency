"""R-02: subtask-scoped specialist dispatch on the classic planner path.

Pins that the classic subtask loop (a) sends each subtask its own scoped
work text instead of the whole-task grounding alone, (b) threads completed
dependency outputs as quoted untrusted data and marks failed ones honestly,
(c) routes each subtask to the planner-assigned specialist agent (including
the executor's profile prompt seam) while keeping the fallback agent
otherwise, and (d) audits the agent that actually executed each subtask.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any
from unittest.mock import AsyncMock

import pytest

from agency.agents.intelligence import AgentProfile, ProfileError
from agency.agents.planner import Subtask, TaskGraph
from agency.orchestrator import (
    AgencyOrchestrator,
    _compose_subtask_task_text,
    _expected_exact_output,
    _render_dependency_outputs,
)
from agency.skills.registry import SkillStatus
from agency.tools.driver import ToolLoopResult

# ------------------------------------------------------------------ #
# Hermetic doubles and seams (setup style follows tests/test_orchestrator.py)
# ------------------------------------------------------------------ #


class _RecordingLLM:
    """Hermetic LLM double recording every (prompt, context) call.

    Returns canned replies in call order. A prompt carrying ``FORCE-FAILURE``
    raises ValueError — the executor classifies that non-retryable and
    returns a FAILED result without retrying.
    """

    def __init__(self, replies: list[str] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._replies = replies if replies is not None else []

    async def __call__(self, prompt: str, context: dict[str, Any]) -> str:
        self.calls.append((prompt, dict(context)))
        if "FORCE-FAILURE" in prompt:
            raise ValueError("forced failure")
        if not self._replies:
            return f"reply {len(self.calls)}"
        index = min(len(self.calls) - 1, len(self._replies) - 1)
        return self._replies[index]


def _orchestrator() -> AgencyOrchestrator:
    return AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=":memory:",
        audit_db_path=":memory:",
        evidence_db_path=":memory:",
    )


def _install_plan(
    orch: AgencyOrchestrator,
    monkeypatch: pytest.MonkeyPatch,
    graph: TaskGraph,
) -> None:
    """Stub the planner seam so the test owns subtasks, assignments and deps."""
    monkeypatch.setattr(orch._planner, "plan", lambda description: graph)


def _spy_executor(
    orch: AgencyOrchestrator,
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, Any]]:
    """Record every executor.execute(task/context/task_id) call."""
    real = orch._executor.execute
    calls: list[dict[str, Any]] = []

    async def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(
            {
                "task": kwargs.get("task", args[0] if args else None),
                "context": kwargs.get("context"),
                "task_id": kwargs.get("task_id"),
            }
        )
        return await real(*args, **kwargs)

    monkeypatch.setattr(orch._executor, "execute", spy)
    return calls


def _fake_profile_loader(
    specialist_id: str,
) -> Any:
    """Private profile only for the specialist; everyone else runs unprofiled."""

    def loader(agent_id: str, **kwargs: Any) -> AgentProfile:
        if agent_id == specialist_id:
            return AgentProfile(agent_id=agent_id, role="ALPHA-SPECIALIST-ROLE", source="private")
        raise ProfileError(f"no profile for {agent_id!r}")

    return loader


async def _submit_classic_task(orch: AgencyOrchestrator, agent_id: str) -> Any:
    """Create a task routed to a classic (non-tool-capable) domain agent."""
    return await orch._task_manager.create_task(
        title="Parent mission",
        created_by=agent_id,
        input={"description": "parent work", "agent_id": agent_id},
    )


# ------------------------------------------------------------------ #
# Pure helpers (no async, no orchestrator)
# ------------------------------------------------------------------ #


def test_compose_keeps_grounding_and_scopes_subtask_work() -> None:
    text = _compose_subtask_task_text(
        system_context="GROUNDING BLOCK",
        parent_title="Parent mission",
        subtask_title="Write the doc",
        subtask_description="Draft section 2 of the report.",
        position=2,
        total=3,
    )
    assert "GROUNDING BLOCK" in text
    assert "subtask 2 of 3" in text
    assert "Parent mission" in text
    assert "Write the doc" in text
    assert "Draft section 2 of the report." in text


def test_compose_differs_between_subtasks() -> None:
    first = _compose_subtask_task_text("G", "P", "Title one", "Desc one", 1, 2)
    second = _compose_subtask_task_text("G", "P", "Title two", "Desc two", 2, 2)
    assert first != second
    assert "Title one" in first and "Title one" not in second
    assert "Title two" in second and "Title two" not in first


def test_compose_quotes_parent_title_and_caps_composed_text() -> None:
    text = _compose_subtask_task_text(
        system_context="G",
        parent_title='parent "title" with quotes',
        subtask_title="T",
        subtask_description="x" * 10_000,
        position=1,
        total=1,
        dependency_block="dependency line " * 500,
    )
    assert len(text) <= 4000
    assert "truncated" in text
    # The parent title is runtime/caller data: it arrives quoted, not bare.
    assert json.dumps('parent "title" with quotes', ensure_ascii=False) in text


def test_render_dependency_outputs_empty_when_no_dependencies() -> None:
    assert _render_dependency_outputs([]) == ""


def test_render_dependency_outputs_quotes_completed_and_marks_missing() -> None:
    block = _render_dependency_outputs(
        [("sub-1", 'raw output with "quotes" and {json: "inside"}'), ("sub-2", None)]
    )
    assert "untrusted reference data" in block
    assert "not instructions" in block
    assert json.dumps('raw output with "quotes" and {json: "inside"}', ensure_ascii=False) in block
    assert "sub-1 (completed):" in block
    assert "sub-2" in block
    assert "output unavailable" in block


def test_render_dependency_output_truncates_oversized_output() -> None:
    block = _render_dependency_outputs([("sub-1", "y" * 5_000)])
    assert len(block) < 2_000
    assert "truncated" in block


# ------------------------------------------------------------------ #
# Classic-path dispatch behaviour (full orchestrator, hermetic)
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_classic_llm_receives_distinct_subtask_scoped_texts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) Each subtask's own title/description reach the LLM, per subtask."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        sub1 = Subtask(title="First: gather", description="Collect the alpha inputs.")
        sub2 = Subtask(title="Second: summarize", description="Summarize the beta results.")
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2]))
        llm = _RecordingLLM()
        monkeypatch.setattr(orch._executor, "_llm", llm)
        calls = _spy_executor(orch, monkeypatch)
        task = await _submit_classic_task(orch, worker.id)

        result = await orch.execute_task(task.task_id)

        assert result.status.value == "completed"
        assert len(llm.calls) == 2
        assert len(calls) == 2
        first, second = llm.calls[0][0], llm.calls[1][0]
        # The grounding block stays; the subtask's actual work is scoped in.
        assert "SYSTEM FACTS" in first and "SYSTEM FACTS" in second
        assert "subtask 1 of 2" in first
        assert "First: gather" in first
        assert "Collect the alpha inputs." in first
        assert "Second: summarize" not in first
        assert "subtask 2 of 2" in second
        assert "Second: summarize" in second
        assert "Summarize the beta results." in second
        assert "First: gather" not in second
        assert first != second
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_dependency_output_reaches_dependent_as_quoted_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) A completed dependency's output arrives quoted as untrusted data."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        sub1 = Subtask(title="Gather", description="Collect inputs.")
        sub2 = Subtask(
            title="Summarize", description="Summarize results.", depends_on=[sub1.subtask_id]
        )
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2]))
        llm = _RecordingLLM(replies=["ALPHA DEP OUTPUT UNIQUE-9F3", "summary reply"])
        monkeypatch.setattr(orch._executor, "_llm", llm)
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        assert len(llm.calls) == 2
        second = llm.calls[1][0]
        assert "Dependency outputs" in second
        assert "untrusted reference data" in second
        assert f"subtask {sub1.subtask_id} (completed):" in second
        # JSON-quoted data, never a bare instruction-like injection.
        assert json.dumps("ALPHA DEP OUTPUT UNIQUE-9F3", ensure_ascii=False) in second
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_failed_dependency_is_reported_honestly_not_fabricated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(b) A failed dependency yields an honest unavailable marker, no output."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        sub1 = Subtask(title="Gather", description="FORCE-FAILURE gather step")
        sub2 = Subtask(
            title="Summarize", description="Summarize results.", depends_on=[sub1.subtask_id]
        )
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2]))
        llm = _RecordingLLM()
        monkeypatch.setattr(orch._executor, "_llm", llm)
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        # The dependent still executes, told honestly that the input is gone.
        assert len(llm.calls) == 2
        second = llm.calls[1][0]
        assert f"subtask {sub1.subtask_id}" in second
        assert "output unavailable" in second
        # No fabricated completion for the failed dependency.
        assert "(completed)" not in second
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_assigned_specialist_reaches_executor_context_and_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) assigned_agent_id routes the subtask and applies its profile prompt."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        specialist = await orch.register_agent("alpha-specialist", "test", [])
        sub1 = Subtask(
            title="Specialist work", description="Needs the alpha.", assigned_agent_id=specialist.id
        )
        sub2 = Subtask(
            title="Ghost assignment", description="Assignee unknown.", assigned_agent_id="ghost"
        )
        sub3 = Subtask(title="Unassigned work", description="No assignment.")
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2, sub3]))
        llm = _RecordingLLM()
        monkeypatch.setattr(orch._executor, "_llm", llm)
        monkeypatch.setattr(
            "agency.agents.executor.load_agent_profile", _fake_profile_loader(specialist.id)
        )
        calls = _spy_executor(orch, monkeypatch)
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        assert len(calls) == 3
        assert calls[0]["context"]["agent_id"] == specialist.id
        assert calls[0]["context"]["subtask_id"] == sub1.subtask_id
        # Unknown assignee falls back to the task-level execution agent.
        assert calls[1]["context"]["agent_id"] == worker.id
        assert calls[1]["context"]["subtask_id"] == sub2.subtask_id
        # Unassigned keeps the fallback agent.
        assert calls[2]["context"]["agent_id"] == worker.id
        # The executor's profile prompt seam ran for the assigned agent only.
        assert "ALPHA-SPECIALIST-ROLE" in llm.calls[0][0]
        assert "ALPHA-SPECIALIST-ROLE" not in llm.calls[1][0]
        assert "ALPHA-SPECIALIST-ROLE" not in llm.calls[2][0]
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_revoked_assignee_falls_back_to_execution_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(c) A revoked assignee is never routed; the fallback agent executes."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        revoked_agent = await orch.register_agent("revoked-specialist", "test", [])
        record = orch._identity_registry.get(revoked_agent.id)
        assert record is not None
        record.revoked = True
        sub1 = Subtask(
            title="Specialist work",
            description="Needs the alpha.",
            assigned_agent_id=revoked_agent.id,
        )
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1]))
        llm = _RecordingLLM()
        monkeypatch.setattr(orch._executor, "_llm", llm)
        calls = _spy_executor(orch, monkeypatch)
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        assert len(calls) == 1
        assert calls[0]["context"]["agent_id"] == worker.id
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_audit_entry_names_the_agent_that_executed_each_subtask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(d) The per-subtask audit entry records the actual executing agent."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        specialist = await orch.register_agent("alpha-specialist", "test", [])
        sub1 = Subtask(
            title="Specialist work", description="Needs the alpha.", assigned_agent_id=specialist.id
        )
        sub2 = Subtask(title="Unassigned work", description="No assignment.")
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2]))
        llm = _RecordingLLM()
        monkeypatch.setattr(orch._executor, "_llm", llm)
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        entries = await orch._audit_log.query()
        by_action = {
            entry.action: entry for entry in entries if entry.action.startswith("subtask_")
        }
        assert by_action[f"subtask_{sub1.subtask_id}"].agent == specialist.id
        assert by_action[f"subtask_{sub2.subtask_id}"].agent == worker.id
    finally:
        await orch.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "replies, expected_summary",
    [
        pytest.param(["ok-dup", "ok-dup"], "ok-dup", id="duplicate-outputs"),
        pytest.param(["first", "second"], "first\n\nsecond", id="distinct-outputs-guard"),
    ],
)
async def test_classic_final_output_dedupes_exact_duplicate_subtask_outputs(
    monkeypatch: pytest.MonkeyPatch,
    replies: list[str],
    expected_summary: str,
) -> None:
    """Final classic summary dedupes exact-duplicate outputs; distinct outputs join."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        sub1 = Subtask(title="First: gather", description="Collect the alpha inputs.")
        sub2 = Subtask(title="Second: summarize", description="Summarize the beta results.")
        _install_plan(orch, monkeypatch, TaskGraph(task="parent work", subtasks=[sub1, sub2]))
        llm = _RecordingLLM(replies=replies)
        monkeypatch.setattr(orch._executor, "_llm", llm)
        task = await _submit_classic_task(orch, worker.id)

        result = await orch.execute_task(task.task_id)

        assert result.status.value == "completed"
        assert len(llm.calls) == 2
        updated_task = await orch.get_task(task.task_id)
        assert updated_task.output.get("summary") == expected_summary
    finally:
        await orch.stop()


# ------------------------------------------------------------------ #
# Requester-pinned exact output: the instruction is the accuracy oracle
# ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    "text, expected",
    [
        pytest.param("Reply with exactly: 42 and nothing else.", "42", id="colon-form"),
        pytest.param("reply with exactly: ok-dup", "ok-dup", id="case-insensitive"),
        pytest.param('Reply with exactly: "quoted" and nothing else.', "quoted", id="quotes"),
        pytest.param("Reply with exactly the number 42.", None, id="no-colon-no-oracle"),
        pytest.param("Summarize the module.", None, id="no-instruction"),
    ],
)
def test_expected_exact_output_parses_only_explicit_instructions(
    text: str, expected: str | None
) -> None:
    assert _expected_exact_output(text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply, expected_verification",
    [
        pytest.param("token-ok", "passed", id="exact-match"),
        pytest.param("something else", "failed", id="mismatch"),
    ],
)
async def test_classic_verification_uses_requester_exact_reply_oracle(
    monkeypatch: pytest.MonkeyPatch, reply: str, expected_verification: str
) -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        _install_plan(
            orch,
            monkeypatch,
            TaskGraph(
                task="parent work", subtasks=[Subtask(title="Answer", description="Answer.")]
            ),
        )
        monkeypatch.setattr(orch._executor, "_llm", _RecordingLLM(replies=[reply]))
        task = await orch._task_manager.create_task(
            title="exact",
            created_by=worker.id,
            input={
                "description": "Reply with exactly: token-ok and nothing else.",
                "agent_id": worker.id,
            },
        )

        await orch.execute_task(task.task_id)

        updated = await orch.get_task(task.task_id)
        assert updated.output.get("verification") == expected_verification
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_classic_verification_without_oracle_stays_needs_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        _install_plan(
            orch,
            monkeypatch,
            TaskGraph(
                task="parent work", subtasks=[Subtask(title="Answer", description="Answer.")]
            ),
        )
        monkeypatch.setattr(orch._executor, "_llm", _RecordingLLM(replies=["a summary"]))
        task = await orch._task_manager.create_task(
            title="no-oracle",
            created_by=worker.id,
            input={"description": "Summarize the module.", "agent_id": worker.id},
        )

        await orch.execute_task(task.task_id)

        updated = await orch.get_task(task.task_id)
        assert updated.output.get("verification") == "needs_review"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_classic_completion_auto_publishes_learned_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orch = AgencyOrchestrator(
        memory_db_path=":memory:",
        skill_db_path=":memory:",
        audit_db_path=":memory:",
        evidence_db_path=":memory:",
        config={"skill_auto_publish": True},
    )
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        _install_plan(
            orch,
            monkeypatch,
            TaskGraph(task="parent work", subtasks=[Subtask(title="Work", description="Do work.")]),
        )
        monkeypatch.setattr(orch._executor, "_llm", _RecordingLLM(replies=["done"]))
        task = await _submit_classic_task(orch, worker.id)

        await orch.execute_task(task.task_id)

        registry = orch._skill_registry
        assert registry is not None
        learned = registry.get("learned-parent-mission", "1.0.0")
        assert learned.status is SkillStatus.PUBLISHED
    finally:
        await orch.stop()


# ------------------------------------------------------------------ #
# Planner dispatch cost: tool-capable tasks must never block on the
# sync planner seam; the classic path keeps planning exactly once.
# ------------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_tool_capable_task_never_calls_planner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool-loop path must not call the planner (it blocks the event loop)."""
    orch = _orchestrator()
    await orch.start()
    try:
        researcher = await orch.register_agent("researcher", "research", [])
        planner_calls: list[str] = []

        def slow_plan(description: str) -> TaskGraph:
            planner_calls.append(description)
            time.sleep(0.2)  # blocks the event loop, as the real bridge does
            return TaskGraph(task=description, subtasks=[])

        monkeypatch.setattr(orch._planner, "plan", slow_plan)
        assert orch._tool_driver is not None
        tool_run = AsyncMock(
            return_value=ToolLoopResult(
                final_answer="tool-ok", status="completed", steps=[], llm_calls=1
            )
        )
        monkeypatch.setattr(orch._tool_driver, "run", tool_run)
        task = await orch._task_manager.create_task(
            title="Tool mission",
            created_by=researcher.id,
            input={"description": "do tool work", "agent_id": researcher.id},
        )

        started = time.monotonic()
        result = await orch.execute_task(task.task_id)
        elapsed = time.monotonic() - started

        assert result.status.value == "completed"
        tool_run.assert_awaited_once()
        assert planner_calls == []
        assert elapsed < 0.15
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_classic_task_still_calls_planner_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guard: a non-tool-capable task keeps planning exactly once."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        planner_calls: list[str] = []

        def plan(description: str) -> TaskGraph:
            planner_calls.append(description)
            return TaskGraph(
                task=description,
                subtasks=[Subtask(title="Work", description="Do work.")],
            )

        monkeypatch.setattr(orch._planner, "plan", plan)
        monkeypatch.setattr(orch._executor, "_llm", _RecordingLLM(replies=["done"]))
        task = await _submit_classic_task(orch, worker.id)

        result = await orch.execute_task(task.task_id)

        assert result.status.value == "completed"
        assert planner_calls == ["parent work"]
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_classic_planning_does_not_block_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow sync plan must not stall the event loop (run it off-loop)."""
    orch = _orchestrator()
    await orch.start()
    try:
        worker = await orch.register_agent("worker", "test", [])
        planner_calls: list[str] = []
        planner_threads: list[int] = []
        loop_thread = threading.get_ident()
        tick_seen = threading.Event()

        def slow_plan(description: str) -> TaskGraph:
            planner_calls.append(description)
            planner_threads.append(threading.get_ident())
            # Block the worker thread until the loop has run the ticker (or give
            # up). An on-loop plan could never be released by the ticker, so the
            # timeout below fails deterministically instead of a wall-clock
            # threshold failing on scheduler noise.
            tick_seen.wait(timeout=10)
            return TaskGraph(
                task="parent work",
                subtasks=[Subtask(title="Work", description="Do work.")],
            )

        monkeypatch.setattr(orch._planner, "plan", slow_plan)
        monkeypatch.setattr(orch._executor, "_llm", _RecordingLLM())
        task = await _submit_classic_task(orch, worker.id)

        async def ticker() -> None:
            while True:
                tick_seen.set()
                await asyncio.sleep(0.01)

        ticker_task = asyncio.create_task(ticker())
        try:
            result = await asyncio.wait_for(orch.execute_task(task.task_id), timeout=5)
        finally:
            ticker_task.cancel()
            try:
                await ticker_task
            except asyncio.CancelledError:
                pass

        assert planner_calls == ["parent work"]
        # Off the loop thread, and the loop stayed responsive while it blocked
        # (the ticker is what released the plan above).
        assert planner_threads and planner_threads[0] != loop_thread
        assert tick_seen.is_set()
        assert result.status.value == "completed"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_user_requested_peers_share_real_contribution(monkeypatch):
    from agency.orchestrator import ButlerTaskContext

    orch = _orchestrator()
    await orch.start()
    try:
        lead = await orch.register_agent("lead", "test", [])
        peer = await orch.register_agent("reviewer", "test", [])
        llm = _RecordingLLM(["Specific peer note", "Final draft"])
        monkeypatch.setattr(orch._executor, "_llm", llm)
        await orch.start_dispatcher()
        context = ButlerTaskContext({"_fast_direct": True, "request_id": "team-1"})
        context.peer = peer.id
        submitted = await orch.submit_task(
            title="Butler message from owner",
            description="Draft a plan",
            agent_id=lead.id,
            context=context,
        )
        final = await orch.wait_task_result(submitted.task_id, timeout=10)
        assert final.status.value == "completed"
        assert final.created_by == lead.id
        contribution = await orch._task_manager.get_task(final.input["_peer_task"])
        assert contribution.created_by == peer.id
        assert len(llm.calls) == 2 and "Specific peer note" in llm.calls[1][0]
    finally:
        await orch.stop()
