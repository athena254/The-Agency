"""Adapter seams: provider conversations and terminal process state.

The service owns session identity, scope and generation fencing. An adapter
owns only its conversation or live process state, and talks to the owner
through one :class:`GenerationOutput` sink bound to the session and to the
generation that was current when the adapter started:

* output is split into bounded chunks before publishing, so one provider
  burst can never exceed the store's per-event payload bound;
* every event is attributed to the bound generation. The sink never reads the
  session again, so after a stop (which rotates the generation) it cannot
  adopt the new one: the store refuses the write and the sink latches shut
  instead of retrying;
* terminal state is reported as an honest phase plus an exit code, never as
  a raw process handle, pid, pipe or environment.

Concrete provider and terminal implementations live in their own modules;
this module is only the seam they share.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

__all__ = [
    "MAX_OUTPUT_CHARS",
    "GenerationOutput",
    "OutputSink",
    "ProcessState",
    "ProviderAdapter",
    "Publish",
    "TerminalAdapter",
]

#: One text event carries at most this many characters. The worst-case JSON
#: escape cost is 12 bytes per character (an astral code point becomes two
#: ``\uXXXX`` escapes), so a chunk always stays inside the store's 16 KiB
#: per-event payload bound.
MAX_OUTPUT_CHARS = 1024

#: Terminal process phases this seam reports. Anything else stays unknown.
_PHASES = frozenset({"starting", "running", "exited"})


class Publish(Protocol):
    """The service's fenced writer (the ``IdeService.publish_output`` shape)."""

    def __call__(
        self, session_id: str, *, generation: int, kind: str, payload: dict[str, Any]
    ) -> int | None: ...


class OutputSink(Protocol):
    """Generation-bound output handed to one adapter instance."""

    @property
    def generation(self) -> int: ...

    def emit(self, kind: str, payload: Mapping[str, Any]) -> int | None: ...

    def text(self, kind: str, text: str) -> int: ...


class GenerationOutput:
    """Publishes bounded output attributed to one admitted generation.

    ``publish`` is the service's fenced writer. Once it refuses a write
    (``None``: the generation was superseded) the sink latches shut and never
    retries under a newer generation.
    """

    def __init__(
        self,
        publish: Publish,
        *,
        session_id: str,
        generation: int,
        max_chars: int = MAX_OUTPUT_CHARS,
    ) -> None:
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session_id is required")
        if not isinstance(generation, int) or generation < 1:
            raise ValueError("generation must be a positive integer")
        if not isinstance(max_chars, int) or max_chars < 1:
            raise ValueError("max_chars must be a positive integer")
        self._publish = publish
        self._session_id = session_id
        self._generation = generation
        self._max_chars = max_chars
        self._writable = True

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def writable(self) -> bool:
        return self._writable

    def emit(self, kind: str, payload: Mapping[str, Any]) -> int | None:
        """Publish one event; returns its sequence or ``None`` when superseded."""
        if not self._writable:
            return None
        seq = self._publish(
            self._session_id, generation=self._generation, kind=kind, payload=dict(payload)
        )
        if seq is None:
            self._writable = False
        return seq

    def text(self, kind: str, text: str) -> int:
        """Publish ``text`` as bounded chunks; stops at the first refusal.

        Returns the number of chunks written. A partial write is possible by
        design: earlier chunks are already durable when a stop supersedes the
        generation mid-stream.
        """
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        written = 0
        for start in range(0, len(text), self._max_chars):
            chunk = text[start : start + self._max_chars]
            if self.emit(kind, {"text": chunk}) is None:
                break
            written += 1
        return written


@dataclass(frozen=True)
class ProcessState:
    """Honest live-process state: a phase and, only after exit, its code."""

    phase: str
    exit_code: int | None = None

    def __post_init__(self) -> None:
        if self.phase not in _PHASES:
            raise ValueError(f"unknown process phase: {self.phase!r}")
        if self.phase == "exited":
            if not isinstance(self.exit_code, int) or isinstance(self.exit_code, bool):
                raise ValueError("an exited process must report its exit code")
        elif self.exit_code is not None:
            raise ValueError("a live process has no exit code")

    def view(self) -> dict[str, Any]:
        """Owner-facing projection: no handle, pid, pipe or environment."""
        return {"phase": self.phase, "exit_code": self.exit_code}


class ProviderAdapter(Protocol):
    """A provider conversation for one session.

    ``start``/``stop`` match the service's ``Worker`` seam; ``send`` and
    ``cancel`` drive the conversation itself.
    """

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None: ...

    def send(self, prompt: str) -> None: ...

    def cancel(self) -> None: ...

    def stop(self, session: dict[str, Any]) -> None: ...


class TerminalAdapter(Protocol):
    """An interactive terminal for one session; owns only live process state."""

    def start(self, session: dict[str, Any], turn: dict[str, Any] | None = None) -> None: ...

    def state(self) -> ProcessState: ...

    def stop(self, session: dict[str, Any]) -> None: ...
