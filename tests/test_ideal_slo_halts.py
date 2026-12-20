"""Strict-TDD tests for Phase 5b SLO halt rules (slo_halts.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agency.forge.slo_halts import HaltDecision, SLOPolicy, evaluate_slo_halts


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
