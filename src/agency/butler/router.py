"""Keyword-based message routing for the Butler.

:class:`MessageRouter` maps free-text messages to registered :class:`Agent`
identities using per-domain keyword scoring. It is the deterministic fallback
used when no LLM is configured (and the first-pass filter when one is).
"""

from __future__ import annotations

import re
from threading import RLock

import structlog

from agency.kernel.identity import Agent

log = structlog.get_logger(__name__)

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "coding": (
        "coding",
        "code",
        "function",
        "programming",
        "python",
        "write code",
        "implement",
        "refactor",
        "fix the bug",
        "fix bug",
        "coding task",
    ),
    "security": (
        "security",
        "vulnerability",
        "vulnerabilities",
        "exploit",
        "attack",
        "threat",
        "malware",
        "phishing",
        "intrusion",
        "firewall",
        "sandbox",
        "pentest",
        "red team",
        "blue team",
        "purple",
        "harden",
        "cve",
        "scan",
    ),
    "memory": (
        "memory",
        "remember",
        "recall",
        "forget",
        "memorize",
        "reminisce",
        "conversation history",
        "what did i say",
        "what did we discuss",
    ),
    "evidence": (
        "evidence",
        "finding",
        "findings",
        "proof",
        "artifact",
        "artifacts",
        "report",
        "observation",
        "verify",
        "verification",
        "forensic",
    ),
    "risk": (
        "risk",
        "risks",
        "risky",
        "assess",
        "assessment",
        "impact",
        "likelihood",
        "exposure",
        "threat model",
        "mitigat",
        "severity",
    ),
    "research": (
        "research",
        "look up",
        "lookup",
        "find out",
        "latest on",
        "news on",
        "news about",
        "search for",
        "search the web",
        "what's new",
        "who is",
        "what is",
        "cite",
        "sources",
    ),
    "task": (
        "task",
        "todo",
        "plan",
        "execute",
        "schedule",
        "workflow",
        "pipeline",
    ),
    "bridge": (
        "bridge",
        "external",
        "telegram",
        "discord",
        "webhook",
        "integrat",
    ),
}

# B-3 forge intents (deterministic, checked before keyword scoring):
# release ("ship/deploy/release my/the/it …") wins over draft, and draft
# requires a build/create/make verb naming a product noun (tool/app/…).
# Plain debug ("fix the bug") has neither shape and stays `coding` below.
FORGE_DRAFT_DOMAIN = "forge-draft"
FORGE_RELEASE_DOMAIN = "forge-release"

_FORGE_RELEASE_PHRASES: tuple[str, ...] = (
    "ship my",
    "ship the",
    "ship it",
    "deploy my",
    "deploy the",
    "deploy it",
    "release my",
    "release the",
    "release it",
)
_FORGE_DRAFT_RE = re.compile(
    r"\b(?:build|create|make)\s+(?:me\s+)?(?:a|an|the)\s+"
    r"(?:[a-z0-9][a-z0-9 _-]{0,60}?\s)?"
    r"(?:tool|app|application|project|dashboard|website|service|cli)\b"
)

# LE-18 deterministic intents (checked before keyword scoring, mirroring the
# forge pre-checks above). Live probes showed the bare keyword table misses
# all of these shapes, so they fell through to the LLM router (history-blind,
# unguided) or to the zero-score first-registered fallback (coding-agent):
#
# * coding request: a write/create/implement/give verb near a code artefact
#   noun, a language + artefact pair, a fix/debug near bug/code vocabulary,
#   or the explicit "just the code" shape;
# * writing request: a draft/compose/write verb near an email/letter/message
#   noun. The approved roster has no writing domain, so this maps to
#   "general" (which pick_domain_agent resolves to the seeded research-agent);
# * explanation: explain-led / why-led / how-led asks and "in simple terms"
#   phrasing. Explanations are general knowledge, explicitly NOT coding
#   unless a coding request is also present (checked first);
# * whole-message greeting: routed to general, never to a specialist.
# Order matters: coding wins over explanation (a fix/code request inside an
# explanation is still a coding ask); writing and explanation both land on
# general. Bare "what is" is deliberately NOT an explanation intent: the
# existing research keyword scoring already maps it (and word-form
# arithmetic) to research, and the fast-path audit reason pins that.
GENERAL_DOMAIN = "general"

