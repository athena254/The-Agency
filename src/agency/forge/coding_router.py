"""One reusable coding entry point over the Forge backends.

The Agency has one coding domain agent. Under it, Forge owns three execution
backends: bounded edits, the factory's apprentice, and external strikers.
This router is the only place that maps a task to a backend. It adds no
authority: every backend runs inside an isolated worktree with Forge gates,
and a PASS report never authorizes merge or release.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

BOUNDED = "bounded"
APPRENTICE = "apprentice"
STRIKER = "striker"
AUTO = "auto"
MODES: tuple[str, ...] = (AUTO, BOUNDED, APPRENTICE, STRIKER)


class CodingBackend(Protocol):
    """One Forge execution path behind a single, uniform call."""

    name: str

    def run(self, task: CodingTask) -> Any: ...


@dataclass(frozen=True)
class CodingTask:
    """A repo, a goal, and the optional inputs a backend needs."""

    repo: Path
    task: str
    mode: str = AUTO
    edits: tuple[Mapping[str, Any], ...] = ()
    command: tuple[str, ...] = ()
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.repo, Path) or not str(self.repo):
            raise ValueError("repo must be a path")
        if not self.task.strip():
            raise ValueError("task must be nonblank")
        if self.mode not in MODES:
            raise ValueError(f"unknown coding mode: {self.mode!r}")


class BoundedEditBackend:
    """Exact single-occurrence replacements with inspection and security gates."""

    name = BOUNDED

    def run(self, task: CodingTask) -> Any:
        from agency.forge.coding_agent import run_coding_agent

        if not task.edits:
            raise ValueError("bounded mode requires edits")
        return run_coding_agent(
            task.repo,
            edits=list(task.edits),
            **dict(task.options),
        )


class ApprenticeBackend:
    """Factory-issued L0 agent; gated coding agent plus LLM review."""

    name = APPRENTICE

    def run(self, task: CodingTask) -> Any:
        from agency.forge.apprentice import run_apprentice

        return run_apprentice(
            task.repo,
            list(task.command),
            task.task,
            **dict(task.options),
        )


class StrikerBackend:
    """External CLI worker in an isolated worktree."""

    name = STRIKER

    def run(self, task: CodingTask) -> Any:
        from agency.forge.external_agent import run_external_agent

        if not task.command:
            raise ValueError("striker mode requires a command")
        return run_external_agent(
            task.repo,
            list(task.command),
            task.task,
            **dict(task.options),
        )


def default_backends() -> dict[str, CodingBackend]:
    """Build the standard backend map. Injectable for tests and extensions."""
    bounded = BoundedEditBackend()
    apprentice = ApprenticeBackend()
    striker = StrikerBackend()
    return {bounded.name: bounded, apprentice.name: apprentice, striker.name: striker}


class CodingRouter:
    """Dispatch one coding task to exactly one Forge backend."""

    def __init__(self, backends: Mapping[str, CodingBackend] | None = None) -> None:
        self._backends: dict[str, CodingBackend] = (
            dict(backends) if backends is not None else default_backends()
        )

    @property
    def modes(self) -> tuple[str, ...]:
        return tuple(sorted(self._backends))

    def resolve(self, task: CodingTask) -> str:
        """Choose a backend from explicit mode or supplied execution inputs."""
        if task.mode != AUTO:
            if task.mode not in self._backends:
                raise ValueError(f"no coding backend for mode {task.mode!r}")
            return task.mode
        if task.edits:
            return BOUNDED
        if task.command:
            return STRIKER
        raise ValueError(
            "coding needs exact edits, a worker command, or explicit apprentice scaffolding"
        )

    def run(self, task: CodingTask) -> Any:
        mode = self.resolve(task)
        backend = self._backends.get(mode)
        if backend is None:
            raise ValueError(f"no coding backend for mode {mode!r}")
        return backend.run(task)


__all__ = [
    "APPRENTICE",
    "AUTO",
    "BOUNDED",
    "MODES",
    "STRIKER",
    "ApprenticeBackend",
    "BoundedEditBackend",
    "CodingBackend",
    "CodingRouter",
    "CodingTask",
    "StrikerBackend",
    "default_backends",
]
