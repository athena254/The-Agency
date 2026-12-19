"""Forge work-order drafting and validation (T08).

A draft separates what is purely local (planning notes) from what the server
accepts (the ordered fields below). Rules:

* a complete spec opens a review preview and nothing else - validation and
  preview never write, call a model, run a runner, insert a queue item or
  touch the network;
* any edit invalidates a prior review;
* a scope change (the server-authorized repository identity) warns before it
  discards the draft;
* repository identity is never inferred from a local checkout - it is only
  ever the value the server provided;
* export is optional and explicit, with a destination and an overwrite check.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

FIELDS: Final[tuple[str, ...]] = (
    "title",
    "goal",
    "scope",
    "acceptance",
    "tests",
    "non_goals",
)

SERVER_FIELDS: Final[tuple[str, ...]] = (*FIELDS, "repo_id")

MAX_FIELD_CHARS: Final = 4000


@dataclass
class ForgeDraft:
    """One work order under construction."""

    title: str = ""
    goal: str = ""
    scope: str = ""
    acceptance: str = ""
    tests: str = ""
    non_goals: str = ""
    # Local-only planning context: never part of a server submission.
    local_notes: str = ""
    # The repository identity the server authorized; never inferred locally.
    repo_id: str = ""
    _review_fingerprint: tuple[tuple[str, str], ...] | None = field(
        default=None, repr=False, compare=False
    )
    _focus: int = field(default=0, repr=False, compare=False)

    # -- editing --------------------------------------------------------- #
    def edit(self, name: str, value: str) -> None:
        """Set one field; any edit invalidates a prior review."""
        if name not in FIELDS:
            raise ValueError(f"unknown field {name!r}")
        if len(value) > MAX_FIELD_CHARS:
            raise ValueError(f"{name} exceeds {MAX_FIELD_CHARS} characters")
        setattr(self, name, value)
        self._review_fingerprint = None

    def notes(self, text: str) -> None:
        """Local planning notes; editing them does not invalidate the review."""
        self.local_notes = text

    # -- validation ------------------------------------------------------ #
    def invalid(self) -> dict[str, str]:
        problems: dict[str, str] = {}
        for name in FIELDS:
            value = getattr(self, name).strip()
            if not value:
                problems[name] = "missing"
            elif len(value) < 3:
                problems[name] = "too short"
        return problems

    def complete(self) -> bool:
        return not self.invalid()

    def missing(self) -> list[str]:
        problems = self.invalid()
        return [name for name in FIELDS if name in problems]

    def focus(self) -> str | None:
        """The field the cursor should be on: the first missing one."""
        missing = self.missing()
        if not missing:
            return None
        self._focus = min(self._focus, len(missing) - 1)
        return missing[self._focus]

    def focus_next(self) -> str | None:
        missing = self.missing()
        if not missing:
            return None
        self._focus = (self._focus + 1) % len(missing)
        return missing[self._focus]

    def focus_previous(self) -> str | None:
        missing = self.missing()
        if not missing:
            return None
        self._focus = (self._focus - 1) % len(missing)
        return missing[self._focus]

    # -- review ---------------------------------------------------------- #
    def _fingerprint(self) -> tuple[tuple[str, str], ...]:
        return tuple((name, getattr(self, name)) for name in SERVER_FIELDS)

    def preview(self) -> dict[str, str] | None:
        """A complete spec opens a review preview and nothing else."""
        if not self.complete():
            return None
        self._review_fingerprint = self._fingerprint()
        return {name: getattr(self, name).strip() for name in SERVER_FIELDS}

    @property
    def reviewed(self) -> bool:
        return self._review_fingerprint is not None and (
            self._review_fingerprint == self._fingerprint()
        )

    # -- scope change ---------------------------------------------------- #
    def has_content(self) -> bool:
        return any(getattr(self, name).strip() for name in FIELDS)

    def change_scope(self, repo_id: str, *, confirmed: bool = False) -> str:
        """Warn before discarding; a confirmed change clears the draft."""
        if repo_id == self.repo_id:
            return ""
        if self.has_content() and not confirmed:
            return (
                f"Changing scope from {self.repo_id or '(none)'} to {repo_id} "
                "discards this draft. Confirm to continue."
            )
        self.repo_id = repo_id
        if confirmed:
            self.discard()
        return ""

    def discard(self) -> None:
        for name in FIELDS:
            setattr(self, name, "")
        self.local_notes = ""
        self._review_fingerprint = None

    # -- export ---------------------------------------------------------- #
    def export(self, destination: str | Path, *, overwrite: bool = False) -> Path:
        """Explicit optional export; requires a current review and a clear path."""
        if not self.reviewed:
            raise PermissionError("review the complete spec before exporting")
        path = Path(destination)
        if path.exists() and not overwrite:
            raise FileExistsError(f"{path} exists; pass overwrite=True to replace it")
        payload = {
            "server_fields": {name: getattr(self, name) for name in SERVER_FIELDS},
            "local_notes": self.local_notes,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
