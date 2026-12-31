"""Requested-agent onboarding and self-improvement.

Turns a free-text request into a governed Agent Factory identity: discovers
relevant published skills, writes a versioned purpose prompt, creates/approves/
activates a blueprint.  During work, ``improve_agent`` refines skills and the
prompt and re-versions the blueprint.  Every write goes through the native
registries so lifecycle transitions and audit events are preserved.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from agency.core.hashing import canonical_sha256
from agency.factory.prompts import PromptKind, PromptRegistry, PromptSpec, PromptStatus
from agency.factory.prompts_builtin import ensure_builtin_prompts
from agency.factory.service import AgentFactory, Blueprint, BlueprintStatus
from agency.factory.skill_profile import (
    ProfileRegistry,
    ProfileResolution,
    ProfileResolutionError,
)
from agency.kernel.identity import Agent, IdentitySource, Role, parse_identity_source, parse_role
from agency.kernel.identity_admission import (
    APPROVED_DOMAIN_ROSTER,
    TypedAgentProposal,
    require_admissible,
)
from agency.selfimprove.distiller import TaskTrace, _description_from_trace, _slugify
from agency.selfimprove.loop import SelfImprovementLoop
from agency.skills.executor import DOCUMENTATION_ONLY_IMPLEMENTATION
from agency.skills.registry import SkillRegistry, SkillSpec, SkillStatus

if TYPE_CHECKING:
    from agency.capability.attestation import AttestationStore
    from agency.capability.contract import CapabilityManifest, CapabilityType

MAX_PURPOSE_CHARS = 8000
MAX_NAME_CHARS = 200
MAX_DOMAIN_CHARS = 128
MAX_BLUEPRINT_ID_LEN = 128
MAX_GAPS = 16
MAX_GAP_CHARS = 512
MAX_NEW_SKILLS = 8
MAX_LIFETIME_LEARNED_SKILLS = 32
SELF_IMPROVE_PERMISSION = "agent.self_improve"
MAX_ID_CHARS = 128

#: Mirrors ``factory.default_agents.DEFAULT_AGENT_OWNER`` without importing it
#: at module scope (that module imports BASE_PROMPT_REFS from here).
REQUESTED_AGENT_OWNER = "owner-default"
REQUESTED_AGENT_PARENT_CREATOR = "requested-agent-parent"

BASE_PROMPT_REFS: tuple[tuple[str, str], ...] = (
    ("agency-base-identity", "1.0.0"),
    ("agency-evidence-discipline", "1.0.0"),
    ("agency-l0-scope", "1.0.0"),
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


@dataclass(frozen=True)
class RequestedAgentRequest:
    blueprint_id: str
    name: str
    purpose: str
    creator: str
    domain: str = "general"
    capabilities: tuple[str, ...] = ()
    approver: str = ""
    tool_requirements: Sequence[str] | None = None
    use_default_profile: bool = False
    # Typed proposal fields. ``role``/``identity_source``/``grants`` are
    # accepted only so they can be rejected explicitly: callers never choose
    # their own role or grants. ``parent_id`` defaults to an approved domain
    # parent resolved by the service.
    role: Any = None
    identity_source: Any = None
    grants: Any = None
    parent_id: str | None = None
    owner_id: str = REQUESTED_AGENT_OWNER
    # Exact approved profile reference; purpose search never authorizes pins.
    profile_id: str = ""
    profile_version: str = ""
    task_scope: str = ""


@dataclass(frozen=True)
class RequestedAgentResult:
    blueprint_id: str
    version: str
    agent_id: str
    attached_skills: tuple[tuple[str, str], ...]
    prompt_refs: tuple[tuple[str, str], ...]
    note: str
    proposal: TypedAgentProposal | None = None
    suggestions: tuple[tuple[str, str], ...] = ()
    ignored_suggestions: tuple[tuple[str, str], ...] = ()
    profile_ref: str = ""
    profile_digest: str = ""


@dataclass(frozen=True)
class ImprovementReport:
    agent_id: str
    blueprint_id: str
    blueprint_version: str
    evolved_skills: tuple[tuple[str, str], ...]
    distilled_skills: tuple[tuple[str, str], ...]
    new_skills: tuple[tuple[str, str], ...]
    prompt_refined: bool
    prompt_version: str
    pending_promotions: tuple[tuple[str, str], ...]
    note: str


def _next_version(versions: list[str]) -> str:
    if not versions:
        return "1.0.0"
    parts = versions[-1].split(".")
    if len(parts) != 3:
        raise ValueError(f"invalid version: {versions[-1]!r}")
    return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"


def _purpose_prompt_id(blueprint_id: str) -> str:
    return f"purpose-{blueprint_id}"


def _successor_manifest(
    bp: Blueprint,
    *,
    prompt_id: str,
    prompt_version: str,
    blueprint_version: str,
) -> CapabilityManifest | None:
    if not bp.capability_manifest_json:
        return None
    from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType

    manifest = CapabilityManifest.from_dict(json.loads(bp.capability_manifest_json))

    def updated(refs: tuple[CapabilityRef, ...]) -> tuple[CapabilityRef, ...]:
        return tuple(
            CapabilityRef(ref.capability_type, ref.capability_id, prompt_version)
            if ref.capability_type is CapabilityType.PROMPT and ref.capability_id == prompt_id
            else ref
            for ref in refs
        )

    own_profile_ref = f"{bp.blueprint_id}@{bp.version}"
    profile_ref = (
        f"{bp.blueprint_id}@{blueprint_version}"
        if manifest.profile_ref == own_profile_ref
        else manifest.profile_ref
    )
    return replace(
        manifest,
        profile_ref=profile_ref,
        direct_refs=updated(manifest.direct_refs),
        resolved_refs=updated(manifest.resolved_refs),
        digest="",
    )


def _canonical_domain(value: str) -> str:
    """Canonical lookup key for domains: trimmed, lowercase blueprint-safe form."""
    return value.strip().lower()


def _nonblank(value: object, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"invalid nonblank string (max {maximum})")
    return value.strip()


def _normalize_gaps(prompt_gaps: Sequence[str] | None) -> tuple[str, ...]:
    if not prompt_gaps:
        return ()
    gaps: list[str] = []
    for raw in prompt_gaps:
        if not isinstance(raw, str):
            continue
        text = raw.strip()[:MAX_GAP_CHARS]
        if text and text not in gaps:
            gaps.append(text)
        if len(gaps) >= MAX_GAPS:
            break
    return tuple(gaps)


def _failed_skill_steps(trace: TaskTrace) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for step in trace.tool_steps:
        if not isinstance(step, dict):
            continue
        if step.get("ok") is not False:
            continue
        sid = step.get("skill_id")
        if not isinstance(sid, str) or not sid.strip():
            continue
        raw_ver = step.get("version")
        ver = raw_ver.strip() if isinstance(raw_ver, str) and raw_ver.strip() else ""
        out.append((sid.strip(), ver))
    return out


def _invoked_skills(trace: TaskTrace) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for step in trace.tool_steps:
        if not isinstance(step, dict):
            continue
        sid = step.get("skill_id")
        if not isinstance(sid, str) or not sid.strip():
            continue
        raw_ver = step.get("version")
        ver = raw_ver.strip() if isinstance(raw_ver, str) and raw_ver.strip() else ""
        out.append((sid.strip(), ver))
    return out


def _derived_gaps(trace: TaskTrace) -> tuple[str, ...]:
    gaps: list[str] = []
    for sid, ver in _failed_skill_steps(trace):
        suffix = f" v{ver}" if ver else ""
        gaps.append(
            f"Skill {sid}{suffix} failed during task {trace.task_id}. "
            "Improve or create a replacement skill."[:MAX_GAP_CHARS]
        )
        if len(gaps) >= MAX_GAPS:
            break
    return tuple(gaps)


def _normalize_description(text: str) -> str:
    """Lowercase, collapse whitespace, and blank digit runs.

    Volatile identifiers (task ids, skill versions) inside generated gap
    descriptions must not defeat cross-cycle dedup (gaps.md #8).
    """
    return re.sub(r"\d+", "#", " ".join(text.lower().split()))


def _description_key(text: str) -> str:
    """Neutral hash of the normalized description (gaps.md #8)."""
    return canonical_sha256(_normalize_description(text))


def _new_gap_skill(
    registry: SkillRegistry, agent_id: str, title: str, gap: str
) -> SkillSpec | None:
    description = gap[:500]
    slug = re.sub(r"[^a-z0-9]+", "-", _normalize_description(description)).strip("-")[:48]
    slug = slug or "gap-skill"
    skill_id = f"gap-{slug}"[:64]
    # Cross-cycle dedup: the same normalized description already registered
    # under this id means the gap was recorded in an earlier cycle (gaps.md #8).
    key = _description_key(description)
    for existing in registry.list_versions(skill_id):
        if _description_key(existing.description) == key:
            return None
    version = _next_version([s.version for s in registry.list_versions(skill_id)])
    spec = SkillSpec(
        skill_id=skill_id,
        version=version,
        name=f"Gap: {title}"[:120],
        description=description,
        inputs={"task": {"type": "string"}},
        outputs={"result": {"type": "string"}},
        permissions=(),
        # Documentation-only metadata (gaps.md #4): no callable is registered
        # for learned gap skills, so never name a nonexistent operation here.
        implementation=DOCUMENTATION_ONLY_IMPLEMENTATION,
        provenance=f"agent-gap:{agent_id}",
        status=SkillStatus.DRAFT,
    )
    try:
        return registry.register(spec)
    except (ValueError, KeyError):
        return None


def _learned_skill_duplicate(registry: SkillRegistry, trace: TaskTrace) -> bool:
    """True when the record ``distill_skill`` would create already exists.

    Mirrors the distiller's id and description derivation so the dedup key
    matches the record that would be registered (gaps.md #8).
    """
    skill_id = f"learned-{_slugify(trace.title)}"[:64]
    key = _description_key(_description_from_trace(trace))
    return any(
        _description_key(item.description) == key for item in registry.list_versions(skill_id)
    )


class RequestedAgentService:
    """Compose governed agents from a request; refine them during work."""

    def __init__(
        self,
        *,
        factory: AgentFactory,
        prompt_registry: PromptRegistry,
        skill_registry: SkillRegistry,
        kernel_registry: Any | None = None,
        attestation_store: AttestationStore | None = None,
        approver: str = "factory-improvement",
        auto_promote: bool = True,
        profile_registry: ProfileRegistry | None = None,
        self_improve_authorizer: Callable[[str, str], bool] | None = None,
        approved_domains: frozenset[str] | set[str] | tuple[str, ...] = APPROVED_DOMAIN_ROSTER,
        domain_owner: str = REQUESTED_AGENT_OWNER,
    ) -> None:
        self._approved_domains = frozenset(approved_domains)
        self._domain_owner = domain_owner.strip() or REQUESTED_AGENT_OWNER
        self._factory = factory
        self._prompt_registry = prompt_registry
        self._skill_registry = skill_registry
        self._kernel = kernel_registry if kernel_registry is not None else factory.kernel_registry
        self._attestation_store = attestation_store
        self._profile_registry = profile_registry
        self._approver = approver
        self._auto_promote = bool(auto_promote)
        # Human gate for self-modification (gaps.md #2): prompt refinement and
        # blueprint re-versioning are denied unless a distinct actor is
        # accepted by this callback for ``agent.self_improve`` (fail closed).
        self._self_improve_authorizer = self_improve_authorizer
        # Lifetime count of learned/gap skills registered by this service.
        self._learned_skill_count = 0
        self._loop = SelfImprovementLoop(skill_registry)

    def _validate_request(self, request: RequestedAgentRequest) -> None:
        if not isinstance(request, RequestedAgentRequest):
            raise TypeError("request must be a RequestedAgentRequest")
        bid = _nonblank(request.blueprint_id, MAX_BLUEPRINT_ID_LEN)
        if _ID_RE.fullmatch(bid) is None:
            raise ValueError(f"invalid blueprint_id: {request.blueprint_id!r}")
        _nonblank(request.name, MAX_NAME_CHARS)
        _nonblank(request.purpose, MAX_PURPOSE_CHARS)
        _nonblank(request.domain, MAX_DOMAIN_CHARS)
        _nonblank(request.creator, MAX_ID_CHARS)
        if request.approver:
            _nonblank(request.approver, MAX_ID_CHARS)
        domain = _canonical_domain(request.domain)
        if domain not in self._approved_domains:
            raise ValueError(
                f"domain {request.domain!r} is not an approved domain "
                f"(approved: {sorted(self._approved_domains)})."
            )
        if request.role is not None and parse_role(request.role) is not Role.SPECIALIZED:
            raise ValueError("caller-supplied role is not permitted (specialized only).")
        if request.identity_source is not None and (
            parse_identity_source(request.identity_source) is not IdentitySource.FACTORY_BLUEPRINT
        ):
            raise ValueError("caller-supplied identity source is not permitted.")
        if request.grants is not None:
            raise ValueError("caller-supplied grants are not permitted.")

    def _require_domain_parent(self, request: RequestedAgentRequest) -> Agent:
        """Resolve the current approved DOMAIN parent for the typed proposal.

        The domain is canonicalized before lookup: mixed case or surrounding
        whitespace never become part of a durable blueprint id. An already
        approved replacement revision is committed through the factory's
        reversion path; a lost live identity is recovered through
        ``recover_active``. Both seams revalidate the manifest before issuing
        the child, so a stale or revoked parent cannot be reused.
        """
        from agency.factory.default_agents import (
            default_agent_blueprint_id,
            default_agent_manifest,
            default_agent_prompt_refs,
        )

        owner = request.owner_id.strip() or self._domain_owner
        domain = _canonical_domain(request.domain)
        parent_id = request.parent_id
        if parent_id is not None:
            parent = self._kernel.get(parent_id)
            if parent is None:
                # Several revisions share one blueprint id after a version
                # replacement; prefer the live revision over a revoked one
                # (list order alone is not a safe tie-break).
                matches = [
                    candidate
                    for candidate in self._kernel.list_agents(include_revoked=True)
                    if candidate.metadata.get("blueprint_id") == parent_id
                ]
                parent = next(
                    (candidate for candidate in matches if not candidate.revoked),
                    matches[0] if matches else None,
                )
            if parent is None or parent.role is not Role.DOMAIN or parent.revoked:
                raise ValueError("parent must be an active DOMAIN agent.")
            if parent.owner_id != owner:
                raise ValueError("cross-owner parent attachment refused.")
            if parent.domain != domain:
                raise ValueError("parent domain differs from the requested domain.")
            return cast(Agent, parent)

        existing = next(
            (
                candidate
                for candidate in self._kernel.list_agents()
                if candidate.role is Role.DOMAIN
                and candidate.domain == domain
                and candidate.owner_id == owner
            ),
            None,
        )
        if existing is not None:
            return cast(Agent, existing)

        bid = default_agent_blueprint_id(domain)
        versions = self._factory.list_versions(bid)
        active = [bp for bp in versions if bp.status is BlueprintStatus.ACTIVE]
        if active:
            current = active[-1]
            prepared = [
                bp
                for bp in versions
                if bp.status is BlueprintStatus.APPROVED
                and tuple(int(part) for part in bp.version.split("."))
                > tuple(int(part) for part in current.version.split("."))
            ]
            if prepared:
                replacement = prepared[-1]
                self._factory.reversion(
                    bid,
                    replacement.version,
                    current.version,
                    evidence=f"Approved {domain} parent upgrade bound to {request.blueprint_id}",
                )
                current = replacement
            runtime_id = current.runtime_agent_id
            parent = self._kernel.get(runtime_id) if runtime_id else None
            if parent is None:
                parent = self._factory.recover_active(
                    bid,
                    current.version,
                    actor=self._approver,
                    evidence=f"Domain parent for requested agent {request.blueprint_id} rehydrated",
                )
            require_admissible(parent, existing=self._kernel.list_agents())
            return cast(Agent, parent)

        approved = [bp for bp in versions if bp.status is BlueprintStatus.APPROVED]
        target_bp: Any = None
        if approved:
            target_bp = approved[-1]
            self._factory.activate(bid, target_bp.version)
        else:
            # Provision the approved domain parent through the same governed
            # create -> approve -> activate lifecycle; no raw identity is written.
            ensure_builtin_prompts(self._prompt_registry)
            capabilities = [
                name for name in (domain, "respond") if self._factory.allows_capability(name)
            ]
            self._factory.create(
                bid,
                "1.0.0",
                f"{domain} Agent",
                domain=domain,
                capabilities=capabilities,
                prompt_refs=default_agent_prompt_refs(domain),
                role=Role.DOMAIN,
                owner_id=owner,
                identity_source=IdentitySource.FACTORY_BLUEPRINT,
                capability_manifest=default_agent_manifest(domain, "1.0.0", capabilities),
                creator=REQUESTED_AGENT_PARENT_CREATOR,
            )
            self._factory.approve(
                bid,
                "1.0.0",
                approver=self._approver,
                evidence=f"Approved domain parent for requested agent {request.blueprint_id}",
            )
            self._factory.activate(bid, "1.0.0")
            target_bp = self._factory.get(bid, "1.0.0")
        parent = self._kernel.get_required(str(target_bp.runtime_agent_id))
        require_admissible(parent, existing=self._kernel.list_agents())
        return cast(Agent, parent)

    def _discover_published_skills(
        self, purpose: str, *, limit: int = 8
    ) -> tuple[tuple[str, str], ...]:
        try:
            found = self._loop.relevant_skills(purpose, limit=limit)
        except Exception:  # noqa: BLE001 - discovery is best-effort
            return ()
        out: list[tuple[str, str]] = []
        for spec in found:
            if spec.status is not SkillStatus.PUBLISHED:
                continue
            key = (spec.skill_id, spec.version)
            if key not in out:
                out.append(key)
            if len(out) >= limit:
                break
        return tuple(out)

    def _resolve_profile(
        self,
        request: RequestedAgentRequest,
        suggestions: tuple[tuple[str, str], ...],
        *,
        role: Role,
        owner: str,
    ) -> ProfileResolution | None:
        """Resolve an exact approved profile; search results stay advisory."""
        from agency.capability.adapters import SkillCapabilityAdapter
        from agency.capability.resolver import CapabilityResolver

        if not request.profile_id and not request.profile_version:
            return None
        if self._profile_registry is None:
            raise ProfileResolutionError(
                "profile_registry_unavailable", "no approved profile authority configured"
            )
        version = request.profile_version or "1.0.0"
        lookup = self._attestation_store.lookup if self._attestation_store is not None else None
        resolver = CapabilityResolver(
            [SkillCapabilityAdapter(self._skill_registry, attestation_lookup=lookup)]
        )
        return self._profile_registry.resolve(
            request.profile_id,
            version,
            resolver=resolver,
            role=role,
            owner_id=owner,
            task_scope=(
                request.task_scope if isinstance(getattr(request, "task_scope", None), str) else ""
            ),
            suggestions=suggestions,
            record_ignored=True,
            skill_registry=self._skill_registry,
        )

    def _purpose_body(
        self,
        request: RequestedAgentRequest,
        attached: tuple[tuple[str, str], ...],
        suggestions: tuple[tuple[str, str], ...] = (),
    ) -> str:
        lines = [
            f"# {request.name}",
            "",
            "## Role",
            "You are an agent manufactured by The Agency's governed Agent Factory.",
            f"- Domain: {request.domain}",
            f"- Purpose: {request.purpose}",
        ]
        if attached:
            lines.append("")
            lines.append(
                "## Pinned Skills (scoped reference data). Only pins marked callable "
                "in the task assignment may be invoked via `agency_skill`."
            )
            for skill_id, version in attached:
                try:
                    description = self._skill_registry.get(skill_id, version).description
                except Exception:  # noqa: BLE001
                    description = ""
                lines.append(f"- {skill_id} v{version}: {description}")
        if suggestions:
            lines.append("")
            lines.append("## Suggested skills (advisory only; NOT pinned and NOT callable)")
            for skill_id, version in suggestions:
                lines.append(f"- {skill_id} v{version}: suggestion only")
        lines.extend(
            [
                "",
                "## Behavior",
                (
                    "- Operate only within the capabilities recorded on your identity; "
                    "never assume authority you were not issued."
                ),
                (
                    "- Stay inside the domain and scope of this blueprint; escalate or stop "
                    "when a request leaves it."
                ),
                (
                    "- State the evidence for every claim; never fabricate tool results, "
                    "outputs or findings."
                ),
                (
                    "- When you notice a missing or insufficient skill, or a prompt rule "
                    "that would improve the work, record it in the self-improvement report "
                    "and recommend a fix."
                ),
                "",
            ]
        )
        return "\n".join(lines)

    def request_agent(self, request: RequestedAgentRequest) -> RequestedAgentResult:
        """Create, approve, and activate a governed agent for ``request``."""
        self._validate_request(request)
        domain = _canonical_domain(request.domain)
        ensure_builtin_prompts(self._prompt_registry)
        tool_requirements = request.tool_requirements
        if tool_requirements is None and request.use_default_profile:
            # Lazy import: agency.tools must never be a module-level factory
            # dependency (gaps.md #1 import-cycle rule).
            from agency.tools.needs import default_requirements

            tool_requirements = default_requirements()

        versions = [bp.version for bp in self._factory.list_versions(request.blueprint_id)]
        version = _next_version(versions)
        # Purpose relevance is advisory only; it never authorizes a pin.
        suggestions = self._discover_published_skills(request.purpose, limit=8)
        owner = request.owner_id.strip() or self._domain_owner
        resolution = self._resolve_profile(request, suggestions, role=Role.SPECIALIZED, owner=owner)
        attached = resolution.attached_skills if resolution is not None else ()
        ignored = resolution.ignored_suggestions if resolution is not None else suggestions
        profile_json = resolution.to_dict() if resolution is not None else None

        pid = _purpose_prompt_id(request.blueprint_id)
        prompt_version = _next_version(
            [s.version for s in self._prompt_registry.list_versions(pid)]
        )
        body = self._purpose_body(request, attached, ignored)
        self._prompt_registry.register(
            PromptSpec(
                prompt_id=pid,
                version=prompt_version,
                name=f"Purpose: {request.name}"[:200],
                description=(request.purpose or request.name)[:2000],
                domain=domain,
                kind=PromptKind.BASE,
                body=body,
                provenance=f"requested-agent:{request.blueprint_id}",
                status=PromptStatus.DRAFT,
            )
        )
        self._prompt_registry.transition(
            pid, prompt_version, PromptStatus.TESTING, evidence="Purpose prompt written"
        )
        self._prompt_registry.transition(
            pid,
            prompt_version,
            PromptStatus.APPROVED,
            evidence="Validated for blueprint pinning",
        )
        self._prompt_registry.publish(
            pid,
            prompt_version,
            evidence="Published for blueprint approval",
            approver=self._approver,
        )

        # Resolve and validate the approved domain parent before any factory
        # write; unapproved domains and caller-chosen roles/grants fail above.
        parent = self._require_domain_parent(request)
        parent_bp_id = str(parent.metadata.get("blueprint_id") or parent.id)
        owner = request.owner_id.strip() or self._domain_owner

        prompt_refs = list(BASE_PROMPT_REFS) + [(pid, prompt_version)]
        from agency.capability.contract import CapabilityManifest, CapabilityRef, CapabilityType

        pins = tuple(
            [CapabilityRef(CapabilityType.SKILL, sid, ver) for sid, ver in attached]
            + [
                CapabilityRef(CapabilityType.PROMPT, ref_id, ref_ver)
                for ref_id, ref_ver in prompt_refs
            ]
        )
        manifest = CapabilityManifest(
            1,
            resolution.ref if resolution is not None else f"{request.blueprint_id}@{version}",
            Role.SPECIALIZED.value,
            domain,
            pins,
            pins,
            (),
            tuple(sorted({cap.strip().lower() for cap in request.capabilities})),
        )
        proposal = TypedAgentProposal(
            blueprint_id=request.blueprint_id,
            version=version,
            role=Role.SPECIALIZED,
            owner_id=owner,
            parent_id=parent_bp_id,
            identity_source=IdentitySource.FACTORY_BLUEPRINT,
            domain=domain,
            capabilities=tuple(request.capabilities),
            source_digest=f"factory:{request.blueprint_id}@{version}",
        )
        self._factory.create(
            request.blueprint_id,
            version,
            request.name,
            domain=domain,
            capabilities=list(request.capabilities),
            tool_requirements=list(tool_requirements or ()),
            skill_refs=list(attached),
            prompt_refs=prompt_refs,
            role=proposal.role,
            owner_id=proposal.owner_id,
            parent_id=proposal.parent_id,
            identity_source=proposal.identity_source,
            skill_profile=profile_json,
            capability_manifest=manifest,
            creator=request.creator,
        )
        approver = request.approver or self._approver
        if approver == request.creator:
            raise ValueError("approver must differ from creator")
        self._factory.approve(
            request.blueprint_id,
            version,
            approver=approver,
            evidence=f"Requested agent {request.name!r} approved",
        )
        current = next(
            (
                bp
                for bp in self._factory.list_versions(request.blueprint_id)
                if bp.status is BlueprintStatus.ACTIVE
            ),
            None,
        )
        if current is not None:
            agent = self._factory.reversion(
                request.blueprint_id,
                version,
                current.version,
                evidence=f"Requested agent {request.name!r} superseded {current.version}",
            )
        else:
            agent = self._factory.activate(request.blueprint_id, version)
        require_admissible(agent, existing=self._kernel.list_agents())
        note = (
            f"Activated agent {agent.id}; pinned skills: {attached or 'none'}; "
            f"purpose prompt {pid} v{prompt_version}; "
            f"typed proposal {proposal.role.value}/{proposal.identity_source.value} "
            f"under {proposal.parent_id}"
        )
        return RequestedAgentResult(
            blueprint_id=request.blueprint_id,
            version=version,
            agent_id=agent.id,
            attached_skills=attached,
            prompt_refs=tuple(prompt_refs),
            note=note,
            proposal=proposal,
            suggestions=suggestions,
            ignored_suggestions=ignored,
            profile_ref=resolution.ref if resolution is not None else "",
            profile_digest=resolution.profile_digest if resolution is not None else "",
        )

    def reusable_specialist(self, request: RequestedAgentRequest) -> tuple[Agent, Agent] | None:
        """Resolve a stable staffing slot. A stale or revoked slot is never reissued."""
        self._validate_request(request)
        versions = self._factory.list_versions(request.blueprint_id)
        if not versions:
            return None
        active = [bp for bp in versions if bp.status is BlueprintStatus.ACTIVE]
        if len(active) != 1:
            raise ValueError("staffing slot has no unique active revision")
        bp = active[0]
        if (
            bp.role is not Role.SPECIALIZED
            or bp.identity_source is not IdentitySource.FACTORY_BLUEPRINT
            or not bp.runtime_agent_id
            or bp.creator != request.creator
            or bp.owner_id != request.owner_id
            or bp.domain != request.domain
            or bp.name != request.name
            or set(bp.capabilities) != set(request.capabilities)
            or bp.task_binding is not None
        ):
            raise ValueError("staffing identity mismatch")
        resolution = self._resolve_profile(
            request, (), role=Role.SPECIALIZED, owner=request.owner_id
        )
        parent = self._require_domain_parent(request)
        if bp.parent_id != (parent.metadata.get("blueprint_id") or parent.id):
            raise ValueError("staffing parent changed")
        agent = self._kernel.get(bp.runtime_agent_id)
        if agent is None:
            agent = self._factory.recover_active(
                bp.blueprint_id,
                bp.version,
                actor=self._approver,
                evidence="Recover approved specialist for matching assignment",
            )
        else:
            self._factory.validate(bp.blueprint_id, bp.version)
        record = self._factory.runtime_registry.get_agent(agent.id)
        if not record or not record.available or record.agent is not agent:
            raise ValueError("specialist unavailable")
        require_admissible(agent, existing=self._kernel.list_agents())
        profile = agent.metadata.get("skill_profile") or {}
        if profile.get("profile_digest") != (
            resolution.profile_digest if resolution else None
        ) or bp.skill_refs != (resolution.attached_skills if resolution else ()):
            raise ValueError("approved profile changed")
        return parent, agent

    def request_specialist(self, request: RequestedAgentRequest) -> tuple[Agent, Agent]:
        """Return the admitted domain parent and its newly issued specialist."""
        issued = self.request_agent(request)
        agent = self._kernel.get_required(issued.agent_id)
        parent = self._require_domain_parent(request)
        if agent.parent_id != (parent.metadata.get("blueprint_id") or parent.id):
            raise ValueError("specialist parent changed during issuance")
        return parent, agent

    def is_factory_issued(self, agent_id: str) -> bool:
        agent = self._kernel.get(agent_id)
        return bool(agent is not None and agent.metadata.get("factory") == "agent-factory-v1")

    def can_improve_agent(self, agent_id: str) -> bool:
        """Bootstrap domain identities can lack immutable blueprint pins."""
        agent = self._kernel.get(agent_id)
        return bool(
            agent
            and not agent.revoked
            and agent.metadata.get("factory") == "agent-factory-v1"
            and all(
                isinstance(agent.metadata.get(k), str) and agent.metadata[k].strip()
                for k in ("blueprint_id", "blueprint_version")
            )
        )

    def _require_self_improve_approval(self, approver: str, agent_id: str) -> str:
        """Human gate before self-modification (gaps.md #2); fails closed.

        The requester — the agent being improved and this service's automated
        identity — can never authorize its own re-versioning. A distinct actor
        must be accepted by ``self_improve_authorizer`` for
        ``agent.self_improve``, mirroring ``AgentFactory.approve``.
        """
        if not isinstance(approver, str) or not approver.strip():
            raise ValueError("self-improvement approver must be a nonblank string.")
        approver = approver.strip()
        if approver == agent_id or approver == self._approver:
            raise ValueError(
                "self-improvement approver must differ from the requester (no self-approval)."
            )
        if self._self_improve_authorizer is None:
            raise PermissionError("no authorizer configured (fail closed).")
        try:
            allowed = self._self_improve_authorizer(approver, SELF_IMPROVE_PERMISSION)
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise PermissionError(f"approver {approver!r} denied for {SELF_IMPROVE_PERMISSION}.")
        return approver

    def improve_agent(
        self,
        agent_id: str,
        trace: TaskTrace,
        *,
        prompt_gaps: Sequence[str] | None = None,
        max_new_skills: int = MAX_NEW_SKILLS,
        approver: str = "",
    ) -> ImprovementReport:
        """Refine skills/prompt for a factory-issued agent, re-version its blueprint.

        Requested-specialist prompt refinement and blueprint re-versioning are
        human-gated (gaps.md #2). Default domain agents receive DRAFT successors
        only, so their active identity and blueprint remain unchanged.
        """
        agent = self._kernel.get_required(agent_id)
        if agent.metadata.get("factory") != "agent-factory-v1":
            raise ValueError(f"agent {agent_id!r} is not factory-issued")
        if not self.can_improve_agent(agent_id):
            raise ValueError("agent unavailable or missing blueprint pins")
        blueprint_id = str(agent.metadata["blueprint_id"])
        old_version = str(agent.metadata["blueprint_version"])
        bp = self._factory.get(blueprint_id, old_version)
        if bp.status is not BlueprintStatus.ACTIVE:
            raise ValueError(f"blueprint {(blueprint_id, old_version)!r} is not ACTIVE")
        is_default_agent = bp.role is Role.DOMAIN and blueprint_id == f"{bp.domain}-agent"

        gaps = _normalize_gaps(prompt_gaps) if prompt_gaps is not None else _derived_gaps(trace)
        if gaps and self._auto_promote and not is_default_agent:
            approver = self._require_self_improve_approval(approver, agent_id)

        targets = list(_failed_skill_steps(trace))
        if gaps:
            for sid, ver in _invoked_skills(trace):
                if (sid, ver) not in targets:
                    targets.append((sid, ver))
        evolved: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for sid, ver in targets:
            if (sid, ver) in seen:
                continue
            seen.add((sid, ver))
            spec = self._loop.evolve(sid, trace, source_version=ver)
            if spec is not None:
                evolved.append((spec.skill_id, spec.version))

        new_skills: list[tuple[str, str]] = []
        for gap in gaps[:max_new_skills]:
            if self._learned_skill_count >= MAX_LIFETIME_LEARNED_SKILLS:
                break
            spec = _new_gap_skill(self._skill_registry, agent_id, trace.title, gap)
            if spec is not None:
                self._learned_skill_count += 1
                key = (spec.skill_id, spec.version)
                if key not in new_skills:
                    new_skills.append(key)

        distilled: list[tuple[str, str]] = []
        if (
            trace.status.strip().lower() == "completed"
            and self._learned_skill_count < MAX_LIFETIME_LEARNED_SKILLS
            and not _learned_skill_duplicate(self._skill_registry, trace)
        ):
            spec = self._loop.distill(trace)
            if spec is not None:
                self._learned_skill_count += 1
                key = (spec.skill_id, spec.version)
                if key not in new_skills and key not in distilled:
                    distilled.append(key)

        prompt_refined = False
        prompt_version = ""
        new_bp_version = ""
        new_agent_id = agent_id
        if gaps and (is_default_agent or self._auto_promote):
            pid = (
                f"default-agent-{bp.domain}"
                if is_default_agent
                else _purpose_prompt_id(blueprint_id)
            )
            versions = [s.version for s in self._prompt_registry.list_versions(pid)]
            if is_default_agent and not versions:
                raise ValueError(f"default agent prompt {pid!r} not found")
            new_prompt_version = _next_version(versions)
            prev = self._prompt_registry.get(pid, versions[-1]) if versions else None
            gaps_text = "\n".join(f"- {gap}" for gap in gaps)
            refinement_label = "default agent" if is_default_agent else "requested agent"
            body = (
                f"{prev.body if prev is not None else ''}"
                f"\n\n## Refinements ({refinement_label} improvement)\n{gaps_text}\n"
            )
            self._prompt_registry.register(
                PromptSpec(
                    prompt_id=pid,
                    version=new_prompt_version,
                    name=(
                        prev.name
                        if is_default_agent and prev is not None
                        else f"Purpose: {bp.name}"
                    )[:200],
                    description=(prev.description if prev is not None else bp.name)[:2000],
                    domain=bp.domain,
                    kind=prev.kind if is_default_agent and prev is not None else PromptKind.BASE,
                    body=body,
                    provenance=(
                        f"default-agent:refined:{bp.domain}"
                        if is_default_agent
                        else f"requested-agent:refined:{blueprint_id}"
                    ),
                    status=PromptStatus.DRAFT,
                )
            )
            if not is_default_agent:
                self._prompt_registry.transition(
                    pid,
                    new_prompt_version,
                    PromptStatus.TESTING,
                    evidence="Refined by self-improvement loop",
                )
                self._prompt_registry.transition(
                    pid,
                    new_prompt_version,
                    PromptStatus.APPROVED,
                    evidence="Validated by self-improvement loop",
                )
                self._prompt_registry.publish(
                    pid,
                    new_prompt_version,
                    evidence="Published for blueprint re-activation",
                    approver=approver,
                )
            prompt_refined = True
            prompt_version = new_prompt_version

            new_bp_version = _next_version(
                [candidate.version for candidate in self._factory.list_versions(blueprint_id)]
            )
            new_refs = [ref for ref in bp.prompt_refs if ref[0] != pid] + [
                (pid, new_prompt_version)
            ]
            self._factory.create(
                blueprint_id,
                new_bp_version,
                bp.name,
                domain=bp.domain,
                capabilities=list(bp.capabilities),
                tool_requirements=list(bp.tool_requirements),
                skill_refs=list(bp.skill_refs),
                prompt_refs=new_refs,
                prompt_params=dict(bp.prompt_params),
                prompt_override=bp.prompt_override,
                role=bp.role,
                owner_id=bp.owner_id,
                parent_id=bp.parent_id,
                identity_source=bp.identity_source,
                task_binding=bp.task_binding,
                skill_profile=bp.skill_profile_json,
                capability_manifest=_successor_manifest(
                    bp,
                    prompt_id=pid,
                    prompt_version=new_prompt_version,
                    blueprint_version=new_bp_version,
                ),
                creator=bp.creator,
            )
            if not is_default_agent:
                self._factory.approve(
                    blueprint_id,
                    new_bp_version,
                    approver=approver,
                    evidence=f"Blueprint re-version for self-improvement: {gaps[0][:200]}",
                )
                # One SQLite transaction: a crash can never leave two ACTIVE
                # blueprints or strand the superseded identity (gaps.md #3).
                new_agent = self._factory.reversion(
                    blueprint_id,
                    new_bp_version,
                    old_version,
                    evidence=f"Superseded by {new_bp_version}",
                )
                new_agent_id = new_agent.id

        pending = tuple(evolved + distilled + new_skills)
        note = (
            f"Skills evolved={len(evolved)} distilled={len(distilled)} "
            f"new={len(new_skills)} prompt_refined={prompt_refined}"
        )
        return ImprovementReport(
            agent_id=new_agent_id,
            blueprint_id=blueprint_id,
            blueprint_version=new_bp_version or old_version,
            evolved_skills=tuple(evolved),
            distilled_skills=tuple(distilled),
            new_skills=tuple(new_skills),
            prompt_refined=prompt_refined,
            prompt_version=prompt_version,
            pending_promotions=pending,
            note=note,
        )

    def promote_skill(self, skill_id: str, version: str, *, evidence: str = "") -> None:
        spec = self._skill_registry.get(skill_id, version)
        if spec.status is SkillStatus.DRAFT:
            self._skill_registry.transition(
                skill_id,
                version,
                SkillStatus.TESTING,
                evidence=evidence or "Promoted by requested-agent service",
            )
        elif spec.status is not SkillStatus.TESTING:
            raise ValueError(f"cannot promote {(skill_id, version)!r} from {spec.status.value}")

    def _publish_with_attestation(
        self,
        registry: Any,
        adapter: Any,
        status_cls: Any,
        capability_type: CapabilityType,
        capability_id: str,
        version: str,
        *,
        approver: str,
        evidence: str,
    ) -> Any:
        """One governed publication path for skills and prompts (gaps.md #5)."""
        from agency.capability.attestation import AttestationError
        from agency.capability.contract import CapabilityRef

        kind = capability_type.value
        target = (capability_id, version)
        if registry.get(capability_id, version).status is status_cls.PUBLISHED:
            raise ValueError(f"{kind} is already published")
        if self._attestation_store is None:
            raise AttestationError(
                f"publication of {target!r} requires a configured attestation store (fail closed)."
            )
        digest = adapter(registry).get(capability_id, version).content_digest
        ref = CapabilityRef(capability_type, capability_id, version)
        if self._attestation_store.get(ref, digest) is None:
            raise AttestationError(f"publication of {target!r} requires attestation")
        current = registry.get(capability_id, version)
        if current.status is status_cls.DRAFT:
            registry.transition(
                capability_id,
                version,
                status_cls.TESTING,
                evidence=evidence or "Promoted to TESTING before publish",
            )
            current = registry.get(capability_id, version)
        if current.status is status_cls.TESTING:
            registry.transition(
                capability_id,
                version,
                status_cls.APPROVED,
                evidence=evidence or "Approved before publish",
            )
        return registry.publish(
            capability_id,
            version,
            evidence or "Published by requested-agent service",
            approver=approver,
        )

    def publish_skill(
        self, skill_id: str, version: str, *, approver: str, evidence: str = ""
    ) -> SkillSpec:
        from agency.capability.adapters import SkillCapabilityAdapter
        from agency.capability.contract import CapabilityType

        return cast(
            "SkillSpec",
            self._publish_with_attestation(
                self._skill_registry,
                SkillCapabilityAdapter,
                SkillStatus,
                CapabilityType.SKILL,
                skill_id,
                version,
                approver=approver,
                evidence=evidence,
            ),
        )

    def publish_prompt(
        self, prompt_id: str, version: str, *, approver: str, evidence: str = ""
    ) -> PromptSpec:
        from agency.capability.adapters import PromptCapabilityAdapter
        from agency.capability.contract import CapabilityType

        return cast(
            "PromptSpec",
            self._publish_with_attestation(
                self._prompt_registry,
                PromptCapabilityAdapter,
                PromptStatus,
                CapabilityType.PROMPT,
                prompt_id,
                version,
                approver=approver,
                evidence=evidence,
            ),
        )


__all__ = [
    "BASE_PROMPT_REFS",
    "MAX_BLUEPRINT_ID_LEN",
    "MAX_DOMAIN_CHARS",
    "MAX_GAPS",
    "MAX_GAP_CHARS",
    "MAX_LIFETIME_LEARNED_SKILLS",
    "MAX_NAME_CHARS",
    "MAX_NEW_SKILLS",
    "MAX_PURPOSE_CHARS",
    "REQUESTED_AGENT_OWNER",
    "SELF_IMPROVE_PERMISSION",
    "ImprovementReport",
    "RequestedAgentRequest",
    "RequestedAgentResult",
    "RequestedAgentService",
]
