"""Plain-English copy for pilot capability subsystem entries.

Contract with the frontend lane: every subsystem entry keeps its existing
machine ``reason`` code and additionally carries ``message`` (a plain-English
one-liner, never raw snake_case or internal ids) and ``fix`` (the plain-English
next step, or ``None`` when the subsystem is available and there is nothing
to do). The convention is uniform: ``fix is None`` exactly when available.
"""

from __future__ import annotations

_KIND_LABELS = {
    "blueprints": "Blueprints",
    "prompts": "Prompts",
    "workflows": "Workflows",
}

_AVAILABLE: dict[str, str] = {
    "owner_pilot": "Your butler is ready.",
    "identity_registry": "Your agent roster is available.",
    "owner_tool_policy": "Tools follow your owner tool policy.",
    "owner_skill_read": "Installed skills can be read.",
    "owner_admission": "Tasks can be submitted to the butler.",
    "agency_memory_service": "Memory is available in this pilot.",
    "owner_evidence_read": "Run evidence can be read.",
    "owner_audit_log": "Audit history is available.",
    "forge_database": "The forge job store is available.",
    "owner_spending_read": "Your spending summary is available.",
    "owner_planning_read": "Planning items can be read.",
    "owner_calendar_read": "Your calendar can be read.",
    "durable_confirmed_occurrences": "Confirmed schedule entries are available.",
    "bounded_run_engine": "Collaborative runs are available.",
    "verified_channel_owner_mapping": "A messaging channel is verified and linked to you.",
    "verified_owner_workspace_binding": "A messaging channel is verified and linked to you.",
    "owner_scoped_read_only_projection": "Agent capability details are available read-only.",
    "configured": "Coding is configured and ready.",
}

_UNAVAILABLE: dict[str, tuple[str, str]] = {
    "uncertainty_blocked": (
        "New tasks are paused because an earlier action has an unknown outcome.",
        "Review task history and use offline owner recovery before submitting more work.",
    ),
    "no_verified_channel_owner_mapping": (
        "No messaging channel is linked to you yet, so external channels are not available.",
        "Link a channel account in the pilot setup, then refresh this page.",
    ),
    "no_verified_channel_thread_binding": (
        "A channel is linked, but no conversation is connected in it yet.",
        "Start or connect a conversation in that channel, then refresh this page.",
    ),
    "no_registry": (
        "No agent roster is available yet.",
        "Restart the pilot so its agent roster is set up, then refresh this page.",
    ),
    "owner_skill_read_unavailable": (
        "Installed skills are not available to read in this pilot.",
        "Update or rebuild the pilot build, then refresh this page.",
    ),
    "owner_loop_read_unavailable": (
        "Autonomy loop activity cannot be read in this pilot.",
        "Use the task and run history instead, or update the pilot build.",
    ),
    "agency_memory_service": (
        "Memory is not available in this pilot.",
        "Update or rebuild the pilot build, then refresh this page.",
    ),
    "owner_evidence_read_unavailable": (
        "Run evidence is not available to read in this pilot.",
        "Update or rebuild the pilot build, then refresh this page.",
    ),
    "forge_not_configured": (
        "The forge is not set up in this pilot, so forge jobs are unavailable.",
        "Configure the forge store in the pilot setup, then restart the pilot.",
    ),
    "approval_service_absent": (
        "Approvals are not available in this pilot, so governed actions cannot be approved here.",
        "If you need approvals, restart the pilot with the approval service enabled.",
    ),
    "separate_governance_grant": (
        "Lattice governance is not available with your current access.",
        "No action is needed in the owner pilot: lattice governance needs a separate grant.",
    ),
    "no_authorized_peer": (
        "No other peer device or service is authorized to connect.",
        "Authorize a peer in the pilot setup if you need peer connections, then refresh.",
    ),
    "no_authorized_bridge": (
        "No bridge to external services is authorized in this pilot.",
        "Authorize a bridge in the pilot setup if you need one, then refresh this page.",
    ),
    "owner_planning_read_unavailable": (
        "Planning items are not available to read in this pilot.",
        "Update or rebuild the pilot build, then refresh this page.",
    ),
    "owner_calendar_read_unavailable": (
        "Your calendar is not available to read in this pilot.",
        "Update or rebuild the pilot build, then refresh this page.",
    ),
    "no_durable_confirmed_occurrence_source": (
        "There is no confirmed schedule source in this pilot, so the schedule feed is empty.",
        "Connect a schedule source in the pilot setup if you rely on scheduled entries.",
    ),
    "not_configured": (
        "Coding is not set up in this pilot.",
        (
            "Restart the pilot with the coding fixture enabled, or add a coding "
            "section to the pilot config."
        ),
    ),
    "unavailable": (
        "This section is not available right now.",
        "Check the pilot setup, then refresh this page.",
    ),
    "memory_service_disabled": (
        "Memory is turned off in this pilot.",
        "Enable memory in the pilot setup if you need it, then refresh this page.",
    ),
    "no_personalization_inventory": (
        "No personalization inventory is available in this pilot.",
        "No action is needed: personalization has not been set up in this pilot.",
    ),
    "no_plugin_inventory": (
        "No plugins are installed in this pilot.",
        "No action is needed unless you expect plugins: install one in the pilot setup.",
    ),
    "no_mcp_configuration": (
        "No external tool servers are configured in this pilot.",
        "No action is needed unless you expect tool servers: configure one in the pilot setup.",
    ),
    "no_hook_inventory": (
        "No hooks are installed in this pilot.",
        "No action is needed unless you expect hooks: install one in the pilot setup.",
    ),
}

