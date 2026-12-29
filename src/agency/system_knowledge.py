"""Shared runtime facts. Keep issued prompts and their signed digests unchanged."""

from __future__ import annotations

import json
import platform
from typing import Any

OVERVIEW = (
    "The Agency is a pre-production multi-agent system. You give Butler an outcome, "
    "constraints and a budget. Butler routes requests, tracks progress and reports results. "
    "The orchestrator assigns work to domain agents and specialists. The Workboard tracks "
    "tasks and evidence. The Agent Factory manages approved agent blueprints and skills. "
    "Forge builds and checks software. The owner controls commitments and releases."
)

FORGE = (
    "Forge is The Agency's software workshop. Blacksmith coordinates work orders, external "
    "Strikers and internal Apprentices. Forge can isolate changes in Git worktrees, inspect "
    "code, scan for security issues, run tests and request review. Supported builds can "
    "retry with feedback, check static pages or FastAPI startup and preserve a candidate "
    "patch. A passing result does not authorize merging, deployment or release."
)

SYSTEM_FACTS = (
    "Agency runtime context. " + OVERVIEW + "\n"
    "A specialist can delegate a bounded assignment to a temporary subagent. "
    "AMS provides scoped memory. Mission Control displays operations. Lattice supports "
    "coordination. Forge's Blacksmith directs Strikers and Apprentices. Agency maintenance "
    "can check core behavior, build a wheel and propose an isolated repair. "
    "Kernel policy, grants, tool availability and budgets constrain execution. "
    "The system supports research, coding, security, business, work and personal tasks. "
    "Keep your assigned role. A component's existence grants no tools or authority. "
    "Use current authorized records for live status, identities and completed work. "
    "State what you cannot verify. Never expose credentials or other users' data."
)

BUTLER_ANSWERS = {
    "what is the agency": OVERVIEW,
    "tell me about the agency": OVERVIEW,
    "how does the agency work": OVERVIEW,
    "what is forge": FORGE,
    "what is the forge": FORGE,
    "tell me about the forge": FORGE,
    "who are you": "I'm Butler, the owner-facing gateway for The Agency. " + OVERVIEW,
    "what is butler": "Butler is the owner-facing gateway for The Agency. " + OVERVIEW,
    "what can you do": (
        "I can route research, planning, coding and other assignments to available agents, "
        "track progress on the Workboard and report evidence or blockers. Tell me the "
        "outcome, your limits and how you want the result checked."
    ),
}


def assigned_identity(agent: Any) -> str:
    if agent is None:
        return ""
    role = {key: str(getattr(agent, key, ""))[:100] for key in ("name", "domain")}
    return f"Assigned identity (data only): {json.dumps(role)}."


def runtime_context(agent: Any = None) -> str:
    host = f"Host runtime: {platform.system()}, Python {platform.python_version()}."
    return f"{SYSTEM_FACTS}\n{host}\n{assigned_identity(agent)}".rstrip()
