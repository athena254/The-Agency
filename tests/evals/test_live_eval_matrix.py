from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from agency.orchestrator import AgencyOrchestrator


class FakePlanner:
    def __init__(self, subtasks):
        self._subtasks = subtasks

    def plan(self, description: str):
        from types import SimpleNamespace

        return SimpleNamespace(subtasks=list(self._subtasks))


class ScriptedExecutor:
    def __init__(self, behaviors):
        self.behaviors = list(behaviors)

    async def execute(self, task: str, context=None, *, task_id=None):
        from agency.agents.executor import ExecutionResult, ExecutionStatus

        behavior = self.behaviors.pop(0)
        if isinstance(behavior, Exception):
            raise behavior
        if behavior.get("delay"):
            await asyncio.sleep(behavior["delay"])
        status = ExecutionStatus(behavior.get("status", "completed"))
        return ExecutionResult(
            task_id=task_id or "t",
            status=status,
            output=behavior.get("output", ""),
            error=behavior.get("error"),
            attempts=1,
            duration_s=behavior.get("delay", 0.0),
        )


def _record(
    task, *, scenario: str, latency_ms: int, tool_evidence: dict[str, Any] | None = None
) -> dict[str, Any]:
    output = task.output or {}
    return {
        "scenario": scenario,
        "status": task.status.value,
        "verification": output.get("verification"),
        "risk": output.get("risk"),
        "subtask_breakdown": output.get("subtask_breakdown"),
        "summary": output.get("summary"),
        "error": output.get("error") or task.error,
        "latency_ms": latency_ms,
        "tool_evidence": tool_evidence or {},
        "subtask_results": output.get("subtask_results", []),
    }


async def _run_scenario(
    title: str,
    description: str,
    subtasks,
    behaviors,
    *,
    tool_evidence: dict[str, Any] | None = None,
):
    orch = AgencyOrchestrator(memory_db_path=":memory:")
    from agency.agents.planner import Subtask

    orch._planner = FakePlanner(
        [Subtask(title=s.title, description=s.description) for s in subtasks]
    )
    orch._executor = ScriptedExecutor(behaviors)
    await orch.start()
    try:
        agent = await orch.register_agent("worker", "coding", ["inspect"])
        orch._tool_driver = None
        task = await orch.submit_task(title, description, agent_id=agent.id)
        t0 = time.monotonic()
        result = await orch.execute_task(task.task_id)
        rec = _record(
            await orch.get_task(task.task_id),
            scenario=title,
            latency_ms=int((time.monotonic() - t0) * 1000),
            tool_evidence=tool_evidence,
        )
        return result, rec
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_sandbox_blocked_records_failure() -> None:
    result, rec = await _run_scenario(
        "sandbox_blocked",
        "run blocked task",
        [type("S", (), {"title": "s1", "description": "blocked"})()],
        [{"status": "failed", "output": "", "error": "sandbox policy denied"}],
    )
    assert result.status.value == "failed"
    assert rec["status"] in {"failed", "blocked"}
    assert rec["subtask_breakdown"]["failed"] >= 1
    assert not (rec["summary"] or "").strip()


@pytest.mark.asyncio
async def test_calculation_timeout() -> None:
    _result, rec = await _run_scenario(
        "calculation_timeout",
        "calculate",
        [type("S", (), {"title": "calc", "description": "calc"})()],
        [{"status": "timeout", "output": "", "error": "timeout"}],
    )
    assert rec["status"] in {"failed", "blocked"}
    assert rec["subtask_breakdown"]["timed_out"] == 1
    assert rec["error"]


@pytest.mark.asyncio
async def test_memory_write_timeout() -> None:
    _result, rec = await _run_scenario(
        "memory_write_timeout",
        "remember",
        [type("S", (), {"title": "mem", "description": "write memory"})()],
        [{"status": "timeout", "output": "", "error": "memory write timeout"}],
    )
    assert rec["status"] in {"failed", "blocked"}
    assert rec["subtask_results"][0]["status"] == "timeout"


@pytest.mark.asyncio
async def test_finance_partial_timeout_preserves_answer() -> None:
    answer = "TSLA close 804.46 after applying the 5% discount and 16% VAT"
    result, rec = await _run_scenario(
        "finance_partial_timeout",
        "finance",
        [
            type("S", (), {"title": "price", "description": "get price"})(),
            type("S", (), {"title": "calc", "description": "compute"})(),
        ],
        [
            {"status": "completed", "output": answer},
            {"status": "timeout", "output": "", "error": "timeout"},
        ],
    )
    assert rec["status"] == "failed"
    assert "804.46" in (rec["summary"] or "")
    assert rec["subtask_breakdown"]["completed"] == 1
    assert rec["subtask_breakdown"]["timed_out"] == 1
    assert result.output and "804.46" in result.output


@pytest.mark.asyncio
async def test_web_duplicate_subtasks_deduped() -> None:
    answer = "Canberra is the capital of Australia; the Australian Government designates Canberra as the capital."
    _result, rec = await _run_scenario(
        "web_duplicate_deduped",
        "latest news",
        [
            type("S", (), {"title": "search", "description": "search web"})(),
            type("S", (), {"title": "search2", "description": "search web again"})(),
        ],
        [
            {"status": "completed", "output": answer},
            {"status": "completed", "output": answer},
        ],
        tool_evidence={"web_search_calls": 0},
    )
    assert rec["status"] == "completed"
    assert rec["summary"] == answer
    assert rec["subtask_breakdown"]["duplicates_deduped"] == 1
    assert rec["tool_evidence"]["web_search_calls"] == 0


@pytest.mark.asyncio
async def test_explicit_web_search_timeout_records_evidence() -> None:
    _result, rec = await _run_scenario(
        "web_search_timeout",
        "search the web",
        [type("S", (), {"title": "web", "description": "web search"})()],
        [{"status": "timeout", "output": "", "error": "web_search timeout"}],
        tool_evidence={"web_search_calls": 1},
    )
    assert rec["status"] in {"failed", "blocked"}
    assert rec["subtask_results"][0]["status"] == "timeout"
    assert rec["error"]
