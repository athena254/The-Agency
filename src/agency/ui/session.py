"""Session state for the unified UI (T03).

Models what a UI session knows: signed out, connecting, ready, degraded or
expired. Authorization and service health are separate facts - a healthy
service never implies an authorized profile, and a failed refresh degrades
but does not authorize anything.

One rule drives every private read: an authorized profile is resolved
*before* any private data is fetched, selection is restored only inside a
permitted scope, and a result is applied only when it belongs to the current
generation and profile. A delayed answer for an old profile can never modify
the new screen.

Locking discards local history that may contain sensitive text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class SessionState(str, Enum):
    SIGNED_OUT = "signed_out"
    CONNECTING = "connecting"
    READY = "ready"
    DEGRADED = "degraded"
    EXPIRED = "expired"


@dataclass(frozen=True)
class ProfileRef:
    """One authorized identity scope: an owner inside a workspace."""

    owner: str
    workspace: str


@dataclass(frozen=True)
class Reference:
    """A record reference that belongs to exactly one profile scope."""

    profile: ProfileRef
    record_id: str

    def matches(self, profile: ProfileRef) -> bool:
        return self.profile == profile


class Client(Protocol):
    """What the session needs from a client; the fake client implements it."""

    async def resolve_profile(self, owner: str, workspace: str) -> ProfileRef | None: ...

    async def revoke(self, profile: ProfileRef) -> None: ...


@dataclass
class FakeClient:
    """Deterministic test client: explicit profiles, explicit revocations."""

    profiles: dict[tuple[str, str], ProfileRef] = field(default_factory=dict)
    revoked: set[tuple[str, str]] = field(default_factory=set)
    calls: list[tuple[str, str, str]] = field(default_factory=list)

    async def resolve_profile(self, owner: str, workspace: str) -> ProfileRef | None:
        self.calls.append(("resolve", owner, workspace))
        if (owner, workspace) in self.revoked:
            return None
        return self.profiles.get((owner, workspace))

    async def revoke(self, profile: ProfileRef) -> None:
        self.calls.append(("revoke", profile.owner, profile.workspace))
        self.revoked.add((profile.owner, profile.workspace))


class Session:
    """One UI session: authorization scope, selection, history, fencing."""

    def __init__(self, client: Client, *, notification_limit: int = 3) -> None:
        self._client = client
        self.state = SessionState.SIGNED_OUT
        self.profile: ProfileRef | None = None
        self.service_healthy = False
        self.selection: str | None = None
        # Bounded history of display lines for the current profile only.
        self.history: list[str] = []
        self.generation = 0
        self.notifications: list[str] = []
        self._notification_limit = notification_limit

    # -- authorization --------------------------------------------------- #
    async def connect(self, owner: str, workspace: str) -> bool:
        """Resolve an authorized profile before any private read."""
        self.state = SessionState.CONNECTING
        self.generation += 1
        generation = self.generation
        profile = await self._client.resolve_profile(owner, workspace)
        if generation != self.generation:
            return False  # superseded while resolving
        if profile is None:
            self.state = SessionState.EXPIRED if self.profile else SessionState.SIGNED_OUT
            self.profile = None
            self._discard_private()
            return False
        if self.profile != profile:
            self._discard_private()
        self.profile = profile
        self.state = SessionState.READY
        return True

    async def switch(self, owner: str, workspace: str) -> bool:
        """Switch profiles; local history never crosses the scope boundary."""
        return await self.connect(owner, workspace)

    def set_service_health(self, healthy: bool) -> None:
        """Health is its own fact; it never authorizes a profile."""
        self.service_healthy = healthy
        if healthy and self.state is SessionState.DEGRADED:
            self.state = SessionState.READY if self.profile else SessionState.SIGNED_OUT

    async def refresh(self) -> bool:
        """Re-resolve the current profile; a failure degrades, never authorizes."""
        if self.profile is None:
            self.state = SessionState.SIGNED_OUT
            return False
        ok = await self.connect(self.profile.owner, self.profile.workspace)
        if not ok:
            self.state = SessionState.DEGRADED
        return ok

    async def revoke_current(self) -> None:
        """Revoke while a request may be in flight: bump the generation."""
        if self.profile is not None:
            await self._client.revoke(self.profile)
        self.generation += 1
        self.profile = None
        self.state = SessionState.SIGNED_OUT
        self._discard_private()

    def mark_expired(self) -> None:
        self.generation += 1
        self.state = SessionState.EXPIRED
        self._discard_private()

    def lock(self) -> None:
        """Lock the session: sensitive local history is discarded."""
        self.generation += 1
        self.profile = None
        self.state = SessionState.SIGNED_OUT
        self._discard_private()

    # -- private reads --------------------------------------------------- #
    def begin_request(self) -> int:
        """Return the generation a result must match to be applied."""
        if self.profile is None:
            raise PermissionError("no authorized profile")
        return self.generation

    def apply_result(self, generation: int, profile: ProfileRef, text: str) -> bool:
        """Apply a delayed result only if it belongs to the current screen."""
        if generation != self.generation or profile != self.profile:
            return False
        self.history = [*self.history[-199:], text]
        return True

    def restore_selection(self, record_id: str, permitted: set[str]) -> bool:
        """Restore a selection only within the current permitted scope."""
        if self.profile is None or record_id not in permitted:
            self.selection = None
            return False
        self.selection = record_id
        return True

    def visible_references(self, references: list[Reference]) -> list[Reference]:
        """Show only references of the current profile; no previews leak."""
        if self.profile is None:
            return []
        return [ref for ref in references if ref.matches(self.profile)]

    # -- display --------------------------------------------------------- #
    def notify(self, text: str) -> bool:
        """Bounded, deduplicated notifications (rate limit by count)."""
        if not text or text in self.notifications:
            return False
        self.notifications = [*self.notifications, text][-self._notification_limit :]
        return True

    def clear(self) -> None:
        """/clear: drop the transcript but keep the authorized scope."""
        self.history = []

    def quit(self) -> None:
        """Quit: nothing private survives in memory."""
        self.lock()

    def _discard_private(self) -> None:
        self.selection = None
        self.history = []
        self.notifications = []
