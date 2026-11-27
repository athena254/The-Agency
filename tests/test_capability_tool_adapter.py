"""Tool capabilities are first-class, resolvable capability contracts."""

from __future__ import annotations

from agency.capability import (
    CapabilityRef,
    CapabilityResolver,
    CapabilityType,
    ToolCapabilityAdapter,
    verify_digest,
)
from agency.tools.base import ToolRisk, ToolSpec


class _Registry:
    def __init__(self, specs: tuple[ToolSpec, ...]) -> None:
        self._specs = specs

    def list_specs(self, allowed_tools: object = None) -> list[ToolSpec]:
        return list(self._specs)


def test_tool_adapter_projects_registered_tool() -> None:
    spec = ToolSpec(
        name="probe_tool",
        description="A probe tool",
        parameters={"type": "object"},
        risk=ToolRisk.READ_ONLY,
    )
    adapter = ToolCapabilityAdapter(_Registry((spec,)))

    refs = adapter.list_refs()
    assert refs == [CapabilityRef(CapabilityType.TOOL_ADAPTER, "probe_tool", "1.0.0")]

    contract = adapter.get("probe_tool", "1.0.0")
    assert contract.name == "probe_tool"
    assert contract.native_state == "REGISTERED_UNVERIFIED"
    assert contract.inputs == {"type": "object"}
    verify_digest(contract)


def test_resolver_accepts_tool_capability_type() -> None:
    spec = ToolSpec(name="probe_tool", description="A probe tool")
    adapter = ToolCapabilityAdapter(_Registry((spec,)))
    resolver = CapabilityResolver([adapter])

    graph = resolver.resolve(
        CapabilityRef(CapabilityType.TOOL_ADAPTER, "probe_tool", "1.0.0"),
        purpose="exploratory",
    )

    assert len(graph.nodes) == 1
