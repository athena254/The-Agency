"""One local entry point over the native stores. No independent publication authority."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agency.capability.attestation import AttestationStore
from agency.capability.contract import CapabilityNotFoundError, CapabilityRef, CapabilityType
from agency.capability.evaluation import EvaluationRunner, EvaluationSuite
from agency.capability.index import CapabilityIndex, build_capability_index
from agency.factory.prompts import PromptRegistry
from agency.factory.service import AgentFactory
from agency.forge.shared_tools import DEFAULT_CATALOG, publish, refresh
from agency.kernel.identity import IdentitySource, Role
from agency.skills.registry import SkillRegistry, SkillSpec
from agency.tools.builtin import register_all
from agency.tools.registry import ToolRegistry
from agency.workflows.registry import WorkflowDefinition, WorkflowRegistry, WorkflowStep


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["agent", "subagent", "skill", "workflow", "tool"]
    id: str = Field(min_length=1)
    version: str = ""
    spec: dict[str, Any]


def _version(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Use a major.minor.patch version")
    return tuple(map(int, value.split(".")))


class CapabilityManager:
    def __init__(
        self,
        *,
        factory: AgentFactory,
        skills: SkillRegistry,
        workflows: WorkflowRegistry,
        tools: ToolRegistry,
        prompts: PromptRegistry,
        catalog: Path = DEFAULT_CATALOG,
        attestations: AttestationStore | None = None,
    ) -> None:
        self.factory = factory
        self.skills = skills
        self.workflows = workflows
        self.tools = tools
        self.prompts = prompts
        self.catalog = catalog
        self.attestations = attestations

    def index(self) -> CapabilityIndex:
        refresh(self.catalog, self.tools)
        return build_capability_index(
            attestation_lookup=self.attestations.lookup if self.attestations else None,
            factory=self.factory,
            skills=self.skills,
            workflows=self.workflows,
            prompts=self.prompts,
            tools=self.tools,
        )

    def evaluate(self, kind: str, key: str, version: str) -> dict[str, Any]:
        mapping = {"subagent": "agent", "tool": "tool_adapter"}
        ref = CapabilityRef(CapabilityType.from_value(mapping.get(kind, kind)), key, version)
        runner = EvaluationRunner(self.index().resolver())
        return runner.run(
            ref, EvaluationSuite("native-checks", "1.0.0"), actor="local-owner"
        ).to_dict()

    def attest(
        self,
        kind: str,
        key: str,
        version: str,
        *,
        approver: str,
        decision_ref: str,
        evidence_ref: str,
        decided_at: str = "",
    ) -> dict[str, Any]:
        """Issue a governed PublicationAttestation for a PUBLISHED capability."""
        if self.attestations is None:
            raise ValueError("AttestationStore is not configured")
        mapping = {"subagent": "agent", "tool": "tool_adapter"}
        ref = CapabilityRef(CapabilityType.from_value(mapping.get(kind, kind)), key, version)
        contract = self.index().get(ref)
        if contract is None:
            raise CapabilityNotFoundError(f"capability not found: {ref}")
        if contract.native_state != "PUBLISHED":
            raise ValueError(
                f"Cannot attest {kind}:{key}@{version} in state {contract.native_state!r}; "
                "must be PUBLISHED"
            )
        existing = self.attestations.get(ref, contract.content_digest)
        if existing is not None:
            return {
                "kind": kind,
                "id": key,
                "version": version,
                "content_digest": contract.content_digest,
                "approver": existing.approver,
                "decision_ref": existing.decision_ref,
                "already_attested": True,
            }
        att = self.attestations.issue(
            ref,
            contract.content_digest,
            approver,
            decision_ref,
            evidence_ref,
            decided_at=decided_at,
        )
        return {
            "kind": kind,
            "id": key,
            "version": version,
            "content_digest": contract.content_digest,
            "approver": att.approver,
            "decision_ref": att.decision_ref,
            "already_attested": False,
        }

    def apply(self, change: Change, *, evolve: bool, approve: bool = False) -> dict[str, Any]:
        kind, key, version = change.kind, change.id, change.version
        spec = dict(change.spec)
        if kind == "tool":
            if not approve or version or set(spec) != {"code", "tests"}:
                raise ValueError(
                    "Trusted tools require --approve, code and tests. Forge assigns the revision."
                )
            revision = publish(key, spec["code"], spec["tests"], tune=evolve, path=self.catalog)
            return {"kind": kind, "id": key, "revision": revision, "state": "published"}

        store: Any = {"skill": self.skills, "workflow": self.workflows}.get(kind, self.factory)
        versions = store.list_versions(key)
        if bool(versions) != evolve:
            raise ValueError(
                "Use create for a new ID and evolve for a new version of an existing ID"
            )
        proposed = _version(version)
        if versions and proposed <= max(_version(v.version) for v in versions):
            raise ValueError("Evolution requires a higher version")
        if kind == "skill":
            skill = SkillSpec(skill_id=key, version=version, **spec)
            state = self.skills.register(skill).status.value
        elif kind == "workflow":
            if set(spec) != {"steps"} or not spec["steps"]:
                raise ValueError("A workflow requires steps")
            steps = tuple(WorkflowStep(**step) for step in spec["steps"])
            self.workflows.register(WorkflowDefinition(key, version, steps))
            state = "REGISTERED_UNVERIFIED"
        else:
            role = Role(spec.pop("role", "subagent" if kind == "subagent" else "domain"))
            if (kind == "subagent" and role != Role.SUBAGENT) or (
                kind == "agent" and role not in {Role.DOMAIN, Role.SPECIALIZED}
            ):
                raise ValueError("Use the correct agent kind and role")
            if {"identity_source", "creator", "skill_profile", "capability_manifest"}.intersection(
                spec
            ):
                raise ValueError("Identity and approved profiles are issued by the factory")
            if versions:
                old = max(versions, key=lambda v: _version(v.version))
                if (
                    role,
                    spec.get("owner_id"),
                    spec.get("parent_id"),
                    spec.get("domain", "general"),
                ) != (old.role, old.owner_id, old.parent_id, old.domain):
                    raise ValueError(
                        "An agent revision must preserve its role, owner, parent and domain"
                    )
            for field, registry in (
                ("skill_refs", self.skills),
                ("workflow_refs", self.workflows),
                ("prompt_refs", self.prompts),
            ):
                for ref_id, ref_version in spec.get(field, ()):
                    registry.get(ref_id, ref_version)
            bp = self.factory.create(
                key,
                version,
                role=role,
                creator="local-owner",
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                **spec,
            )
            state = bp.status.value
        return {"kind": kind, "id": key, "version": version, "state": state}


@contextmanager
def local_manager(
    *,
    attestation_authorizer: Callable[[str, str], bool] | None = None,
) -> Iterator[CapabilityManager]:
    """Use the same paths as the serving stack without starting a dispatcher."""
    with ExitStack() as stack:
        skills = SkillRegistry(os.getenv("AGENCY_SKILL_DB_PATH", "data/skills.db"))
        stack.callback(skills.close)
        workflows = WorkflowRegistry(os.getenv("AGENCY_WORKFLOWS_DB", "data/workflows.db"))
        stack.callback(workflows.close)
        prompts = PromptRegistry(os.getenv("AGENCY_PROMPTS_DB", "data/prompts.db"))
        stack.callback(prompts.close)
        factory = AgentFactory(
            os.getenv("AGENCY_FACTORY_DB", "data/factory.db"), prompt_resolver=prompts
        )
        stack.callback(factory.close)
        attestations = AttestationStore(
            authorizer=attestation_authorizer,
            db_path=os.getenv("AGENCY_ATTESTATION_DB", "data/attestations.db"),
        )
        stack.callback(attestations.close)
        tools = ToolRegistry()
        stack.callback(tools.close)
        register_all(tools)
        from agency.orchestrator import service_tool_config
        from agency.tools.builtin import CalculatorTool, UtcTimeTool, register_opt_in_external_tools

        config = service_tool_config()
        if config["tools_enable_utilities"]:
            tools.register(CalculatorTool())
            tools.register(UtcTimeTool())
        if config["tools_enable_optin_external"]:
            register_opt_in_external_tools(tools)
        from agency.tools.builtin.workspace import register_workspace_tools

        register_workspace_tools(tools, Path("workspace/agents").absolute())
        yield CapabilityManager(
            attestations=attestations,
            factory=factory,
            skills=skills,
            workflows=workflows,
            prompts=prompts,
            tools=tools,
        )
