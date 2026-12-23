"""Mandatory human gates are named from paths and shown in approval briefs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from agency.forge.approval_grants import ApprovalGrantStore
from agency.forge.approvals import ApprovalRecord, _brief
from agency.forge.gate_attestation import attest_human_gates
from agency.forge.human_gates import required_human_gates
from agency.forge.orchestration import JobState

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _bound_record(**over: object) -> dict:
    record = {
        "approver": "alice",
        "decision": "approve",
        "caveats": ("gate_reviewed:auth",),
        "note": "",
        "job_id": "job-1",
        "artifact_sha": "artifact-abc",
        "base_sha": "base-1",
        "expires_at": (NOW + timedelta(days=1)).isoformat(),
    }
    record.update(over)
    return record


def _attest(record: object, **context: object):
    return attest_human_gates(["src/auth/login.py"], record, now=NOW, **context)


def test_path_based_gates() -> None:
    assert "auth" in required_human_gates(["src/auth/login.py"])
    assert "payments" in required_human_gates(["billing/checkout.py"])
    assert "factory_guardrails" in required_human_gates([".github/workflows/ci.yml"])
    assert required_human_gates(["src/landing.ts"]) == ()


def test_approval_brief_shows_required_gates() -> None:
    job = SimpleNamespace(
        job_id="j-1",
        title="Harden auth",
        state=JobState.AWAITING_HUMAN,
        gate="PASS",
        report_id="r-1",
        changed_paths=("src/auth/login.py", "billing/checkout.py"),
        repo="C:/repo",
        updated_at="2026-01-01T00:00:00Z",
    )
    brief = _brief(job)  # type: ignore[arg-type]
    assert "auth" in brief.required_human_gates
    assert "payments" in brief.required_human_gates


# --------------------------------------------------------------------------- #
# C08: bind evidence to one candidate at consumption
# --------------------------------------------------------------------------- #
BOUND = {"job_id": "job-1", "artifact_sha": "artifact-abc", "base_sha": "base-1"}


def test_matching_authorized_decision_allowed() -> None:
    att = _attest(_bound_record(), **BOUND)
    assert att.allowed is True
    assert att.missing_gates == ()


def test_one_byte_changed_after_review_fails() -> None:
    att = _attest(_bound_record(), job_id="job-1", artifact_sha="artifact-abd", base_sha="base-1")
    assert att.allowed is False
    assert "artifact_sha_mismatch" in att.reasons


def test_base_replaced_fails() -> None:
    att = _attest(_bound_record(), job_id="job-1", artifact_sha="artifact-abc", base_sha="base-2")
    assert att.allowed is False
    assert "base_sha_mismatch" in att.reasons


def test_expired_decision_fails() -> None:
    record = _bound_record(expires_at=(NOW - timedelta(seconds=1)).isoformat())
    att = _attest(record, **BOUND)
    assert att.allowed is False
    assert "decision_expired" in att.reasons


def test_approval_replayed_from_another_job_fails() -> None:
    att = _attest(_bound_record(), job_id="job-2", artifact_sha="artifact-abc", base_sha="base-1")
    assert att.allowed is False
    assert "job_id_mismatch" in att.reasons


def test_unbound_record_fails_closed() -> None:
    bare = {"approver": "alice", "decision": "approve", "caveats": ("gate_reviewed:auth",)}
    att = _attest(bare, **BOUND)
    assert att.allowed is False
    assert "job_id_unbound" in att.reasons
    assert "artifact_sha_unbound" in att.reasons
    assert "base_sha_unbound" in att.reasons


def test_revoked_approval_fails() -> None:
    att = _attest(_bound_record(revoked_at=NOW.isoformat()), **BOUND)
    assert att.allowed is False
    assert "approval_revoked" in att.reasons


def test_real_approval_record_binds_its_job_id() -> None:
    record = ApprovalRecord(
        job_id="job-1",
        approver="alice",
        decision="approve",
        at=NOW.isoformat(),
        state_after="AWAITING_HUMAN",
        caveats=("no_auto_merge", "gate_reviewed:auth"),
    )
    assert attest_human_gates(["src/auth/login.py"], record, job_id="job-1").allowed is True
    replayed = attest_human_gates(["src/auth/login.py"], record, job_id="job-2")
    assert replayed.allowed is False
    assert "job_id_mismatch" in replayed.reasons


def test_approval_grant_binds_artifact_and_expiry() -> None:
    store = ApprovalGrantStore(":memory:")
    try:
        grant = store.create_grant(
            approver="alice",
            repo="C:/repo",
            action_class="ship",
            env="local",
            artifact_sha="artifact-abc",
            expires_at=NOW + timedelta(days=1),
        )
        record = _bound_record(job_id="job-1")
        allowed = _attest([record, grant], job_id="job-1", artifact_sha="artifact-abc")
        assert allowed.allowed is True
        tampered = _attest([record, grant], job_id="job-1", artifact_sha="artifact-abd")
        assert tampered.allowed is False
        assert "artifact_sha_mismatch" in tampered.reasons
    finally:
        store.close()


def test_no_context_keeps_existing_behavior() -> None:
    record = {"approver": "alice", "decision": "approve", "caveats": ("gate_reviewed:auth",)}
    assert attest_human_gates(["src/auth/login.py"], record).allowed is True
