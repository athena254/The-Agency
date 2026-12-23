"""Pure Forge assignment-policy tests (no job store, no runner, no work)."""

from __future__ import annotations

from pathlib import Path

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
from agency.forge.promotion_ledger import PromotionLedger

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


def test_striker_admitted_on_external_runner_only() -> None:
    # Owner decision: strikers run when asked (external runner) or as the
    # apprentice fallback. The internal runner is the apprentice's lane.
    external = validate_forge_assignment(role="striker", runner_kind=RUNNER_EXTERNAL)
    assert external.admitted is True
    internal = validate_forge_assignment(role="striker", runner_kind=RUNNER_INTERNAL)
    assert internal.admitted is False
    assert internal.code == "wrong_runner"


def test_apprentice_requires_internal_runner() -> None:
    ok = validate_forge_assignment(
        role="apprentice", runner_kind=RUNNER_INTERNAL, job_class="trivial", tool_budget=99
    )
    assert ok.admitted is True
    assert ok.effective_tool_budget == 12  # enforced hard cap
    wrong = validate_forge_assignment(role="apprentice", runner_kind=RUNNER_EXTERNAL)
    assert wrong.admitted is False
    assert wrong.code == "wrong_runner"


_WORKER_FIXTURES = (("apprentice", RUNNER_INTERNAL), ("striker", RUNNER_EXTERNAL))


@pytest.mark.parametrize(("role", "runner"), _WORKER_FIXTURES)
def test_each_worker_fixture_admits_only_its_own_connector(role: str, runner: str) -> None:
    own = validate_forge_assignment(role=role, runner_kind=runner, job_class="trivial")
    assert own.admitted is True
    other = RUNNER_EXTERNAL if runner == RUNNER_INTERNAL else RUNNER_INTERNAL
    swapped = validate_forge_assignment(role=role, runner_kind=other, job_class="trivial")
    assert swapped.admitted is False
    assert swapped.code == "wrong_runner"


@pytest.mark.parametrize(("role", "runner"), _WORKER_FIXTURES)
def test_missing_worker_refused_for_both_fixtures(role: str, runner: str) -> None:
    decision = validate_forge_assignment(
        role=role,
        runner_kind=runner,
        job_class="trivial",
        worker_available=False,
        worker_reason="no approved worker",
    )
    assert decision.admitted is False
    assert decision.code == "worker_unavailable"
    assert "no approved worker" in decision.reason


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


def test_promotion_gated_apprentice_requires_ledger_promotion(tmp_path: Path) -> None:
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    gated = {
        "role": "apprentice",
        "runner_kind": RUNNER_INTERNAL,
        "job_class": "standard",
        "promotion_required": True,
        "apprentice_identity": "apprentice-1",
    }
    unpromoted = validate_forge_assignment(promotion_ledger=ledger, **gated)
    assert unpromoted.admitted is False
    assert unpromoted.code == "promotion_ledger_refused"

    missing_ledger = validate_forge_assignment(promotion_ledger=None, **gated)
    assert missing_ledger.admitted is False
    assert missing_ledger.code == "promotion_ledger_refused"

    ledger.record_promotion("apprentice-1", approver="human-lead")
    promoted = validate_forge_assignment(promotion_ledger=ledger, **gated)
    assert promoted.admitted is True


def test_ledger_does_not_gate_non_promotion_work(tmp_path: Path) -> None:
    ledger = PromotionLedger(tmp_path / "promotions.jsonl")
    striker = validate_forge_assignment(
        role="striker",
        runner_kind=RUNNER_EXTERNAL,
        promotion_required=True,
        promotion_ledger=ledger,
        apprentice_identity="apprentice-1",
    )
    assert striker.admitted is True
    trivial = validate_forge_assignment(
        role="apprentice",
        runner_kind=RUNNER_INTERNAL,
        job_class="trivial",
        promotion_ledger=ledger,
        apprentice_identity="apprentice-1",
    )
    assert trivial.admitted is True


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


# --------------------------------------------------------------------------- #
# X09: bind specialist responsibilities to real workers
# --------------------------------------------------------------------------- #
def test_specialist_bindings_map_onto_existing_workers() -> None:
    from agency.forge.assignment_policy import APPROVED_FORGE_ROLES, specialist_binding

    for code, expected_role in (
        ("A03", "blacksmith"),
        ("C01", "striker"),
        ("C02", "striker"),
        ("C03", "striker"),
    ):
        binding = specialist_binding(code)
        assert binding.code == code
        assert binding.worker_role == expected_role
        assert binding.worker_role in APPROVED_FORGE_ROLES
        assert binding.model and "@" in binding.model  # pinned version
        assert binding.context and binding.checks
    with pytest.raises(ValueError, match="specialist"):
        specialist_binding("Z99")


def test_specialist_code_is_not_a_worker_identity() -> None:
    from agency.forge.assignment_policy import specialist_binding, validate_forge_role

    assert specialist_binding("C02").worker_role == "striker"
    decision = validate_forge_role("c02")
    assert decision.admitted is False
    assert decision.code == "unknown_role"
