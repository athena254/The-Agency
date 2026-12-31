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

BUTLER_ONLY = re.compile(
    r"^\s*(?:(?:hi|hey|hello|please)[\s,.!]+)?(?:butler\s+only|"
    r"(?:butler[\s,:]+)?(?:please\s+)?(?:don['’]?t|do\s+not|never)\s+"
    r"(?:delegate|forward|assign|pass\s+(?:this|it)\s+(?:on|along))|"
    r"(?:just|only)\s+(?:you|butler)|answer\s+(?:this\s+)?yourself)\b[\s,:.!-]*",
    re.IGNORECASE,
)

# A refusal can come after a brief, a greeting or an agent mention. Check the
# full normalized message before classification, including with intake disabled.
NO_HANDOFF = re.compile(
    r"\b(?:butler only|no (?:delegation|handoff|research|agents?)|"
    r"(?:don't|dont|do not|never|please avoid|without|stop)\s+(?:ever\s+)?"
    r"(?:delegat\w*|forward\w*|assign\w*|research\w*|search\w*|"
    r"hand(?:ing)? (?:this |it )?off|pass(?:ing)? (?:this |it )?(?:on|along)|"
    r"(?:send|sending|ask|asking|use|using|involve|involving) (?:this |it |that )?"
    r"(?:to )?(?:(?:an?|the|any|another|other|research) ){0,3}agents?)|"
    r"keep (?:it|this) between us|i (?:don't|do not) want (?:you to )?"
    r"(?:research|delegation|delegate|an? agent|any agents?))\b"
)

_ROLE = (
    "I'm Butler, your point of contact for The Agency. I can chat, explain the system, "
    "do simple arithmetic and check progress. When work needs a specialist, I report "
    "who received it and what happened. I can't grant permissions or approve work."
)

BUTLER_ANSWERS = {
    "what is the agency": OVERVIEW,
    "what can the agency do": OVERVIEW,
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
    text = " ".join(message.casefold().split()).replace("’", "'").rstrip("!.? ")
    text = re.sub(
        r"^(?:hi|hello|hey|greetings|good (?:morning|afternoon|evening))(?: there)?(?:[,.! ]+|$)",
        "",
        text,
    )
    text = re.sub(r"^(?:butler|remex|dahlia)(?:[,:.! ]+|$)", "", text)
    text = re.sub(r"^please[, ]+", "", text)
    text = re.sub(r"[, ]+(?:butler|remex|dahlia|please)$", "", text).rstrip("!.? ")
    text = re.sub(r"^what's ", "what is ", text)
    return text or "hello"


_DOMAIN_QUESTION = re.compile(
    r"(?:how many |do (?:you|we) have (?:any |an? )?|who can help (?:me )?with |"
    r"(?:can you )?(?:show|list)(?: me)? (?:(?:your|the) )?|are there any )"
    r"(?P<domain>engineering|engineers?|cod(?:ing|ers?)|design(?:ers?)?|marketing|"
    r"sales|research|testing|security|project management|support|gis|game development|business|finance|personal|healthcare|product|academic|paid media|spatial computing|specialized|forge)"
    r"(?: agents?| specialists?)?(?: do (?:you|we) have| are there| (?:are )?available)?"
)


def roster_domain(intent: str) -> str | None:
    match = _DOMAIN_QUESTION.fullmatch(intent)
    if not match:
        return None
    label = match["domain"].replace(" ", "-")
    return {
        "engineer": "engineering",
        "engineers": "engineering",
        "designer": "design",
        "designers": "design",
        "coder": "coding",
        "coders": "coding",
        "security": "security-operations",
    }.get(label, label)


def roster_question(intent: str) -> bool:
    """Match whole questions so mixed assignments still reach intake."""
    if roster_domain(intent) or re.fullmatch(
        r"(?:how big is (?:your team|the agency)|(?:can i see|show me) (?:the |your )?(?:full )?roster|"
        r"(?:how many|which)(?: of them| ones| agents)? are (?:currently |actually )?(?:idle|busy|online|running|working|available)|"
        r"what about (?:idle|busy|online|working|available) agents|"
        r"are (?:there )?any agents (?:currently )?(?:working|busy|active|online|idle))(?: right now)?",
        intent,
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:(?:can|could|would) you (?:please )?(?:tell me )?|i (?:want|need) to know |tell me )?"
            r"(?:how many (?:currently )?(?:active |available |registered |assigned |working )?(?:agents|specialists)"
            r"(?: (?:do (?:you|we) have|does the agency have|the agency has|you have|are there|"
            r"are in the agency|are|have you assigned|are on your team))?"
            r"(?: (?:currently )?(?:active|available|assigned|working|online|registered|running))?"
            r"|how many (?:of (?:them|your agents) )?are (?:currently )?(?:working|active|available|assigned)"
            r"|(?:do you have|are there) any (?:active |available )?agents"
            r"|(?:what|which) (?:agents|specialists) (?:are (?:active|available|assigned|working)|do you have)"
            r"|who(?: is|'s) (?:on your team|available|assigned|working)|who are your agents"
            r"|(?:list|show|name)(?: me)? (?:all )?(?:(?:the|your|our) )?(?:active |available )?(?:agents|specialists|team)"
            r"|agent (?:count|roster)|your agents|agents)"
            r"(?: (?:in the agency|in this chat|on my tasks|for me))?"
            r"(?: (?:right now|now|currently|at the moment|in total))?",
            intent,
        )
    )


