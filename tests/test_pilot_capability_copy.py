"""Plain-English capability copy: no raw snake_case codes reach the UI."""

from __future__ import annotations

import pytest

from agency.prototype.capability_copy import copy_for


@pytest.mark.parametrize(
    "reason",
    [
        "no_verified_channel_owner_mapping",
        "no_verified_channel_thread_binding",
        "approval_service_absent",
        "separate_governance_grant",
        "no_authorized_peer",
        "no_authorized_bridge",
        "forge_not_configured",
        "owner_loop_read_unavailable",
        "no_registry",
        "blueprints_registry_unavailable",
        "prompts_registry_unavailable",
        "workflows_registry_unavailable",
        "blueprints_read_failed",
        "prompts_read_failed",
        "workflows_route_unmounted",
        "no_durable_confirmed_occurrence_source",
        "owner_skill_read_unavailable",
        "owner_evidence_read_unavailable",
        "owner_planning_read_unavailable",
        "owner_calendar_read_unavailable",
        "some_unknown_backend_reason",
    ],
)
def test_unavailable_copy_is_plain_english_with_a_fix(reason: str) -> None:
    message, fix = copy_for(reason, available=False)
    assert message and "_" not in message and reason not in message
    assert fix and "_" not in fix and reason not in fix


@pytest.mark.parametrize(
    "reason",
    [
        "owner_pilot",
        "identity_registry",
        "owner_tool_policy",
        "owner_admission",
        "owner_audit_log",
        "forge_database",
        "owner_spending_read",
        "bounded_run_engine",
        "owner_blueprints_read_only",
        "owner_prompts_read_only",
        "owner_workflows_read_only",
        "durable_confirmed_occurrences",
        "verified_channel_owner_mapping",
        "agency_memory_service",
        "some_unknown_backend_reason",
    ],
)
def test_available_copy_has_no_fix(reason: str) -> None:
    message, fix = copy_for(reason, available=True)
    assert message and "_" not in message and reason not in message
    assert fix is None


def test_channel_and_approval_spot_checks() -> None:
    channels_message, channels_fix = copy_for("no_verified_channel_owner_mapping", available=False)
    assert "channel" in channels_message.lower()
    assert channels_fix
    approvals_message, approvals_fix = copy_for("approval_service_absent", available=False)
    assert "approval" in approvals_message.lower()
    assert approvals_fix


def test_inventory_available_messages() -> None:
    assert copy_for("owner_blueprints_read_only", available=True) == (
        "Blueprints are readable (read-only).",
        None,
    )
    assert copy_for("owner_prompts_read_only", available=True)[0] == (
        "Prompts are readable (read-only)."
    )
    assert copy_for("owner_workflows_read_only", available=True)[0] == (
        "Workflows are readable (read-only)."
    )


def test_unknown_code_humanized_fallback_never_leaks_snake_case() -> None:
    message, fix = copy_for("some_unknown_backend_reason", available=False)
    assert message == "Some unknown backend reason is not available right now."
    assert fix
    available_message, available_fix = copy_for("some_unknown_backend_reason", available=True)
    assert available_message == "Some unknown backend reason."
    assert available_fix is None


def test_memory_copy_differs_by_availability() -> None:
    available_message, available_fix = copy_for("agency_memory_service", available=True)
    unavailable_message, unavailable_fix = copy_for("agency_memory_service", available=False)
    assert "available" in available_message and available_fix is None
    assert "not available" in unavailable_message and unavailable_fix
