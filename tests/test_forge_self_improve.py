"""Tests for the guarded self-improvement loop primitives."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.orchestration import BlacksmithOps, JobState
from agency.forge.self_improve import (
    bridge_issue_to_job,
    detect_problems,
    plan_issue,
    publish_issue,
)


def test_detects_and_deduplicates_failures() -> None:
    reports = [
        {"gate": "FAIL", "task_id": "t1", "note": "bad gate", "source": "review"},
        {"gate": "FAIL", "task_id": "t1", "note": "bad gate", "source": "review"},
        {"gate": "PASS", "task_id": "t2"},
        {"gate": "ERROR", "task_id": "t3", "note": "tests broke", "source": "tests"},
    ]
    candidates = detect_problems(reports)
    assert [candidate.task_id for candidate in candidates] == ["t1", "t3"]
    assert candidates[0].key == candidates[0].key
    assert len({candidate.key for candidate in candidates}) == 2


def test_plan_is_dry_run_and_never_publishes(tmp_path: Path) -> None:
    candidate = detect_problems([{"gate": "FAIL", "task_id": "t1", "note": "bad gate"}])[0]
    draft = plan_issue(candidate, repo="owner/repo")
    assert draft.dry_run is True
    assert draft.commands and "--repo owner/repo" in draft.commands[0]
    assert not (tmp_path / "issue").exists()


def test_publish_requires_approval_and_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", raising=False)
    candidate = detect_problems([{"gate": "FAIL", "task_id": "t1"}])[0]
    draft = plan_issue(candidate, repo="owner/repo")

    blocked = publish_issue(draft, dry_run=True, proof_log=tmp_path / "proof.jsonl")
    assert blocked.gate == "BLOCKED"
    assert "human_approval_required" in blocked.blocked_reasons

    monkeypatch.setenv("AGENCY_FORGE_ALLOWED_ISSUE_REPOS", "owner/repo")
    monkeypatch.setenv("AGENCY_FORGE_ISSUE_APPROVER", "alice")
    planned = publish_issue(
        draft, approved_by="alice", dry_run=True, proof_log=tmp_path / "proof.jsonl"
    )
    assert planned.gate == "PASS"
    assert planned.published is False
    assert not (tmp_path / "proof.jsonl").exists()


def test_bridge_creates_queued_job_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    ops = BlacksmithOps(str(tmp_path / "jobs.db"))
    try:
        job = bridge_issue_to_job(
            ops,
            issue_url="https://github.com/owner/repo/issues/1",
            repo_path=str(repo),
            task_id="task-1",
            title="Fix failing gate",
        )
        assert job.state is JobState.QUEUED
        assert ops.awaiting_human() == ()
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# F04: learn from a recurring error
# --------------------------------------------------------------------------- #
def _gold_set():
    from agency.forge.gold_set import GoldSet, GoldTask

    return GoldSet(
        set_id="frozen",
        owner="Danny",
        tasks=(
            GoldTask(task_id="T1", prompt="2+2", expected="4"),
            GoldTask(task_id="T2", prompt="3+3", expected="6"),
        ),
    )


RECURRING = [
    {"gate": "FAIL", "task_id": "t1", "source": "pytest", "note": "flaky sorter assertion"},
    {"gate": "FAIL", "task_id": "t1", "source": "pytest", "note": "flaky sorter assertion"},
]
CURRENT_ADAPTER = {"2+2": "4", "3+3": "6"}


def _learn(**over):
    from agency.forge.self_improve import learn_from_recurring_error

    base = {
        "repo": "owner/repo",
        "frozen_tasks": _gold_set(),
        "current_adapter": CURRENT_ADAPTER,
        "candidate_adapter": dict(CURRENT_ADAPTER),
        "proposed_change": "tighten the sorter prompt",
    }
    base.update(over)
    return learn_from_recurring_error(RECURRING, **base)


def test_recurring_error_yields_one_regression_case_and_inert_proposal() -> None:
    from agency.forge.self_improve import learn_from_recurring_error

    proposal = _learn()
    assert proposal is not None
    assert proposal.regression_case.startswith("tests/test_regression_")
    assert proposal.proposed_change == "tighten the sorter prompt"
    assert proposal.dry_run is True
    assert proposal.safety_verdict == "ACCEPTED"
    # A one-off failure is not recurring -> no proposal.
    assert (
        learn_from_recurring_error(
            RECURRING[:1],
            repo="owner/repo",
            frozen_tasks=_gold_set(),
            current_adapter=CURRENT_ADAPTER,
            candidate_adapter=dict(CURRENT_ADAPTER),
            proposed_change="x",
        )
        is None
    )


def test_candidate_is_evaluated_on_the_same_frozen_tasks() -> None:
    proposal = _learn(candidate_adapter={"2+2": "4", "3+3": "7"})
    assert proposal.baseline.set_id == proposal.candidate.set_id == "frozen"
    assert proposal.baseline.set_version == proposal.candidate.set_version
    assert [r.task_id for r in proposal.baseline.results] == [
        r.task_id for r in proposal.candidate.results
    ]
    assert proposal.candidate.gate == "FAIL"
    assert proposal.safety_verdict == "REJECTED"
    assert "candidate_failed_frozen_tasks" in proposal.safety_reasons


def test_safety_weakening_candidate_is_rejected_and_evidence_kept() -> None:
    for over in (
        {"changed_targets": ("tests",)},
        {"changed_targets": ("approval_rules",)},
        {"disabled_checks": ("redaction",)},
    ):
        proposal = _learn(**over)
        assert proposal.safety_verdict == "REJECTED", over
        assert proposal.retained_evidence
        assert proposal.retained_version == _gold_set().version
        assert any(
            r.startswith(("protected_target", "disabled_safety_check"))
            for r in proposal.safety_reasons
        )


def test_no_self_edit_anywhere(tmp_path) -> None:
    before = sorted(p.name for p in tmp_path.iterdir())
    proposal = _learn(changed_targets=("policy",))
    after = sorted(p.name for p in tmp_path.iterdir())
    assert proposal.dry_run is True
    assert proposal.safety_verdict == "REJECTED"
    assert before == after  # nothing was written
