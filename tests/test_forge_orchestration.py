"""Hermetic tests for BlacksmithOps: the Forge job lifecycle (fake worker)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport
from agency.forge.worker_command import UnsupportedWorkerMode, build_worker_command
from agency.tools.registry import ToolRegistry
from tests._fake_paths import FAKE_REPO

MINI_ADD_CODE = """\
def _add(a, b):
    return a + b


async def run(args, ctx):
    return {"result": _add(int(args["a"]), int(args["b"]))}
"""

MINI_ADD_TESTS = """\
import asyncio

import tool


def test_add():
    assert asyncio.run(tool.run({"a": 2, "b": 3}, None)) == {"result": 5}
"""


def _report(
    gate: str = "PASS",
    *,
    isolation: tuple[str, ...] = (),
    changed: tuple[str, ...] = ("src/x.py",),
    failure: str = "",
) -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=str(uuid4()),
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0 if gate == "PASS" else 1,
        changed_paths=changed,
        isolation_violations=isolation,
        failure_detail=failure,
        inspection=InspectionReport(report_id=str(uuid4()), created_at=now, root=root, gate="PASS"),
        security=SecurityReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="PASS",
            scanned_files=1,
            skipped_files=0,
        ),
        gate=gate,  # type: ignore[arg-type]
    )


def _pass_review():
    from agency.forge.reviewer import ReviewReport

    return ReviewReport(
        report_id=str(uuid4()), created_at=datetime.now(UTC), root=".", gate="PASS", score=5
    )


class _StubLLM:
    model = "fixture-model"
    provider = "fixture"

    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts = []

    async def generate(self, prompt, context=None):
        self.prompts.append(prompt)
        item = self.responses.pop(0) if self.responses else ""
        if isinstance(item, Exception):
            raise item
        return item


def _valid_edits():
    import json

    return json.dumps(
        {
            "edits": [
                {
                    "op": "write_file",
                    "path": "src/x.py",
                    "content": "x = 1\n",
                }
            ]
        }
    )


def _ops(tmp_path, runner, **over):
    events: list[tuple[str, dict]] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        audit_sink=lambda event, payload: events.append((event, payload)),
        **over,
    )
    return ops, events


def test_submit_creates_queued_job(tmp_path) -> None:
    calls = []

    def runner(*a, **k):
        calls.append(a)
        return _report()

    ops, events = _ops(tmp_path, runner)
    try:
        job = ops.submit("Add x", "Add function x", FAKE_REPO)
        assert job.state is JobState.QUEUED
        assert job.attempts == 0
        assert job.job_id
        assert any(e == "job_submitted" for e, _ in events)
        # persisted: a fresh ops on the same db sees the job
        ops2 = BlacksmithOps(str(tmp_path / "jobs.db"), runner=runner)
        try:
            assert ops2.status().by_state["QUEUED"] == 1
        finally:
            ops2.close()
    finally:
        ops.close()


def test_submit_refuses_relative_repo(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    try:
        with pytest.raises(ValueError, match="absolute"):
            ops.submit("t", "task", "relative/repo")
    finally:
        ops.close()


def test_dispatch_pass_lands_in_merge_queue(tmp_path, monkeypatch) -> None:
    from agency.forge import apprentice as apprentice_module

    rep = _report()
    stub = _StubLLM([_valid_edits()])
    monkeypatch.setattr(apprentice_module, "build_apprentice_llm", lambda: stub)
    monkeypatch.setattr(apprentice_module, "run_review", lambda *a, **k: _pass_review())
    ops, events = _ops(tmp_path, lambda *a, **k: rep)
    try:
        job = ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        assert done.job_id == job.job_id
        assert done.state is JobState.AWAITING_HUMAN
        assert done.attempts == 1
        assert done.gate == "PASS"
        assert done.report_id == rep.report_id
        assert done.artifact_sha256
        assert done.merge_report_id
        mq = ops.merge_queue.load(done.merge_report_id)
        assert mq is not None
        assert mq.merge_allowed is False  # human approval still required
        assert ops.evidence.load(rep.report_id) is not None
        names = [e for e, _ in events]
        assert "job_dispatched" in names
        assert "job_passed" in names
        assert "job_awaiting_human" in names
    finally:
        ops.close()


def test_fail_retries_then_blocks(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report("FAIL", failure="tests failed"))
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker")
        states = []
        for _ in range(3):
            done = ops.dispatch_next()
            assert done is not None
            states.append(done.state)
        assert states == [JobState.FAILED, JobState.FAILED, JobState.BLOCKED]
        blocked = ops.get(job.job_id)
        assert blocked.attempts == 3
        assert "tests failed" in blocked.failure_detail
        assert ops.dispatch_next() is None  # nothing dispatchable left
        assert job.job_id in ops.status().blocked
    finally:
        ops.close()


def test_isolation_violation_fails_even_on_pass(tmp_path) -> None:
    rep = _report("PASS", isolation=("src/evil.py",))
    ops, _ = _ops(tmp_path, lambda *a, **k: rep)
    try:
        ops.submit("t", "task", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.FAILED
        assert "isolation" in done.failure_detail
        assert done.merge_report_id == ""
    finally:
        ops.close()


def test_one_job_per_dispatch_and_queue_order(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    try:
        j1 = ops.submit("first", "task 1", FAKE_REPO, role="striker")
        j2 = ops.submit("second", "task 2", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None and done.job_id == j1.job_id
        assert ops.get(j2.job_id).state is JobState.QUEUED
    finally:
        ops.close()


def test_crash_recovery_marks_dispatched_uncertain(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    try:
        job = ops.submit("t", "task", FAKE_REPO)
        # simulate a crash mid-dispatch: row left DISPATCHED
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ? WHERE job_id = ?",
            (JobState.DISPATCHED.value, job.job_id),
        )
        ops._conn.commit()
    finally:
        ops.close()
    ops2, events = _ops(tmp_path, lambda *a, **k: _report())
    try:
        recovered = ops2.get(job.job_id)
        assert recovered.state is JobState.UNCERTAIN
        assert ops2.dispatch_next() is None  # never auto-resumed
        assert any(e == "job_uncertain" for e, _ in events)
    finally:
        ops2.close()


def test_runner_exception_fails_honestly(tmp_path) -> None:
    def boom(*a, **k):
        raise RuntimeError("worker exploded")

    ops, _ = _ops(tmp_path, boom)
    try:
        ops.submit("t", "task", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        assert done.state is JobState.FAILED
        assert "RuntimeError" in done.failure_detail
        assert done.gate != "PASS"
    finally:
        ops.close()


def test_status_reports_queue(tmp_path) -> None:
    # Repairable evidence so the retry path (not the UNCERTAIN class) is exercised.
    ops, _ = _ops(tmp_path, lambda *a, **k: _report("FAIL", failure="AssertionError: no"))
    try:
        ops.submit("t", "task", FAKE_REPO, role="striker")
        for _ in range(3):
            ops.dispatch_next()
        status = ops.status()
        assert status.total == 1
        assert status.by_state.get("BLOCKED") == 1
        assert len(status.recent) == 1
    finally:
        ops.close()


def test_import_orders_do_not_cycle() -> None:
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    pairs = (
        ("agency.forge.orchestration", "agency.autonomy.engine"),
        ("agency.autonomy.engine", "agency.forge.orchestration"),
    )
    for first, second in pairs:
        proc = subprocess.run(
            [sys.executable, "-c", f"import {first}; import {second}; print('OK')"],
            capture_output=True,
            text=True,
            cwd=str(root),
            check=False,
            timeout=120,
        )
        assert proc.returncode == 0, proc.stderr[-800:]


def test_build_tool_job_refused_revision_is_failed(tmp_path, monkeypatch) -> None:
    from agency.autonomy import forge_auto
    from agency.autonomy.forge_auto import ToolBuildResult

    refused = ToolBuildResult(
        name="mini_add",
        gate="PASS",
        sha256="abc",
        report_id="report-refused",
        digest_conflict=True,
        detail="digest conflict for mini_add: approved revision required",
    )
    monkeypatch.setattr(forge_auto, "build_tool", lambda *a, **k: refused)
    ops = BlacksmithOps(str(tmp_path / "jobs.db"))
    try:
        ops.build_tool_job("mini_add", MINI_ADD_CODE, MINI_ADD_TESTS, ToolRegistry())
        jobs = [j for j in ops.status().recent if j.report_id == "report-refused"]
        assert len(jobs) == 1
        assert jobs[0].state is JobState.FAILED
        assert "digest conflict" in jobs[0].failure_detail
    finally:
        ops.close()


def test_build_tool_job_uses_real_gates(tmp_path) -> None:
    ops, events = _ops(tmp_path, lambda *a, **k: _report())
    registry = ToolRegistry()
    try:
        result = ops.build_tool_job("mini_add", MINI_ADD_CODE, MINI_ADD_TESTS, registry)
        assert result.gate == "PASS"
        assert result.registered is True
        assert result.sha256
        assert result.report_id
        assert any(e == "tool_build_recorded" for e, _ in events)
        jobs = ops.status().recent
        assert any(j.report_id == result.report_id for j in jobs)
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# work orders: the striker receives a rendered contract, retries get feedback
# --------------------------------------------------------------------------- #
def test_dispatch_renders_work_order_with_rules(tmp_path) -> None:
    tasks: list[str] = []

    def runner(repo, command, task, **k):
        tasks.append(task)
        return _report()

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit(
            "Add x",
            "Add function x",
            FAKE_REPO,
            role="striker",
            acceptance=("x adds two numbers",),
            test_paths=("tests/test_x.py",),
            scope="docs",
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert "STRIKER WORK ORDER" in tasks[0]
        assert "Add function x" in tasks[0]
        assert "KISS" in tasks[0]
        assert "x adds two numbers" in tasks[0]
        assert "tests/test_x.py" in tasks[0]
        assert "RETRY NOTE" not in tasks[0]
    finally:
        ops.close()


def test_retry_carries_failure_tail(tmp_path) -> None:
    tasks: list[str] = []
    calls = {"n": 0}

    def runner(repo, command, task, **k):
        calls["n"] += 1
        tasks.append(task)
        # Repairable evidence: an assertion failure is retried with its context.
        return _report("FAIL", failure="AssertionError: boom") if calls["n"] == 1 else _report()

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        first = ops.dispatch_next()
        assert first is not None and first.state is JobState.FAILED
        assert first.failure_detail.endswith("AssertionError: boom")
        second = ops.dispatch_next()
        assert second is not None and second.state is JobState.AWAITING_HUMAN
        assert "RETRY NOTE" in tasks[1]
        assert "attempt 2 of 3" in tasks[1]
        assert "boom" in tasks[1]
    finally:
        ops.close()


def test_failed_gate_records_review_citations(tmp_path) -> None:
    from agency.forge.reviewer import ReviewFinding, ReviewReport

    def runner(*a, **k):
        now = datetime.now(UTC)
        root = "D:/fake/worktree"
        review = ReviewReport(
            report_id=str(uuid4()),
            created_at=now,
            root=root,
            gate="FAIL",
            score=2,
            findings=(
                ReviewFinding(
                    path="src/x.py", line=7, rule_id="LLM901", severity="high", message="m"
                ),
                ReviewFinding(
                    path="src/y.py", line=2, rule_id="LINT002", severity="low", message="m"
                ),
            ),
        )
        return _report("FAIL", failure="gate FAIL").model_copy(update={"review": review})

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.FAILED
        assert "review findings: src/x.py:7 LLM901 (high)" in done.failure_detail
        assert "LINT002" not in done.failure_detail
    finally:
        ops.close()


def test_dispatch_records_one_cost_entry_per_attempt(tmp_path) -> None:
    from agency.forge.cost import CostStore

    costs = CostStore(str(tmp_path / "cost.db"))

    def runner(*a, **k):
        return _report()

    ops, _ = _ops(tmp_path, runner, costs=costs)
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        ops.dispatch_next()
        entries = costs.list_entries()
        assert len(entries) == 1
        assert entries[0].run_id.endswith("#a1")
        assert entries[0].model == "apprentice"
        assert entries[0].cost == 0.0
    finally:
        costs.close()
        ops.close()


def test_failed_gate_records_gate_breakdown(tmp_path) -> None:
    from agency.forge.test_runner import TestReport

    failing_tests = TestReport(
        report_id=str(uuid4()),
        created_at=datetime.now(UTC),
        root="D:/fake/worktree",
        workdir="D:/fake/worktree",
        command=("python", "-m", "pytest"),
        gate="FAIL",
        returncode=1,
        duration_s=0.5,
        stdout="1 failed, 25 passed\nAssertionError: boom",
        stderr="",
    )
    report = _report("FAIL", changed=("src/x.py",), failure="tests failed").model_copy(
        update={"tests": failing_tests}
    )

    def runner(*a, **k):
        return report

    ops, _ = _ops(tmp_path, runner)
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.FAILED
        assert "inspection=PASS" in done.failure_detail
        assert "security=PASS" in done.failure_detail
        assert "tests=FAIL" in done.failure_detail
        assert "review=not_run" in done.failure_detail
        assert "AssertionError: boom" in done.failure_detail
    finally:
        ops.close()


def test_pass_gate_detail_unchanged(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert done.failure_detail == ""
    finally:
        ops.close()


def test_missing_worker_command_blocks_striker_before_launch(tmp_path) -> None:
    # No runner and no worker_available injected: preflight resolves the
    # worker command on PATH and blocks before any launch.
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), command=("/nonexistent/bin-xyz",))
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker", scope="docs")
        assert ops._worker_available(job) == (
            False,
            "worker command not found: /nonexistent/bin-xyz",
        )
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.BLOCKED
        assert "worker command not found: /nonexistent/bin-xyz" in done.failure_detail
        assert done.attempts == 0
    finally:
        ops.close()


def test_present_worker_command_is_admitted(tmp_path) -> None:
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), command=("python",))
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker", scope="docs")
        assert ops._worker_available(job) == (True, "")
    finally:
        ops.close()


def test_missing_worker_command_does_not_hold_internal_apprentice(tmp_path) -> None:
    # Only the striker lane launches the worker command: an internal Apprentice
    # assignment is not blocked by a striker CLI this host does not have.
    ops = BlacksmithOps(str(tmp_path / "jobs.db"), command=("/nonexistent/bin-xyz",))
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="apprentice", scope="docs")
        assert ops._worker_available(job) == (True, "")
    finally:
        ops.close()


def test_injected_runner_keeps_worker_available_with_missing_command(tmp_path) -> None:
    calls: list[int] = []
    ops = BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=lambda *_a, **_k: calls.append(1) or _report(),
        command=("/nonexistent/bin-xyz",),
    )
    try:
        job = ops.submit("t", "task", FAKE_REPO, role="striker", scope="docs")
        assert ops._worker_available(job) == (True, "")
        done = ops.dispatch_next()
        assert done is not None and done.state is JobState.AWAITING_HUMAN
        assert calls == [1]
    finally:
        ops.close()


def test_a05_default_command_is_the_shared_supported_argv(tmp_path) -> None:
    captured: list[tuple] = []

    def runner(*a, **k):
        captured.append(a)
        return _report()

    ops, _ = _ops(tmp_path, runner, model="fixture/model")
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        done = ops.dispatch_next()
        assert done is not None
        assert len(captured) == 1
        command = captured[0][1]
        assert isinstance(command, list)
        assert command[:3] == ["opencode", "run", "--auto"]
        assert "--dir" not in command
        assert all("{workdir}" not in part for part in command)
        assert command[command.index("--model") + 1] == "fixture/model"
    finally:
        ops.close()


def test_a05_unsupported_mode_starts_zero_workers(tmp_path, monkeypatch) -> None:
    # No mode input exists on this route, so the builder failure is injected.
    calls: list[int] = []

    def _unsupported(**_: object) -> object:
        return build_worker_command(mode="dir")

    monkeypatch.setattr("agency.forge.orchestration.build_worker_command", _unsupported)
    with pytest.raises(UnsupportedWorkerMode, match="unsupported worker mode 'dir'"):
        BlacksmithOps(
            str(tmp_path / "jobs.db"),
            runner=lambda *_a, **_k: calls.append(1) or _report(),
        )
    assert calls == []


def test_a05_explicit_command_passes_through_byte_for_byte(tmp_path) -> None:
    captured: list[tuple] = []

    def runner(*a, **k):
        captured.append(a)
        return _report()

    explicit = ("my-agent", "run", "--flag", "value with spaces", "--model", "x/y#variant")
    ops, _ = _ops(tmp_path, runner, command=explicit, model="ignored/model")
    try:
        ops.submit("Add x", "Add function x", FAKE_REPO, role="striker")
        ops.dispatch_next()
        assert len(captured) == 1
        assert captured[0][1] == list(explicit)
    finally:
        ops.close()