_CODING_REQUEST_RE = re.compile(
    r"\b(?:write|create|implement|generate|produce|code|program|give\s+me|show\s+me)"
    r"(?:\s+\w+){0,4}?\s+"
    r"(?:code|function|program|programme|script|class|method|snippet|module)\b"
    r"|\b(?:fix|debug)\b(?:\s+\w+){0,4}?\s+(?:bug|error|code|function|script)\b"
    r"|\b(?:python|javascript|typescript|java|c\+\+|c#|rust|golang)\b"
    r"(?:\s+\w+){0,2}?\s+(?:code|function|program|script)\b"
    r"|\bjust\s+the\s+code\b"
)
_WRITING_REQUEST_RE = re.compile(
    r"\b(?:draft|compose|write|prepare)\b(?:\s+\w+){0,5}?\s+"
    r"(?:e?-?mail|letter|message|note|reply|response|memo)\b"
)
_EXPLAIN_RE = re.compile(
    r"^\s*(?:please\s+)?(?:explain|why|how\s+(?:does|do|is|are|can))\b"
    r"|\btell\s+me\s+why\b"
    r"|\bexplain\s+why\b"
    r"|\bin\s+(?:simple\s+terms|plain\s+english)\b"
    r"|\bsimply\s+put\b"
)
_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|greetings|good\s+morning|good\s+afternoon|good\s+evening)\b[!. ]*$"
)

# A follow-up continues the previous turn instead of stating a fresh topic:
# a leading continuation marker ("And which month...", "What about...") or an
# anaphoric pronoun ("there", "that", "it") near the front of a short ask.
_FOLLOWUP_LEAD_RE = re.compile(r"^\s*(?:and|also|so|then|what\s+about|how\s+about)\b")
_FOLLOWUP_PRONOUNS = frozenset({"there", "that", "this", "it", "they", "them", "those", "these"})


def is_followup_message(message: str) -> bool:
    """Whether ``message`` reads as a continuation of a prior turn (LE-18)."""
    text = message.strip().lower()
    if not text:
        return False
    if _FOLLOWUP_LEAD_RE.match(text):
        return True
    tokens = re.findall(r"[a-z0-9]+", text)
    if len(tokens) > 12:
        return False
    # Only an early pronoun counts: a later "that" is usually a relative
    # clause ("a function that reverses..."), not an anaphoric follow-up.
    return any(token in _FOLLOWUP_PRONOUNS for token in tokens[:4])


def prior_domain_from_context(context: dict[str, object] | None) -> str | None:
    """Return the server-stamped prior-turn domain from ``context``, if any."""
    if not isinstance(context, dict):
        return None
    for key in ("_prior_domain", "prior_domain"):
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return None


def _deterministic_intent(text: str) -> str | None:
    """Map the LE-18 deterministic intents on already-lowercased ``text``."""
    if _CODING_REQUEST_RE.search(text):
        return "coding"
    if _WRITING_REQUEST_RE.search(text):
        return GENERAL_DOMAIN
    if _EXPLAIN_RE.search(text):
        return GENERAL_DOMAIN
    if _GREETING_RE.match(text):
        return GENERAL_DOMAIN
    return None


_WORD_RE = re.compile(r"[a-z0-9]+(?:[ _-][a-z0-9]+)*")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
# Tokens shared by nearly every agent name/id: they carry no routing signal.
_GENERIC_AGENT_TOKENS = frozenset({"agent", "department", "the", "and", "for"})


def _keywords_for(domain: str) -> tuple[str, ...]:
    return DOMAIN_KEYWORDS.get(domain.strip().lower(), ())


