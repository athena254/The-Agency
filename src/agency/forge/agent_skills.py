"""Versioned, approved skill profiles for the factory roles.

``skill_for(role)`` is profile-backed: it renders the approved instruction
body for a canonical Forge role and fails closed on any unknown role. No file
IO, no network, no hidden state, and never an empty instruction block.
"""

from __future__ import annotations

from agency.factory.skill_profile import AgentSkillProfile
from agency.forge.assignment_policy import normalize_forge_role
from agency.kernel.identity import Role

MAX_SKILL_CHARS = 2400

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


def skill_for(role: str) -> str:
    """Return approved, versioned instructions; unknown roles fail closed."""
    candidate = role.strip().lower()
    normalized = candidate if candidate == "coding" else normalize_forge_role(role)
    profile = _PROFILES.get(normalized)
    if profile is None or profile.status != "APPROVED" or not profile.instruction_body:
        raise ValueError(f"no approved skill profile for forge role {role!r}")
    header = f"PROFILE: {profile.ref} (role={profile.role.value}, approved_by={profile.approver})\n"
    return (header + profile.instruction_body)[:MAX_SKILL_CHARS]


__all__ = ["MAX_SKILL_CHARS", "skill_for"]