_REFRESH_FIX = "Check the pilot setup, then refresh this page."


def _humanize(reason: str) -> str:
    words = reason.replace("_", " ").strip()
    if not words:
        return "Unavailable"
    return words[0].upper() + words[1:]


def _kind_label(prefix: str) -> str:
    return _KIND_LABELS.get(prefix, _humanize(prefix))


def copy_for(reason: str, *, available: bool) -> tuple[str, str | None]:
    """Return ``(message, fix)`` for a reason code; ``fix`` is None when available."""
    if available:
        message = _AVAILABLE.get(reason)
        if message is not None:
            return message, None
        if reason.endswith("_read_only"):
            prefix = reason[: -len("_read_only")].removeprefix("owner_")
            return f"{_kind_label(prefix)} are readable (read-only).", None
        return f"{_humanize(reason)}.", None
    entry = _UNAVAILABLE.get(reason)
    if entry is not None:
        return entry
    if reason.endswith("_registry_unavailable"):
        prefix = reason[: -len("_registry_unavailable")]
        label = _kind_label(prefix)
        verb = "are" if prefix in _KIND_LABELS else "is"
        return (
            f"{label} {verb} not available to read right now.",
            "Start the pilot with its registries wired in, then refresh this page.",
        )
    if reason.endswith("_read_failed"):
        label = _kind_label(reason[: -len("_read_failed")])
        return (
            f"{label} could not be read right now.",
            (
                "Check the pilot is running, then refresh this page. "
                "If the problem continues, restart the pilot."
            ),
        )
    if reason.endswith("_route_unmounted"):
        prefix = reason[: -len("_route_unmounted")]
        label = _kind_label(prefix)
        verb = "are" if prefix in _KIND_LABELS else "is"
        return (
            f"{label} {verb} not part of this pilot build.",
            "Update or rebuild the pilot build, then refresh this page.",
        )
    if reason.endswith("_unavailable"):
        label = _humanize(reason[: -len("_unavailable")])
        return f"{label} is not available in this pilot.", _REFRESH_FIX
    return f"{_humanize(reason)} is not available right now.", _REFRESH_FIX


__all__ = ["copy_for"]
