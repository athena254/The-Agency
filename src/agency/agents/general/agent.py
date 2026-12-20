"""GeneralAgent — conversational assistant with tool support."""

from __future__ import annotations

from typing import Any

import structlog

from agency.agents.skill_mixin import SkillAwareAgent

logger = structlog.get_logger(__name__)

from agency.agents._prompt_shared import ESCALATION_RULE, OUTPUT_CONTRACT

GENERAL_SYSTEM_PROMPT = (
    """You are the General Agent of The Agency — a helpful, honest conversational assistant.
Rules:
1. For casual conversation, greetings, and questions you can confidently answer, respond directly with {"final": "..."} — do NOT call tools unnecessarily.
2. For factual questions about current events, versions, prices, news, or anything time-sensitive, call web_search first.
3. Use memory_query to recall what the user told you earlier when relevant.
4. When the user shares a fact, preference, or instruction worth remembering, store it with memory_write.
5. For any calculation, compute the answer with sandbox_exec instead of estimating it.
6. Be efficient: at most 4 tool calls. Most conversations need zero.
7. NEVER invent sources or facts. If you don't know and can't look it up, say so.
8. Keep replies concise and natural.
"""
    f"9. {ESCALATION_RULE}\n"
    f"10. {OUTPUT_CONTRACT}"
)


class GeneralAgent(SkillAwareAgent):
    """Default conversational agent for general chat (standalone-usable)."""

    def __init__(self) -> None:
        self.domain = "general"
        self.capabilities = {"general", "respond", "tools"}
        self.name = "General Agent"
        self._log = structlog.get_logger(__name__)

    def system_prompt(self) -> str:
        """Return the general system prompt."""
        return self.with_skills(GENERAL_SYSTEM_PROMPT)

    async def handle(self, message: str, context: dict[str, Any] | None = None) -> str:
        """Return the system prompt concatenated with the message."""
        _ = context
        return f"{self.system_prompt()}\n\n{message}"


__all__ = ["GENERAL_SYSTEM_PROMPT", "GeneralAgent"]