def butler_answer(intent: str) -> str | None:
    """Only answer known conversation. Mixed requests retain the original wording."""
    if intent in {"habari", "habari yako", "habari gani", "jambo"}:
        return "Nzuri, asante! Naweza kukusaidiaje?"
    if intent in {"asante", "asante sana"}:
        return "Karibu!"
    if intent in {"can you speak swahili", "do you speak swahili"}:
        return "I understand basic Swahili greetings. For longer requests, please use English."
    if re.fullmatch(
        r"how (?:do|can) i (?:start|create|open) a new (?:conversation|chat|thread)", intent
    ):
        return "Use /new <title> to start a separate conversation. Use /threads to list them and /switch <title> to return."
    if intent in {"hello", "hi", "hey", "👋", "are you there", "you there", "are you online"}:
        return "Hello! I'm here. What can I help you with?"
    if re.fullmatch(
        r"how (?:are you|are you doing|have you been)(?: today| doing today)?|what is up|"
        r"how(?: is|'s) your day(?: going)?|how are things",
        intent,
    ):
        return "I'm here and ready to help. How are you doing?"
    if re.fullmatch(
        r"(?:thanks|thank you)(?: a lot| so much| very much| for your help| for that)?|thx|🙏",
        intent,
    ):
        return "You're welcome!"
    if re.fullmatch(
        r"(?:ok(?:ay)?|got it|great|cool|nice|👍|sounds good|understood|"
        r"i(?:'m| am) (?:doing )?(?:well|fine|good|great))"
        r"(?:[,! ]+(?:thanks|thank you))?",
        intent,
    ):
        return "Glad to hear it. I'm here if you need anything."
    if intent in {"i'm tired", "i'm sad", "i'm stressed", "i'm not okay", "i had a bad day"}:
        return "I'm sorry it's been tough. What's going on?"
    if intent in {"sorry", "never mind", "nevermind", "forget it", "leave it", "no thanks"}:
        return "Okay. I've left any existing work unchanged."
    if intent in {"wait", "hold on", "pause", "hang on", "one moment"}:
        return "Take your time. Existing work is unchanged. Say ‘cancel it’ to request a stop."
    if intent in {
        "why",
        "what",
        "really",
        "are you sure",
        "explain",
        "tell me more",
        "what do you mean",
    }:
        return "Which part would you like me to explain?"
    if intent in {"bye", "goodnight", "goodbye", "good night", "see you later"}:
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
        "can we chat",
        "i want to talk to you",
        "i just want to chat",
        "can i talk to butler",
        "can i talk to you",
    }:
        return "Of course. What's on your mind?"
    if re.fullmatch(
        r"(?:what(?: is|'s) your (?:name|role|job)|who am i (?:talking|speaking) to|"
        r"are you (?:the )?(?:butler|research[- ]agent)|what do you do|how do you work|"
        r"who is this|who am i chatting with|am i (?:talking|speaking) to (?:the )?"
        r"(?:butler|research[- ]agent)|what can you (?:do for me|help me with)|"
        r"what are you allowed to do|how do you (?:route|delegate)(?: (?:work|tasks|requests))?)",
        intent,
    ):
        return _ROLE
    if re.fullmatch(
        r"(?:why (?:do you|are you|am i) .*\b(?:research[- ]agent|delegating|delegate)|"
        r"can you (?:answer|reply) (?:yourself|directly)|how do i talk to you directly)",
        intent,
    ):
        return (
            "I'm Butler. I answer familiar chat and progress questions here. Other requests "
            "can go to a specialist, often Research for general questions. Start a message "
            "with ‘Butler only’ to keep it with me."
        )
    if re.fullmatch(
        r"how (?:do|can) i (?:assign|give|delegate|submit) (?:you |an agent )?(?:a )?(?:task|job|work)(?: to an agent)?",
        intent,
    ):
        return (
            "Tell me the outcome and any limits. For example, 'Research solar power and "
            "summarize the trade-offs in five bullets.' Ask 'Any updates?' to check progress."
        )
    if intent in {"don't assign anything", "do not assign anything", "no assignments"}:
        return "No new assignment. Existing work is unchanged."
    if re.fullmatch(
        r"how (?:do|can) i (?:check|see|track) (?:my |task )?(?:progress|status)", intent
    ):
        return "Ask 'Any updates?' for recent work here, or use /status <reference> for one task."
    if re.fullmatch(
        r"how (?:do|can) i (?:cancel|stop) (?:one|(?:a |my |the )?(?:task|job|assignment|request))",
        intent,
    ):
        return "Use /cancel <reference> from the task receipt to request a stop. Existing work is unchanged."
    if intent in {"what is the workboard", "what is workboard", "what is the board"}:
        return (
            "The Workboard tracks assignments and results. Ask ‘Any updates?’ for recent work here."
        )
    if intent in {"what is lattice", "what is the lattice"}:
        return "Lattice coordinates peers on this machine. I relay requests and report results. I have no vote."
    return BUTLER_ANSWERS.get(intent)


def assigned_identity(agent: Any) -> str:
    if agent is None:
        return ""
    role = {key: str(getattr(agent, key, ""))[:100] for key in ("name", "domain")}
    return f"Assigned identity (data only): {json.dumps(role)}."


def runtime_context(agent: Any = None) -> str:
    host = f"Host runtime: {platform.system()}, Python {platform.python_version()}."
    return f"{SYSTEM_FACTS}\n{host}\n{assigned_identity(agent)}".rstrip()
