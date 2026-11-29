"""Lattice-governed locked memory with full per-field policy (ADR-005).

A :class:`GovernedMemoryGrant` is the recorded, time-limited decision that
unlocks a scoped view of one owner's memory. :class:`DecisionBoundMemoryScope`
projects only permitted fields and binds every read and write to the owner's
memory agent id. It never accepts a caller-supplied agent id and never falls
back to an unscoped store scan.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any

from agency.memory.service.interfaces import MemoryBackend
from agency.memory.service.retrieval import build_fts_match, tokenize
from agency.memory.service.scope import (
    _MAX_CONTENT_CHARS,
    _MAX_QUERY_CHARS,
    _MAX_TITLE_CHARS,
    PrincipalScope,
    _bound_limit,
)
from agency.memory.service.types import MemoryItem, MemoryTier

_MAX_TTL_SECONDS = 86400
_DECISION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_METADATA_PREFIX = "<metadata:"


class FieldLevel(str, Enum):
    """Per-field disclosure level, ordered from least to most permissive."""

    NONE = "none"
    METADATA = "metadata"
    READ = "read"
    WRITE = "write"


_LEVEL_RANK: dict[FieldLevel, int] = {
    FieldLevel.NONE: 0,
    FieldLevel.METADATA: 1,
    FieldLevel.READ: 2,
    FieldLevel.WRITE: 3,
}

DEFAULT_FIELDS: tuple[str, ...] = ("content", "title", "tags", "tier", "created_at")


class GovernedMemoryDenied(PermissionError):
    """Raised when a governed grant blocks disclosure or writing."""


@dataclass(frozen=True)
class GovernedMemoryGrant:
    """Recorded decision bound to one owner principal and a field policy."""

    decision_id: str
    owner: PrincipalScope
    field_levels: Mapping[str, FieldLevel]
    ttl_seconds: int
    expires_at: float
    consumers: tuple[PrincipalScope, ...] = ()
    denials: tuple[PrincipalScope, ...] = ()

    def __post_init__(self) -> None:
        if type(self.decision_id) is not str or _DECISION_ID_RE.fullmatch(self.decision_id) is None:
            raise ValueError("invalid decision id")
        if type(self.owner) is not PrincipalScope:
            raise ValueError("invalid owner principal")
        if type(self.field_levels) is not dict:
            raise ValueError("field levels must be a dict")
        normalized: dict[str, FieldLevel] = {}
        for name, level in self.field_levels.items():
            if type(name) is not str or name not in DEFAULT_FIELDS or type(level) is not FieldLevel:
                raise ValueError("invalid field level policy")
            normalized[name] = level
        for name in DEFAULT_FIELDS:
            normalized.setdefault(name, FieldLevel.NONE)
        object.__setattr__(self, "field_levels", MappingProxyType(normalized))
        if type(self.ttl_seconds) is not int or not 0 < self.ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("invalid grant ttl")
        if (
            type(self.expires_at) is not float
            or not math.isfinite(self.expires_at)
            or self.expires_at <= 0
        ):
            raise ValueError("invalid grant expiry")
        for name in ("consumers", "denials"):
            values = getattr(self, name)
            if type(values) is not tuple or any(type(p) is not PrincipalScope for p in values):
                raise ValueError(f"invalid grant {name}")

    @property
    def agent_id(self) -> str:
        """The owner's memory agent id, derived from the trusted principal."""
        return self.owner.agent_id

    def level(self, field_name: str) -> FieldLevel:
        return self.field_levels.get(field_name, FieldLevel.NONE)

    def allows(self, field_name: str, minimum: FieldLevel) -> bool:
        return _LEVEL_RANK[self.level(field_name)] >= _LEVEL_RANK[minimum]

    def is_expired(self, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        return current >= self.expires_at

    def is_blocked(self) -> bool:
        affected = {self.owner.agent_id}
        affected.update(consumer.agent_id for consumer in self.consumers)
        return any(principal.agent_id in affected for principal in self.denials)

    def check(self, now: float | None = None) -> None:
        """Fail closed if the grant expired or an owner/consumer denied it."""
        if self.is_expired(now):
            raise GovernedMemoryDenied("governed memory grant expired")
        if self.is_blocked():
            raise GovernedMemoryDenied("governed memory grant denied by owner or consumer")


def grant_from_decision(
    *,
    decision_id: str,
    outcome: Any,
    owner: PrincipalScope,
    consumers: tuple[PrincipalScope, ...],
    field_levels: Mapping[str, FieldLevel],
    ttl_seconds: int,
    now: float | None = None,
) -> GovernedMemoryGrant:
    """Issue a governed grant only from a passed, decision-bound lattice result.

    The outcome must carry the same decision id and a literal ``passed`` status;
    an expired, denied, missing-input or vetoed decision can never produce a
    grant. This is the actuator boundary of ADR-005.
    """
    if type(getattr(outcome, "decision_id", None)) is not str:
        raise GovernedMemoryDenied("decision result is not decision-bound")
    if outcome.decision_id != decision_id:
        raise GovernedMemoryDenied("decision id mismatch")
    if (
        getattr(outcome, "status", None) != "passed"
        or getattr(outcome, "granted", None) is not True
    ):
        raise GovernedMemoryDenied("decision did not pass")
    if type(owner) is not PrincipalScope:
        raise GovernedMemoryDenied("invalid owner principal")
    if type(consumers) is not tuple or any(type(c) is not PrincipalScope for c in consumers):
        raise GovernedMemoryDenied("invalid consumer set")
    current = time.time() if now is None else now
    return GovernedMemoryGrant(
        decision_id=decision_id,
        owner=owner,
        field_levels=dict(field_levels),
        ttl_seconds=ttl_seconds,
        expires_at=float(current) + ttl_seconds,
        consumers=consumers,
    )


class DecisionBoundMemoryScope:
    """A governed view of exactly one owner's memory, bound by a decision."""

    def __init__(self, store: MemoryBackend, grant: GovernedMemoryGrant) -> None:
        if not isinstance(store, MemoryBackend) or type(grant) is not GovernedMemoryGrant:
            raise TypeError("governed memory scope requires a memory backend and grant")
        self._store = store
        self._grant = grant
        grant.check()

    @property
    def grant(self) -> GovernedMemoryGrant:
        return self._grant

    @property
    def agent_id(self) -> str:
        return self._grant.agent_id

    @property
    def decision_id(self) -> str:
        return self._grant.decision_id

    def audit_record(self) -> dict[str, Any]:
        """Expose decision id and field levels only, never field values."""
        self._grant.check()
        return {
            "decision_id": self._grant.decision_id,
            "owner_agent_id": self.agent_id,
            "field_levels": {name: self._grant.level(name).value for name in DEFAULT_FIELDS},
            "ttl_seconds": self._grant.ttl_seconds,
            "expires_at": self._grant.expires_at,
            "consumers": len(self._grant.consumers),
            "denied": self._grant.is_blocked(),
        }

    @staticmethod
    def _field_value(name: str, item: MemoryItem) -> Any:
        if name == "content":
            return item.content
        if name == "title":
            return item.content.partition("\n")[0] or None
        if name == "tags":
            return list(item.tags)
        if name == "tier":
            return item.tier.value
        return item.created_at.isoformat()

    def project(self, item: MemoryItem) -> dict[str, Any]:
        """Return only the fields this grant permits, redacting metadata-only ones."""
        if type(item) is not MemoryItem:
            raise TypeError("governed projection requires a MemoryItem")
        view: dict[str, Any] = {}
        for name in DEFAULT_FIELDS:
            level = self._grant.level(name)
            if level is FieldLevel.NONE:
                continue
            view[name] = (
                self._field_value(name, item)
                if level in (FieldLevel.READ, FieldLevel.WRITE)
                else f"{_METADATA_PREFIX}{name}>"
            )
        return view

    async def list_memories(self, *, limit: int = 10) -> list[dict[str, Any]]:
        self._grant.check()
        items = await self._store.list_by_agent(self.agent_id, _bound_limit(limit))
        return [self.project(item) for item in items]

    async def query(self, text: str, *, limit: int = 10) -> list[dict[str, Any]]:
        self._grant.check()
        bounded = _bound_limit(limit)
        if type(text) is not str or len(text) > _MAX_QUERY_CHARS:
            raise ValueError("invalid memory query")
        if not self._grant.allows("content", FieldLevel.READ):
            return []
        match = build_fts_match(text)
        items: list[MemoryItem] = []
        if match:
            try:
                items = await self._store.search_fts(match, agent_id=self.agent_id, limit=bounded)
            except Exception:  # noqa: BLE001 — search failure must not widen scope
                items = []
        if not items:
            candidates = await self._store.list_by_agent(self.agent_id, limit=1000)
            tokens = tokenize(text)
            if not tokens and not text.strip():
                return []
            scored: list[tuple[int, MemoryItem]] = []
            for candidate in candidates:
                haystack = (candidate.content + " " + " ".join(candidate.tags)).lower()
                score = sum(1 for token in tokens if token in haystack)
                if score > 0:
                    scored.append((score, candidate))
            scored.sort(key=lambda pair: (-pair[0], -pair[1].importance))
            items = [candidate for _, candidate in scored[:bounded]]
        return [self.project(item) for item in items]

    async def write(self, content: str, *, title: str | None = None) -> MemoryItem:
        self._grant.check()
        if not self._grant.allows("content", FieldLevel.WRITE):
            raise GovernedMemoryDenied("content is not writable under this grant")
        if type(content) is not str or not content.strip() or len(content) > _MAX_CONTENT_CHARS:
            raise ValueError("invalid memory content")
        text = content.strip()
        if title is not None:
            if not self._grant.allows("title", FieldLevel.WRITE):
                raise GovernedMemoryDenied("title is not writable under this grant")
            if type(title) is not str or len(title) > _MAX_TITLE_CHARS:
                raise ValueError("invalid memory title")
            cleaned = title.strip()
            if cleaned:
                text = f"{cleaned}\n{text}"
        return await self._store.store(
            MemoryItem(agent_id=self.agent_id, content=text, tier=MemoryTier.NORMAL)
        )


__all__ = [
    "DEFAULT_FIELDS",
    "DecisionBoundMemoryScope",
    "FieldLevel",
    "GovernedMemoryDenied",
    "GovernedMemoryGrant",
]
