"""Tests for the human approval surface."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.approvals import ApprovalError, decide, list_briefs
from agency.forge.orchestration import BlacksmithOps, JobState


def _awaiting(tmp_path: Path) -> tuple[BlacksmithOps, str]:
    ops = BlacksmithOps(str(tmp_path / "jobs.db"))
    job = ops.submit("build slice", "do the work", str(tmp_path / "repo"))
    ops._transition(job, JobState.AWAITING_HUMAN, "test_setup")
    return ops, job.job_id


def test_lists_only_awaiting_jobs(tmp_path: Path) -> None:
    ops, job_id = _awaiting(tmp_path)
    try:
        briefs = list_briefs(ops)
        assert [brief.job_id for brief in briefs] == [job_id]
        assert briefs[0].state == JobState.AWAITING_HUMAN.value
    finally:
        ops.close()


def test_approve_records_without_shipping(tmp_path: Path) -> None:
    ops, job_id = _awaiting(tmp_path)
    try:
        record = decide(ops, job_id, "alice", "approve", note="looks good")
        assert record.decision == "approve"
        assert record.state_after == JobState.AWAITING_HUMAN.value
        assert "no_release_authorization" in record.caveats
    finally:
        ops.close()


def test_reject_blocks_the_job(tmp_path: Path) -> None:
    ops, job_id = _awaiting(tmp_path)
    try:
        record = decide(ops, job_id, "alice", "reject")
        assert record.state_after == JobState.BLOCKED.value
        assert list_briefs(ops) == ()
    finally:
        ops.close()


def test_generic_approver_and_bad_decision_are_refused(tmp_path: Path) -> None:
    ops, job_id = _awaiting(tmp_path)
    try:
        with pytest.raises(ApprovalError):
            decide(ops, job_id, "agent", "approve")
        with pytest.raises(ApprovalError):
            decide(ops, job_id, "alice", "ship")
    finally:
        ops.close()


# --------------------------------------------------------------------------- #
# X15: decision packets per mandatory category
# --------------------------------------------------------------------------- #
CATEGORY_PATHS = {
    "auth": "src/auth/login.py",
    "payments": "billing/checkout.py",
    "permissions": "src/acl/roles.py",
    "crypto": "src/crypto/keyring.py",
    "vendor_spend": "vendor/invoice.py",
    "legal_safety": "legal/terms.md",
    "factory_guardrails": ".github/workflows/ci.yml",
}


def _job_for(path: str):
    from types import SimpleNamespace

    from agency.forge.orchestration import JobState

    return SimpleNamespace(
        job_id="job-1",
        title="Consequential change",
        state=JobState.AWAITING_HUMAN,
        gate="PASS",
        report_id="r-1",
        changed_paths=(path,),
        repo="C:/repo",
    )


def test_each_mandatory_category_gets_a_complete_packet() -> None:
    from datetime import UTC, datetime

    from agency.forge.approvals import make_decision_packet, validate_decision_packet
    from agency.forge.human_gates import required_human_gates

    now = datetime(2026, 1, 1, tzinfo=UTC)
    for category, path in CATEGORY_PATHS.items():
        job = _job_for(path)
        assert category in required_human_gates(job.changed_paths)
        packet = make_decision_packet(
            job, category=category, environment="local", candidate_id="cand-1", now=now
        )
        assert packet.context
        assert packet.evidence
        assert packet.options
        assert packet.recommendation == "escalate"
        assert packet.deadline
        assert packet.default_hold is True
        assert (
            validate_decision_packet(packet, environment="local", candidate_id="cand-1", now=now)
            == ()
        )


def test_packet_consumption_rejections() -> None:
    from datetime import UTC, datetime, timedelta

    from agency.forge.approvals import make_decision_packet, validate_decision_packet

    now = datetime(2026, 1, 1, tzinfo=UTC)
    packet = make_decision_packet(
        _job_for("src/auth/login.py"),
        category="auth",
        environment="local",
        candidate_id="cand-1",
        now=now,
    )

    assert "wrong_environment" in validate_decision_packet(packet, environment="prod", now=now)
    assert "reused_evidence" in validate_decision_packet(packet, candidate_id="cand-2", now=now)
    assert "decision_expired" in validate_decision_packet(packet, now=now + timedelta(hours=2))
    silent = packet.model_copy(update={"options": (), "recommendation": ""})
    assert "no_decision" in validate_decision_packet(silent, now=now)
    assert "default_must_hold" in validate_decision_packet(
        packet.model_copy(update={"default_hold": False}), now=now
    )
