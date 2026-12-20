"""Tool capabilities are first-class, resolvable capability contracts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from agency.capability import (
    CapabilityRef,
    CapabilityResolver,
    CapabilityType,
    ToolCapabilityAdapter,
    verify_digest,
)
from agency.tools.base import ToolContext, ToolResult, ToolRisk, ToolSpec
from agency.tools.registry import ToolRegistry


class _Registry:
    def __init__(self, specs: tuple[ToolSpec, ...]) -> None:
        self._specs = specs

    def list_specs(self, allowed_tools: object = None) -> list[ToolSpec]:
        return list(self._specs)


class _ProbeTool:
    """Minimal live Tool double with a fixed output."""

    def __init__(self, name: str, output: str, description: str = "A probe tool") -> None:
        self.spec = ToolSpec(name=name, description=description)
        self._output = output

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult(tool=self.spec.name, ok=True, output=self._output)


def _digest(char: str) -> str:
    return "sha256:" + char * 64


def _payload(pack: str, version: str) -> dict[str, Any]:
    return {
        "manifest_name": pack,
        "manifest_version": version,
        "source": f"https://example.test/{pack}",
        "content_hash": _digest("1"),
    }


def _call(registry: ToolRegistry, name: str) -> str:
    result = asyncio.run(registry.call(name, {}, ToolContext(agent_id="tester", task_id="t1")))
    assert result.ok, result.error
    return str(result.output)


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


def test_tool_adapter_without_ledger_attributes_no_digest() -> None:
    spec = ToolSpec(name="probe_tool", description="A probe tool")
    contract = ToolCapabilityAdapter(_Registry((spec,))).get("probe_tool", "1.0.0")
    assert contract.implementation_ref is None
    assert contract.provenance.source_digest is None
    assert contract.provenance.source_id == "tool_registry"


def test_same_name_different_digest_never_shares_provenance() -> None:
    registry = ToolRegistry()
    first = _ProbeTool("probe_tool", "first")
    registry.register(first)
    digest_a = _digest("a")
    assert (
        registry.record_revision("probe_tool", digest_a, version="1.0.0", tool=first)
        == "REGISTERED"
    )
    assert registry.record_provenance("probe_tool", digest_a, _payload("pack-a", "1.0.0"))
    adapter = ToolCapabilityAdapter(registry)

    contract_a = adapter.get("probe_tool", "1.0.0")
    assert contract_a.implementation_ref == digest_a
    assert contract_a.provenance.source_digest == digest_a
    assert contract_a.provenance.source_id == "pack-a"
    assert contract_a.provenance.upstream_url == "https://example.test/pack-a"
    verify_digest(contract_a)
    assert _call(registry, "probe_tool") == "first"

    second = _ProbeTool("probe_tool", "second", description="A different probe tool")
    digest_b = _digest("b")
    assert (
        registry.record_revision(
            "probe_tool", digest_b, version="1.0.1", tool=second, approved=True
        )
        == "ACTIVATED"
    )
    assert registry.record_provenance("probe_tool", digest_b, _payload("pack-b", "1.0.1"))

    contract_b = adapter.get("probe_tool", "1.0.0")
    assert contract_b.content_digest != contract_a.content_digest
    assert contract_b.implementation_ref == digest_b
    assert contract_b.provenance.source_digest == digest_b
    assert contract_b.provenance.source_id == "pack-b"
    assert contract_b.extra is not None and contract_b.extra["manifest_version"] == "1.0.1"
    verify_digest(contract_b)
    assert _call(registry, "probe_tool") == "second"


def test_refused_competing_revision_keeps_the_old_projection() -> None:
    registry = ToolRegistry()
    first = _ProbeTool("probe_tool", "first")
    registry.register(first)
    digest_a = _digest("a")
    assert (
        registry.record_revision("probe_tool", digest_a, version="1.0.0", tool=first)
        == "REGISTERED"
    )
    assert registry.record_provenance("probe_tool", digest_a, _payload("pack-a", "1.0.0"))
    adapter = ToolCapabilityAdapter(registry)
    before = adapter.get("probe_tool", "1.0.0")

    second = _ProbeTool("probe_tool", "second", description="A different probe tool")
    digest_b = _digest("b")
    assert (
        registry.record_revision("probe_tool", digest_b, version="1.0.1", tool=second) == "CONFLICT"
    )
    assert registry.record_provenance("probe_tool", digest_b, _payload("pack-b", "1.0.1")) is False

    after = adapter.get("probe_tool", "1.0.0")
    assert after == before  # the refused revision never shares the old provenance
    assert after.implementation_ref == digest_a
    assert after.provenance.source_digest == digest_a
    assert after.provenance.source_id == "pack-a"
    verify_digest(after)
    assert _call(registry, "probe_tool") == "first"


def test_projection_behavior_digest_and_provenance_agree_across_restart(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "tool-ledger.db"
    registry = ToolRegistry(ledger_path=ledger)
    tool = _ProbeTool("probe_tool", "stable")
    registry.register(tool)
    digest = _digest("c")
    payload = _payload("pack-c", "1.0.0")
    assert (
        registry.record_revision("probe_tool", digest, version="1.0.0", tool=tool) == "REGISTERED"
    )
    assert registry.record_provenance("probe_tool", digest, payload)
    before = ToolCapabilityAdapter(registry).get("probe_tool", "1.0.0")
    assert _call(registry, "probe_tool") == "stable"
    registry.close()

    reopened = ToolRegistry(ledger_path=ledger)
    reopened.register(_ProbeTool("probe_tool", "stable"))
    after = ToolCapabilityAdapter(reopened).get("probe_tool", "1.0.0")
    assert after == before
    assert reopened.active_digest("probe_tool") == digest
    assert reopened.active_provenance("probe_tool") == payload
    assert after.provenance.source_digest == digest
    assert after.implementation_ref == digest
    assert _call(reopened, "probe_tool") == "stable"
    reopened.close()
