"""Hermetic tests for BlacksmithOps: the Forge job lifecycle (fake worker)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from agency.admission.models import OwnerPrincipal
from agency.forge import board_bridge
from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.security_scan import SecurityReport
from agency.forge.worker_command import UnsupportedWorkerMode, build_worker_command
from agency.prototype.board import OpenTopic
from agency.prototype.collaboration import ConversationStore
from agency.prototype.forge_api import ForgeGateway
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


# --------------------------------------------------------------------------- #
# board bridge: a topic shows only committed events of trusted submissions
# --------------------------------------------------------------------------- #
async def _board_setup(tmp_path):
    store = ConversationStore(str(tmp_path / "board.db"))
    await store.initialize()
    principal = OwnerPrincipal("owner", "local", "subject")
    thread_id = "thread-1"
    await store.put_thread(principal, thread_id, "thread-request", "group", ["research"], None)
    opened = await store.board_open_topic(
        principal,
        OpenTopic(
            request_id="topic-1",
            thread_id=thread_id,
            work_id=thread_id,
            title="Docs",
            body="reviewed excerpt",
        ),
    )
    snapshot = board_bridge.Snapshot(topic_id=opened["topic_id"], seq=1, excerpt="reviewed excerpt")
    return store, principal, snapshot


async def _projected_bodies(store, principal, topic_id) -> list[str]:
    detail = await store.board_get_topic(principal, topic_id)
    return [post["body"] for post in detail["posts"][1:]]


async def _link_cursor(store) -> int:
    rows = await store._write(lambda c: c.execute("SELECT cursor FROM board_forge").fetchall())
    assert len(rows) == 1
    return int(rows[0][0])


async def test_fenced_noop_advances_cursor_and_later_event_projects_once(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    gateway = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=ops)
    store, principal, snapshot = await _board_setup(tmp_path)
    job, _ = ops.submit_once(
        request_key="trusted-1", fingerprint="a" * 64, title="t", task="x", repo=str(tmp_path)
    )
    queued = f"Forge {job.job_id} | QUEUED"
    try:
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": job.job_id}, "trusted-1"
        )

        # A fenced no-op projects nothing, but it is consumed: the durable
        # cursor advances past it (append-only, so nothing is lost).
        ops._fenced(job, "result_fenced", "stale lease generation 0")
        fenced_seq = gateway.events(job.job_id)[-1]["seq"]
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == [queued]
        assert await _link_cursor(store) == fenced_seq

        # Replaying the same refresh neither duplicates the post nor moves on.
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == [queued]
        assert await _link_cursor(store) == fenced_seq

        # A later real transition has a higher seq: it still projects once.
        moved = ops._transition(job, JobState.FAILED, "job_failed", "boom")
        assert moved is not None
        final_seq = gateway.events(job.job_id)[-1]["seq"]
        assert final_seq > fenced_seq
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        projected = await _projected_bodies(store, principal, snapshot.topic_id)
        assert projected == [queued, f"Forge {job.job_id} | FAILED"]
        assert await _link_cursor(store) == final_seq

        # Exactly once: another refresh adds nothing.
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == projected
    finally:
        gateway.close()


async def test_link_target_is_bound_to_the_gateway_paths(tmp_path) -> None:
    """Characterization: target hashes the absolute db and repo paths.

    Same paths (a restart) keep matching durable links; different paths do not.
    Pinned so a future change to the digest is a deliberate decision: old links
    must keep matching.
    """
    store, principal, snapshot = await _board_setup(tmp_path)
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    gateway = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=ops)
    job, _ = ops.submit_once(
        request_key="trusted-1", fingerprint="a" * 64, title="t", task="x", repo=str(tmp_path)
    )
    queued = f"Forge {job.job_id} | QUEUED"
    try:
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": job.job_id}, "trusted-1"
        )
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == [queued]
        linked_target = board_bridge.target(gateway)
    finally:
        gateway.close()

    # Restart with the same absolute paths: same target, the link still
    # matches, and the durable cursor keeps the post from replaying.
    restarted_ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    restarted = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=restarted_ops)
    try:
        assert board_bridge.target(restarted) == linked_target
        await board_bridge.refresh(store, principal, snapshot.topic_id, restarted)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == [queued]
    finally:
        restarted.close()

    # Restart with different paths: a different target silently orphans the
    # same link, so nothing new is projected.
    moved = ForgeGateway(tmp_path / "moved.db", tmp_path / "moved-repo")
    try:
        assert board_bridge.target(moved) != linked_target
        await board_bridge.refresh(store, principal, snapshot.topic_id, moved)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == [queued]
    finally:
        moved.close()


async def test_forged_forge_link_projects_nothing(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    gateway = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=ops)
    store, principal, snapshot = await _board_setup(tmp_path)
    trusted, _ = ops.submit_once(
        request_key="trusted-1", fingerprint="a" * 64, title="t", task="x", repo=str(tmp_path)
    )
    unrelated, _ = ops.submit_once(
        request_key="other-1", fingerprint="b" * 64, title="t", task="x", repo=str(tmp_path)
    )
    try:
        # An existing job that is not this request's job, and an unknown job id.
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": unrelated.job_id}, "trusted-1"
        )
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": "unknown-job"}, "trusted-1"
        )
        rows = await store._write(lambda c: c.execute("SELECT job FROM board_forge").fetchall())
        assert rows == []
        assert await _projected_bodies(store, principal, snapshot.topic_id) == []

        # The trusted submission is recorded and its committed event is shown.
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": trusted.job_id}, "trusted-1"
        )
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        detail = await store.board_get_topic(principal, snapshot.topic_id)
        assert [post["body"] for post in detail["posts"][1:]] == [
            f"Forge {trusted.job_id} | QUEUED"
        ]
        assert detail["posts"][1]["actor_kind"] == "system"
        assert detail["posts"][1]["actor_id"] == "forge"
    finally:
        gateway.close()


async def test_stale_lease_fenced_event_projects_no_post(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    gateway = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=ops)
    store, principal, snapshot = await _board_setup(tmp_path)
    job, _ = ops.submit_once(
        request_key="trusted-1", fingerprint="a" * 64, title="t", task="x", repo=str(tmp_path)
    )
    try:
        # The production writer for a result refused by a stale lease: the event
        # records the same state on both sides and must never become a post.
        ops._fenced(job, "result_fenced", "stale lease generation 0")

        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": job.job_id}, "trusted-1"
        )
        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        bodies = await _projected_bodies(store, principal, snapshot.topic_id)
        assert bodies == [f"Forge {job.job_id} | QUEUED"]
        pattern = re.compile(rf"Forge {re.escape(job.job_id)} \| [A-Z_]+\Z")
        assert all(pattern.fullmatch(body) for body in bodies)
    finally:
        gateway.close()


async def test_link_to_an_unloadable_job_projects_no_post(tmp_path) -> None:
    ops, _ = _ops(tmp_path, lambda *a, **k: _report())
    gateway = ForgeGateway(tmp_path / "jobs.db", tmp_path, ops=ops)
    store, principal, snapshot = await _board_setup(tmp_path)
    job, _ = ops.submit_once(
        request_key="trusted-1", fingerprint="a" * 64, title="t", task="x", repo=str(tmp_path)
    )
    try:
        # A durable link outlives its job: the events remain but the job row is gone.
        ops._conn.execute("DELETE FROM forge_jobs WHERE job_id = ?", (job.job_id,))
        ops._conn.commit()
        await board_bridge.link(
            store, principal, snapshot, gateway, {"job_id": job.job_id}, "trusted-1"
        )

        await board_bridge.refresh(store, principal, snapshot.topic_id, gateway)
        assert await _projected_bodies(store, principal, snapshot.topic_id) == []
    finally:
        gateway.close()


@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "missing",
        "changed",
        "unapproved",
        "added",
        "invalid",
        "revoked",
        "managed",
        "replay",
        "override",
    ],
)
def test_queue_binds_approved_adapter(tmp_path, monkeypatch, change):
    import hashlib
    import json

    repo = tmp_path / "repo"
    path = repo / ".factory" / "adapter.yaml"
    path.parent.mkdir(parents=True)
    raw = b"version: 1\ntest_command: pytest -q\n"
    digest = hashlib.sha256(raw).hexdigest()
    policy = json.dumps({str(repo): digest})
    monkeypatch.delenv("AGENCY_FORGE_APPROVED_ADAPTERS", raising=False)
    if change not in ("added", "unapproved"):
        monkeypatch.setenv("AGENCY_FORGE_APPROVED_ADAPTERS", policy)
    if change not in ("added", "managed"):
        path.write_bytes(raw)
    calls = []

    def capture(*args, **kwargs):
        calls.append(args[2])
        return _report()

    ops, _ = _ops(tmp_path, capture)
    try:
        if change == "replay":
            submission = {
                "request_key": "once",
                "fingerprint": "abc",
                "repo": str(repo),
                "title": "Docs",
                "task": "Update the README",
            }
            job, _ = ops.submit_once(**submission)
            path.write_bytes(raw + b"build_command: make\n")
            replay, _ = ops.submit_once(**submission)
            assert replay.job_id == job.job_id and replay.adapter_sha256 == digest
        else:
            job = ops.submit(
                "Docs",
                "Update the README",
                str(repo),
                role="striker",
                route="managed" if change == "managed" else "standard",
                verify_command="other" if change == "override" else "",
            )
        if change == "changed":
            path.write_bytes(raw + b"lint_command: ruff check\n")
        if change == "invalid":
            path.write_text("version: [")
        if change == "missing":
            path.unlink()
        if change == "added":
            path.write_bytes(raw)
            monkeypatch.setenv("AGENCY_FORGE_APPROVED_ADAPTERS", policy)
        if change == "revoked":
            monkeypatch.delenv("AGENCY_FORGE_APPROVED_ADAPTERS")
        result = ops.dispatch_next()
        if change == "valid":
            assert ops.get(job.job_id).adapter_sha256 == digest
            assert len(calls) == 1 and digest in calls[0] and "pytest -q" in calls[0]
        else:
            assert not calls
            assert result.state == JobState.BLOCKED
    finally:
        ops.close()