class MessageRouter:
    """Route messages to agents by domain keyword scoring.

    Usage::

        router = MessageRouter()
        router.register_agent(agent)
        agent = await router.route("assess the risk of this finding", {})
    """

    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}
        self._lock = RLock()
        self._log = structlog.get_logger(__name__)

    def register_agent(self, agent: Agent) -> Agent:
        """Register (or replace) an agent by its id. Returns the agent."""
        with self._lock:
            self._agents[agent.id] = agent
        self._log.info("router.agent_registered", agent_id=agent.id, domain=agent.domain)
        return agent

    def unregister_agent(self, agent_id: str) -> bool:
        """Remove an agent; returns True if it existed."""
        with self._lock:
            return self._agents.pop(agent_id, None) is not None

    def list_agents(self) -> list[Agent]:
        """Return all registered agents in registration order."""
        with self._lock:
            return list(self._agents.values())

    def detect_domain(self, message: str) -> str | None:
        """Return the highest-scoring domain for ``message``.

        Ties are resolved deterministically to the first domain declared in
        :data:`DOMAIN_KEYWORDS` (the strict-greater comparison keeps the first
        maximum). ``None`` is returned only for blank/whitespace-only input or
        when no domain scores above zero -- a tie is never ``None``.
        """
        text = message.strip().lower()
        if not text:
            return None
        # Forge intents first: release is decision-required (never a draft),
        # draft requires the product-noun shape above. Neither reuses the
        # generic scoring below, so "build a feature" cannot draft by score.
        if any(phrase in text for phrase in _FORGE_RELEASE_PHRASES):
            return FORGE_RELEASE_DOMAIN
        if _FORGE_DRAFT_RE.search(text):
            return FORGE_DRAFT_DOMAIN
        # LE-18 deterministic intents next (coding/writing/explanation/
        # greeting), before the blunt keyword scoring below.
        intent = _deterministic_intent(text)
        if intent is not None:
            return intent
        words = set(_WORD_RE.findall(text))
        phrases = text  # multi-word keywords matched by substring
        best_domain: str | None = None
        best_score = 0
        for domain, keywords in DOMAIN_KEYWORDS.items():
            score = 0
            for keyword in keywords:
                kw = keyword.lower()
                if " " in kw:
                    if kw in phrases:
                        score += 2  # phrase match is a strong signal
                elif kw in words or kw in phrases:
                    score += 1
            if score > best_score:
                best_score = score
                best_domain = domain
        return best_domain if best_score > 0 else None

    def deterministic_domain(self, message: str) -> str | None:
        """Return the deterministic (non-scoring) domain for ``message``.

        Covers the forge intents and the LE-18 coding/writing/explanation/
        greeting intents. ``None`` means the keyword scorer (or the caller's
        LLM/decision layers) must decide.
        """
        text = message.strip().lower()
        if not text:
            return None
        if any(phrase in text for phrase in _FORGE_RELEASE_PHRASES):
            return FORGE_RELEASE_DOMAIN
        if _FORGE_DRAFT_RE.search(text):
            return FORGE_DRAFT_DOMAIN
        return _deterministic_intent(text)

    async def route(self, message: str, context: dict[str, object] | None = None) -> Agent:
        """Pick the best agent for ``message``.

        Selection order:
        1. The canonical ``<domain>-agent`` (else best name score) among
           agents whose domain matches :meth:`detect_domain`.
        2. For a signal-free follow-up, the prior turn's domain carried in
           ``context`` (``_prior_domain``/``prior_domain``, LE-18).
        3. A scored specialist whose name score is at least 2 or whose
           domain is corroborated by the message keywords; a weak winner
           falls back to the research/general agent.
        4. The research/general agent, else the first registered.

        Raises :exc:`ValueError` if no agents are registered.
        """
        with self._lock:
            agents = list(self._agents.values())
        if not agents:
            raise ValueError("No agents registered — cannot route message.")

        domain = self.detect_domain(message)
        if domain is None:
            # LE-18: a pronoun-led/short continuation inherits the prior
            # turn's domain instead of defaulting to a specialist. Only a
            # signal-free follow-up inherits; a fresh ask with its own
            # detected domain always wins (checked above by ordering).
            prior_domain = prior_domain_from_context(context)
            if prior_domain is not None and is_followup_message(message):
                picked = pick_domain_agent(agents, prior_domain, message)
                if picked is not None:
                    self._log.info(
                        "router.followup_inherited",
                        domain=prior_domain,
                        agent_id=picked.id,
                    )
                    return picked
        if domain is not None:
            picked = pick_domain_agent(agents, domain, message)
            if picked is not None:
                self._log.info("router.routed", domain=domain, agent_id=picked.id)
                return picked
        # No agent owns the detected domain (or none was detected): score each
        # agent by its own domain keywords plus name/id token overlap, so
        # dynamically-registered agents are reachable without a keyword table.
        scored = sorted(
            agents,
            key=lambda a: self._score(a.domain, message) + self._name_score(a, message),
            reverse=True,
        )
        best = scored[0]
        best_name_score = self._name_score(best, message)
        best_domain_score = self._score(best.domain, message)
        best_score = best_domain_score + best_name_score
        if best_score > 0:
            corroborated = (
                domain is not None and best.domain.strip().lower() == domain.lower()
            ) or best_domain_score > 0
            if best_name_score >= 2 or corroborated:
                self._log.info("router.routed", domain=best.domain, agent_id=best.id)
                return best
            # Weak specialist winner (e.g. a name-score-1 tie): registration
            # order must not decide. Fall back to the research/general agent.
            fallback = pick_domain_agent(agents, "general", message)
            if fallback is not None:
                self._log.info("router.fallback_general", agent_id=fallback.id)
                return fallback

        # Zero-signal path (LE-18): registration order must not crown the
        # first seeded specialist (coding-agent) for a signal-free ask —
        # the LE-10 general/research fallback applies here too. The
        # first-registered fallback remains only for rosters with no
        # general/research agent at all.
        fallback = pick_domain_agent(agents, GENERAL_DOMAIN, message)
        if fallback is not None:
            self._log.info("router.fallback_general", agent_id=fallback.id)
            return fallback

        for agent in agents:
            if agent.domain.strip().lower() == "general":
                self._log.info("router.fallback_general", agent_id=agent.id)
                return agent
        self._log.info("router.fallback_first", agent_id=agents[0].id)
        return agents[0]

    @staticmethod
    def _name_score(agent: Agent, message: str) -> int:
        """Count message words that also occur in the agent's id/name/domain."""
        words = {w for w in _TOKEN_RE.findall(message.strip().lower()) if len(w) >= 3}
        if not words:
            return 0
        raw_tokens = _TOKEN_RE.findall(f"{agent.id} {agent.name} {agent.domain}".lower())
        tokens = {t for t in raw_tokens if len(t) >= 3 and t not in _GENERIC_AGENT_TOKENS}
        return len(words & tokens)

    @staticmethod
    def _score(domain: str, message: str) -> int:
        text = message.strip().lower()
        words = set(_WORD_RE.findall(text))
        score = 0
        for keyword in _keywords_for(domain):
            kw = keyword.lower()
            if " " in kw:
                if kw in text:
                    score += 2
            elif kw in words or kw in text:
                score += 1
        return score


