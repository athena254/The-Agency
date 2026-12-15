"""FA-6 linear splitter: parent spawns <=4 single-role dependency children."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from agency.forge.evidence import EvidenceStore
from agency.forge.external_agent import ExternalAgentReport
from agency.forge.inspection import InspectionReport
from agency.forge.merge_queue import MergeQueueStore
from agency.forge.orchestration import BlacksmithOps, ForgeJob, JobState, LinearStep
from agency.forge.security_scan import SecurityReport
from tests._fake_paths import FAKE_REPO


def _report(report_id: str, gate: str = "PASS") -> ExternalAgentReport:
    now = datetime.now(UTC)
    root = "D:/fake/worktree"
    return ExternalAgentReport(
        report_id=report_id,
        created_at=now,
        worktree_path=root,
        branch="blacksmith-test",
        task="t",
        exit_code=0 if gate == "PASS" else 1,
        changed_paths=("src/x.py",),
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


def _ops(tmp_path: Path, runner, **over: object) -> BlacksmithOps:
    return BlacksmithOps(
        str(tmp_path / "jobs.db"),
        runner=runner,
        evidence=EvidenceStore(str(tmp_path / "evidence.db")),
        merge_queue=MergeQueueStore(str(tmp_path / "mq.db")),
        **over,  # type: ignore[arg-type]
    )


def _dispatch_until_parent_terminal(ops: BlacksmithOps, parent_id: str) -> ForgeJob:
    for _ in range(8):
        ops.dispatch_next()
        parent = ops.get(parent_id)
        if parent.state in (JobState.PASSED, JobState.FAILED):
            return parent
    raise AssertionError(f"parent never terminalized, state={ops.get(parent_id).state}")


def test_apprentice_only_chain_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agency.forge import apprentice as apprentice_module

    apprentice_calls: list[str] = []

    def fake_edit(repo: str, _command: object, task: str, **kwargs: object) -> ExternalAgentReport:
        apprentice_calls.append(str(kwargs.get("job_id")))
        return _report(f"apprentice-report-{len(apprentice_calls)}")

    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", fake_edit)
    striker_calls: list[str] = []

    def runner(*_a: object, **_k: object) -> ExternalAgentReport:
        striker_calls.append("striker")
        return _report("striker-report")

    ops = _ops(tmp_path, runner)
    try:
        parent, children = ops.submit_linear_split(
            title="Research then draft",
            repo=FAKE_REPO,
            steps=[
                LinearStep(title="research", task="Research step one", role="apprentice"),
                LinearStep(title="draft", task="Draft step two", role="apprentice"),
            ],
        )
        assert parent.container is True
        assert len(children) == 2
        assert children[0].depends_on == ()
        assert children[1].depends_on == (children[0].job_id,)
        assert all(c.parent_job_id == parent.job_id for c in children)
        assert all(c.role == "apprentice" for c in children)

        done = _dispatch_until_parent_terminal(ops, parent.job_id)
        assert done.state is JobState.PASSED
        assert [ops.get(c.job_id).state for c in children] == [
            JobState.AWAITING_HUMAN,
            JobState.AWAITING_HUMAN,
        ]
        # Sequential: second apprentice call happened only after first landed.
        assert apprentice_calls == [children[0].job_id, children[1].job_id]
        assert striker_calls == []  # genuine PASS verdicts never fall back
        for child in children:
            stored = ops.get(child.job_id)
            assert stored.report_id.startswith("apprentice-report-")
            assert ops.evidence.load(stored.report_id) is not None
    finally:
        ops.close()


def test_mixed_chain_attributes_each_step_to_actual_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.forge import apprentice as apprentice_module

    monkeypatch.setattr(
        apprentice_module,
        "run_apprentice_edit",
        lambda *a, **k: _report("apprentice-report-1"),
    )
    striker_tasks: list[str] = []

    def runner(_repo: str, _command: object, task: str, **_kwargs: object) -> ExternalAgentReport:
        striker_tasks.append(task)
        return _report("striker-report-2")

    ops = _ops(tmp_path, runner)
    try:
        parent, children = ops.submit_linear_split(
            title="Mixed chain",
            repo=FAKE_REPO,
            steps=[
                LinearStep(
                    title="research", task="Research the topic thoroughly", role="apprentice"
                ),
                LinearStep(title="polish", task="Polish the final wording now", role="striker"),
            ],
        )
        done = _dispatch_until_parent_terminal(ops, parent.job_id)
        assert done.state is JobState.PASSED
        first, second = ops.get(children[0].job_id), ops.get(children[1].job_id)
        assert first.role == "apprentice"
        assert first.report_id == "apprentice-report-1"
        assert ops.evidence.load(first.report_id) is not None
        assert second.role == "striker"
        assert second.report_id == "striker-report-2"
        assert ops.evidence.load(second.report_id) is not None
        assert "Polish the final wording now" in striker_tasks[0]
    finally:
        ops.close()


def test_missing_grant_step_blocked_and_successors_never_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agency.forge import apprentice as apprentice_module

    apprentice_calls: list[str] = []

    def fake_edit(repo: str, _command: object, task: str, **kwargs: object) -> ExternalAgentReport:
        apprentice_calls.append(str(kwargs.get("job_id")))
        return _report("apprentice-report")

    monkeypatch.setattr(apprentice_module, "run_apprentice_edit", fake_edit)

    def worker_available(job: object) -> tuple[bool, str]:
        if getattr(job, "step_index", -1) == 1:
            return False, "no grant for step two worker"
        return True, ""

    ops = _ops(tmp_path, lambda *a, **k: _report("striker"), worker_available=worker_available)
    try:
        parent, children = ops.submit_linear_split(
            title="Grant chain",
            repo=FAKE_REPO,
            steps=[
                LinearStep(title="one", task="First plain step", role="apprentice"),
                LinearStep(title="two", task="Second plain step", role="apprentice"),
                LinearStep(title="three", task="Third plain step", role="apprentice"),
            ],
        )
        done = _dispatch_until_parent_terminal(ops, parent.job_id)
        assert done.state is JobState.FAILED
        assert ops.get(children[0].job_id).state is JobState.AWAITING_HUMAN
        blocked = ops.get(children[1].job_id)
        assert blocked.state is JobState.BLOCKED
        assert "no grant for step two" in blocked.failure_detail
        successor = ops.get(children[2].job_id)
        assert successor.state is JobState.BLOCKED
        assert "dependency" in successor.failure_detail
        # The successor's worker was never invoked.
        assert apprentice_calls == [children[0].job_id]
    finally:
        ops.close()


def test_dependency_skip_does_not_block_independent_job(tmp_path: Path) -> None:
    seen_tasks: list[str] = []

    def runner(_repo: str, _command: object, task: str, **_kwargs: object) -> ExternalAgentReport:
        seen_tasks.append(task)
        return _report("runner-report")

    ops = _ops(tmp_path, runner)
    try:
        blocker = ops.submit("blocker", "blocker task", FAKE_REPO, role="striker", scope="docs")
        dependent = ops.submit(
            "dependent",
            "dependent task",
            FAKE_REPO,
            role="striker",
            scope="docs",
            depends_on=(blocker.job_id,),
        )
        independent = ops.submit(
            "independent", "independent task", FAKE_REPO, role="striker", scope="docs"
        )
        # Simulate the blocker being claimed in-flight by another controller:
        # it is out of the claimable set but not terminal, so the dependent
        # must be skipped without head-of-line blocking the independent job.
        ops._conn.execute(
            "UPDATE forge_jobs SET state = ? WHERE job_id = ?",
            (JobState.DISPATCHED.value, blocker.job_id),
        )
        ops._conn.commit()
        done = ops.dispatch_next()
        assert done is not None
        assert done.job_id == independent.job_id
        assert ops.get(dependent.job_id).state is JobState.QUEUED
        assert any("independent task" in t for t in seen_tasks)
    finally:
        ops.close()


def test_splitter_caps_at_four_steps(tmp_path: Path) -> None:
    ops = _ops(tmp_path, lambda *a, **k: _report("r"))
    try:
        steps = [
            LinearStep(title=f"s{i}", task=f"plain step {i}", role="striker") for i in range(5)
        ]
        with pytest.raises(ValueError, match="1..4|four|steps"):
            ops.submit_linear_split(title="too many", repo=FAKE_REPO, steps=steps)
        with pytest.raises(ValueError):
            ops.submit_linear_split(title="empty", repo=FAKE_REPO, steps=[])
        assert ops.status().total == 0
    finally:
        ops.close()
