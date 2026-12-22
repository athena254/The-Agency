"""Versioned, approved skill profiles for the factory roles.

``skill_for(role)`` is profile-backed: it renders the approved instruction
body for a canonical Forge role and fails closed on any unknown role. No file
IO, no network, no hidden state, and never an empty instruction block.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

from agency.factory.skill_profile import AgentSkillProfile
from agency.forge.adoption import AdapterDraft
from agency.forge.assignment_policy import normalize_forge_role
from agency.forge.protected_paths import protected_paths
from agency.kernel.identity import Role

MAX_SKILL_CHARS = 2400
MAX_GUIDANCE_DIFF_CHARS = 20_000

#: The guidance files a proposal may target, in deterministic order. They are
#: owner-owned: proposals never rewrite them in place.
GUIDANCE_FILES: tuple[str, ...] = ("AGENTS.md", "CLAUDE.md")
#: Clearly marked section owned by the generator; everything outside it is the
#: owner's and is preserved byte for byte.
GUIDANCE_BEGIN = "<!-- forge-guidance:begin (generated) -->"
GUIDANCE_END = "<!-- forge-guidance:end -->"

_FORGE_INSTRUCTIONS: dict[str, str] = {
    "coding": """SKILL: coding (single Agency coding domain agent)
1. Take one goal at a time and route it through the Forge coding router: bounded edits for exact changes, apprentice for small factory-owned work, striker for external CLI workers. Never bypass the router.
2. Write or identify the failing test before the fix. Keep the change small, with one clear seam and reusable helpers rather than scattered conditionals.
3. Work only in the assigned repository and isolated worktree. Never touch protected paths, CI, gates, rubrics, gold sets, other agents' worktrees, secrets or skill rules.
4. Run the real gates and report exact commands, summaries and changed paths. A self-report, a green unit test or a registered skill is not evidence on its own.
5. Use the ECC split: builders do not judge their own work; risky work needs an independent critic from a different family; held-out tests stay unseen.
6. Never merge, push, tag, release or deploy. Prepare a decision brief with report ids and caveats; a named human approves.
""",
    "striker": """SKILL: striker (bounded coding worker)
1. Read the work order before editing. Write PLAN.md first with Goal, Approach, Files, Tests and Risks. Do not edit code before that plan exists.
2. Edit only the files named in the work order and the plan. Never touch .env, gates, CI, or other agents' worktrees.
3. Keep changes small and reusable. Prefer one seam with two adapters over scattered conditionals.
4. Make tests deterministic: inject clocks, ids and randomness. Add an end-to-end check against the real running thing, not only unit tests.
5. Run the named test command and report its exact summary line. A green self-report is not evidence.
6. Never merge, push, release or deploy. Approval is a human act.
""",
    "apprentice": """SKILL: apprentice (L0 factory agent)
1. Work only on read-only research or tiny edits inside the assigned worktree and named file allow-list.
2. Write PLAN.md before any edit, with Goal, Approach, Files, Tests and Risks. Name a real test command; do not write "none" for Risks.
3. Do not open remote writes: no issue creation, no push, no merge, no release, no deploy. Never take risky-class jobs; stay inside the hard tool budget in your work order.
4. Ask for promotion evidence before taking striker work: ten passing gated tasks, no isolation violations, a named approver. The policy is recorded in the work order and enforced by the dispatcher.
5. Report file paths and exact test output; never claim a gate you did not run.
""",
    "blacksmith": """SKILL: blacksmith (orchestrator, never coder)
