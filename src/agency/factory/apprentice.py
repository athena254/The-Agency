"""Human-approved promotion of factory-issued apprentices to the A1 rung."""

from __future__ import annotations

from agency.factory.service import AgentFactory, BlueprintStatus

A1_CAPABILITIES = ("forge", "forge.read", "forge.inspect")
A1_CEILINGS = (
    ("forge.read", "L1_SAFE_ANALYSIS"),
    ("forge.inspect", "L1_SAFE_ANALYSIS"),
)

_BASE_PROMPT_REFS = (
    ("agency-base-identity", "1.0.0"),
    ("agency-evidence-discipline", "1.0.0"),
    ("agency-l0-scope", "1.0.0"),
)
_A1_PROMPT_REFS = _BASE_PROMPT_REFS + (("apprentice-researcher", "1.0.0"),)
_CREATOR = "apprentice-promotion"


def _next_version(version: str) -> str:
    """Return the next patch version for an exact X.Y.Z string."""
    major, minor, patch = version.split(".")
    return f"{major}.{minor}.{int(patch) + 1}"


def promote_apprentice_a1(
    factory: AgentFactory, blueprint_id: str, *, approver: str, evidence: str
) -> str:
    """Promote the latest blueprint version to an A1 read/analysis identity."""
    versions = factory.list_versions(blueprint_id)
    if not versions:
        raise ValueError(f"unknown blueprint {blueprint_id!r}.")
    if factory._is_prompt_published is None or factory._prompt_resolver is None:
        raise ValueError("promotion requires prompt publication callbacks (fail closed).")

    latest = versions[-1]
    existing_promotion = (
        len(versions) >= 2
        and latest.creator == _CREATOR
        and latest.capabilities == A1_CAPABILITIES
        and latest.capability_ceilings == A1_CEILINGS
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
            capabilities=A1_CAPABILITIES,
            capability_ceilings=A1_CEILINGS,
            prompt_refs=_A1_PROMPT_REFS,
            creator=_CREATOR,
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
                evidence="superseded by A1 promotion",
            ).id
        else:
            agent_id = factory.activate(candidate.blueprint_id, candidate.version).id
            factory.revoke(
                previous.blueprint_id,
                previous.version,
                evidence="superseded by A1 promotion",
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
                evidence="superseded by A1 promotion",
            )
    else:
        raise ValueError("promotion candidate cannot be activated or resumed.")
    return agent_id


__all__ = ["A1_CAPABILITIES", "A1_CEILINGS", "promote_apprentice_a1"]
