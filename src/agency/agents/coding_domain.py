"""CodingAgent — the Agency's single coding domain agent.

It does not implement its own editing or gates. One call goes through
:class:`agency.forge.coding_router.CodingRouter`, which selects exactly one
Forge backend: bounded edits, the apprentice, or an external striker. What
lives inside Forge stays inside Forge: Blacksmith (manager), strikers and
apprentices. A PASS report is evidence, never merge or release authority.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agency.forge.agent_skills import skill_for
from agency.forge.coding_router import AUTO, CodingRouter, CodingTask

DEFAULT_WORKSPACE = Path(__file__).resolve().parents[3]

CODING_SYSTEM_PROMPT = """You are the Coding Agent of The Agency — a disciplined implementer.
Rules:
1. Work only in the repository and isolated worktree you were given.
2. Never edit protected paths, CI, gates, rubrics, gold sets or agent rules.
3. Prefer the smallest bounded change; write or identify the failing test before the fix.
4. Route work through Forge: bounded edits, apprentice, or striker. Never bypass its gates.
5. Report the real gate output, changed files and caveats. A PASS is evidence, not approval.
6. Never merge, push, tag, release or deploy. A named human owns those decisions.
7. Do not invent test results, costs or evidence; say plainly what was not run."""


class CodingAgent:
    """Domain agent for coding work; a facade over the Forge coding router."""

    def __init__(
        self,
        workspace: Path | str | None = None,
        router: CodingRouter | None = None,
    ) -> None:
        self.domain = "coding"
        self.capabilities = {"code", "coding", "edit", "test", "forge"}
        self.name = "Coding Agent"
        self.workspace = Path(workspace) if workspace is not None else DEFAULT_WORKSPACE
        self.router = router if router is not None else CodingRouter()

    def system_prompt(self) -> str:
        """Base rules plus the bounded coding-domain skill bundle."""
        return CODING_SYSTEM_PROMPT + "\n\n" + skill_for("coding")

    async def handle(self, message: str, context: dict[str, Any] | None = None) -> str:
        """Chat-facing surface: the prompt plus the request, like other domains."""
        _ = context
        return f"{CODING_SYSTEM_PROMPT}\n\n{message}"

    def run(
        self,
        task: str,
        *,
        mode: str = AUTO,
        edits: tuple[Mapping[str, Any], ...] = (),
        command: tuple[str, ...] = (),
        repo: Path | str | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> Any:
        """Run one coding task through exactly one Forge backend."""
        workdir = Path(repo) if repo is not None else self.workspace
        order = CodingTask(
            repo=workdir,
            task=task,
            mode=mode,
            edits=tuple(edits),
            command=tuple(command),
            options=dict(options or {}),
        )
        return self.router.run(order)

    async def arun(self, *args: Any, **kwargs: Any) -> Any:
        """Async wrapper that keeps one source of truth for the sync path."""
        return await asyncio.to_thread(self.run, *args, **kwargs)


__all__ = ["CODING_SYSTEM_PROMPT", "DEFAULT_WORKSPACE", "CodingAgent"]
