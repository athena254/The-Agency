"""T13 cutover guard tests: prerequisites, stop conditions, rollback.

The cutover itself is owner-gated; these tests prove the guard refuses to
flip the default without the required evidence and that rollback rules are
explicit. No switch is changed in the real environment.
"""

from __future__ import annotations

import pytest

from agency.ui.cutover import (
    REQUIRED_EVIDENCE,
    STOP_CONDITIONS,
    cutover,
    cutover_ready,
    must_stop,
    rollback_plan,
    safe_after_failure,
)


def test_cutover_requires_every_prerequisite() -> None:
    ready, missing = cutover_ready({})
    assert ready is False
    assert missing == REQUIRED_EVIDENCE
    partial = {"t12_acceptance": True, "owner_breaking_changes_review": True}
    ready, missing = cutover_ready(partial)
    assert ready is False and missing == ("production_release_gates",)


def test_cutover_refuses_and_changes_nothing_when_blocked() -> None:
    env: dict[str, str] = {"AGENCY_UNIFIED_TUI": "1"}
    with pytest.raises(PermissionError, match="production_release_gates"):
        cutover({"t12_acceptance": True, "owner_breaking_changes_review": True}, env=env)
    assert env == {"AGENCY_UNIFIED_TUI": "1"}  # untouched


def test_cutover_removes_the_temporary_switch_when_ready() -> None:
    env: dict[str, str] = {"AGENCY_UNIFIED_TUI": "1"}
    message = cutover(dict.fromkeys(REQUIRED_EVIDENCE, True), env=env)
    assert "AGENCY_UNIFIED_TUI" not in env
    assert "default" in message


@pytest.mark.parametrize("condition", STOP_CONDITIONS)
def test_every_declared_stop_condition_halts_the_rollout(condition: str) -> None:
    assert must_stop([condition]) == condition
    assert must_stop(["nothing_wrong"]) is None


def test_rollback_keeps_ledgers_and_records_its_reason() -> None:
    steps = rollback_plan(reason="duplicate_work")
    assert steps[0] == "reason: duplicate_work"
    assert "keep the server ledgers intact" in steps
    assert "reconcile pending references" in steps
    assert "restore the last approved package and configuration" in steps
    with pytest.raises(ValueError):
        rollback_plan(reason="  ")


def test_no_silent_fallback_after_auth_or_transport_failure() -> None:
    for failure in ("authentication", "transport"):
        message = safe_after_failure(failure, prior_path_safe=True)
        assert "no silent fallback" in message
        unsafe = safe_after_failure(failure, prior_path_safe=False)
        assert "authorized scriptable operations" in unsafe
    assert safe_after_failure("validation", prior_path_safe=True).startswith("retry")
