"""Deterministic, rebuildable capability discovery index.

The index is a read model over adapter projections. It is never
authoritative for publication, revocation, permission, or exact
version content. Callers must re-resolve a ref through an adapter
or resolver before using it for composition, approval, evaluation,
or execution.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from agency.capability.adapters import (
    AgentBlueprintCapabilityAdapter,
    CapabilityAdapter,
    PromptCapabilityAdapter,
    SkillCapabilityAdapter,
    ToolCapabilityAdapter,
    WorkflowCapabilityAdapter,
)
from agency.capability.contract import (
    CapabilityContract,
    CapabilityRef,
    CapabilityType,
)
from agency.capability.resolver import CapabilityResolver

_UNVERIFIED_STATES = frozenset(
    {"PUBLISHED_UNATTESTED", "REGISTERED_UNVERIFIED", "DRAFT", "TESTING"}
)

#: Default lazy-rebuild TTL for :class:`CapabilityIndex` (C-3): a skill or
#: prompt published after startup becomes discoverable within this window
#: without a restart and without registry hooks.
DEFAULT_TTL_S = 30.0
CAPABILITY_INDEX_TTL_ENV = "AGENCY_CAPABILITY_INDEX_TTL_S"


@dataclass(frozen=True)
class CapabilityQuery:
    text: str = ""
    capability_type: CapabilityType | None = None
    tags: tuple[str, ...] = ()
    include_unverified: bool = False
    limit: int = 50

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError(f"invalid text: {self.text!r}")
        if len(self.text) > 500:
            raise ValueError(f"invalid text length: {len(self.text)}")
        raw_type: object = self.capability_type
        if raw_type is None:
            resolved_type = None
        elif isinstance(raw_type, CapabilityType):
            resolved_type = raw_type
        elif isinstance(raw_type, str):
            resolved_type = CapabilityType.from_value(raw_type)
        else:
            raise TypeError(f"invalid capability_type: {raw_type!r}")
        object.__setattr__(self, "capability_type", resolved_type)
        tags = tuple(self.tags) if self.tags is not None else ()
        for tag in tags:
            if not isinstance(tag, str):
                raise TypeError(f"invalid tag: {tag!r}")
        object.__setattr__(self, "tags", tags)
        if not isinstance(self.include_unverified, bool):
            raise TypeError(f"invalid include_unverified: {self.include_unverified!r}")
        if type(self.limit) is not int or not 1 <= self.limit <= 500:
            raise ValueError(f"invalid limit: {self.limit!r}")


@dataclass(frozen=True)
class CapabilitySearchResult:
    contract: CapabilityContract

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.contract.ref.to_dict(),
            "name": self.contract.name,
            "lifecycle_state": self.contract.lifecycle_state,
            "native_state": self.contract.native_state,
            "content_digest": self.contract.content_digest,
            "requested_permissions": list(self.contract.requested_permissions),
            "tags": list(self.contract.tags),
        }


@dataclass(frozen=True)
class IndexBuildReport:
    count: int
    types: tuple[str, ...]


class CapabilityIndex:
    """Rebuildable read model over capability adapters.

    Rebuild from native registries via adapters whenever native state
    may have changed. Stale results are a discovery aid only; re-resolve
    through an adapter or resolver before use.

    Lazy TTL rebuild (C-3): :meth:`search`/:meth:`get` rebuild from the
    adapters once ``ttl_s`` seconds (monotonic) have elapsed since the
    last successful build, so capabilities published after startup become
    discoverable without a restart and without registry hooks. A
    never-built index stays empty until an explicit :meth:`rebuild`.
    ``ttl_s=None`` disables expiry; ``ttl_s=0`` rebuilds on every read.
    """

    def __init__(
        self,
        adapters: Iterable[CapabilityAdapter],
        *,
        ttl_s: float | None = DEFAULT_TTL_S,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if ttl_s is not None:
            if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)):
                raise TypeError(f"invalid ttl_s: {ttl_s!r}")
            if math.isnan(ttl_s) or ttl_s < 0:  # NaN or negative
                raise ValueError(f"invalid ttl_s: {ttl_s!r}")
        self._adapters = tuple(adapters)
        self._ttl_s = float(ttl_s) if ttl_s is not None else None
        self._clock = clock
        self._index: dict[tuple[CapabilityType, str, str], CapabilityContract] = {}
        self._built = False
        self._built_at: float | None = None

    @property
    def ttl_s(self) -> float | None:
        """Seconds between lazy rebuilds (``None`` = never expires)."""
        return self._ttl_s

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    def _ensure_fresh(self) -> None:
        """Rebuild lazily once the TTL since the last build has elapsed."""
        if not self._built or self._ttl_s is None or self._built_at is None:
            return
        if self._now() - self._built_at >= self._ttl_s:
            self.rebuild()

    def resolver(self) -> CapabilityResolver:
        """Resolve from the same native sources as discovery, bypassing cached results."""
        return CapabilityResolver(self._adapters)

    def rebuild(self) -> IndexBuildReport:
        built: dict[tuple[CapabilityType, str, str], CapabilityContract] = {}
        for adapter in self._adapters:
            for ref in adapter.list_refs():
                contract = adapter.get(ref.capability_id, ref.version)
                built[
                    (contract.ref.capability_type, contract.ref.capability_id, contract.ref.version)
                ] = contract
        self._index = built
        self._built = True
        self._built_at = self._now()
        types = tuple(sorted({key[0].value for key in built}))
        return IndexBuildReport(count=len(built), types=types)

    def search(self, query: CapabilityQuery) -> list[CapabilitySearchResult]:
        self._ensure_fresh()
        if not self._built:
            return []
        text = query.text.casefold()
        results: list[CapabilitySearchResult] = []
        for contract in sorted(
            self._index.values(),
            key=lambda c: (c.ref.capability_type.value, c.ref.capability_id, c.ref.version),
        ):
            if query.capability_type is not None and (
                contract.ref.capability_type is not query.capability_type
            ):
                continue
            if not query.include_unverified and contract.lifecycle_state in _UNVERIFIED_STATES:
                continue
            if text:
                haystack = (
                    f"{contract.name} {contract.description} {contract.ref.capability_id}"
                ).casefold()
                if text not in haystack:
                    continue
            if query.tags and not set(query.tags).issubset(set(contract.tags)):
                continue
            results.append(CapabilitySearchResult(contract))
            if len(results) >= query.limit:
                break
        return results

    def get(self, ref: CapabilityRef) -> CapabilityContract | None:
        """Return the indexed contract for ``ref``, or ``None``.

        Index lookup only (after the lazy TTL rebuild): the indexed record
        may still be stale within its TTL window. Re-resolve via adapter
        before use.
        """
        self._ensure_fresh()
        return self._index.get((ref.capability_type, ref.capability_id, ref.version))

    def is_stale(self, contract: CapabilityContract) -> bool:
        stored = self.get(contract.ref)
        if stored is None:
            return True
        return stored.content_digest != contract.content_digest

    def __len__(self) -> int:
        return len(self._index)


def _ttl_from_env() -> float:
    raw = os.environ.get(CAPABILITY_INDEX_TTL_ENV, "").strip()
    if not raw:
        return DEFAULT_TTL_S
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TTL_S
    return value if value >= 0 and not math.isnan(value) else DEFAULT_TTL_S


def build_capability_index(
    *,
    skills: Any,
    prompts: Any,
    tools: Any,
    factory: Any = None,
    workflows: Any = None,
    attestation_lookup: Any = None,
    ttl_s: float | None = None,
    clock: Callable[[], float] | None = None,
) -> CapabilityIndex:
    """Project the supplied native registries into one index.

    ``ttl_s`` defaults to the ``AGENCY_CAPABILITY_INDEX_TTL_S`` env value,
    else :data:`DEFAULT_TTL_S` — the owner-tunable knob for the lazy TTL
    rebuild (C-3).
    """

    def skill_ids() -> list[str]:
        rows = skills._conn.execute("SELECT DISTINCT skill_id FROM skills").fetchall()
        return [row[0] for row in rows]

    def prompt_ids() -> list[str]:
        return [spec.prompt_id for spec in prompts.list_specs()]

    index = CapabilityIndex(
        [
            SkillCapabilityAdapter(
                skills, attestation_lookup=attestation_lookup, list_ids=skill_ids
            ),
            PromptCapabilityAdapter(
                prompts, attestation_lookup=attestation_lookup, list_ids=prompt_ids
            ),
            ToolCapabilityAdapter(tools),
            *(
                [AgentBlueprintCapabilityAdapter(factory, list_ids=factory.list_ids)]
                if factory is not None
                else []
            ),
            *(
                [WorkflowCapabilityAdapter(workflows, list_ids=workflows.list_ids)]
                if workflows is not None
                else []
            ),
        ],
        ttl_s=_ttl_from_env() if ttl_s is None else ttl_s,
        clock=clock,
    )
    index.rebuild()
    return index


__all__ = [
    "CAPABILITY_INDEX_TTL_ENV",
    "DEFAULT_TTL_S",
    "CapabilityIndex",
    "CapabilityQuery",
    "CapabilitySearchResult",
    "IndexBuildReport",
    "build_capability_index",
]