def pick_domain_agent(agents: list[Agent], domain: str, message: str = "") -> Agent | None:
    """Pick the agent for ``domain`` deterministically, order-independent where it matters.

    Preference: the canonical ``<domain>-agent`` id (the seeded identity),
    else the best name score against ``message`` (ties keep roster order),
    else the first candidate. The pseudo-domain ``"general"`` maps
    explicitly to the seeded ``research-agent`` when present, else to a
    ``general``-domain agent, else to the ``research`` domain.
    """
    wanted = domain.strip().lower()
    if not wanted:
        return None
    if wanted == "general":
        for agent in agents:
            if agent.id.strip().lower() == "research-agent":
                return agent
        candidates = [a for a in agents if a.domain.strip().lower() == "general"]
        canonical = "general-agent"
        if not candidates:
            candidates = [a for a in agents if a.domain.strip().lower() == "research"]
            canonical = "research-agent"
    else:
        candidates = [a for a in agents if a.domain.strip().lower() == wanted]
        canonical = f"{wanted}-agent"
    if not candidates:
        return None
    for agent in candidates:
        if agent.id.strip().lower() == canonical:
            return agent
    return max(candidates, key=lambda a: MessageRouter._name_score(a, message))


__all__ = [
    "DOMAIN_KEYWORDS",
    "FORGE_DRAFT_DOMAIN",
    "FORGE_RELEASE_DOMAIN",
    "GENERAL_DOMAIN",
    "MessageRouter",
    "is_followup_message",
    "pick_domain_agent",
    "prior_domain_from_context",
]
