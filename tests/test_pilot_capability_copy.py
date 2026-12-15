"""Plain-English capability copy: no raw snake_case codes reach the UI."""

from __future__ import annotations

import ast
from pathlib import Path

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


# --------------------------------------------------------------------------- #
# M3 corpus guard: every reason code emitted by the pilot/inventories/channels
# sources must have explicit copy or match a documented suffix pattern in
# capability_copy.copy_for (patterns: *_registry_unavailable, *_read_failed,
# *_route_unmounted, *_unavailable, owner_*_read_only). A newly added reason
# code without copy therefore fails here instead of leaking snake_case.
# --------------------------------------------------------------------------- #

_REASON_SOURCES = ("pilot.py", "inventories_api.py", "channels_api.py")
_SUFFIX_PATTERNS = (
    "_registry_unavailable",
    "_read_failed",
    "_route_unmounted",
    "_unavailable",
    "_read_only",
)


def _template(node: object) -> str | None:
    """Render a string constant / f-string node as a literal or {} template."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def _reason_literals(tree: ast.AST) -> set[str]:
    """Reason-code literals in reason positions only (not every snake string)."""
    found: set[str] = set()

    def harvest(node: object) -> None:
        if isinstance(node, ast.IfExp):
            harvest(node.body)
            harvest(node.orelse)
            return
        text = _template(node)
        if text is not None:
            found.add(text)

    for node in ast.walk(tree):
        # entry(available, "code") calls in pilot._subsystem_map
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "entry" and len(node.args) >= 2:
                harvest(node.args[1])
        # {"reason": "code"} dict values
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "reason":
                    harvest(value)
        # reason = "code" assignments (incl. conditional expressions)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "reason":
                    harvest(node.value)
        # return <rows>, "code" tuples (inventories _read)
        if (
            isinstance(node, ast.Return)
            and isinstance(node.value, ast.Tuple)
            and len(node.value.elts) == 2
        ):
            harvest(node.value.elts[1])
    return found


def _covered(literal: str) -> bool:
    from agency.prototype import capability_copy

    if literal in capability_copy._AVAILABLE or literal in capability_copy._UNAVAILABLE:
        return True
    # Templates like "{}_route_unmounted" / "owner_{}_read_only" end with the
    # same documented suffixes as their concrete instantiations.
    return any(literal.endswith(pattern) for pattern in _SUFFIX_PATTERNS)


def test_every_emitted_reason_code_has_plain_english_copy() -> None:
    import agency.prototype

    source_dir = Path(agency.prototype.__file__).parent
    emitted: set[str] = set()
    for name in _REASON_SOURCES:
        tree = ast.parse((source_dir / name).read_text(encoding="utf-8"))
        emitted |= _reason_literals(tree)
    # Guard against the scan silently going empty.
    assert len(emitted) >= 25, sorted(emitted)
    missing = sorted(literal for literal in emitted if not _covered(literal))
    assert missing == []
    for literal in emitted:
        if "{}" in literal:
            continue
        for available in (True, False):
            message, fix = copy_for(literal, available=available)
            assert "_" not in message
            # Raw-code leakage only applies to snake_case codes; a single-word
            # code like "configured" may legitimately appear as English.
            if "_" in literal:
                assert literal not in message
                assert fix is None or literal not in fix
            assert fix is None or "_" not in fix
