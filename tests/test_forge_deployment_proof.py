"""Hermetic tests for artifact binding and observed staged dry-run proof."""

from __future__ import annotations

from typing import Any

import pytest

from agency.forge.deployment import (
    CANONICAL_STEPS,
    execute_deployment_step,
    plan_deployment,
    run_staged_dry_run,
)


def test_plan_binds_artifact_sha_to_verification_digest() -> None:
    plan = plan_deployment(
        "release-bind-1", "prod", verification={"pipeline": {"digest": "sha256:abc"}}
    )
    assert plan.artifact_sha == "sha256:abc"

    explicit = plan_deployment(
        "release-bind-2",
        "prod",
        artifact_sha="sha256:abc",
        verification={"digest": "sha256:abc"},
    )
    assert explicit.artifact_sha == "sha256:abc"


def test_conflicting_verification_digest_fails_closed() -> None:
    with pytest.raises(ValueError, match="artifact_sha"):
        plan_deployment(
            "release-bind-3",
            "prod",
            artifact_sha="sha256:right",
            verification={"digest": "sha256:wrong"},
        )


def test_plan_without_verification_keeps_empty_digest() -> None:
    assert plan_deployment("release-bind-4", "staging", steps=("staging",)).artifact_sha == ""


def test_evidence_chain_carries_and_checks_artifact_sha() -> None:
    plan = plan_deployment(
        "release-bind-5", "staging", steps=("staging",), artifact_sha="sha256:abc", dry_run=False
    )
    good = execute_deployment_step(
        plan,
        "staging",
        evidence={"artifact_sha": "sha256:abc"},
        runner=lambda *_: "evidence://staging",
    )
    assert good.status == "PASS"
    assert good.artifact_sha == "sha256:abc"

    bad = execute_deployment_step(
        plan,
        "staging",
        evidence={"artifact_sha": "sha256:wrong"},
        runner=lambda *_: "evidence://staging",
    )
    assert bad.status == "FAIL"
    assert bad.detail == "artifact_sha_mismatch"
    assert bad.evidence_ref == ""


def test_staged_dry_run_proof_uses_observed_results_for_one_target() -> None:
    calls: list[tuple[str, str]] = []

    def observer(step: str, target: str) -> dict[str, str]:
        calls.append((step, target))
        return {"status": "PASS", "evidence_ref": f"evidence://{target}/{step}"}

    plan = plan_deployment(
        "release-proof-1",
        "canary",
        steps=("staging", "smoke", "canary"),
        artifact_sha="sha256:abc",
    )
    proof = run_staged_dry_run(plan, observer)

    assert proof.gate == "PASS"
    assert proof.target == "canary"
    assert proof.artifact_sha == "sha256:abc"
    assert proof.dry_run is True
    assert proof.decisions == ("staging:PASS", "smoke:PASS", "canary:PASS")
    assert [step.step for step in proof.steps] == list(plan.steps)
    assert [step.evidence_ref for step in proof.steps] == [
        "evidence://canary/staging",
        "evidence://canary/smoke",
        "evidence://canary/canary",
    ]
    assert all(step.artifact_sha == "sha256:abc" for step in proof.steps)
    assert calls == [(step, "canary") for step in CANONICAL_STEPS[:3]]


def test_staged_dry_run_proof_stops_on_first_observed_failure() -> None:
    calls: list[str] = []

    def observer(step: str, _target: str) -> dict[str, str]:
        calls.append(step)
        status = "FAIL" if step == "smoke" else "PASS"
        return {"status": status, "evidence_ref": f"evidence://{step}"}

    plan = plan_deployment("release-proof-2", "prod")
    proof = run_staged_dry_run(plan, observer)

    assert proof.gate == "FAIL"
    assert proof.decisions == ("staging:PASS", "smoke:FAIL")
    assert calls == ["staging", "smoke"]
    assert proof.steps[-1].detail == "observed"


def test_bare_pass_string_is_not_an_observation() -> None:
    plan = plan_deployment("release-proof-3", "staging", steps=("staging",))
    proof = run_staged_dry_run(plan, lambda *_: "PASS")  # type: ignore[arg-type,return-value]
    assert proof.gate == "FAIL"
    assert proof.steps[0].detail == "observation_not_mapping"
    assert proof.decisions == ("staging:FAIL",)


def test_missing_proof_ref_and_runner_error_fail_closed() -> None:
    plan = plan_deployment("release-proof-4", "staging", steps=("staging",))
    no_ref: Any = {"status": "PASS"}
    proof = run_staged_dry_run(plan, lambda *_: no_ref)
    assert proof.gate == "FAIL"
    assert proof.steps[0].detail == "observation_ref_missing"

    def boom(_step: str, _target: str) -> Any:
        raise RuntimeError("boom")

    failed = run_staged_dry_run(plan, boom)
    assert failed.gate == "FAIL"
    assert "RuntimeError" in failed.steps[0].detail


def test_real_rollout_is_out_of_scope() -> None:
    calls: list[str] = []
    plan = plan_deployment("release-proof-5", "prod", dry_run=False)

    def observer(step: str, _target: str) -> dict[str, str]:
        calls.append(step)
        return {"status": "PASS", "evidence_ref": f"evidence://{step}"}

    proof = run_staged_dry_run(plan, observer)
    assert proof.gate == "BLOCKED"
    assert calls == []
    assert "no production rollout" in proof.note

    no_runner = run_staged_dry_run(
        plan_deployment("release-proof-6", "staging", steps=("staging",)), None
    )
    assert no_runner.gate == "FAIL"
    assert no_runner.steps[0].detail == "runner_unavailable"
