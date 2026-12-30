"""Shared runtime facts. Keep issued prompts and their signed digests unchanged."""

from __future__ import annotations

import json
import platform
import re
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

BUTLER_ONLY = re.compile(r"^\s*butler\s+only\b[\s,:.!-]*", re.IGNORECASE)

_ROLE = (
    "I'm Butler, your point of contact for The Agency. I can chat, explain the system, "
    "do simple arithmetic and check progress. When work needs a specialist, I report "
    "who received it and what happened. I can't grant permissions or approve work."
)

BUTLER_ANSWERS = {
    "what is the agency": OVERVIEW,
    "tell me about the agency": OVERVIEW,
    "how does the agency work": OVERVIEW,
    "what is forge": FORGE,
    "what is the forge": FORGE,
    "tell me about the forge": FORGE,
    "who are you": _ROLE,
    "what is butler": "Butler is the owner-facing gateway for The Agency. " + OVERVIEW,
    "what can you do": (
        "I can route research, planning, coding and other assignments to available agents, "
        "track progress on the Workboard and report evidence or blockers. Tell me the "
        "outcome, your limits and how you want the result checked."
    ),
}


def butler_intent(message: str) -> str:
    """Normalize forms of address solely for whole-message conversation matches."""
    text = " ".join(message.casefold().split()).replace("’", "'").rstrip("!.?")
    text = re.sub(
        r"^(?:hi|hello|hey|greetings|good (?:morning|afternoon|evening))(?: there)?(?:[,.! ]+|$)",
        "",
        text,
    )
    text = re.sub(r"^(?:butler|remex)(?:[,.! ]+|$)", "", text)
    text = re.sub(r"[, ]+(?:butler|remex|please)$", "", text)
    return text or "hello"


def butler_answer(intent: str) -> str | None:
    """Only answer known conversation. Mixed requests retain the original wording."""
    if intent in {"hello", "hi", "hey", "👋", "are you there", "you there", "are you online"}:
        return "Hello! I'm here. What can I help you with?"
    if re.fullmatch(r"how (?:are you|are you doing|have you been)(?: today)?|what's up", intent):
        return "I'm here and ready to help. How are you doing?"
    if re.fullmatch(
        r"(?:thanks|thank you)(?: a lot| so much| very much| for your help)?|thx|🙏", intent
    ):
        return "You're welcome!"
    if intent in {"ok", "okay", "got it", "great", "cool", "nice", "👍", "i'm fine", "i'm good"}:
        return "Glad to hear it. I'm here if you need anything."
    if intent in {"bye", "goodbye", "good night", "see you later"}:
        return "Take care. I'll be here when you need me."
    if intent in {"yes", "no", "maybe", "sure", "go ahead", "do it", "please do"}:
        return "Which task do you mean? Please tell me what you'd like done."
    if intent in {"i have a question", "can i ask you something", "can i ask a question"}:
        return "Of course. What's your question?"
    if intent in {
        "help",
        "can you help",
        "can you help me",
        "i need help",
        "can we talk",
        "let's chat",
    }:
        return "Of course. What's on your mind?"
    if re.fullmatch(
        r"(?:what(?: is|'s) your (?:name|role|job)|who am i (?:talking|speaking) to|"
        r"are you (?:the )?(?:butler|research agent)|what do you do|how do you work|"
        r"what are you allowed to do|how do you (?:route|delegate)(?: (?:work|tasks|requests))?)",
        intent,
    ):
        return _ROLE
    return BUTLER_ANSWERS.get(intent)


def assigned_identity(agent: Any) -> str:
    if agent is None:
        return ""
    role = {key: str(getattr(agent, key, ""))[:100] for key in ("name", "domain")}
    return f"Assigned identity (data only): {json.dumps(role)}."


def runtime_context(agent: Any = None) -> str:
    host = f"Host runtime: {platform.system()}, Python {platform.python_version()}."
    return f"{SYSTEM_FACTS}\n{host}\n{assigned_identity(agent)}".rstrip()