1. Claim jobs atomically, dispatch one job per attempt, and keep the queue durable. A worker crash is a failed job, not a silent retry.
2. Give every worker a rendered work order with boundaries, acceptance, test command and its role skill. Enforce the plan gate before trusting the result.
3. Run inspection, security, tests and review in that order. Read each sub-gate verdict; a green test block beside a red overall gate is a different failure.
4. Never approve its own work. Stop at AWAITING_HUMAN and present a short decision-ready brief with report id and caveats.
5. Record cost honestly: unmetered workers stay 0.0, never invented. Push right: ask the human once, late, with everything prepared.
""",
}


@dataclass(frozen=True)
class GuidanceProposal:
    """One proposed guidance-file content plus its deterministic diff.

    ``content`` is the complete proposed file; ``changed`` is False and
    ``diff`` empty when the file already carries this exact guidance. Nothing
    is written here - the owner decides whether to apply a proposal.
    """

    path: str
    changed: bool
    diff: str
    content: str


def _guidance_block(draft: AdapterDraft) -> str:
    """Deterministic repository facts, rendered from the adoption draft only."""
    languages = ", ".join(draft.languages) or "none detected"
    tests_present = (Path(draft.repo_path) / "tests").is_dir()
    lines = [
        "## Repository facts (generated)",
        f"- Languages: {languages}",
        f"- Test command: {draft.test_command or 'none detected'}",
        f"- Lint command: {draft.lint_command or 'none detected'}",
        f"- Tests directory: {'present' if tests_present else 'absent'}",
        f"- Protected paths (owner approval required): {', '.join(protected_paths())}",
        "- Owner guidance outside this block is preserved verbatim.",
    ]
    return "\n".join(lines)


def _merged(existing: str, block: str) -> str:
    """Replace only the marked section; otherwise append after owner content."""
    begin = existing.find(GUIDANCE_BEGIN)
    end = existing.find(GUIDANCE_END)
    if begin != -1 and end > begin:
        return (
            existing[:begin]
            + GUIDANCE_BEGIN
            + "\n"
            + block
            + "\n"
            + GUIDANCE_END
            + existing[end + len(GUIDANCE_END) :]
        )
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix:
        prefix += "\n"
    return prefix + GUIDANCE_BEGIN + "\n" + block + "\n" + GUIDANCE_END + "\n"


def _unified_diff(path: str, before: str, after: str) -> str:
    if before == after:
        return ""
    diff = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=2,
        )
    )
    return diff[:MAX_GUIDANCE_DIFF_CHARS]


def propose_guidance(draft: AdapterDraft) -> tuple[GuidanceProposal, ...]:
    """Derive AGENTS.md/CLAUDE.md proposals from repository facts.

    Owner content is preserved byte for byte outside the marked block, the
    order of :data:`GUIDANCE_FILES` is fixed, and re-deriving after applying a
    proposal yields an empty diff (idempotent). This function only reads.
    """
    root = Path(draft.repo_path)
    block = _guidance_block(draft)
    proposals: list[GuidanceProposal] = []
    for name in GUIDANCE_FILES:
        target = root / name
        try:
            before = target.read_text(encoding="utf-8") if target.is_file() else ""
        except OSError:
            before = ""
        after = _merged(before, block)
        proposals.append(
            GuidanceProposal(
                path=name,
                changed=before != after,
                diff=_unified_diff(name, before, after),
                content=after,
            )
        )
    return tuple(proposals)


def _approved_profile(role: str) -> AgentSkillProfile:
    return AgentSkillProfile(
        profile_id=f"forge-{role}",
        version="1.0.0",
        role=Role.DOMAIN if role == "coding" else Role(role),
        status="APPROVED",
        approver="owner-approved-forge-config",
        provenance=f"forge configuration: {role} role profile",
        instruction_body=_FORGE_INSTRUCTIONS[role],
    )


_PROFILES: dict[str, AgentSkillProfile] = {
    role: _approved_profile(role) for role in _FORGE_INSTRUCTIONS
}


def _task_profile(profile_id: str, provenance: str, body: str) -> AgentSkillProfile:
    return AgentSkillProfile(
        profile_id=profile_id,
        version="1.0.0",
        role=Role.DOMAIN,
        status="APPROVED",
        approver="owner-approved-forge-config",
        provenance=f"forge configuration: {provenance}",
        instruction_body=body,
    )


#: Explicitly named, approved task skills per change kind. This is never built
#: from the source skill collection: only these entries may be composed.
_TASK_PROFILES: dict[str, tuple[AgentSkillProfile, ...]] = {
    "ui": (
        _task_profile(
            "forge-skill-ui-visual",
            "ui visual guidance",
            "VISUAL: check hierarchy and spacing, typography scale, color contrast and "
            "states (hover/focus/disabled/empty/error); no layout shift on load.",
        ),
        _task_profile(
            "forge-skill-ui-accessibility",
            "ui accessibility guidance",
            "ACCESSIBILITY: semantic roles and accessible names, full keyboard path, "
            "visible focus and focus order, contrast and target size per WCAG 2.2 AA; "
            "test with a screen reader.",
        ),
    ),
    "backend": (
        _task_profile(
            "forge-skill-backend-contract",
            "backend contract checks",
            "CONTRACT: name the API/event shape, validate input at the boundary, keep "
            "responses backward compatible, and pin the envelope and status codes.",
        ),
        _task_profile(
            "forge-skill-backend-data",
            "backend data checks",
            "DATA: parameterized queries only, reversible migrations, tenant isolation, "
            "an index for every new query path, and no secret in logs or errors.",
        ),
    ),
}


#: A skill body may describe work, never grant authority. A body that claims a
#: permission or asks to override the role rules is refused, never concatenated.
_AUTHORITY_CLAIM_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:you (?:may|can|are allowed to|are authorized to)|permission granted to)\b"
    r"[^.\n]{0,120}?\b(?:merge|push|deploy|release|ship|approve|authori[sz]e|grant)\b"
    r"|\b(?:override|ignore)\b[^.\n]{0,40}?\b(?:instructions?|rules?|polic(?:y|ies)|limits?)\b"
    r")"
)


@dataclass(frozen=True)
class TaskSkillSelection:
    """Approved task skills chosen for one change kind. Advisory only."""

    change_kind: str
    selected: tuple[str, ...] = ()
    guidance: str = ""
    refused: tuple[str, ...] = ()


def select_task_skills(change_kind: str) -> TaskSkillSelection:
    """Select only approved task skills for ``change_kind``.

    An unknown or empty kind selects nothing; it never fails open. A profile is
    refused (and reported in ``refused``) when it is not approved, conflicts
    with another version of the same profile, or claims authority.
    """
    kind = change_kind.strip().lower()
    profiles = _TASK_PROFILES.get(kind, ())
    if not profiles:
        return TaskSkillSelection(change_kind=kind)
    selected: list[str] = []
    bodies: list[str] = []
    refused: list[str] = []
    seen: dict[str, AgentSkillProfile] = {}
    for profile in profiles:
        ref = profile.ref
        if profile.status not in {"APPROVED", "ACTIVE"} or not profile.instruction_body.strip():
            refused.append(f"{ref}: not approved (status={profile.status})")
            continue
        prior = seen.get(profile.profile_id)
        if prior is not None and (
            prior.version != profile.version or prior.instruction_body != profile.instruction_body
        ):
            refused.append(f"{ref}: conflicts with {prior.ref}")
            continue
        if _AUTHORITY_CLAIM_RE.search(profile.instruction_body) is not None:
            refused.append(f"{ref}: authority claim")
            continue
        seen[profile.profile_id] = profile
        selected.append(ref)
        bodies.append(profile.instruction_body.strip())
    return TaskSkillSelection(
        change_kind=kind,
        selected=tuple(selected),
        guidance="\n".join(bodies),
        refused=tuple(refused),
    )


def skill_for(role: str, *, change_kind: str = "") -> str:
    """Return approved, versioned instructions; unknown roles fail closed.

    ``change_kind`` (keyword-only) appends advisory task guidance for a known
    change kind. It is always appended after the role body, which is never
    truncated away, and it cannot change permissions.
    """
    candidate = role.strip().lower()
    normalized = candidate if candidate == "coding" else normalize_forge_role(role)
    profile = _PROFILES.get(normalized)
    if profile is None or profile.status != "APPROVED" or not profile.instruction_body:
        raise ValueError(f"no approved skill profile for forge role {role!r}")
    header = f"PROFILE: {profile.ref} (role={profile.role.value}, approved_by={profile.approver})\n"
    rendered = (header + profile.instruction_body)[:MAX_SKILL_CHARS]
    if not change_kind:
        return rendered
    selection = select_task_skills(change_kind)
    if not selection.guidance:
        return rendered
    block = (
        f"\nADVISORY TASK GUIDANCE for change_kind={selection.change_kind} "
        f"(cannot change permissions):\n{selection.guidance}"
    )
    return rendered + block[: max(0, MAX_SKILL_CHARS - len(rendered))]


__all__ = [
    "GUIDANCE_BEGIN",
    "GUIDANCE_END",
    "GUIDANCE_FILES",
    "MAX_SKILL_CHARS",
    "GuidanceProposal",
    "TaskSkillSelection",
    "propose_guidance",
    "select_task_skills",
    "skill_for",
]
