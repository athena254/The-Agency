"""System policy for staffing an authenticated job, independent of the chat transport."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import TYPE_CHECKING

from agency.agents.bootstrap import authorize_agent_request

if TYPE_CHECKING:
    from agency.butler.config import ReferenceProfile
from agency.factory.requested_agent import RequestedAgentRequest
from agency.factory.skill_profile import AgentSkillProfile, ProfileRegistry, SkillPin
from agency.kernel.identity import Role
from agency.kernel.identity_admission import APPROVED_DOMAIN_ROSTER, RETIRED_DEFAULT_DOMAINS
from agency.skills.executor import DOCUMENTATION_ONLY_IMPLEMENTATION
from agency.skills.registry import SkillRegistry, SkillStatus

_REQUEST = re.compile(
    r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?(?:create|request|spawn|issue|hire|build)\s+(?:me\s+)?"
    r"(?:(?:a|an)\s+)?(?:new\s+)?(?:(?P<label>[\w -]{1,64}?)\s+)?"
    r"(?:specialist|agent)(?:\s+from\s+(?:the\s+)?agent factory)?"
    r"(?:\s+using\s+(?:the\s+)?profile\s+(?P<profile>[\w.-]+)(?:@(?P<version>\d+\.\d+\.\d+))?)?"
    r"(?:\s+(?:to|for|who can|that can)\s+|\s*[:,-]\s*)(?P<job>.+)$",
    re.IGNORECASE | re.DOTALL,
)


def is_staffing_request(message: str) -> bool:
    return _REQUEST.fullmatch(message.strip()) is not None


@dataclass(frozen=True)
class StaffingPolicy:
    actors: frozenset[str]
    domains: tuple[str, ...]
    profiles: dict[str, ReferenceProfile]

    def resolve(self, message: str, actor: str) -> tuple[str, RequestedAgentRequest]:
        """Authorize before profile lookup, inventory access or any issuance."""
        match = _REQUEST.fullmatch(message.strip())
        if not match or not match["job"].strip():
            raise ValueError("missing job")
        label = " ".join((match["label"] or "research").casefold().split())
        words = set(label.split())
        domains = words.intersection(APPROVED_DOMAIN_ROSTER)
        if len(domains) > 1 or words.intersection(RETIRED_DEFAULT_DOMAINS):
            raise PermissionError("ambiguous or retired domain")
        domain = next(iter(domains), "research")
        job = match["job"].strip()
        request = RequestedAgentRequest(
            blueprint_id="",
            name=f"{label} specialist",
            purpose=job,
            creator=actor,
            domain=domain,
            capabilities=("respond",),
            profile_id=match["profile"] or "",
            profile_version=match["version"] or "",
        )
        authorize_agent_request(
            request,
            authorizer=lambda caller, permission: (
                permission == "agent.request" and caller in self.actors
            ),
            allowed_domains=self.domains,
        )
        request = select_profile(request, self.profiles)
        # The worker's prompt must never retain an earlier job or its answer.
        profile = request.profile_id
        version = request.profile_version or ("1.0.0" if profile else "")
        key = f"{request.owner_id}\0{actor}\0{domain}\0{label}\0{profile}\0{version}"
        purpose = f"Handle {label} assignments within the current task scope."
        if profile:
            purpose += f" Use the assigned {profile} profile."
        return job, replace(
            request,
            blueprint_id="staff-" + sha256(key.encode()).hexdigest()[:32],
            purpose=purpose,
            profile_version=version,
        )


def select_profile(
    request: RequestedAgentRequest, profiles: dict[str, ReferenceProfile]
) -> RequestedAgentRequest:
    """Prefer an exact operator phrase. Never resolve ties by insertion order."""
    if request.profile_id:
        if (
            request.profile_id in profiles
            and request.domain not in profiles[request.profile_id].domains
        ):
            raise ValueError("profile outside domain")
        return request
    text = " " + " ".join(re.findall(r"\w+", request.purpose.casefold())) + " "
    matches: dict[str, int] = {}
    for name, profile in profiles.items():
        if request.domain not in profile.domains:
            continue
        for phrase in profile.phrases:
            terms = re.findall(r"\w+", phrase.casefold())
            if terms and " " + " ".join(terms) + " " in text:
                matches[name] = max(len(terms), matches.get(name, 0))
    if not matches:
        return request
    best = [name for name, score in matches.items() if score == max(matches.values())]
    if len(best) != 1:
        raise ValueError("ambiguous profile")
    return replace(request, profile_id=best[0], profile_version="1.0.0")


def reference_registry(
    profiles: dict[str, ReferenceProfile],
    skills: SkillRegistry,
    governor: str,
    authorize: Callable[[str, str], bool],
) -> ProfileRegistry:
    """Provision only explicitly configured permissionless reference material.

    The factory checks the digest and publication attestation again on issuance.
    Missing pins remain unavailable without preventing unrelated chat at startup.
    """
    registry = ProfileRegistry(authorizer=authorize)
    for name, policy in profiles.items():
        try:
            spec = skills.get(policy.skill_id, policy.version)
        except KeyError:
            continue
        if (
            spec.status is not SkillStatus.PUBLISHED
            or spec.permissions
            or spec.implementation != DOCUMENTATION_ONLY_IMPLEMENTATION
        ):
            continue
        pin = SkillPin(
            skill_id=policy.skill_id,
            version=policy.version,
            digest=policy.digest,
            form="instructions",
        )
        registry.register(
            AgentSkillProfile(
                profile_id=name,
                version="1.0.0",
                role=Role.SPECIALIZED,
                owner_id="owner-default",
                creator="butler-reference-config",
                pins=(pin,),
            )
        )
        registry.approve(
            name,
            "1.0.0",
            approver=governor,
            evidence=f"BUTLER_FACTORY_PROFILES {name} {policy.digest}",
        )
    return registry
