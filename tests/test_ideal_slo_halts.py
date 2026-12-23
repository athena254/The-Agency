"""Strict-TDD tests for Phase 5b SLO halt rules (slo_halts.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.slo_halts import HaltDecision, SLOPolicy, admit, evaluate_slo_halts


def test_clean_metrics_without_cap_do_not_halt() -> None:
    decision = evaluate_slo_halts(
        {"first_pass_regressions": 0, "unresolved_blocked": 0},
        policy=SLOPolicy(),
    )

    assert decision.halt is False
    assert decision.reasons == ()
    assert decision.cost_reported is False
    assert decision.caveats == ()


def test_repeated_first_pass_regression_halts() -> None:
    decision = evaluate_slo_halts(
        {"first_pass_regressions": 2, "unresolved_blocked": 0},
        policy=SLOPolicy(max_first_pass_regressions=2),
    )

    assert decision.halt is True
    assert "repeated_first_pass_regression" in decision.reasons


def test_unresolved_blocked_escalations_halt() -> None:
    decision = evaluate_slo_halts(
        {"first_pass_regressions": 0, "unresolved_blocked": 3},
        policy=SLOPolicy(max_unresolved_blocked=3),
    )

    assert decision.halt is True
    assert "unresolved_blocked_escalations" in decision.reasons


def test_metered_cost_at_cap_halts() -> None:
    decision = evaluate_slo_halts(
        {
            "first_pass_regressions": 0,
            "unresolved_blocked": 0,
            "cost_usd": 10.0,
            "cost_metered": True,
        },
        policy=SLOPolicy(cost_cap_usd=10.0),
    )

    assert decision.halt is True
    assert "cost_cap_exceeded" in decision.reasons
    assert decision.cost_reported is True


def test_metered_cost_under_cap_does_not_halt() -> None:
    decision = evaluate_slo_halts(
        {
            "first_pass_regressions": 0,
            "unresolved_blocked": 0,
            "cost_usd": 5.0,
            "cost_metered": True,
        },
        policy=SLOPolicy(cost_cap_usd=10.0),
    )

    assert decision.halt is False
    assert decision.cost_reported is True
    assert decision.caveats == ()


def test_unmetered_cost_with_cap_fails_closed() -> None:
    decision = evaluate_slo_halts(
        {
            "first_pass_regressions": 0,
            "unresolved_blocked": 0,
            "cost_usd": 0.0,
        },
        policy=SLOPolicy(cost_cap_usd=10.0),
    )

    assert decision.halt is True
    assert "cost_unmetered_cap_set" in decision.reasons
    assert "cost_not_metered" in decision.caveats
    assert decision.cost_reported is False


@pytest.mark.parametrize(
    "bad_metrics",
    [
        ["not", "a", "mapping"],
        {"first_pass_regressions": "2", "unresolved_blocked": 0},
        {"first_pass_regressions": 0, "unresolved_blocked": True},
        {"first_pass_regressions": 0, "unresolved_blocked": 0, "cost_usd": "5.0"},
        {"first_pass_regressions": 0, "unresolved_blocked": 0, "cost_metered": "yes"},
        {"first_pass_regressions": 0, "unresolved_blocked": 0, "cost_usd": -1.0},
        {"first_pass_regressions": 0, "unresolved_blocked": 0, "cost_usd": float("nan")},
    ],
)
def test_bad_metric_types_are_rejected(bad_metrics: object) -> None:
    with pytest.raises(ValueError):
        evaluate_slo_halts(bad_metrics, policy=SLOPolicy())


def test_invalid_policy_bounds_are_rejected() -> None:
    with pytest.raises(ValueError):
        SLOPolicy(max_first_pass_regressions=-1)
    with pytest.raises(ValueError):
        SLOPolicy(max_unresolved_blocked=-1)
    with pytest.raises(ValueError):
        SLOPolicy(cost_cap_usd=-1.0)


def test_decision_fields_are_bounded() -> None:
    with pytest.raises(ValueError):
        HaltDecision(halt=True, reasons=("x" * 201,), cost_reported=False)
    with pytest.raises(ValueError):
        HaltDecision(halt=True, reasons=tuple("r" for _ in range(21)), cost_reported=False)
    with pytest.raises(ValueError):
        HaltDecision(halt=True, caveats=("y" * 201,), cost_reported=False)


def _policy() -> SLOPolicy:
    return SLOPolicy(max_slots=2, deadline_s=10.0, cost_cap_usd=10.0)


def _clean_cost(cost: float) -> dict[str, object]:
    return {"cost_usd": cost, "cost_metered": True}


@pytest.mark.parametrize(
    ("active_slots", "action"),
    [(1, "ADMIT"), (2, "WAIT"), (3, "HALT")],
)
def test_slot_boundaries(active_slots: int, action: str) -> None:
    decision = admit(
        _clean_cost(5.0), policy=_policy(), active_slots=active_slots, now=5.0, started_at=0.0
    )

    assert decision.action == action
    assert decision.slots_used == active_slots
    assert decision.slots_limit == 2
    if action == "WAIT":
        assert "slots_full_wait" in decision.reasons
    if action == "HALT":
        assert "slot_limit_exceeded" in decision.reasons


@pytest.mark.parametrize(
    ("now", "action"),
    [(9.99, "ADMIT"), (10.0, "HALT"), (10.1, "HALT")],
)
def test_deadline_boundaries(now: float, action: str) -> None:
    """Deadline uses the same >= halt rule as cost (at the deadline halts)."""
    decision = admit(_clean_cost(5.0), policy=_policy(), active_slots=0, now=now, started_at=0.0)

    assert decision.action == action
    if action == "HALT":
        assert "deadline_exceeded" in decision.reasons


@pytest.mark.parametrize(
    ("cost", "action"),
    [(9.99, "ADMIT"), (10.0, "HALT"), (10.01, "HALT")],
)
def test_cost_boundaries(cost: float, action: str) -> None:
    decision = admit(_clean_cost(cost), policy=_policy(), active_slots=0, now=0.0, started_at=0.0)

    assert decision.action == action
    if action == "HALT":
        assert "cost_cap_exceeded" in decision.reasons


def test_admission_is_evaluated_before_retry_too() -> None:
    """The same pure check is used before initial work and before a retry."""
    initial = admit(_clean_cost(1.0), policy=_policy(), active_slots=0, now=0.0, started_at=0.0)
    retry = admit(_clean_cost(1.0), policy=_policy(), active_slots=2, now=0.0, started_at=0.0)
    expired = admit(_clean_cost(1.0), policy=_policy(), active_slots=0, now=11.0, started_at=0.0)

    assert initial.action == "ADMIT"
    assert retry.action == "WAIT"  # another worker holds the final slot
    assert expired.action == "HALT"


def test_missing_clock_with_a_deadline_fails_closed() -> None:
    decision = admit(_clean_cost(1.0), policy=_policy(), active_slots=0, now=None)

    assert decision.action == "HALT"
    assert "deadline_clock_unavailable" in decision.reasons


def test_unmetered_cost_with_cap_halts_admission() -> None:
    decision = admit({}, policy=_policy(), active_slots=0, now=0.0, started_at=0.0)

    assert decision.action == "HALT"
    assert "cost_unmetered_cap_set" in decision.reasons
    assert "cost_not_metered" in decision.caveats
    assert decision.cost_reported is False


def test_halt_evidence_is_readable() -> None:
    decision = admit(_clean_cost(20.0), policy=_policy(), active_slots=3, now=20.0, started_at=0.0)

    assert decision.action == "HALT"
    assert {"slot_limit_exceeded", "deadline_exceeded", "cost_cap_exceeded"} <= set(
        decision.reasons
    )
    # Evidence stays readable: bounded, serializable, and no secrets.
    payload = decision.model_dump_json()
    assert "slot_limit_exceeded" in payload
    assert all(len(reason) <= 200 for reason in decision.reasons)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"active_slots": True}, "active_slots"),
        ({"active_slots": -1}, "active_slots"),
        ({"active_slots": 0, "now": float("nan"), "started_at": 0.0}, "now"),
        ({"active_slots": 0, "now": 1.0, "started_at": 2.0}, "now"),
    ],
)
def test_admission_rejects_untrusted_inputs(kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        admit(_clean_cost(1.0), policy=_policy(), **kwargs)


def test_slo_halts_source_has_no_process_execution() -> None:
    source = (Path(__file__).parents[1] / "src/agency/forge/slo_halts.py").read_text(
        encoding="utf-8"
    )
    for forbidden in ("subprocess", "os.system", "eval(", "exec(", "importlib"):
        assert forbidden not in source


def test_null_cost_with_a_claimed_metering_flag_stays_unmetered() -> None:
    decision = evaluate_slo_halts(
        {
            "first_pass_regressions": 0,
            "unresolved_blocked": 0,
            "cost_usd": None,
            "cost_metered": True,
        },
        policy=SLOPolicy(cost_cap_usd=10.0),
    )

    assert decision.halt is True
    assert "cost_unmetered_cap_set" in decision.reasons
    assert "cost_not_metered" in decision.caveats
    assert decision.cost_reported is False


def test_null_cost_without_a_cap_reports_no_cost() -> None:
    decision = evaluate_slo_halts(
        {
            "first_pass_regressions": 0,
            "unresolved_blocked": 0,
            "cost_usd": None,
            "cost_metered": True,
        },
        policy=SLOPolicy(),
    )

    assert decision.halt is False
    assert decision.cost_reported is False


# --------------------------------------------------------------------------- #
# X19: progressive delivery under an environment-owned policy
# --------------------------------------------------------------------------- #
def _rollout_policy(**over):
    from agency.forge.slo_halts import RolloutPolicy

    base = {
        "stages": ("1%", "10%", "50%", "100%"),
        "sample_window_s": 60.0,
        "min_sample": 10,
        "error_limit": 0.01,
        "latency_limit_ms": 500.0,
        "stop_action": "rollback",
        "risk_class": "low",
    }
    base.update(over)
    return RolloutPolicy(**base)


def _telemetry(**over):
    from agency.forge.slo_halts import TelemetrySample

    base = {"samples": 100, "errors": 0, "latency_p95_ms": 100.0, "captured_at": 1000.0}
    base.update(over)
    return TelemetrySample(**base)


def test_rollout_policy_is_validated_before_the_trial() -> None:
    from pydantic import ValidationError

    from agency.forge.slo_halts import RolloutPolicy

    with pytest.raises(ValidationError):
        RolloutPolicy(
            stages=("1%",),
            sample_window_s=60.0,
            min_sample=10,
            error_limit=0.1,
            latency_limit_ms=100.0,
        )  # no stop_action: refused before any trial
    with pytest.raises(ValidationError):
        _rollout_policy(min_sample=0)
    with pytest.raises(ValidationError):
        _rollout_policy(error_limit=2.0)


def test_telemetry_states_hold_stop_or_promote() -> None:
    from agency.forge.slo_halts import evaluate_rollout

    policy = _rollout_policy()
    assert evaluate_rollout(policy, _telemetry(), now=1010.0).action == "PROMOTE"
    insufficient = evaluate_rollout(policy, _telemetry(samples=5), now=1010.0)
    assert insufficient.action == "HOLD"
    stale = evaluate_rollout(policy, _telemetry(captured_at=800.0), now=1010.0)
    assert stale.action == "HOLD"
    assert "stale_telemetry" in stale.reasons
    absent = evaluate_rollout(policy, None, now=1010.0)
    assert absent.action == "HOLD"

    errored = evaluate_rollout(policy, _telemetry(errors=10), now=1010.0)
    assert errored.action == "STOP"
    assert any("error_limit" in reason for reason in errored.reasons)
    assert "recovery_plan_missing" in errored.reasons
    slow = evaluate_rollout(policy, _telemetry(latency_p95_ms=900.0), now=1010.0)
    assert slow.action == "STOP"


def test_degraded_telemetry_invokes_the_approved_recovery_path() -> None:
    from agency.forge.rollback_plan import RollbackPlan
    from agency.forge.slo_halts import evaluate_rollout

    rehearsed = RollbackPlan(
        plan_id="rb-1",
        target="staging",
        owner="danny",
        steps=("restore previous version",),
        rehearsed_at="2026-01-01T00:00:00+00:00",
        verified=True,
    )
    decision = evaluate_rollout(
        _rollout_policy(), _telemetry(errors=10), now=1010.0, rollback_plan=rehearsed
    )
    assert decision.action == "STOP"
    assert decision.recovery == "rehearsed_rollback_plan"

    unrehearsed = RollbackPlan(plan_id="rb-2", target="staging", owner="danny", steps=("restore",))
    held = evaluate_rollout(
        _rollout_policy(), _telemetry(errors=10), now=1010.0, rollback_plan=unrehearsed
    )
    assert held.action == "STOP"
    assert held.recovery == "rollback_required"
    assert "recovery_plan_not_rehearsed" in held.reasons


def test_risk_paths_map_to_exposure_paths() -> None:
    from agency.forge.slo_halts import RISK_PATHS, evaluate_rollout

    assert RISK_PATHS == {"low": "normal", "medium": "canary", "high": "slow_canary"}
    for risk, expected in (("low", "normal"), ("medium", "canary"), ("high", "slow_canary")):
        decision = evaluate_rollout(_rollout_policy(risk_class=risk), _telemetry(), now=1010.0)
        assert decision.path == expected


def test_production_is_never_switched_on() -> None:
    from agency.forge.slo_halts import evaluate_rollout

    blocked = evaluate_rollout(
        _rollout_policy(risk_class="high"), _telemetry(), now=1010.0, environment="prod"
    )
    assert blocked.action == "HOLD"
    assert any(reason.startswith("production_missing") for reason in blocked.reasons)

    unproven = evaluate_rollout(
        _rollout_policy(),
        _telemetry(),
        now=1010.0,
        environment="prod",
        authority_current=True,
        staging_evidence=True,
        recovery_rehearsed=True,
    )
    assert unproven.action == "LIVE_UNPROVEN"
    assert unproven.reasons == ("no_authorized_live_runner",)

    even_with_runner = evaluate_rollout(
        _rollout_policy(),
        _telemetry(),
        now=1010.0,
        environment="prod",
        authority_current=True,
        staging_evidence=True,
        recovery_rehearsed=True,
        live_runner=True,
    )
    assert even_with_runner.action == "LIVE_UNPROVEN"  # no production switch exists
