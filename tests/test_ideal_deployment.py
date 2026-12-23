"""Strict-TDD tests for Phase 3a deployment governor (deployment.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.deployment import execute_deployment_step, plan_deployment


def test_plan_deployment_defaults_to_all_steps_and_dry_run() -> None:
    plan = plan_deployment("release-1", "prod")

    assert plan.release_id == "release-1"
    assert plan.target == "prod"
    assert plan.steps == ("staging", "smoke", "canary", "prod")
    assert plan.dry_run is True
    assert plan.approver == ""
    assert plan.rollback_ref == ""


def test_plan_deployment_rejects_empty_release_id() -> None:
    with pytest.raises(ValueError):
        plan_deployment("", "prod")


def test_plan_deployment_rejects_empty_target() -> None:
    with pytest.raises(ValueError):
        plan_deployment("release-1", "")


def test_plan_deployment_rejects_unknown_step() -> None:
    with pytest.raises(ValueError, match="step"):
        plan_deployment("release-1", "prod", steps=("staging", "teleport"))


def test_plan_deployment_rejects_steps_not_ending_at_target() -> None:
    with pytest.raises(ValueError, match="target"):
        plan_deployment("release-1", "prod", steps=("staging", "smoke"))


def test_plan_deployment_rejects_out_of_order_steps() -> None:
    with pytest.raises(ValueError, match="order"):
        plan_deployment("release-1", "staging", steps=("smoke", "staging"))


def test_staging_pass_then_canary_allowed() -> None:
    calls: list[tuple[str, str]] = []

    def fake_runner(step: str, target: str) -> str:
        calls.append((step, target))
        return f"evidence://{step}"

    plan = plan_deployment(
        "release-2", "canary", steps=("staging", "smoke", "canary"), dry_run=False
    )
    staging = execute_deployment_step(plan, "staging", evidence={}, runner=fake_runner)
    assert staging.status == "PASS"

    canary = execute_deployment_step(
        plan,
        "canary",
        evidence={"staging": staging.status, "smoke": "PASS"},
        runner=fake_runner,
    )
    assert canary.step == "canary"
    assert canary.status == "PASS"
    assert canary.evidence_ref == "evidence://canary"
    assert calls == [("staging", "canary"), ("canary", "canary")]


def test_staging_fail_blocks_canary() -> None:
    called: list[str] = []

    def fake_runner(step: str, target: str) -> str:
        called.append(step)
        return "evidence://unexpected"

    plan = plan_deployment(
        "release-3", "canary", steps=("staging", "smoke", "canary"), dry_run=False
    )
    result = execute_deployment_step(
        plan, "canary", evidence={"staging": "FAIL", "smoke": "PASS"}, runner=fake_runner
    )
    assert result.status == "FAIL"
    assert "staging" in result.detail
    assert called == []


def test_canary_fail_blocks_prod() -> None:
    called: list[str] = []

    def fake_runner(step: str, target: str) -> str:
        called.append(step)
        return "evidence://unexpected"

    plan = plan_deployment(
        "release-4",
        "prod",
        approver="alice",
        rollback_ref="rollback.md",
        dry_run=False,
    )
    result = execute_deployment_step(
        plan,
        "prod",
        evidence={"staging": "PASS", "smoke": "PASS", "canary": "FAIL"},
        runner=fake_runner,
    )
    assert result.status == "FAIL"
    assert "canary" in result.detail
    assert called == []


def test_dry_run_skips_without_calling_runner() -> None:
    called: list[str] = []

    def fake_runner(step: str, target: str) -> str:
        called.append(step)
        return "evidence://unexpected"

    plan = plan_deployment("release-5", "staging", steps=("staging",))
    result = execute_deployment_step(plan, "staging", evidence={}, runner=fake_runner)
    assert result.status == "SKIP"
    assert result.evidence_ref == "dry_run_no_effect"
    assert called == []


def test_no_runner_fails_closed() -> None:
    plan = plan_deployment("release-6", "staging", steps=("staging",), dry_run=False)
    result = execute_deployment_step(plan, "staging", evidence={})
    assert result.status == "FAIL"
    assert result.detail == "runner_unavailable"


def _prod_evidence() -> dict[str, str]:
    return {"staging": "PASS", "smoke": "PASS", "canary": "PASS"}


def test_prod_without_named_approver_blocked() -> None:
    called: list[str] = []

    def fake_runner(step: str, target: str) -> str:
        called.append(step)
        return "evidence://unexpected"

    plan = plan_deployment("release-7", "prod", rollback_ref="rollback.md", dry_run=False)
    result = execute_deployment_step(plan, "prod", evidence=_prod_evidence(), runner=fake_runner)
    assert result.status == "FAIL"
    assert "approver" in result.detail
    assert called == []


def test_prod_without_rollback_ref_blocked() -> None:
    plan = plan_deployment("release-8", "prod", approver="alice", dry_run=False)
    result = execute_deployment_step(plan, "prod", evidence=_prod_evidence(), runner=lambda *_: "x")
    assert result.status == "FAIL"
    assert "rollback" in result.detail


@pytest.mark.parametrize("generic", ["human", "owner", "admin", "auto", "system", ""])
def test_generic_approver_rejected(generic: str) -> None:
    plan = plan_deployment(
        "release-9", "prod", approver=generic, rollback_ref="rollback.md", dry_run=False
    )
    result = execute_deployment_step(plan, "prod", evidence=_prod_evidence(), runner=lambda *_: "x")
    assert result.status == "FAIL"
    assert "approver" in result.detail


def test_prod_with_named_approver_and_rollback_passes() -> None:
    plan = plan_deployment(
        "release-10", "prod", approver="alice", rollback_ref="rollback.md", dry_run=False
    )
    result = execute_deployment_step(
        plan, "prod", evidence=_prod_evidence(), runner=lambda *_: "evidence://prod"
    )
    assert result.status == "PASS"
    assert result.evidence_ref == "evidence://prod"


def test_runner_exception_fails_closed() -> None:
    def boom(step: str, target: str) -> str:
        raise RuntimeError("boom")

    plan = plan_deployment("release-11", "staging", steps=("staging",), dry_run=False)
    result = execute_deployment_step(plan, "staging", evidence={}, runner=boom)
    assert result.status == "FAIL"
    assert result.evidence_ref == ""
    assert "RuntimeError" in result.detail
    assert len(result.detail) <= 200


def test_step_not_in_plan_fails_closed() -> None:
    plan = plan_deployment("release-12", "staging", steps=("staging",), dry_run=False)
    result = execute_deployment_step(plan, "prod", evidence={}, runner=lambda *_: "x")
    assert result.status == "FAIL"
    assert "plan" in result.detail


def test_deployment_source_has_no_process_execution_or_ship_import() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/deployment.py").read_text(
        encoding="utf-8"
    )
    for forbidden in (
        "subprocess",
        "os.system",
        "eval(",
        "exec(",
        "importlib",
        "from agency.forge.ship",
        "import agency.forge.ship",
    ):
        assert forbidden not in source


# X18: staging and recovery evidence
def test_staging_rehearsal_separates_simulated_and_observed() -> None:
    from agency.forge.deployment import rehearse_rollback
    from tests.test_forge_deployment_proof import _plan, _Target

    simulated = rehearse_rollback(
        _plan(), _Target(), version_a="A", version_b="B", environment_id="staging-1"
    )
    observed = rehearse_rollback(
        _plan(),
        _Target(),
        version_a="A",
        version_b="B",
        environment_id="staging-1",
        authorized=True,
    )

    assert simulated.simulated is True
    assert observed.simulated is False
    # Same immutable artifact and environment, separate records.
    assert simulated.artifact_sha == observed.artifact_sha
    assert observed.environment_id == "staging-1"
    assert observed.observed_version == "A"
    assert observed.restored_at
    assert simulated.gate == observed.gate == "PASS"


def test_invalid_rollback_plan_and_failed_rollback_hold_promotion() -> None:
    from agency.forge.deployment import rehearse_rollback
    from agency.forge.rollback_plan import (
        RollbackPlan,
        observed_rehearsal_time,
        validate_rollback_plan,
    )
    from tests.test_forge_deployment_proof import _plan, _Target

    unrehearsed = RollbackPlan(
        plan_id="rb-1", target="prod", owner="danny", steps=("restore previous version",)
    )
    ok, reasons = validate_rollback_plan(unrehearsed)
    assert ok is False  # holds promotion
    assert any("rehearsed_at" in reason for reason in reasons)

    failed = rehearse_rollback(
        _plan(), _Target(refuse_restore=True), version_a="A", version_b="B", authorized=True
    )
    assert failed.escalation_required is True
    assert failed.restored_at == ""
    with pytest.raises(ValueError):
        observed_rehearsal_time(failed)


def test_mark_rehearsed_cannot_come_from_a_plan_alone() -> None:
    from agency.forge.deployment import rehearse_rollback
    from agency.forge.rollback_plan import observed_rehearsal_time
    from tests.test_forge_deployment_proof import _plan, _Target

    simulated = rehearse_rollback(_plan(), _Target(), version_a="A", version_b="B")
    observed = rehearse_rollback(_plan(), _Target(), version_a="A", version_b="B", authorized=True)

    with pytest.raises(ValueError, match="plan alone"):
        observed_rehearsal_time(None)
    with pytest.raises(ValueError, match="simulated"):
        observed_rehearsal_time(simulated)
    assert observed_rehearsal_time(observed) == observed.restored_at
