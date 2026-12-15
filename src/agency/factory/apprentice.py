"""Human-approved promotion of factory-issued apprentices to the A1/A2 rungs."""

from __future__ import annotations

from agency.factory.service import AgentFactory, BlueprintStatus

A1_CAPABILITIES = ("forge", "forge.read", "forge.inspect")
A1_CEILINGS = (
    ("forge.read", "L1_SAFE_ANALYSIS"),
    ("forge.inspect", "L1_SAFE_ANALYSIS"),
)
# A2 (PLAN_APPRENTICE_CAPABILITY §2): worktree edits + isolated tests only.
# No sandbox_exec / web / memory tools — those are A3 (design-only here).
A2_CAPABILITIES = ("forge", "forge.read", "forge.inspect", "forge.edit", "forge.test")
A2_CEILINGS = (
    ("forge.read", "L1_SAFE_ANALYSIS"),
    ("forge.inspect", "L1_SAFE_ANALYSIS"),
    ("forge.edit", "L2_CONTROLLED_TESTING"),
    ("forge.test", "L2_CONTROLLED_TESTING"),
)

_BASE_PROMPT_REFS = (
    ("agency-base-identity", "1.0.0"),
    ("agency-evidence-discipline", "1.0.0"),
    ("agency-l0-scope", "1.0.0"),
)
_A1_PROMPT_REFS = _BASE_PROMPT_REFS + (("apprentice-researcher", "1.0.0"),)
_CREATOR = "apprentice-promotion"
_A2_CREATOR = "apprentice-promotion-a2"


def _next_version(version: str) -> str:
    """Return the next patch version for an exact X.Y.Z string."""
    major, minor, patch = version.split(".")
    return f"{major}.{minor}.{int(patch) + 1}"


def _promote_rung(
    factory: AgentFactory,
    blueprint_id: str,
    *,
    approver: str,
    evidence: str,
    capabilities: tuple[str, ...],
    ceilings: tuple[tuple[str, str], ...],
    creator: str,
    rung_label: str,
) -> str:
    versions = factory.list_versions(blueprint_id)
    if not versions:
        raise ValueError(f"unknown blueprint {blueprint_id!r}.")
    if factory._is_prompt_published is None or factory._prompt_resolver is None:
        raise ValueError("promotion requires prompt publication callbacks (fail closed).")

    latest = versions[-1]
    existing_promotion = (
        len(versions) >= 2
        and latest.creator == creator
        and latest.capabilities == capabilities
        and latest.capability_ceilings == ceilings
        and latest.prompt_refs == _A1_PROMPT_REFS
        and latest.version == _next_version(versions[-2].version)
        and latest.name == versions[-2].name
        and latest.domain == versions[-2].domain
    )
    previous = versions[-2] if existing_promotion else latest
    if previous.status not in (BlueprintStatus.ACTIVE, BlueprintStatus.APPROVED):
        raise ValueError(
            f"promotion requires an ACTIVE or APPROVED blueprint, found {previous.status.value}."
        )

    if existing_promotion:
        candidate = latest
    else:
        candidate = factory.create(
            blueprint_id,
            _next_version(previous.version),
            previous.name,
            domain=previous.domain,
            capabilities=capabilities,
            capability_ceilings=ceilings,
            prompt_refs=_A1_PROMPT_REFS,
            creator=creator,
        )
    if candidate.status is BlueprintStatus.DRAFT:
        candidate = factory.approve(
            candidate.blueprint_id,
            candidate.version,
            approver=approver,
            evidence=evidence,
        )
    else:
        authorizer = factory._authorizer
        if (
            candidate.approver != approver
            or authorizer is None
            or authorizer(approver, "agent.approve") is not True
        ):
            raise PermissionError(
                "only the recorded authorized approver may resume this promotion."
            )
    if candidate.status is BlueprintStatus.APPROVED:
        if previous.status is BlueprintStatus.ACTIVE:
            # FA-5 atomic cutover: activate + revoke-old commit in ONE
            # BEGIN IMMEDIATE transaction (reversion); the old version
            # stays ACTIVE until that transaction commits.
            agent_id = factory.reversion(
                candidate.blueprint_id,
                candidate.version,
                previous.version,
                evidence=f"superseded by {rung_label} promotion",
            ).id
        else:
            agent_id = factory.activate(candidate.blueprint_id, candidate.version).id
            factory.revoke(
                previous.blueprint_id,
                previous.version,
                evidence=f"superseded by {rung_label} promotion",
            )
    elif candidate.status is BlueprintStatus.ACTIVE and candidate.runtime_agent_id:
        agent_id = candidate.runtime_agent_id
        if previous.version != candidate.version and previous.status in (
            BlueprintStatus.ACTIVE,
            BlueprintStatus.APPROVED,
        ):
            # Resume after a legacy interrupted cutover (candidate already
            # ACTIVE): finish revoking the superseded version only.
            factory.revoke(
                previous.blueprint_id,
                previous.version,
                evidence=f"superseded by {rung_label} promotion",
            )
    else:
        raise ValueError("promotion candidate cannot be activated or resumed.")
    return agent_id


def promote_apprentice_a1(
    factory: AgentFactory, blueprint_id: str, *, approver: str, evidence: str
) -> str:
    """Promote the latest blueprint version to an A1 read/analysis identity."""
    return _promote_rung(
        factory,
        blueprint_id,
        approver=approver,
        evidence=evidence,
        capabilities=A1_CAPABILITIES,
        ceilings=A1_CEILINGS,
        creator=_CREATOR,
        rung_label="A1",
    )


def promote_apprentice_a2(
    factory: AgentFactory, blueprint_id: str, *, approver: str, evidence: str
) -> str:
    """Promote the latest blueprint version to an A2 worktree-edit identity.

    A2 grants ``forge.edit``/``forge.test`` at L2_CONTROLLED_TESTING (edits
    inside the assigned worktree via the gated coding-agent path plus the
    isolated test runner, protected paths enforced). No sandbox/web/memory
    tools — A3 remains design-only.
    """
    return _promote_rung(
        factory,
        blueprint_id,
        approver=approver,
        evidence=evidence,
        capabilities=A2_CAPABILITIES,
        ceilings=A2_CEILINGS,
        creator=_A2_CREATOR,
        rung_label="A2",
    )


__all__ = [
    "A1_CAPABILITIES",
    "A1_CEILINGS",
    "A2_CAPABILITIES",
    "A2_CEILINGS",
    "promote_apprentice_a1",
    "promote_apprentice_a2",
]
