"""Memory backend factory.

Always builds the AMS-backed adapter. ``settings`` is kept for backwards
compatibility so the public signature does not change.
"""

from __future__ import annotations

import os

from agency.config.settings import AgencySettings
from agency.memory.service.adapter import AMSMemoryAdapter
from agency.memory.service.embedder import Embedder


def memory_path(default: str = "data/memory.db") -> str:
    """Resolve the service setting and the settings CLI alias consistently."""
    return os.getenv("AGENCY_MEMORY_DB") or os.getenv("AGENCY_MEMORY_DB_PATH") or default


def build_memory_backend(
    db_path: str,
    *,
    settings: AgencySettings | None = None,
    embedder: Embedder | None = None,
) -> AMSMemoryAdapter:
    """Build the AMS-backed legacy memory backend."""

    del settings  # accepted for compatibility; AMS owns storage policy
    return AMSMemoryAdapter(db_path, embedder=embedder)


__all__ = ["build_memory_backend", "memory_path"]
