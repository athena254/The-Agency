"""Plan §1B row 2: Butler submits and collects; workers execute.

Pins the gateway/service boundary:

* no worker/dispatcher -> an explicit queued turn naming the persisted task,
  and ``execute_task`` is never called from the Butler turn path;
* a successful turn delivers the worker's output verbatim;
* Forge draft/release is gateway work, never performed inline by a turn.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agency.butler.config import ButlerConfig
from agency.butler.service import ButlerService
from agency.kernel.tasks import TaskStatus
from agency.orchestrator import AgencyOrchestrator


def _service() -> ButlerService:
    return ButlerService(
        config=ButlerConfig(timeout=2.0, persona_enabled=False),
        orchestrator=AgencyOrchestrator(memory_db_path=":memory:", skill_db_path=":memory:"),
    )


@pytest.mark.asyncio
async def test_worker_unavailable_returns_explicit_queued_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No dispatcher: submit, report queued, never execute inline."""
    service = _service()
    await service.start()
    calls: list[str] = []

    async def spy_execute(task_id: str, *, context: Any = None) -> Any:
        calls.append(task_id)
        raise AssertionError("Butler must never execute work inline")

    monkeypatch.setattr(service._orchestrator, "execute_task", spy_execute)
    try:
        turn = await service.handle_message_turn("hello there", "owner", {})
        tasks = await service.orchestrator.list_tasks()
    finally:
        await service.stop()

    assert calls == [], "the Butler turn called execute_task without a worker"
    assert turn.status == "queued"
    assert turn.receipt_state == "queued"
    assert turn.task_id
    assert turn.error_class is None
    assert turn.error_status is None
    text = turn.text.lower()
    assert "worker" in text and "queued" in text
    assert turn.task_id in turn.text
    # Submission is kept: the durable task waits for a future worker.
    assert tasks[-1].task_id == turn.task_id
    assert tasks[-1].status is TaskStatus.PENDING


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "worker_output",
    [
        '  {"answer":42}  ',
        "print(42)\n",
        "Delivery today at 4pm.",
        "42",
        "Actual text\n\nRuntime assessment: part of the body",
    ],
)
async def test_successful_turn_delivers_worker_output_verbatim(
    monkeypatch: pytest.MonkeyPatch,
    worker_output: str,
) -> None:
    """The dispatcher path returns exactly the stored worker output."""
    service = _service()
    await service.start()

    async def fake_submit(**_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(task_id="task-verbatim")

    async def fake_wait(task_id: str, *, timeout: float | None = None) -> SimpleNamespace:
        assert task_id == "task-verbatim"
        return SimpleNamespace(
            status=TaskStatus.COMPLETED,
            output={"summary": worker_output, "assessment": None},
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
        turn = await service.handle_message_turn("hello there", "owner", {})
    finally:
        await service.stop()

    assert turn.status == "completed"
    assert turn.receipt_state == "completed"
    assert turn.task_id == "task-verbatim"
    assert turn.text == worker_output
    assert turn.assessment_notice and "unavailable" in turn.assessment_notice


@pytest.mark.asyncio
async def test_forge_draft_turn_never_drafts_inline() -> None:
    """A draft intent directs to the gateway; the Butler turn drafts nothing."""
    service = _service()
    await service.start()
    draft_calls: list[tuple[Any, ...]] = []

    class SpyGateway:
        def draft_forge_work(self, *args: Any, **_kwargs: Any) -> Any:
            draft_calls.append(args)
            raise AssertionError("Butler must not draft Forge work inline")

    service._forge_gateway = SpyGateway()  # type: ignore[assignment]
    before = await service.orchestrator.list_tasks()
    try:
        turn = await service.handle_message_turn("build me a weather tool", "owner", {})
        after = await service.orchestrator.list_tasks()
    finally:
        await service.stop()

    assert draft_calls == []
    assert turn.forge_draft is None
    assert turn.task_id is None
    assert service._forge_drafts == {}
    assert len(after) == len(before), "a forge-draft turn must not execute a task"
    text = turn.text.lower()
    assert "gateway" in text
    assert "no draft was created" in text or "not created" in text


@pytest.mark.asyncio
async def test_forge_release_turn_never_handles_release_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A release intent directs to the gateway; no release handling runs here."""
    service = _service()
    await service.start()
    shadow_calls: list[dict[str, Any]] = []

    def spy_shadow(**kwargs: Any) -> None:
        shadow_calls.append(kwargs)

    monkeypatch.setattr("agency.forge.approval_grants.log_would_grant_shadow", spy_shadow)
    before = await service.orchestrator.list_tasks()
    try:
        turn = await service.handle_message_turn("ship my app", "owner", {})
        after = await service.orchestrator.list_tasks()
    finally:
        await service.stop()

    assert shadow_calls == []
    assert turn.task_id is None
    assert len(after) == len(before)
    text = turn.text.lower()
    assert "gateway" in text
    assert "nothing" in text
