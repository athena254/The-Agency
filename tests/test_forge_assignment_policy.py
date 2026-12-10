"""Pure Forge assignment-policy tests (no job store, no runner, no work)."""

from __future__ import annotations

import pytest

from agency.forge.apprentice_policy import PROMOTION_TASK_THRESHOLD, PromotionEvidence
from agency.forge.assignment_policy import (
    RUNNER_EXTERNAL,
    RUNNER_INTERNAL,
    AssignmentRefused,
    normalize_forge_role,
    require_forge_assignment,
    validate_forge_assignment,
    validate_forge_role,
)

_PROMOTED = PromotionEvidence(
    passed_tasks=PROMOTION_TASK_THRESHOLD, isolation_violations=0, approver="human-lead"
)


def test_approved_worker_roles_and_unknown_role_refused() -> None:
    assert validate_forge_role("striker").admitted is True
    assert validate_forge_role("apprentice").admitted is True
    assert validate_forge_role("wizard").admitted is False
    assert validate_forge_role("wizard").code == "unknown_role"
    assert normalize_forge_role("  STRIKER ") == "striker"
    with pytest.raises(ValueError, match="unknown forge role"):
        normalize_forge_role("wizard")


def test_manager_role_cannot_be_assigned_as_a_worker() -> None:
    decision = validate_forge_assignment(role="blacksmith", runner_kind=RUNNER_INTERNAL)
    assert decision.admitted is False
    assert decision.code == "role_not_assignable"


def test_striker_is_refused_apprentice_only() -> None:
    # Owner decision: external strikers are gone from Forge. Any runner kind
    # refuses with a reason that names both the ban and the runner mismatch,
    # so downstream substring checks keep working.
    external = validate_forge_assignment(role="striker", runner_kind=RUNNER_EXTERNAL)
    assert external.admitted is False
    assert "wrong_runner" in external.code
    assert "striker" in external.reason
    internal = validate_forge_assignment(role="striker", runner_kind=RUNNER_INTERNAL)
    assert internal.admitted is False
    assert "wrong_runner" in internal.code


def test_apprentice_requires_internal_runner() -> None:
    ok = validate_forge_assignment(
        role="apprentice", runner_kind=RUNNER_INTERNAL, job_class="trivial", tool_budget=99
    )
    assert ok.admitted is True
    assert ok.effective_tool_budget == 12  # enforced hard cap
    wrong = validate_forge_assignment(role="apprentice", runner_kind=RUNNER_EXTERNAL)
    assert wrong.admitted is False
    assert wrong.code == "wrong_runner"


def test_unavailable_worker_refused_before_launch() -> None:
    decision = validate_forge_assignment(
        role="apprentice",
        runner_kind=RUNNER_INTERNAL,
        job_class="trivial",
        worker_available=False,
        worker_reason="no approved connection",
    )
    assert decision.admitted is False
    assert decision.code == "worker_unavailable"
    assert "no approved connection" in decision.reason


def test_apprentice_capability_policy_refused_before_launch() -> None:
    risky = validate_forge_assignment(
        role="apprentice", runner_kind=RUNNER_INTERNAL, job_class="risky"
    )
    assert risky.admitted is False
    assert risky.code == "apprentice_policy_refused"
    # Apprentice-only default policy admits standard work on the internal lane.
    standard = validate_forge_assignment(
        role="apprentice", runner_kind=RUNNER_INTERNAL, job_class="standard"
    )
    assert standard.admitted is True
    promoted = validate_forge_assignment(
        role="apprentice",
        runner_kind=RUNNER_INTERNAL,
        job_class="standard",
        promotion_evidence=_PROMOTED,
    )
    assert promoted.admitted is True


def test_require_forge_assignment_raises_zero_operation_decision() -> None:
    with pytest.raises(AssignmentRefused, match="wrong_runner"):
        require_forge_assignment(role="apprentice", runner_kind=RUNNER_EXTERNAL)
    result = require_forge_assignment(
        role="apprentice",
        runner_kind=RUNNER_INTERNAL,
        job_class="trivial",
        tool_budget=3,
    )
    assert result.admitted is True
    assert result.effective_tool_budget == 3
