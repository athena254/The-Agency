"""E03: rehearse failure and rollback on an injected local target."""

from __future__ import annotations

from datetime import UTC, datetime

from agency.forge.deployment import DeploymentPlan, rehearse_rollback

AT = datetime(2026, 1, 1, tzinfo=UTC)


class _Target:
    """Stateful local target: deploy/health/serve/fixtures, with a call log."""

    def __init__(self, *, refuse_restore: bool = False) -> None:
        self.version = "A"
        self.log: list[str] = []
        self.fixtures = b"fixture-data-A"
        self.responses = {"A": "response-A", "B": "response-B"}
        self.refuse_restore = refuse_restore

    def deploy(self, version: str) -> bool:
        self.log.append(f"deploy:{version}")
        if self.refuse_restore and version == "A" and self.version == "B":
            return False
        self.version = version
        return True

    def health(self) -> bool:
        self.log.append(f"health:{self.version}")
        return self.version == "A"

    def serve(self) -> str:
        return self.responses[self.version]

    def fixture_bytes(self) -> bytes:
        return self.fixtures


def _plan() -> DeploymentPlan:
    return DeploymentPlan(
        release_id="rel-1", target="staging", steps=("staging",), created_at=AT, dry_run=True
    )


def test_a_then_b_then_restore_keeps_the_original_response_and_fixtures() -> None:
    target = _Target()
    fixtures_before = target.fixture_bytes()

    proof = rehearse_rollback(_plan(), target, version_a="A", version_b="B", clock=lambda: AT)

    assert proof.gate == "PASS"
    assert proof.observed_version == "A"
    assert proof.restored_at == AT.isoformat()
    assert proof.escalation_required is False
    assert target.serve() == "response-A"
    assert target.fixture_bytes() == fixtures_before
    assert "deploy:B" in target.log and "health:B" in target.log
    assert "deploy:A" in target.log


def test_rollback_failure_requires_escalation() -> None:
    target = _Target(refuse_restore=True)

    proof = rehearse_rollback(_plan(), target, version_a="A", version_b="B", clock=lambda: AT)

    assert proof.gate == "FAIL"
    assert proof.escalation_required is True
    assert proof.restored_at == ""


def test_rehearsal_is_simulated_not_observed() -> None:
    proof = rehearse_rollback(_plan(), _Target(), version_a="A", version_b="B", clock=lambda: AT)
    # A rehearsal is always marked simulated; it never claims observed production.
    assert proof.simulated is True
    assert proof.dry_run is True


def test_rehearsal_has_no_remote_call_and_no_production_change() -> None:
    target = _Target()
    proof = rehearse_rollback(_plan(), target, version_a="A", version_b="B", clock=lambda: AT)
    # Only the injected local target was touched; no network, no approval store.
    assert all(call.split(":")[0] in {"deploy", "health"} for call in target.log)
    assert target.version == "A"
    assert proof.gate == "PASS"
