"""CodingAgent — the Agency's single coding domain agent.

It does not implement its own editing or gates. One call goes through
:class:`agency.forge.coding_router.CodingRouter`, which selects exactly one
Forge backend: bounded edits, the apprentice, or an external striker. What
lives inside Forge stays inside Forge: Blacksmith (manager), strikers and
apprentices. A PASS report is evidence, never merge or release authority.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from agency.agents.skill_bundle import dynamic_skill_prompt
from agency.agents.skill_mixin import SkillAwareAgent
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


class CodingAgent(SkillAwareAgent):
    """Domain agent for coding work; a facade over the Forge coding router."""

    def __init__(
        self,
        workspace: Path | str | None = None,
        router: CodingRouter | None = None,
        skill_refs: Sequence[tuple[str, str]] = (),
        skill_registry: object | None = None,
    ) -> None:
        self.domain = "coding"
        self.capabilities = {"code", "coding", "edit", "test", "forge"}
        self.name = "Coding Agent"
        self.workspace = Path(workspace) if workspace is not None else DEFAULT_WORKSPACE
        self.router = router if router is not None else CodingRouter()
        self.skill_refs = tuple(skill_refs)
        self.skill_registry = skill_registry

    @classmethod
    def from_blueprint(
        cls,
        blueprint: Any,
        *,
        workspace: Path | str | None = None,
        router: CodingRouter | None = None,
        skill_registry: object | None = None,
    ) -> CodingAgent:
        """Build a coding agent with the blueprint's published skill refs."""
        refs = tuple((str(pair[0]), str(pair[1])) for pair in getattr(blueprint, "skill_refs", ()))
        return cls(
            workspace=workspace,
            router=router,
            skill_refs=refs,
            skill_registry=skill_registry,
        )

    def prompt_for(self, task: str = "") -> str:
        """Build the prompt; with a task, disclose only relevant skills."""
        prompt = self.with_skills(CODING_SYSTEM_PROMPT + "\n\n" + skill_for("coding"))
        dynamic = dynamic_skill_prompt(self.skill_refs, registry=self.skill_registry, task=task)
        return prompt + "\n\n" + dynamic if dynamic else prompt

    def system_prompt(self) -> str:
        """Default prompt: base rules plus static and bounded dynamic skills."""
        return self.prompt_for()

    async def handle(self, message: str, context: dict[str, Any] | None = None) -> str:
        """Chat-facing surface: the prompt plus the request, like other domains."""
        _ = context
        return f"{self.prompt_for(message)}\n\n{message}"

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
