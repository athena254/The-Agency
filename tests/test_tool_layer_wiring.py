"""Opt-in tool registration is explicit, never implicit."""

from __future__ import annotations

from agency.orchestrator import AgencyOrchestrator


def _names(orchestrator: AgencyOrchestrator) -> set[str]:
    assert orchestrator._tool_registry is not None
    return {spec.name for spec in orchestrator._tool_registry.list_specs()}


def test_opt_in_local_tools_require_explicit_config() -> None:
    default = AgencyOrchestrator()
    default._build_tool_layer()
    baseline = _names(default)

    enabled = AgencyOrchestrator(config={"tools_enable_optin_local": True})
    enabled._build_tool_layer()
    extra = _names(enabled)

    assert "calculator" in extra
    assert "calculator" not in baseline
